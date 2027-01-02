"""Canonical fields and reversible conversions at the native note boundary."""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
import math
import re
from typing import Any
from vwa.formats.host_capabilities import inspect_project_capabilities
from .edit_plan import number, validate_note_patch
from .edit_policy import EditPolicy, HardBoundaryError, explicit_lock_violated


@dataclass(frozen=True)
class NoteFieldSpec:
    key: str
    group: str
    label: str
    unit: str
    hosts: tuple
    host_variants: tuple
    native_path: tuple
    value_type: str = "number"
    minimum: float = -1e6
    maximum: float = 1e6
    decimals: int = 3
    default: object = None
    creatable: bool = True
    capability_status: str = "direct"
    notes: str = ""


VOC = ("vpr", "vprx", "vsqx")
ALL = ("svp", "ustx", "acep", "acep2", *VOC)
SPECS = {}


def _register(key, hosts, path, kind="number", **options):
    group, _, label = key.rpartition(".")
    spec = NoteFieldSpec(
        key,
        group or "core",
        label,
        label.rpartition("_")[2] if label.endswith(("_ms", "_cents", "_hz", "_rad")) else "",
        hosts,
        options.pop("variants", ()),
        tuple(path.split(".")),
        kind,
        **options,
    )
    for host in hosts:
        SPECS[host, key] = spec


for hosts, paths in [
    (("svp",), "onset duration pitch lyrics phonemes"),
    (("ustx",), "position duration tone lyric lyric"),
    (("acep", "acep2"), "pos dur pitch lyric pron"),
    (VOC, "pos duration number lyric phoneme"),
]:
    for key, path in zip(("onset", "duration", "pitch", "lyric", "pronunciation"), paths.split()):
        _register(
            key,
            hosts,
            path,
            "text" if key in ("lyric", "pronunciation") else "integer",
            minimum=1 if key == "duration" else 0,
            maximum=127 if key == "pitch" else 2**52,
        )
_register("lyric_kind", ALL, "lyric", "kind")
_register("phonemes", ("svp",), "phonemes", "phones")
_register("phonemes", ("ustx",), "phoneme_overrides", "phones")
_register("phonemes", ("acep", "acep2"), "consonant", "phones", notes="Keep brLen and consonant separate.")
for host, path in [("svp", "detune"), ("ustx", "tuning")]:
    _register("fine_tune_cents", (host,), path, minimum=-1200, maximum=1200, default=0)
_register(
    "fine_tune_cents",
    ("acep", "acep2", *VOC),
    "pitch",
    "approx",
    capability_status="approximated",
    notes="Round to a whole MIDI key.",
)
for key, path in dict(
    enabled="dF0Vbr",
    start_ms="tF0VbrStart",
    fade_in_ms="tF0VbrLeft",
    fade_out_ms="tF0VbrRight",
    depth_cents="dF0Vbr",
    frequency_hz="fF0Vbr",
    period_ms="fF0Vbr",
    phase_rad="pF0Vbr",
    modulation="dF0VbrMod",
).items():
    _register(
        "vibrato." + key,
        ("svp",),
        "attributes." + path,
        "bool" if key == "enabled" else "number",
        minimum=-math.pi if key == "phase_rad" else 0,
    )
for key, path in dict(
    offset_ms="tF0Offset",
    left_ms="tF0Left",
    right_ms="tF0Right",
    left_depth_cents="dF0Left",
    right_depth_cents="dF0Right",
).items():
    _register("transition." + key, ("svp",), "attributes." + path, variants=("sv1",))
for key, path in dict(
    enabled="length",
    start_ms="length",
    fade_in_ms="in",
    fade_out_ms="out",
    depth_cents="depth",
    frequency_hz="period",
    period_ms="period",
    phase_rad="shift",
    drift_cents="drift",
).items():
    _register("vibrato." + key, ("ustx",), "vibrato." + path, "bool" if key == "enabled" else "number")
_register("expression.velocity", VOC, "velocity", "integer", minimum=0, maximum=127)
for key, abbr in dict(velocity="vel", opening="ope", breathiness="bre", voice_color="clr").items():
    _register("expression." + key, ("ustx",), abbr, "text" if key == "voice_color" else "number")
for key, path in dict(
    opening="opening", breathiness="breathiness", vocal_mode="vocalMode", voice_color="voiceColor", take_id="takeId"
).items():
    _register(
        "expression." + key,
        tuple(h for h in ALL if h != "ustx" or key == "take_id"),
        path,
        "text" if key in ("vocal_mode", "voice_color", "take_id") else "number",
        creatable=False,
    )
NOTE_FIELD_SPECS = tuple(dict.fromkeys(SPECS.values()))
_FIELD_NAMES = frozenset(key for _, key in SPECS)

TOKENS = {"-": "melisma", "+": "continuation", "br": "breath", "sil": "rest", "pau": "rest", "r": "rest"}


def classify_lyric_token(text, *, literal=False):
    if literal:
        return "syllable"
    return TOKENS.get(text.strip().lower(), "phonetic" if text.startswith(".") else "syllable")


def _path(note, host, spec):
    key = spec.key
    if key == "expression.take_id":
        for obj, prefix in [(note, ()), (note.get("retakes"), ("retakes",))]:
            if isinstance(obj, dict):
                for name in ("takeId", "takeID", "take_id", "activeTakeId", "activeTake", "take"):
                    if name in obj:
                        return (*prefix, name)
    if key == "pronunciation" and host == "acep" and "pronunciation" in note:
        return ("pronunciation",)
    if host == "svp" and key.startswith("vibrato."):
        alias = {
            "dF0Vbr": "tF0VbrDepth",
            "fF0Vbr": "tF0VbrFreq",
            "pF0Vbr": "tF0VbrPhase",
            "dF0VbrMod": "tF0VbrMod",
        }.get(spec.native_path[-1])
        if alias and alias in note.get("attributes", {}):
            return ("attributes", alias)
    return spec.native_path


def take_ids(obj):
    if not isinstance(obj, dict):
        return ()
    values = obj.get("takes", ())
    if isinstance(values, dict):
        return tuple(values)
    return tuple(v.get("id", v.get("uuid")) if isinstance(v, dict) else v for v in values or ())


def _phones(note, host, variant, phones=None):
    attr = note.get("attributes", {})
    if host == "ustx":
        rows = note.get("phoneme_overrides", [])
        names = {"symbol": "phoneme", "start_ms": "offset"}
    elif host == "acep":
        if phones is None:
            return [{"symbol": note.get("pron", ""), "brLen": note.get("brLen"), "consonant": note.get("consonant")}]
        if len(phones) != 1 or set(phones[0]) - {"symbol", "brLen", "consonant"}:
            return False
        for k, v in phones[0].items():
            note["pron" if k == "symbol" else k] = v
        return True
    elif variant == "sv2" or isinstance(note.get("phonemes"), list):
        rows = note.get("phonemes") if isinstance(note.get("phonemes"), list) else attr.get("phonemes", [])
        names = dict(
            symbol="symbol", duration_ratio="durationRatio", strength="strength", start_ms="startMs", end_ms="endMs"
        )
    else:
        if phones is None:
            symbols = note.get("phonemes", "").split()
            return [
                dict(
                    symbol=s,
                    duration_ratio=(attr.get("dur", []) + [1] * len(symbols))[i],
                    strength=(attr.get("strength", []) + [1] * len(symbols))[i],
                )
                for i, s in enumerate(symbols)
            ]
        if any(set(p) - {"symbol", "duration_ratio", "strength"} for p in phones):
            return False
        note["phonemes"] = " ".join(p["symbol"] for p in phones)
        for k, path in [("duration_ratio", "dur"), ("strength", "strength")]:
            if path in attr or any(k in p for p in phones):
                note.setdefault("attributes", {})[path] = [p.get(k, 1) for p in phones]
        return True
    if phones is None:
        return [{k: r[v] for k, v in names.items() if v in r} for r in rows]
    if any(set(p) - names.keys() for p in phones):
        return False
    out = []
    for i, p in enumerate(phones):
        row = dict(rows[i]) if i < len(rows) else {}
        if host == "ustx":
            row.setdefault("index", i)
        row.update({names[k]: v for k, v in p.items()})
        out.append(row)
    if host == "ustx":
        note["phoneme_overrides"] = out
    elif isinstance(note.get("phonemes"), list) or "phonemes" not in note and "phonemes" not in attr:
        note["phonemes"] = out
    else:
        note.setdefault("attributes", {})["phonemes"] = out
    return True


def _convert(host, key, value, note, writing, duration_ms):
    if value is None:
        return None
    if key == "vibrato.enabled":
        if not writing:
            return value > 0
        return (0.5 if host == "svp" else 65) if value else 0
    if (host, key) in (("svp", "vibrato.period_ms"), ("ustx", "vibrato.frequency_hz")):
        return 1000 / value if value else None
    scale = 1
    if host == "svp":
        if key.endswith("_ms"):
            scale = 1000
        elif key.endswith("depth_cents"):
            scale = 100
    if host == "ustx":
        vib = note.get("vibrato", {})
        if key == "vibrato.phase_rad":
            scale = math.tau / 100
        if key == "vibrato.drift_cents":
            scale = vib.get("depth", 0) / 100
        if key.endswith("_ms") and key != "vibrato.period_ms":
            if not duration_ms:
                return None
            if key == "vibrato.start_ms":
                return 100 * (1 - value / duration_ms) if writing else duration_ms * (1 - value / 100)
            scale = duration_ms * vib.get("length", 0) / 10000
    if scale == 1:
        return value
    if not scale:
        return None
    return value / scale if writing else value * scale


def _field(note: dict[str, Any], host: str, variant: str, key: str, caps: Any, *, write: bool = False, value: Any = None, duration_ms: float | None = None) -> tuple[str, Any]:
    spec = SPECS.get((host, key))
    if not spec or spec.host_variants and variant not in spec.host_variants:
        return "unsupported", None
    status = caps.note_field_status(key, spec.capability_status)
    if status == "unsupported":
        return status, None
    path = _path(note, host, spec)
    parent = note if len(path) == 1 else note.get(path[0], {})
    name = path[-1]
    raw = parent.get(name)
    if write and spec.value_type in ("number", "integer"):
        number(value, spec.minimum, spec.maximum)
        if spec.value_type == "integer" and type(value) is not int:
            raise HardBoundaryError("INVALID_GEOMETRY", key)
    if write and host == "ustx" and key == "fine_tune_cents":
        if int(value) != value:
            raise HardBoundaryError("INVALID_GEOMETRY", key)
        value = int(value)
    if key == "lyric_kind":
        if (
            write
            and value in TOKENS.values()
            and classify_lyric_token(note.get("lyrics", note.get("lyric", ""))) != value
        ):
            note["lyrics" if host == "svp" else "lyric"] = next(k for k, v in TOKENS.items() if v == value)
        return status, classify_lyric_token(note.get("lyrics", note.get("lyric", "")))
    if key == "phonemes":
        result = _phones(note, host, variant, value if write else None)
        return ("unsupported", None) if result is False else (status, result)
    if key == "pronunciation" and host == "ustx":
        lyric = note.get("lyric", "")
        match = re.search(r"\s*\[([^\]]*)\]$", lyric)
        if write:
            note["lyric"] = (lyric[: match.start()] if match else lyric) + (f" [{value}]" if value else "")
        return status, match[1] if match else ""
    if key == "pronunciation" and isinstance(raw, list):
        return "unsupported", None
    if key == "expression.take_id":
        if write and (value is None or type(value) not in (str, int)):
            return "unsupported", None
        takes = take_ids(note) or take_ids(note.get("retakes") or {}) or caps.available_takes
        if not takes or write and value not in takes:
            return "unsupported", None
    if key in ("expression.voice_color", "expression.vocal_mode"):
        choices = caps.declared_voice_colors if key.endswith("color") else caps.declared_vocal_modes
        if not choices or write and value not in choices:
            return "unsupported", None
    if host == "ustx" and name in ("vel", "clr", "ope", "bre"):
        if name not in caps.declared_expressions and name not in ("vel", "clr"):
            return "unsupported", None
        rows = note.get("phoneme_expressions", [])
        row: dict[str, Any] | None = next((r for r in rows if r.get("abbr") == name and not r.get("index")), None)
        if write:
            if row is None:
                row = {"abbr": name, "index": 0}
                note.setdefault("phoneme_expressions", []).append(row)
            row["value"] = choices.index(value) if name == "clr" else value
        old = row.get("value") if row else None
        return status, choices[int(old)] if name == "clr" and old is not None else old
    if not spec.creatable and name not in parent:
        return "unsupported", None
    if status == "approximated":
        if write and key == "fine_tune_cents":
            pitch = SPECS[host, "pitch"].native_path[0]
            note[pitch] = number(note[pitch] + round(number(value) / 100), 0, 127)
        return status, None
    if write:
        native = _convert(host, key, value, note, True, duration_ms)
        if native is None:
            return "unsupported", None
        if host == "ustx" and name in ("length", "in", "out"):
            number(native, 0, 100)
        if len(path) > 1:
            parent = note.setdefault(path[0], {})
        parent[name] = native
    return status, _convert(host, key, raw, note, False, duration_ms)


def read_canonical_note(data, fmt, host_variant, note_dict, *, capabilities=None, duration_ms=None):
    caps = capabilities or inspect_project_capabilities(data, fmt)
    result = {}
    for host, key in SPECS:
        if host != fmt:
            continue
        status, value = _field(note_dict, fmt, host_variant, key, caps, duration_ms=duration_ms)
        if status != "direct":
            continue
        group, _, name = key.rpartition(".")
        (result.setdefault(group, {}) if group else result)[name] = value
    return result


def apply_note_patch(note_dict: dict[str, Any], fmt: str, host_variant: str, patch: Mapping[str, Any], *, policy: EditPolicy | None = None, capabilities: Any = None, duration_ms: float | None = None):
    if policy is None:
        policy = EditPolicy()
    # A standalone note has no container. ScoreEditEngine validates the
    # actual container before supplying its capabilities.
    caps = capabilities or replace(inspect_project_capabilities({}, fmt), writable_container=None)
    if fmt == "acep2" or capabilities and caps.writable_container is False:
        raise HardBoundaryError("UNSAFE_CONTAINER_WRITE")
    if policy.respect_explicit_locks and explicit_lock_violated(
        note_dict, tuple(patch.keys()), legacy_protection=policy.legacy_protection
    ):
        raise HardBoundaryError("EXPLICIT_LOCK")
    validate_note_patch(patch)
    note = deepcopy(note_dict)
    original = note.get("lyrics", note.get("lyric"))
    if host_variant == "sv2" and "phonemes" in patch and "pronunciation" in patch and "phonemes" not in note:
        note["phonemes"] = ""
    manual = any(note.get(k) for k in ("phonemes", "phoneme", "phoneme_overrides", "pron", "pronunciation")) or any(
        note.get("attributes", {}).get(k) for k in ("dur", "strength", "phonemes")
    )
    if fmt == "ustx" and original and "lyric" in patch:
        hint = re.search(r"\s*\[([^\]]+)\]$", original)
        if hint:
            manual = True
            if policy.phoneme_policy == "preserve" and "pronunciation" not in patch:
                patch = dict(patch, pronunciation=hint[1])
    if manual and patch.get("lyric", original) != original:
        if policy.phoneme_policy in ("rebind", "replace") and not patch.keys() & {"pronunciation", "phonemes"}:
            raise HardBoundaryError("PHONEME_REBIND_REQUIRED")
        if policy.phoneme_policy == "rebind" and "pronunciation" in patch and isinstance(note.get("phonemes"), str):
            if len(note["phonemes"].split()) != len(patch["pronunciation"].split()):
                raise HardBoundaryError("PHONEME_REBIND_REQUIRED")
        if policy.phoneme_policy in ("regenerate", "replace"):
            for k in ("phonemes", "phoneme", "phoneme_overrides", "pron", "pronunciation"):
                if k in note:
                    note[k] = [] if isinstance(note[k], list) else ""
            for k in ("dur", "strength", "phonemes"):
                note.get("attributes", {}).pop(k, None)
    fields = {}
    for k, v in patch.items():
        if k in ("expression", "transition", "vibrato"):
            fields.update({k + "." + name: x for name, x in v.items()})
        else:
            fields[k] = v
    unknown = fields.keys() - _FIELD_NAMES
    if unknown:
        names = ", ".join(sorted(_FIELD_NAMES | {"onset_s", "duration_s"}))
        raise HardBoundaryError("INVALID_GEOMETRY", f"Unknown note fields: {', '.join(sorted(unknown))}. Supported: {names}")
    if {"vibrato.frequency_hz", "vibrato.period_ms"} <= fields.keys():
        raise HardBoundaryError("INVALID_GEOMETRY")
    rows = []
    for key in sorted(
        fields, key=lambda k: k not in ("lyric", "pitch", "vibrato.enabled", "vibrato.start_ms", "vibrato.depth_cents")
    ):
        value = fields[key]
        status, _ = _field(note, fmt, host_variant, key, caps, write=True, value=value, duration_ms=duration_ms)
        if status == "approximated" and policy.loss_policy == "strict":
            raise HardBoundaryError("UNREPRESENTABLE_CURVE", key)
        rows.append(dict(key=key, status="applied" if status == "direct" else status))
    if fmt == "ustx" and "vibrato" in patch:
        vib = note.get("vibrato", {})
        if vib.get("in", 0) + vib.get("out", 0) > 100:
            raise HardBoundaryError("INVALID_GEOMETRY", "Vibrato fades exceed its length.")
    if manual and patch.get("lyric", original) != original and policy.phoneme_policy in ("replace", "rebind"):
        if not any(row["key"] in ("pronunciation", "phonemes") and row["status"] == "applied" for row in rows):
            raise HardBoundaryError("PHONEME_REBIND_REQUIRED")
    note_dict.update(note)
    return tuple(rows)
