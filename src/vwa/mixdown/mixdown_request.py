"""Pure mixdown processing snapshots and execution request construction.

The preset editor, continuous audition, and export renderer all start from the
same plain-dictionary processing snapshot.  This module has no Qt, media, or
file-probing dependencies; callers supply the actual render sample rate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from numbers import Real
import unicodedata
from pathlib import Path
from vwa.mixdown import mixdown_contract as contract

from collections.abc import Mapping, Sequence
import os
from typing import Any

from vwa.mixdown.mixdown_contract import (
    EQ_BAND_TYPES,
    REVERB_PROFILES,
    finite_number,
    normalize_eq_bands,
    project_eq_band,
    valid_sample_rate,
)


PROCESSING_APPLY_SCOPE = "vocal_processing_and_output_width"

__all__ = [
    "PROCESSING_APPLY_SCOPE",
    "REVERB_PROFILES",
    "build_mixdown_request",
    "build_processing_state",
    "normalize_mcp_mixdown_request",
    "processing_request_fields",
]


def _boolean(value: Any, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{label} must be a boolean")
    return value


def _bounded_number(value: Any, label: str, minimum: float,
                    maximum: float) -> float:
    number = finite_number(value, label)
    if not minimum <= number <= maximum:
        raise ValueError(
            f"{label} must be between {minimum:g} and {maximum:g} inclusive")
    return float(number)


def _path_text(value: Any, label: str) -> str:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a non-empty path")
    try:
        text = os.fspath(value)
    except TypeError as error:
        raise ValueError(f"{label} must be a non-empty path") from error
    if isinstance(text, bytes):
        text = os.fsdecode(text)
    text = str(text)
    if not text.strip():
        raise ValueError(f"{label} must be a non-empty path")
    if "\x00" in text:
        raise ValueError(f"{label} contains an invalid NUL character")
    return text


def _project_bands(value: Any, sample_rate: float) -> list[dict[str, Any]]:
    bands = normalize_eq_bands(value)
    if bands is None:
        return []
    return [
        project_eq_band(band, sample_rate=sample_rate)
        for band in bands
    ]


def build_processing_state(
    *,
    sample_rate: Any,
    eq_enabled: Any,
    eq_bands: Any,
    compression_enabled: Any,
    compression_strength: Any,
    reverb_enabled: Any,
    reverb_profile: Any,
    reverb_mix: Any,
    reverb_predelay_ms: Any,
    width: Any,
) -> dict[str, Any]:
    """Return a fresh portable processing snapshot.

    ``eq_bands`` are validated by :func:`normalize_eq_bands` and projected to
    the supplied source render sample rate.  The returned dictionaries and
    lists never alias caller-owned state.
    """
    rate = valid_sample_rate(sample_rate)
    profile = reverb_profile
    if not isinstance(profile, str) or profile not in REVERB_PROFILES:
        raise ValueError("reverb_profile must be small, natural, or wide")
    return {
        "apply_scope": PROCESSING_APPLY_SCOPE,
        "eq_enabled": _boolean(eq_enabled, "eq_enabled"),
        "eq_bands": _project_bands(eq_bands, rate),
        "compression_enabled": _boolean(
            compression_enabled, "compression_enabled"),
        "compression_strength": _bounded_number(
            compression_strength, "compression_strength", 0.0, 1.0),
        "reverb_enabled": _boolean(reverb_enabled, "reverb_enabled"),
        "reverb_profile": str(profile),
        "reverb_mix": _bounded_number(reverb_mix, "reverb_mix", 0.0, 1.0),
        "reverb_predelay_ms": int(round(_bounded_number(
            reverb_predelay_ms, "reverb_predelay_ms", 0.0, 120.0))),
        "width": _bounded_number(width, "width", 0.0, 2.0),
    }


def _processing_value(processing: Mapping[str, Any], name: str) -> Any:
    if name not in processing:
        raise ValueError(f"processing is missing {name}")
    return processing[name]


def processing_request_fields(
    processing: Mapping[str, Any],
    *,
    sample_rate: Any,
    bypass_processing: Any = False,
) -> dict[str, Any]:
    """Project one processing snapshot to renderer request fields.

    Bypass shared EQ, compression and reverb here. The track projection
    handles vocal de-essing. Width stays active in both audition mixes.
    """
    if not isinstance(processing, Mapping):
        raise TypeError("processing must be an object")
    bypass = _boolean(bypass_processing, "bypass_processing")
    scope = _processing_value(processing, "apply_scope")
    if scope != PROCESSING_APPLY_SCOPE:
        raise ValueError("processing apply_scope is not supported")

    snapshot = build_processing_state(
        sample_rate=sample_rate,
        eq_enabled=_processing_value(processing, "eq_enabled"),
        eq_bands=_processing_value(processing, "eq_bands"),
        compression_enabled=_processing_value(
            processing, "compression_enabled"),
        compression_strength=_processing_value(
            processing, "compression_strength"),
        reverb_enabled=_processing_value(processing, "reverb_enabled"),
        reverb_profile=_processing_value(processing, "reverb_profile"),
        reverb_mix=_processing_value(processing, "reverb_mix"),
        reverb_predelay_ms=_processing_value(
            processing, "reverb_predelay_ms"),
        width=_processing_value(processing, "width"),
    )

    use_eq = snapshot["eq_enabled"] and not bypass
    use_compression = snapshot["compression_enabled"] and not bypass
    use_reverb = snapshot["reverb_enabled"] and not bypass
    bands = snapshot["eq_bands"]
    if not use_eq:
        bands = [dict(band, enabled=False) for band in bands]

    highpass = next(
        (band for band in bands if band["type"] == "highpass"), None)
    bell = next((band for band in bands if band["type"] == "bell"), None)
    return {
        "eq_low_cut_hz": (
            float(highpass["freq_hz"]) if use_eq and highpass is not None
            else 0.0),
        "eq_presence_db": (
            float(bell["gain_db"]) if use_eq and bell is not None else 0.0),
        "eq_bands": bands,
        "compression_strength": (
            snapshot["compression_strength"] if use_compression else 0.0),
        "reverb_enabled": use_reverb,
        "reverb_mix": snapshot["reverb_mix"] if use_reverb else 0.0,
        "reverb_profile": snapshot["reverb_profile"],
        "reverb_predelay_ms": (
            snapshot["reverb_predelay_ms"] if use_reverb else 0.0),
        "width": snapshot["width"],
    }


def _vocal_request(row: Mapping[str, Any], index: int, bypass: bool) -> dict[str, Any]:
    if not isinstance(row, Mapping):
        raise ValueError(f"vocals[{index}] must be an object")
    required = (
        "path", "gain_db", "offset_seconds", "mute", "solo", "pan",
        "reverb_send",
    )
    missing = [name for name in required if name not in row]
    if missing:
        raise ValueError(
            f"vocals[{index}] is missing {', '.join(missing)}")
    track = {
        "path": _path_text(row["path"], f"vocals[{index}].path"),
        "gain_db": _bounded_number(
            row["gain_db"], f"vocals[{index}].gain_db", -120.0, 24.0),
        "offset_seconds": _bounded_number(
            row["offset_seconds"], f"vocals[{index}].offset_seconds",
            -21_600.0, 21_600.0),
        "mute": _boolean(row["mute"], f"vocals[{index}].mute"),
        "solo": _boolean(row["solo"], f"vocals[{index}].solo"),
        "pan": _bounded_number(
            row["pan"], f"vocals[{index}].pan", -1.0, 1.0),
        "reverb_send": _bounded_number(
            row["reverb_send"], f"vocals[{index}].reverb_send", 0.0, 1.0),
    }
    track["bypass"] = _boolean(row.get("bypass", False), f"vocals[{index}].bypass")
    if "track_fx" in row:
        track["track_fx"] = row["track_fx"]
    if "eq_bands" in row:
        track["eq_bands"] = row["eq_bands"]
    if "compression_strength" in row:
        track["compression_strength"] = row["compression_strength"]
    strength = _bounded_number(
        row.get("deess_strength", 0.0), f"vocals[{index}].deess_strength", 0.0, 1.0)
    if strength > 0.0 and not bypass:
        track["deess_strength"] = strength
    return track


def build_mixdown_request(
    processing: Mapping[str, Any],
    *,
    vocals: Sequence[Mapping[str, Any]],
    instrumental_path: Any,
    output_path: Any,
    instrumental_db: Any,
    instrumental_mute: Any,
    instrumental_solo: Any,
    instrumental_pan: Any,
    sample_rate: Any,
    bypass_processing: Any = False,
) -> dict[str, Any]:
    """Build one fresh renderer request without probing any media path."""
    if isinstance(vocals, (str, bytes)) or not isinstance(vocals, Sequence):
        raise ValueError("vocals must be a sequence of track objects")
    if not vocals:
        raise ValueError("请至少选择一路人声。")
    bypass = _boolean(bypass_processing, "bypass_processing")
    tracks = [_vocal_request(row, index, bypass) for index, row in enumerate(vocals)]
    result = {
        "vocals": tracks,
        "bypass_processing": bypass,
        "instrumental_path": _path_text(
            instrumental_path, "instrumental_path") if instrumental_path not in (None, "") else None,
        "output_path": _path_text(output_path, "output_path"),
        "instrumental_db": _bounded_number(
            instrumental_db, "instrumental_db", -120.0, 24.0),
        "instrumental_mute": _boolean(
            instrumental_mute, "instrumental_mute"),
        "instrumental_solo": _boolean(
            instrumental_solo, "instrumental_solo"),
        "instrumental_pan": _bounded_number(
            instrumental_pan, "instrumental_pan", -1.0, 1.0),
    }
    result.update(processing_request_fields(
        processing,
        sample_rate=sample_rate,
        bypass_processing=bypass_processing,
    ))
    return result


MAX_OFFSET_SECONDS = contract.MAX_OFFSET_SECONDS
EQ_BANDS_MAX = contract.MAX_EQ_BANDS


@dataclass(frozen=True)
class _EqBand:
    kind: str
    freq_hz: float
    gain_db: float
    q: float
    enabled: bool


@dataclass(frozen=True)
class _TrackFx:
    compression: bool
    threshold_db: float
    ratio: float
    attack_ms: float
    release_ms: float
    gate_db: float
    room: str
    reverb_wet: float
    reverb_decay: float
    reverb_delay_ms: float
    reverb_low_cut_hz: float
    reverb_high_cut_hz: float


@dataclass(frozen=True)
class _VocalTrack:
    path: Path | None
    gain_db: float
    offset_seconds: float
    mute: bool = False
    solo: bool = False
    pan: float = 0.0
    reverb_send: float = 1.0
    deess_strength: float = 0.0
    bypass: bool = False
    eq_bands: tuple[_EqBand, ...] | None = None
    compression_strength: float | None = None
    fx: _TrackFx | None = None


@dataclass(frozen=True)
class _Settings:
    vocals: tuple[_VocalTrack, ...]
    backing: _VocalTrack
    instrumental_path: Path | None
    output_path: Path
    instrumental_db: float
    instrumental_mute: bool
    instrumental_solo: bool
    instrumental_pan: float
    eq_low_cut_hz: float
    eq_presence_db: float
    compression_strength: float
    reverb_enabled: bool
    reverb_mix: float
    reverb_profile: str
    preview_start_seconds: float | None
    preview_duration_seconds: float | None
    eq_bands: tuple[_EqBand, ...] | None = None
    reverb_predelay_ms: float = 0.0
    width: float = 1.0
    uses_v3: bool = True
    bypass_processing: bool = False
    bit_depth: int = 24
    export_limiter_enabled: bool = True
    export_limiter_ceiling_dbtp: float = -1.0
    warnings: list[str] = field(default_factory=list)

    @property
    def has_preview(self) -> bool:
        return (self.preview_start_seconds is not None
                or self.preview_duration_seconds is not None)


def _finite_number(request: Mapping[str, Any], name: str, minimum: float,
                   maximum: float, *, label: str | None = None) -> float:
    shown = label or name
    if name not in request:
        raise ValueError(f"混音参数缺少 {shown}。")
    value = request[name]
    if isinstance(value, bool):
        raise ValueError(f"{shown} 必须是有限数字。")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{shown} 必须是有限数字。") from None
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ValueError(f"{shown} 应在 {minimum:g} 到 {maximum:g} 之间，且不能是 NaN 或无穷大。")
    return number


def _boolean_value(request: Mapping[str, Any], name: str, default: bool = False,
                    *, label: str | None = None) -> bool:
    shown = label or name
    if name not in request:
        return default
    value = request[name]
    if type(value) is not bool:
        raise ValueError(f"{shown} 必须是布尔值。")
    return value


def _optional_number(request: Mapping[str, Any], name: str, default: float,
                     minimum: float, maximum: float, *,
                     label: str | None = None) -> float:
    shown = label or name
    if name not in request:
        return default
    value = request[name]
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{shown} 必须是有限数字。")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{shown} 必须是有限数字。") from None
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ValueError(
            f"{shown} 应在 {minimum:g} 到 {maximum:g} 之间，且不能是 NaN 或无穷大。")
    return number


def _strict_number(request: Mapping[str, Any], name: str, minimum: float,
                   maximum: float, *, label: str | None = None) -> float:
    shown = label or name
    if name not in request:
        raise ValueError(f"混音参数缺少 {shown}。")
    value = request[name]
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{shown} 必须是有限数字。")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{shown} 必须是有限数字。") from None
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ValueError(
            f"{shown} 应在 {minimum:g} 到 {maximum:g} 之间，且不能是 NaN 或无穷大。")
    return number


def _eq_bands_value(request: Mapping[str, Any]) -> tuple[_EqBand, ...] | None:
    if "eq_bands" not in request:
        return None
    raw = request["eq_bands"]
    if not isinstance(raw, list):
        raise ValueError(f"eq_bands 必须是包含 0–{EQ_BANDS_MAX} 个 EQ 段对象的列表。")
    if len(raw) > EQ_BANDS_MAX:
        raise ValueError(f"eq_bands 最多包含 {EQ_BANDS_MAX} 段。")
    bands: list[_EqBand] = []
    for index, item in enumerate(raw):
        prefix = f"eq_bands[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{prefix} 必须是对象。")
        for field_name in ("type", "freq_hz", "gain_db", "q", "enabled"):
            if field_name not in item:
                raise ValueError(f"{prefix} 缺少 {field_name}。")
        kind = item["type"]
        if not isinstance(kind, str) or kind not in EQ_BAND_TYPES:
            raise ValueError(
                f"{prefix}.type 必须是 highpass、lowshelf、bell 或 highshelf。")
        frequency = _strict_number(
            item, "freq_hz", contract.EQ_MIN_FREQUENCY_HZ,
            contract.EQ_MAX_FREQUENCY_HZ, label=f"{prefix}.freq_hz")
        gain = _strict_number(
            item, "gain_db", contract.EQ_MIN_GAIN_DB,
            contract.EQ_MAX_GAIN_DB, label=f"{prefix}.gain_db")
        q = _strict_number(
            item, "q", contract.EQ_MIN_Q, contract.EQ_MAX_Q,
            label=f"{prefix}.q")
        enabled = _boolean_value(item, "enabled", label=f"{prefix}.enabled")
        bands.append(_EqBand(kind, frequency, gain, q, enabled))
    return tuple(bands)


def _uses_v3(request: Mapping[str, Any]) -> bool:
    if any(name in request for name in (
            "eq_bands", "reverb_predelay_ms", "width", "instrumental_mute",
            "instrumental_solo", "instrumental_pan")):
        return True
    vocals_raw = request.get("vocals")
    if isinstance(vocals_raw, list):
        return any(
            isinstance(item, Mapping)
            and any(name in item for name in ("mute", "solo", "pan", "reverb_send", "deess_strength"))
            for item in vocals_raw
        )
    return False


def _optional_seconds(request: Mapping[str, Any], name: str, *, positive: bool) -> float | None:
    value = request.get(name)
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是有限秒数。")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是有限秒数。") from None
    if not math.isfinite(number) or number < 0 or (positive and number <= 0):
        relation = "大于 0" if positive else "不小于 0"
        raise ValueError(f"{name} 必须是{relation}的有限秒数。")
    return number


def _path_value(request: Mapping[str, Any], name: str, *,
                label: str | None = None) -> Path:
    shown = label or name
    value = request.get(name)
    if value is None or isinstance(value, bool):
        raise ValueError(f"混音参数缺少有效路径：{shown}。")
    try:
        raw = os.fspath(value)
    except TypeError:
        raise ValueError(f"混音参数缺少有效路径：{shown}。") from None
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ValueError(f"混音参数缺少有效路径：{shown}。")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    try:
        return path.resolve(strict=False)
    except OSError as error:
        raise ValueError(f"混音路径无效：{path}。") from error


def _normal_path(path: Path) -> str:
    value = os.path.normcase(os.path.abspath(os.fspath(path)))
    return unicodedata.normalize("NFC", value)


def _track_fx(value) -> _TrackFx | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError('请检查单轨效果设置。')
    room = value.get('room', 'small')
    if room not in ('small', 'wide', 'plate'):
        raise ValueError('请选择可用的混响空间。')
    return _TrackFx(
        compression=_boolean_value(value, 'compression', False),
        threshold_db=_optional_number(value, 'threshold', -18., -60., 0.),
        ratio=_optional_number(value, 'ratio', 2., 1., 12.),
        attack_ms=_optional_number(value, 'attack', 20., 1., 100.),
        release_ms=_optional_number(value, 'release', 160., 30., 600.),
        gate_db=_optional_number(value, 'gate', -80., -80., -24.),
        room=room,
        reverb_wet=_optional_number(value, 'wet', -1., -1., 1.),
        reverb_decay=_optional_number(value, 'decay', .58, 0., 1.),
        reverb_delay_ms=_optional_number(value, 'predelay', 0., 0., 120.),
        reverb_low_cut_hz=_optional_number(value, 'lowCut', 20., 20., 500.),
        reverb_high_cut_hz=_optional_number(value, 'highCut', 20000., 1500., 20000.),
    )


def _vocal_tracks(request: Mapping[str, Any]) -> tuple[_VocalTrack, ...]:
    legacy_names = ("vocal_path", "vocal_db", "offset_seconds")
    if "vocals" in request:
        if any(name in request for name in legacy_names):
            raise ValueError(
                "vocals 不能与旧版 vocal_path、vocal_db 或 offset_seconds 同时提供。"
            )
        value = request["vocals"]
        if not isinstance(value, list) or not value:
            raise ValueError("请至少选择一路人声。")
        tracks = []
        for index, item in enumerate(value):
            prefix = f"vocals[{index}]"
            if not isinstance(item, Mapping):
                raise ValueError(f"{prefix} 必须是对象。")
            tracks.append(_VocalTrack(
                path=_path_value(item, "path", label=f"{prefix}.path"),
                gain_db=_finite_number(
                    item, "gain_db", -120.0, 24.0, label=f"{prefix}.gain_db"
                ),
                offset_seconds=_finite_number(
                    item, "offset_seconds", -MAX_OFFSET_SECONDS, MAX_OFFSET_SECONDS,
                    label=f"{prefix}.offset_seconds",
                ),
                mute=_boolean_value(item, "mute", False, label=f"{prefix}.mute"),
                solo=_boolean_value(item, "solo", False, label=f"{prefix}.solo"),
                pan=_optional_number(
                    item, "pan", 0.0, -1.0, 1.0, label=f"{prefix}.pan"
                ),
                reverb_send=_optional_number(
                    item, "reverb_send", 1.0, 0.0, 1.0,
                    label=f"{prefix}.reverb_send",
                ),
                bypass=_boolean_value(item, "bypass", False),
                eq_bands=_eq_bands_value(item),
                fx=_track_fx(item.get("track_fx")),
                compression_strength=(_optional_number(item, "compression_strength", 0.0, 0.0, 1.0)
                                      if "compression_strength" in item else None),
                deess_strength=_optional_number(
                    item, "deess_strength", 0.0, 0.0, 1.0,
                    label=f"{prefix}.deess_strength",
                ),
            ))
        return tuple(tracks)

    return (_VocalTrack(
        path=_path_value(request, "vocal_path"),
        gain_db=_finite_number(request, "vocal_db", -120.0, 24.0),
        offset_seconds=_finite_number(
            request, "offset_seconds", -MAX_OFFSET_SECONDS, MAX_OFFSET_SECONDS
        ),
    ),)


def _settings(request: Mapping[str, Any], *, validate_output=False, overwrite: bool | None = None) -> _Settings:
    if not isinstance(request, Mapping):
        raise TypeError("render 的 request 必须是字典。")

    vocals = _vocal_tracks(request)
    instrumental_path = (_path_value(request, "instrumental_path")
                         if request.get("instrumental_path") not in (None, "") else None)
    output_path = _path_value(request, "output_path") if validate_output else Path(request.get("output_path") or ".")

    if validate_output and output_path.suffix.lower() != ".wav":
        raise ValueError("混音输出必须使用 .wav 文件名。")
    sources = [
        (track.path, f"歌声轨 {index + 1}")
        for index, track in enumerate(vocals)
    ]
    if instrumental_path is not None:
        sources.append((instrumental_path, "伴奏"))
    for source, label in sources:
        if not source.is_file():
            raise FileNotFoundError(f"找不到{label}文件：{source}")
        if validate_output and _normal_path(output_path) == _normal_path(source):
            raise ValueError("混音输出不能与任一人声或伴奏源文件重叠。")
    allow_overwrite = bool(request.get("overwrite", True)) if overwrite is None else bool(overwrite)
    if validate_output and not allow_overwrite and os.path.lexists(output_path):
        raise FileExistsError(f"输出文件已经存在，为避免覆盖已拒绝：{output_path}")

    instrumental_db = _finite_number(request, "instrumental_db", -120.0, 24.0)
    instrumental_mute = _boolean_value(request, "instrumental_mute", False)
    instrumental_solo = _boolean_value(request, "instrumental_solo", False)
    instrumental_pan = _optional_number(
        request, "instrumental_pan", 0.0, -1.0, 1.0
    )
    eq_bands = _eq_bands_value(request)
    if eq_bands is None:
        low_cut = _finite_number(request, "eq_low_cut_hz", 0.0, 20000.0)
        presence = _finite_number(request, "eq_presence_db", -24.0, 24.0)
    else:
        # The old two-parameter EQ remains accepted and validated when supplied,
        # but eq_bands is the authoritative chain once present.
        low_cut = _optional_number(request, "eq_low_cut_hz", 0.0, 0.0, 20000.0)
        presence = _optional_number(request, "eq_presence_db", 0.0, -24.0, 24.0)
    if 0.0 < low_cut < 10.0:
        raise ValueError("eq_low_cut_hz 必须为 0（旁通）或不小于 10 Hz。")
    compression = _finite_number(request, "compression_strength", 0.0, 1.0)
    reverb = _finite_number(request, "reverb_mix", 0.0, 1.0)
    reverb_enabled = _boolean_value(request, "reverb_enabled", reverb > 0.0)
    reverb_predelay = _optional_number(
        request, "reverb_predelay_ms", 0.0, 0.0, 120.0)
    width = _optional_number(request, "width", 1.0, 0.0, 2.0)
    reverb_profile = request.get("reverb_profile", "natural")
    if reverb_profile not in ("small", "natural", "wide"):
        raise ValueError("混响空间类型无效。")
    preview_start = _optional_seconds(request, "preview_start_seconds", positive=False)
    preview_duration = _optional_seconds(request, "preview_duration_seconds", positive=True)
    bypass = _boolean_value(request, "bypass_processing", False)
    raw_bit_depth = request.get("bit_depth", 24)
    if isinstance(raw_bit_depth, str) and raw_bit_depth.strip().lower() in ("float32", "32", "32f"):
        bit_depth = 32
    elif type(raw_bit_depth) is int and raw_bit_depth in (16, 24, 32):
        bit_depth = raw_bit_depth
    else:
        raise ValueError("请选择 16 位、24 位或 32 位浮点 WAV。")
    export_limiter_enabled = _boolean_value(request, "export_limiter_enabled", True)
    export_limiter_ceiling_dbtp = _optional_number(
        request, "export_limiter_ceiling_dbtp", -1.0, -6.0, 0.0,
        label="export_limiter_ceiling_dbtp",
    )
    backing_bands = request.get("instrumental_eq_bands")
    backing = _VocalTrack(
        path=instrumental_path, gain_db=instrumental_db,
        offset_seconds=_optional_number(request, "instrumental_offset_seconds", 0.,
                                        -MAX_OFFSET_SECONDS, MAX_OFFSET_SECONDS),
        mute=instrumental_mute, solo=instrumental_solo, pan=instrumental_pan,
        reverb_send=_optional_number(request, "instrumental_reverb_send", 0., 0., 1.),
        deess_strength=_optional_number(request, "instrumental_deess_strength", 0., 0., 1.),
        bypass=_boolean_value(request, "instrumental_bypass", False),
        fx=_track_fx(request.get("instrumental_track_fx")),
        eq_bands=_eq_bands_value({"eq_bands": backing_bands}) if backing_bands is not None else (),
        compression_strength=_optional_number(request, "instrumental_compression_strength", 0., 0., 1.),
    )

    return _Settings(
        vocals=vocals,
        backing=backing,
        instrumental_path=instrumental_path,
        output_path=output_path,
        instrumental_db=instrumental_db,
        instrumental_mute=instrumental_mute,
        instrumental_solo=instrumental_solo,
        instrumental_pan=instrumental_pan,
        eq_low_cut_hz=low_cut,
        eq_presence_db=presence,
        compression_strength=compression,
        reverb_enabled=reverb_enabled and not bypass,
        reverb_mix=reverb if reverb_enabled and not bypass else 0.0,
        reverb_profile=reverb_profile,
        preview_start_seconds=preview_start,
        preview_duration_seconds=preview_duration,
        eq_bands=eq_bands,
        reverb_predelay_ms=reverb_predelay,
        width=width,
        bypass_processing=bypass,
        bit_depth=bit_depth,
        export_limiter_enabled=export_limiter_enabled,
        export_limiter_ceiling_dbtp=export_limiter_ceiling_dbtp,
    )


def _audibility(settings: _Settings) -> tuple[list[bool], bool]:
    backing_present = settings.instrumental_path is not None
    any_solo = (any(track.solo and not track.mute for track in settings.vocals)
                or (backing_present and settings.instrumental_solo and not settings.instrumental_mute))
    vocal_audible = [
        not track.mute and (not any_solo or track.solo)
        for track in settings.vocals
    ]
    backing_audible = (
        backing_present and not settings.instrumental_mute
        and (not any_solo or settings.instrumental_solo)
    )
    return vocal_audible, backing_audible


def export_guard_warnings(request):
    return {"has_solo_tracks": bool((request.get("instrumental_path") and request.get("instrumental_solo")) or any(
                row.get("solo") for row in request.get("vocals", ()))),
            "global_bypass_active": bool(request.get("bypass_processing", False))}


_MCP_REQUEST_KEYS = frozenset({
    "output_path", "vocals", "vocal_path", "vocal_db", "offset_seconds",
    "instrumental_path", "instrumental_db", "instrumental_offset_seconds",
    "instrumental_mute", "instrumental_solo", "instrumental_pan",
    "instrumental_reverb_send", "instrumental_deess_strength", "instrumental_bypass",
    "instrumental_track_fx", "instrumental_eq_bands", "instrumental_compression_strength",
    "eq_bands", "eq_low_cut_hz", "eq_presence_db", "compression_strength",
    "reverb_mix", "reverb_enabled", "reverb_profile", "reverb_predelay_ms",
    "width", "preview_start_seconds", "preview_duration_seconds",
    "bypass_processing", "bit_depth", "overwrite",
    "export_limiter_enabled", "export_limiter_ceiling_dbtp",
})
_MCP_VOCAL_KEYS = frozenset({
    "path", "gain_db", "offset_seconds", "mute", "solo", "pan",
    "reverb_send", "bypass", "eq_bands", "track_fx", "compression_strength",
    "deess_strength", "name", "label", "role",
})
_MCP_KEY_HINTS = {
    "instrumental": "instrumental_path",
    "backing": "instrumental_path",
    "backing_path": "instrumental_path",
    "output": "output_path",
}


def mixdown_export_state(request):
    """Keep the desktop track fields and the replayable song request in sync."""
    def track(identity, row):
        return dict(id=identity, path=row['path'], name=row.get('name') or row.get('label') or Path(row['path']).stem,
                    gain=row.get('gain_db', 0.), offset=row.get('offset_seconds', 0.),
                    muted=row.get('mute', False), solo=row.get('solo', False), pan=row.get('pan', 0.),
                    bypass=row.get('bypass', False), send=row.get('reverb_send', 1.))

    tracks = [track(str(i), row) for i, row in enumerate(request['vocals'])]
    if request.get('instrumental_path'):
        backing = {k.removeprefix('instrumental_'): v for k, v in request.items() if k.startswith('instrumental_')}
        tracks.append(track('instrumental', dict(backing, gain_db=backing['db'])))
    params = {k: v for k, v in request.items() if k != 'output_path'}
    params.setdefault('instrumental_path', None)
    return dict(last_export_path=request['output_path'], tracks=tracks, request=params)


def normalize_mcp_mixdown_request(request: Mapping[str, Any]) -> dict[str, Any]:
    """Reject unknown mixdown keys loudly and apply safe defaults for MCP callers."""
    if not isinstance(request, Mapping):
        raise ValueError("mixdown request 必须是对象。")
    unknown = sorted(set(request.keys()) - _MCP_REQUEST_KEYS)
    if unknown:
        hints = [f"{k}（请改用 {_MCP_KEY_HINTS[k]}）" if k in _MCP_KEY_HINTS else k for k in unknown]
        raise ValueError(f"混音参数包含未识别字段：{', '.join(hints)}。")
    out = dict(request)
    if "vocals" in out:
        vocals = out["vocals"]
        if not isinstance(vocals, list) or not vocals:
            raise ValueError("vocals 必须为非空数组。")
        normalized_vocals = []
        for idx, row in enumerate(vocals):
            if not isinstance(row, Mapping):
                raise ValueError(f"vocals[{idx}] 必须是对象。")
            bad_vocal = sorted(set(row.keys()) - _MCP_VOCAL_KEYS)
            if bad_vocal:
                raise ValueError(f"vocals[{idx}] 包含未识别字段：{', '.join(bad_vocal)}。")
            normalized_vocals.append({
                "gain_db": 0.0,
                "offset_seconds": 0.0,
                **row,
            })
        out["vocals"] = normalized_vocals
    out.setdefault("instrumental_db", 0.0)
    out.setdefault("eq_low_cut_hz", 80.0)
    out.setdefault("eq_presence_db", 0.0)
    out.setdefault("compression_strength", 0.0)
    out.setdefault("reverb_mix", 0.0)
    return out
