"""Pure read-only project/media loaders and inspection helpers shared across layers.

This module provides read-only score and project access without importing
workflow or orchestration code.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import Future, TimeoutError
from dataclasses import dataclass
from functools import cached_property
import copy
import hashlib
from importlib import import_module
import math
from pathlib import Path
import re
import subprocess
from threading import Lock
import time
from typing import Any

from vwa.app.common import app_path, file_hash, load_config, native_path
from vwa.formats.conversion_registry import PROJECT_FORMATS as PROJECT_FORMATS
from vwa.formats.project_score_reader import read_score as read_score
from vwa.tuning import style_catalog
from vwa.formats import svp_adapter, ustx_adapter
from vwa.formats.score_ir import ScoreProject, score_note
from vwa.formats.svp_adapter import project_data as project_data
from vwa.formats.ustx_adapter import USTX_MAX_BYTES as USTX_MAX_BYTES, read_ustx as read_ustx, read_ustx_bytes as read_ustx_bytes
from vwa.tuning.tuning_clock import SV_QUARTER as _SV_QUARTER
from vwa.app.vwa_io import json_digest as _json_digest

STYLE_ADAPTERS = {
    'ustx': 'vwa.formats.ustx_tuning',
    'vpr': 'vwa.formats.vpr_adapter',
    'vprx': 'vwa.formats.vprx_adapter',
    'vsqx': 'vwa.formats.vsqx_adapter',
    'acep': 'vwa.formats.acep_adapter:ACEP',
    'ufdata': 'vwa.formats.acep_adapter:UFDATA',
}
TUNING_SUFFIXES = frozenset('.' + fmt for fmt in ('svp', *STYLE_ADAPTERS))


@dataclass(frozen=True)
class SourceSnapshot:
    path: Path
    format: str
    sha256: str
    size: int
    data: dict

    @cached_property
    def score(self) -> ScoreProject:
        return score_project(self.data, self.format, source_path=self.path)


AUDIO_FORMATS = ('wav', 'flac', 'mp3', 'ogg')


def validate_export_options(projects, audio):
    if (not isinstance(projects, list) or not isinstance(audio, list)
            or any(fmt not in PROJECT_FORMATS for fmt in projects)
            or any(fmt not in AUDIO_FORMATS for fmt in audio)
            or len(set(projects)) != len(projects) or len(set(audio)) != len(audio)):
        raise ValueError('请选择支持的工程与音频格式。')


def library():
    import os
    import sys
    from vwa.app.common import DATA_ROOT, ROOT
    from vwa.formats.conversion_registry import converter_class, export_runtime

    runtime = export_runtime(ROOT)
    if runtime is None:
        raise FileNotFoundError('找不到工程转换运行库，请在组件管理中检查安装。')
    settings = DATA_ROOT / 'cache/export-app'
    settings.mkdir(parents=True, exist_ok=True)
    if str(runtime) not in sys.path:
        sys.path.insert(0, str(runtime))
    prev_appdata = os.environ.get('APPDATA')
    prev_local = os.environ.get('LOCALAPPDATA')
    os.environ['APPDATA'] = os.environ['LOCALAPPDATA'] = str(settings)
    try:
        from vwa.formats.libresvip_compat import apply_svip_compat_patches, apply_vsqx_compat_patches

        apply_vsqx_compat_patches()
        apply_svip_compat_patches()
        from libresvip.model.base import Project, SingingTrack, InstrumentalTrack
        from libresvip.plugins.mid.midi_converter import MidiConverter
        converters = {name: (MidiConverter if name == 'mid' else converter_class(name)) for name in PROJECT_FORMATS}
    finally:
        if prev_appdata is None:
            os.environ.pop('APPDATA', None)
        else:
            os.environ['APPDATA'] = prev_appdata
        if prev_local is None:
            os.environ.pop('LOCALAPPDATA', None)
        else:
            os.environ['LOCALAPPDATA'] = prev_local
    return converters, Project, SingingTrack, InstrumentalTrack


def voices_for(request):
    if request.get('voice_mode') == 'single':
        return ('vocals',)
    stems = request.get('imported_stems') if isinstance(request, dict) else None
    if stems:
        from vwa.analysis.voice_roles import imported_vocal_keys
        keys = imported_vocal_keys(stems)
        if keys:
            return keys
    return ('lead', 'backing')


def ustx_playback(project):
    """Use the score clock without the USTX reader's four-beat tempo prefix."""
    from libresvip.core.tick_counter import skip_tempo_list

    return project.model_copy(update={'song_tempo_list': skip_tempo_list(project.song_tempo_list, 1920)})


def inspect_video(path, ffmpeg=None, *, require_audio=True):
    from vwa.analysis.audio_primitives import probe_media_json

    path = app_path(path)
    if not path.is_file():
        raise ValueError('找不到成品视频，请选择完整文件路径。')
    ff = ffmpeg or load_config()['ffmpeg']
    probed = probe_media_json(path, ffmpeg=ff, timeout=30.0)
    if probed is not None:
        if probed.duration is None or not probed.has_video or (require_audio and not probed.has_audio):
            raise ValueError(
                '成品需要同时包含视频和音频，且能读取完整时长。' if require_audio
                else '原视频需要包含可读取的画面和时长。'
            )
        return {
            'path': str(path), 'bytes': path.stat().st_size,
            'duration': probed.duration,
            'width': probed.width, 'height': probed.height,
            'fps': probed.fps,
        }
    result = subprocess.run(
        [ff, '-hide_banner', '-i', str(path)],
        capture_output=True, encoding='utf-8', errors='replace',
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=30,
    )
    text = result.stderr
    duration = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', text)
    if not duration or not re.search(r'Stream .*Video:', text) or (require_audio and not re.search(r'Stream .*Audio:', text)):
        raise ValueError(
            '成品需要同时包含视频和音频，且能读取完整时长。' if require_audio
            else '原视频需要包含可读取的画面和时长。'
        )
    hours, minutes, seconds = map(float, duration.groups())
    size = re.search(r'Video:.*?\b(\d{2,5})x(\d{2,5})\b', text)
    fps = re.search(r'Video:[^\n]*?\b(\d+(?:\.\d+)?) fps', text)
    return {
        'path': str(path), 'bytes': path.stat().st_size,
        'duration': hours * 3600 + minutes * 60 + seconds,
        'width': int(size[1]) if size else None, 'height': int(size[2]) if size else None,
        'fps': float(fps[1]) if fps else None,
    }


def _raw(path):
    return Path(native_path(path)).read_bytes()


def _stat(path):
    return Path(native_path(path)).stat()


def project_format(path):
    suffix = Path(path).suffix.casefold()
    if suffix not in TUNING_SUFFIXES:
        raise ValueError('请选择 SVP、USTX、VPR、VPRX、VSQX、ACEP 或 UFData 工程。')
    return suffix[1:]


def style_adapter(format):
    name = STYLE_ADAPTERS.get(format)
    if not name:
        return None
    module, _, symbol = name.partition(':')
    adapter = import_module(module)
    return getattr(adapter, symbol) if symbol else adapter


def native_adapter(format):
    if format == 'svp':
        return svp_adapter
    if format == 'ustx':
        return ustx_adapter
    return style_adapter(format)


def _project(raw, format='svp'):
    return native_adapter(format).read(raw)


_SOURCE_CACHE_SIZE = 8
_source_cache = OrderedDict()
_source_pending = {}
_source_lock = Lock()


def clear_source_cache():
    """Clear cached parse results, including entries currently being loaded."""
    with _source_lock:
        _source_cache.clear()
        _source_pending.clear()


def copy_project_data(value):
    """Copy mutable JSON containers without dispatching on every scalar."""
    if type(value) is dict:
        return {key: copy_project_data(item) if isinstance(item, (dict, list)) else item
                for key, item in value.items()}
    if type(value) is list:
        return [copy_project_data(item) if isinstance(item, (dict, list)) else item for item in value]
    if isinstance(value, dict):
        return value.copy()
    return value


def _source_stamp(info):
    return info.st_mtime_ns, info.st_size, info.st_ctime_ns, info.st_dev, info.st_ino


def read_project(path, format=None):
    if format is not None and Path(path).suffix.casefold() != '.' + format:
        return _project(path if format in ('vpr', 'vprx') else _raw(path), format)
    return read_source(path).data


_READ_RETRY_DELAYS = (0.08, 0.16, 0.32)


def _read_stable_attempt(path, format, stamp, stop_check):
    size = stamp[1]
    if format in ('vpr', 'vprx'):
        limit = style_adapter(format).MAX_FILE_BYTES
        if not 0 < size <= limit:
            raise ValueError('VPR 工程为空或超过 512 MiB。')
        sha = file_hash(path, check=stop_check)
        data = _project(path, format)
        if file_hash(path, check=stop_check) != sha:
            raise ValueError('读取期间 VPR 工程发生变化，请重新载入。')
    else:
        if not 0 < size <= 64 * 1024**2:
            raise ValueError('工程为空或超过 64 MiB。')
        raw = _raw(path)
        data = (native_adapter(format).read(raw, stop_check=stop_check)
                if format == 'vsqx' else _project(raw, format))
        if len(raw) != size:
            raise ValueError('源工程已改变，请重新载入。')
        sha = hashlib.sha256(raw).hexdigest()
    if _source_stamp(_stat(path)) != stamp:
        raise ValueError('源工程已改变，请重新载入。')
    return sha, data


def _read_stable_source_with_stamp(path, format, stamp, stop_check):
    current_stamp = stamp
    last_exc = None
    for attempt in range(len(_READ_RETRY_DELAYS) + 1):
        if stop_check is not None and stop_check():
            raise InterruptedError(str(path))
        try:
            if attempt > 0:
                current_stamp = _source_stamp(_stat(path))
            sha, data = _read_stable_attempt(path, format, current_stamp, stop_check)
            return sha, data, current_stamp
        except InterruptedError:
            raise
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            if isinstance(exc, ValueError) and '超过' in str(exc):
                raise
            last_exc = exc
            if attempt >= len(_READ_RETRY_DELAYS):
                raise
            time.sleep(_READ_RETRY_DELAYS[attempt])
    raise last_exc


def _read_stable_source(path, format, stamp, stop_check):
    sha, data, _ = _read_stable_source_with_stamp(path, format, stamp, stop_check)
    return sha, data


def read_source(path, *, stop_check=None):
    """Read a stable project view and give each caller its own mutable payload."""
    path = Path(path).resolve()
    format = project_format(path)
    stamp = _source_stamp(_stat(path))
    key = (str(path), *stamp[:2])
    with _source_lock:
        cached = _source_cache.get(key)
        if cached is not None and cached[0] == stamp:
            _source_cache.move_to_end(key)
            result = cached[1]
            future = None
            leader = False
        else:
            pending_key = key, stamp
            future = _source_pending.get(pending_key)
            leader = future is None
            if leader:
                future = _source_pending[pending_key] = Future()
    final_stamp = stamp
    if leader:
        try:
            # A caller's cancellation must not poison an uncancelled waiter.
            sha, data, final_stamp = _read_stable_source_with_stamp(path, format, stamp, stop_check)
            result = (sha, data)
        except BaseException as exc:
            with _source_lock:
                if _source_pending.get(pending_key) is future:
                    _source_pending.pop(pending_key)
            future.set_exception(exc)
            raise
        final_key = (str(path), *final_stamp[:2])
        with _source_lock:
            if _source_pending.get(pending_key) is future:
                _source_pending.pop(pending_key)
                for previous in tuple(_source_cache):
                    if previous != final_key and previous[0] == final_key[0]:
                        del _source_cache[previous]
                _source_cache[final_key] = final_stamp, result
                _source_cache.move_to_end(final_key)
                if len(_source_cache) > _SOURCE_CACHE_SIZE:
                    _source_cache.popitem(last=False)
        future.set_result((result, final_stamp))
    elif future is not None:
        while True:
            if stop_check is not None and stop_check():
                raise InterruptedError(str(path))
            try:
                result, final_stamp = future.result(timeout=.1 if stop_check is not None else None)
                break
            except TimeoutError:
                continue
            except InterruptedError:
                return read_source(path, stop_check=stop_check)
    elif format in ('vpr', 'vprx') and file_hash(path, check=stop_check) != result[0]:
        # Archives may be overwritten in place with their original timestamps.
        with _source_lock:
            if _source_cache.get(key) is cached:
                _source_cache.pop(key)
        return read_source(path, stop_check=stop_check)
    if stop_check is not None and stop_check():
        raise InterruptedError(str(path))
    sha, data = result
    cloned = copy_project_data(data) if format in ('svp', 'vsqx', 'vpr', 'vprx', 'acep', 'ufdata') else copy.deepcopy(data)
    return SourceSnapshot(path, format, sha, final_stamp[1], cloned)


def score_project(data, format, *, source_path=None) -> ScoreProject:
    return ScoreProject.from_native(data, format, native_adapter(format),
                                    source_path=source_path)


def score_layout(data, format):
    """Compatibility geometry view for the existing tuning editor."""
    return score_project(data, format).geometry


def inspect_project(path, *, snapshot=None, geometry=None):
    snapshot = read_source(path) if snapshot is None else snapshot
    path, format, sha = snapshot.path, snapshot.format, snapshot.sha256
    score, layout = geometry or snapshot.score.geometry
    tracks = []
    for row, track in zip(layout.tracks, score['tracks']):
        if row.instrumental is None:
            raise ValueError('SVP轨道格式无效。')
        tracks.append({
            'track_index': row.index, 'name': track.get('name', '演唱轨'),
            'note_count': row.note_count, 'instrumental': row.instrumental,
        })
    if not any(not row['instrumental'] for row in tracks):
        raise ValueError('工程中没有演唱轨。')
    from vwa.tuning.tuning_project_identity import inspect_candidate_origin

    return {
        'path': str(path), 'sha256': sha, 'bytes': snapshot.size, 'tracks': tracks,
        'format': format, 'format_version': layout.version,
        'synthesizer_v_2': getattr(layout, 'sv2', False),
        'candidate_origin': inspect_candidate_origin(path, sha256=sha),
        **({'format_notice': layout.notice} if hasattr(layout, 'notice') else {}),
    }


STYLE_CONTEXT_SCHEMA_VERSION = 1
STYLE_CONTEXT_KIND = "vwa.style-context"


def _stable_id(prefix: str, value: dict[str, Any]) -> str:
    return prefix + "_" + _json_digest(value)[:24]


def _preset_catalog() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return (
        style_catalog.style_descriptors(style_catalog.VISIBLE_STYLES),
        style_catalog.technique_descriptors(style_catalog.TECHNIQUE_IDS),
    )


def _lyric(note: dict[str, Any]) -> tuple[str | None, str | None, bool]:
    raw = note.get("lyrics", note.get("lyric"))
    if not isinstance(raw, str):
        return None, None if raw is None else str(raw), False
    text = raw.strip()
    if not text or text == "+":
        return None, raw, False
    return text, raw, True


def _note_is_singing(note: dict[str, Any], lyric: str | None) -> bool:
    marker = (lyric or "").lower()
    attributes = note.get("attributes")
    muted = isinstance(attributes, dict) and attributes.get("muted") is True
    non_singing = (
        marker in ("sil", "sp", "pau", "br")
        or (marker.startswith("br") and marker[2:].isdigit())
        or note.get("musicalType") == "rap"
        or muted
    )
    return not non_singing


def _context_unknown(
    code: str, message: str, track_index: int,
    *, note_index: int | None = None,
) -> dict[str, Any]:
    value = {
        "code": code,
        "message": message,
        "track_index": track_index,
    }
    if note_index is not None:
        value["note_index"] = note_index
    return value


def context_for_snapshot(snapshot, geometry=None) -> dict[str, Any]:
    source, format, source_sha = snapshot.path, snapshot.format, snapshot.sha256
    project, layout = geometry or snapshot.score.geometry
    clock = layout.clock
    track_rows: list[dict[str, Any]] = []
    note_rows: list[dict[str, Any]] = []
    unknown_rows: list[dict[str, Any]] = []

    for track_index, raw_track in enumerate(project["tracks"]):
        if not isinstance(raw_track, dict):
            track_id = _stable_id("track", {
                "source_sha256": source_sha,
                "track_index": track_index,
                "invalid": True,
            })
            track_rows.append({
                "track_id": track_id,
                "track_index": track_index,
                "name": None,
                "vocal": False,
                "instrumental": None,
                "offset_tick": None,
                "offset_quarters": None,
                "main_group_present": False,
                "note_count_raw": 0,
                "note_count_parsed": 0,
                "database": None,
                "voice": None,
                "eligible_for_style": False,
                "ineligibility_reasons": ["track.invalid"],
            })
            unknown_rows.append(_context_unknown(
                "track.invalid", "轨道不是对象，无法生成风格证据。", track_index,
            ))
            continue

        name = raw_track.get("name") if isinstance(raw_track.get("name"), str) else None
        track_id = _stable_id("track", {
            "source_sha256": source_sha,
            "track_index": track_index,
            "name": name,
        })
        reasons: list[str] = []
        first_reason = ""

        def reason(code: str, message: str) -> None:
            nonlocal first_reason
            if code not in reasons:
                if not reasons:
                    first_reason = message
                reasons.append(code)
                unknown_rows.append(_context_unknown(code, message, track_index))

        raw_ref = raw_track.get("mainRef", {})
        if raw_ref is None:
            raw_ref = {}
        if not isinstance(raw_ref, dict):
            reason("track.main_ref_invalid", "mainRef 不是对象，不能安全应用风格。")
            raw_ref = {}

        instrumental_value = raw_ref.get("isInstrumental", False)
        if type(instrumental_value) is not bool:
            reason("track.instrumental_unknown", "伴奏标记不是布尔值，不能确认是否为演唱轨。")
            instrumental = None
            vocal = False
        else:
            instrumental = instrumental_value
            vocal = not instrumental_value
            if instrumental_value:
                reason("track.instrumental", "该轨道是伴奏轨，不能作为风格目标。")

        main_offset = raw_ref.get("blickOffset", 0)
        main_offset = main_offset if type(main_offset) is int else None
        track = layout.tracks[track_index]
        for code, message in track.issues.items():
            reason(code, message)

        parsed_count = 0
        placed_notes = ((placement, note) for placement in track.placements for note in placement.notes)
        for placement, note in placed_notes:
            note_index, raw_note = note.index, note.data
            onset, duration = raw_note["onset"], raw_note["duration"]
            offset, project_onset = placement.offset, note.start
            try:
                projected = score_note(track, placement, note, clock)
                start_seconds, end_seconds = projected.start_sec, projected.end_sec
            except (TypeError, ValueError, OverflowError) as error:
                reason("note.time_invalid", "音符时间无法通过速度表换算。")
                unknown_rows.append(_context_unknown(
                    "note.time_invalid", "音符时间无法换算：" + str(error),
                    track_index, note_index=note_index,
                ))
                continue
            if not all(math.isfinite(value) for value in (start_seconds, end_seconds)) or end_seconds <= start_seconds:
                reason("note.time_invalid", "音符换算后的起止秒无效。")
                unknown_rows.append(_context_unknown(
                    "note.time_invalid", "音符换算后的起止秒无效。",
                    track_index, note_index=note_index,
                ))
                continue

            singing = _note_is_singing(raw_note, _lyric(raw_note)[0])
            lyric, lyric_raw, lyric_known = _lyric(
                {"lyrics": raw_note["source_lyric"]} if "source_lyric" in raw_note else raw_note)
            pitch = note.pitch
            pitch_known = pitch is not None
            reference = {"group_placement": placement.key} if format != "svp" or placement.library_index is not None else {}
            note_payload = {
                "source_sha256": source_sha,
                "track_index": track_index,
                "track_id": track_id,
                "note_index": note_index,
                "onset_tick": onset,
                "duration_tick": duration,
                "track_offset_tick": offset,
                "pitch": pitch,
                "lyric": lyric,
                "lyric_raw": lyric_raw,
                **reference,
            }
            note_id = _stable_id("note", note_payload)
            if not lyric_known:
                unknown_rows.append(_context_unknown(
                    "lyric.unknown", "歌词缺失或为未知占位符。",
                    track_index, note_index=note_index,
                ))
            if not pitch_known:
                unknown_rows.append(_context_unknown(
                    "pitch.unknown", "音符音高缺失或不是有限数字。",
                    track_index, note_index=note_index,
                ))
            protection = getattr(placement, 'protection', None) or getattr(placement, 'note_protections', {}).get(note_index)
            note_rows.append({
                "note_id": note_id,
                "track_id": track_id,
                "track_index": track_index,
                "note_index": note_index,
                "pitch": pitch,
                "pitch_known": pitch_known,
                "onset_tick": onset,
                "duration_tick": duration,
                "track_offset_tick": offset,
                "project_onset_tick": project_onset,
                **({"project_end_tick": note.end, **reference} if placement.adapted else {}),
                "start_seconds": start_seconds,
                "end_seconds": end_seconds,
                "lyric": lyric,
                "lyric_raw": lyric_raw,
                "lyric_known": lyric_known,
                "singing": singing,
                **({"read_only_reason": protection[1]} if protection else {}),
            })
            parsed_count += 1

        if parsed_count == 0:
            reason("track.no_notes", "轨道没有可安全定位的音符。")
        track_rows.append({
            "track_id": track_id,
            "track_index": track_index,
            "name": name,
            "vocal": vocal,
            "instrumental": instrumental,
            "offset_tick": main_offset,
            "offset_quarters": None if main_offset is None else main_offset / _SV_QUARTER,
            "main_group_present": isinstance(raw_track.get("mainGroup"), dict),
            "note_count_raw": track.raw_count,
            "note_count_parsed": parsed_count,
            "database": copy.deepcopy(raw_ref.get("database")),
            "voice": copy.deepcopy(raw_ref.get("voice")),
            "eligible_for_style": bool(vocal and parsed_count and not reasons),
            "ineligibility_reasons": reasons,
            "read_only_reason": first_reason,
            "style_only": track.style_only,
        })

    presets, techniques = _preset_catalog()
    return {
        "schema": STYLE_CONTEXT_SCHEMA_VERSION,
        "kind": STYLE_CONTEXT_KIND,
        "source_path": str(source),
        "source_sha256": source_sha,
        "format": format,
        "format_version": layout.version,
        "synthesizer_v_2": getattr(layout, "sv2", False),
        "tempo": [{"position_tick": tick, "bpm": float(bpm), "start_seconds": seconds}
                  for tick, bpm, seconds in zip(clock.positions, clock.bpms, clock.seconds)],
        "meter": [{"index": row.bar, "numerator": row.numerator, "denominator": row.denominator,
                   "position_tick": clock.position_at_bar(row.bar)} for row in clock.meters],
        "time_basis": {
            "tick": ("SVP blick" if format == "svp"
                     else f"shared score blick (1 native tick = {getattr(layout, 'step', 1470000)} blick)"),
            "quarter_ticks": _SV_QUARTER,
            "native_tick_step": clock.step,
            "native_content_origin": clock.native_origin,
            "project_start_tick": clock.project_start,
            "measure_prefix": clock.measure_prefix,
            "note_fields": "onset_tick/duration_tick are group-local; start_seconds/end_seconds are project positions including placement offset and trim",
            "region_fields": "project seconds",
        },
        "tracks": track_rows,
        "notes": note_rows,
        "presets": presets,
        "preset_ids": list(style_catalog.VISIBLE_STYLES),
        "techniques": techniques,
        "technique_ids": list(style_catalog.TECHNIQUE_IDS),
        "unknowns": unknown_rows,
        "semantic_model_used": False,
        "local_only": True,
    }


def note_components(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group notes joined by positive overlap; adjacent edges stay independent."""
    components: list[dict[str, Any]] = []
    for note in sorted(
        notes,
        key=lambda row: (
            row["start_seconds"], row["end_seconds"],
            row["track_index"], row["note_index"],
        ),
    ):
        start = float(note["start_seconds"])
        end = float(note["end_seconds"])
        if components and start < components[-1]["end"] - 1e-9:
            current = components[-1]
            current["end"] = max(current["end"], end)
            current["note_ids"].append(note["note_id"])
        else:
            components.append({
                "start": start,
                "end": end,
                "note_ids": [note["note_id"]],
            })
    return components
