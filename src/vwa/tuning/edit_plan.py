"""Immutable public score transaction contract."""

from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
from typing import Any, Literal
from vwa.formats.edit_ir import freeze_mapping
from .edit_policy import EditConflict, EditPolicy, HardBoundaryError


@dataclass(frozen=True)
class EditOperation:
    op: str
    payload: Mapping[str, Any]

    def __post_init__(self):
        object.__setattr__(self, "payload", freeze_mapping(self.payload))


@dataclass(frozen=True)
class EditPlan:
    operations: tuple[EditOperation, ...]
    policy: EditPolicy = EditPolicy()
    expected_source_sha256: str | None = None
    timebase: Literal["music", "seconds", "native_ticks"] = "music"
    ppq: int | None = None
    dry_run: bool = False

    def __post_init__(self):
        object.__setattr__(self, "operations", tuple(self.operations))


@dataclass(frozen=True)
class EditPreview:
    ok: bool
    source_sha256: str
    affected_note_ids: tuple[str, ...]
    created_ids: Mapping[str, str]
    affected_placements: tuple[str, ...]
    shared_reference_impacts: Mapping[str, int]
    capability_rows: tuple[Mapping[str, Any], ...]
    conflicts: tuple[EditConflict, ...]
    warnings: tuple[str, ...]
    stats: Mapping[str, Any]

    def __post_init__(self):
        for key in ("affected_note_ids", "affected_placements", "conflicts", "warnings"):
            object.__setattr__(self, key, tuple(getattr(self, key)))
        for key in ("created_ids", "shared_reference_impacts", "stats"):
            object.__setattr__(self, key, freeze_mapping(getattr(self, key)))
        object.__setattr__(self, "capability_rows", tuple(map(freeze_mapping, self.capability_rows)))


@dataclass(frozen=True)
class EditReceipt:
    ok: bool
    preview: EditPreview
    output_data: Any | None
    output_sha256: str | None
    curve_receipts: tuple[Mapping[str, Any], ...]

    def __post_init__(self):
        object.__setattr__(self, "curve_receipts", tuple(map(freeze_mapping, self.curve_receipts)))


def number(value, minimum=-(2**52), maximum=2**52):
    if type(value) not in (float, int) or not minimum <= value <= maximum or not isfinite(value):
        raise HardBoundaryError("INVALID_GEOMETRY", "Expected a finite number within bounds.")
    return value


def validate_vibrato_patch(patch):
    if not isinstance(patch, Mapping) or {"frequency_hz", "period_ms"} <= patch.keys():
        raise HardBoundaryError("INVALID_GEOMETRY", "Choose either frequency_hz or period_ms.")
    for k, v in patch.items():
        if k == "enabled":
            if type(v) is not bool:
                raise HardBoundaryError("INVALID_GEOMETRY", k)
        else:
            number(v, 1e-9 if k in ("frequency_hz", "period_ms") else -1e8)
    return patch


def validate_note_patch(patch):
    if not isinstance(patch, Mapping):
        raise HardBoundaryError("INVALID_GEOMETRY")
    for key in ("onset", "duration"):
        if key in patch and key + "_s" in patch:
            raise HardBoundaryError("INVALID_GEOMETRY", f"Choose either {key} or {key}_s.")
    flat_vibrato = {k.removeprefix("vibrato."): v for k, v in patch.items() if k.startswith("vibrato.")}
    if flat_vibrato:
        if not isinstance(patch.get("vibrato", {}), Mapping):
            raise HardBoundaryError("INVALID_GEOMETRY")
        validate_vibrato_patch({**patch.get("vibrato", {}), **flat_vibrato})
    for key, value in patch.items():
        if type(value) is float:
            number(value)
        if key in ("expression", "transition"):
            if not isinstance(value, Mapping):
                raise HardBoundaryError("INVALID_GEOMETRY", key)
            for item in value.values():
                if type(item) is float:
                    number(item)
        if key in ("pitch", "duration", "onset", "duration_s", "onset_s"):
            number(value, 1e-12 if key in ("duration", "duration_s") else 0, 127 if key == "pitch" else 2**52)
            if key == "pitch" and type(value) is not int:
                raise HardBoundaryError("INVALID_GEOMETRY", key)
        elif key == "vibrato":
            validate_vibrato_patch(value)
        elif key in ("pronunciation", "lyric") and (
            not isinstance(value, str)
            or len(value) > 300
            or (key == "lyric" and not value.strip())
            or any(ord(c) < 32 for c in value)
        ):
            raise HardBoundaryError("INVALID_GEOMETRY", key)
        elif key == "lyric_kind" and value not in ("syllable", "melisma", "continuation", "breath", "rest", "phonetic"):
            raise HardBoundaryError("INVALID_GEOMETRY", key)
        elif key == "phonemes":
            if not isinstance(value, (list, tuple)) or len(value) > 256:
                raise HardBoundaryError("RESOURCE_LIMIT")
            for phone in value:
                if not isinstance(phone, Mapping) or not isinstance(phone.get("symbol", ""), str):
                    raise HardBoundaryError("INVALID_GEOMETRY")
                allowed = {"symbol", "start_ms", "end_ms", "duration_ratio", "strength", "brLen", "consonant"}
                if unknown := phone.keys() - allowed:
                    raise HardBoundaryError("INVALID_GEOMETRY", f"Unknown phoneme fields: {sorted(unknown)}. "
                                            f"Supported: {sorted(allowed)}")
                for k, v in phone.items():
                    if k != "symbol":
                        number(v, 1e-9 if k == "duration_ratio" else -1e8)
                if "end_ms" in phone and phone["end_ms"] <= phone.get("start_ms", -1e8):
                    raise HardBoundaryError("INVALID_GEOMETRY")
    return patch
