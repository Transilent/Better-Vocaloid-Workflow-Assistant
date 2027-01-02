"""Qt-free project format conversion domain service, preflight inspection, and subprocess runner.

Never imports PySide6 or LibreSVIP at module level so cold startup stays fast and
process-wide YAML behavior stays isolated in the converter worker subprocess.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Callable
from uuid import uuid4

from vwa.app.common import ROOT
from vwa.formats.project_convert_compat import friendly_project_error, strip_extended_prefix
from vwa.app.vwa_io import file_hash, resilient_tempdir
from vwa.app.worker_runner import run_worker_process


from vwa.formats.conversion_registry import (
    EXTENSION_TO_FORMAT, NATIVE_INSPECT_FORMATS, READABLE_FORMATS,
    SPECS_BY_ID, WRITABLE_FORMATS, FormatSpec, export_runtime,
)

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_CONVERTER_OPTIONS_DEFAULTS = {
    'pitch_mode': 'keep',       # 'keep' | 'strip'
    'lyric_mode': 'adapt',      # 'adapt' | 'raw'
    'include_instrumental': True,
    'split_tracks': False,
    'selected_tracks': None,    # list[int] of vocal track indices (0-based among vocal tracks), or None = all
    'overwrite': False,         # allow overwriting an existing non-source output file
}


def spec_to_dict(spec: FormatSpec) -> dict[str, Any]:
    return {
        'id': spec.id,
        'label': spec.label,
        'shortLabel': spec.short_label,
        'extensions': list(spec.extensions),
        'primaryExt': spec.extensions[0],
        'group': spec.group,
        'canRead': spec.can_read,
        'canWrite': spec.can_write,
        'supportsPitch': spec.supports_pitch,
        'supportsInstrumental': spec.supports_instrumental,
        'supportsMultitrack': spec.supports_multitrack,
        'highFidelityReader': spec.high_fidelity_reader,
        'note': spec.note,
    }


def catalog() -> dict[str, Any]:
    """Return UI-ready format catalog grouped into Core, Lyrics, and Extended."""
    all_exts = sorted({ext for spec in READABLE_FORMATS for ext in spec.extensions})
    filter_globs = ' '.join(f'*{ext}' for ext in all_exts)
    return {
        'inputFormats': [spec_to_dict(s) for s in READABLE_FORMATS],
        'outputCoreFormats': [spec_to_dict(s) for s in WRITABLE_FORMATS if s.group == 'core'],
        'outputLyricsFormats': [spec_to_dict(s) for s in WRITABLE_FORMATS if s.group == 'lyrics'],
        'outputExtendedFormats': [spec_to_dict(s) for s in WRITABLE_FORMATS if s.group == 'extended'],
        'openFileFilter': f'支持的人声工程 ({filter_globs})',
        'runtimeAvailable': export_runtime_available(),
    }


def detect_format(path: str | Path) -> str:
    suffix = Path(path).suffix.casefold()
    fmt = EXTENSION_TO_FORMAT.get(suffix)
    if not fmt:
        raise ValueError(f'暂不支持该工程文件后缀：{suffix or "(无后缀)"}')
    return fmt


def export_runtime_available(root: Path | None = None) -> bool:
    return export_runtime(ROOT if root is None else root) is not None


def _sanitize_filename_part(text: str, fallback: str = 'track') -> str:
    cleaned = _INVALID_FILENAME_CHARS.sub('_', str(text or '').strip()).strip(' .')
    return cleaned[:48] if cleaned else fallback


def _unique_non_clobbering_path(
    directory: Path, stem: str, ext: str, *, source_resolved: Path, overwrite: bool = False,
) -> Path:
    candidate = (directory / f'{stem}{ext}').resolve()
    if candidate != source_resolved and (overwrite or not candidate.exists()):
        return candidate
    for idx in range(2, 1000):
        candidate = (directory / f'{stem}_{idx}{ext}').resolve()
        if candidate != source_resolved and (overwrite or not candidate.exists()):
            return candidate
    raise ValueError('目标目录已有过多同名文件，请更换输出目录。')


def plan_output_paths(
    source_path: str | Path,
    target_format: str,
    output_dir: str | Path | None = None,
    *,
    vocal_track_names: list[str] | tuple[str, ...] = (),
    split_tracks: bool = False,
    overwrite: bool = False,
) -> list[dict[str, Any]]:
    """Compute safe, non-clobbering output paths for single or per-track split exports."""
    if target_format not in SPECS_BY_ID or not SPECS_BY_ID[target_format].can_write:
        raise ValueError(f'目标格式 {target_format!r} 不支持导出。')
    source = Path(source_path).expanduser().resolve()
    directory = Path(output_dir).expanduser().resolve() if output_dir else source.parent
    ext = SPECS_BY_ID[target_format].extensions[0]
    base_stem = _sanitize_filename_part(source.stem, fallback='converted')

    if split_tracks and len(vocal_track_names) > 1:
        planned = []
        used: set[Path] = set()
        for index, name in enumerate(vocal_track_names):
            tag = _sanitize_filename_part(name, fallback=f'track_{index + 1}')
            stem = f'{base_stem} - {tag}'
            path = _unique_non_clobbering_path(directory, stem, ext, source_resolved=source, overwrite=overwrite)
            n = 2
            while path in used or path == source or (not overwrite and path.exists()):
                path = (directory / f'{stem}_{n}{ext}').resolve()
                n += 1
            used.add(path)
            planned.append({'path': str(path), 'fileName': path.name, 'trackName': name or f'轨道 {index + 1}'})
        return planned

    path = _unique_non_clobbering_path(directory, base_stem, ext, source_resolved=source, overwrite=overwrite)
    return [{'path': str(path), 'fileName': path.name, 'trackName': ''}]


def normalize_options(options: dict[str, Any] | None) -> dict[str, Any]:
    raw = dict(_CONVERTER_OPTIONS_DEFAULTS)
    if isinstance(options, dict):
        raw.update(options)
    pitch_mode = raw.get('pitch_mode', 'keep')
    if pitch_mode not in ('keep', 'strip'):
        raise ValueError('音高策略必须是 keep 或 strip。')
    lyric_mode = raw.get('lyric_mode', 'adapt')
    if lyric_mode not in ('adapt', 'raw'):
        raise ValueError('歌词策略必须是 adapt 或 raw。')
    selected = raw.get('selected_tracks')
    if selected is not None:
        if not isinstance(selected, (list, tuple)) or any(type(i) is not int or i < 0 for i in selected):
            raise ValueError('所选轨道索引无效。')
        selected = sorted(set(selected))
    return {
        'pitch_mode': pitch_mode,
        'lyric_mode': lyric_mode,
        'include_instrumental': bool(raw.get('include_instrumental', True)),
        'split_tracks': bool(raw.get('split_tracks', False)),
        'selected_tracks': selected,
        'overwrite': bool(raw.get('overwrite', False)),
    }


def _format_tempo_summary(tempos: list[dict[str, Any]]) -> str:
    if not tempos:
        return '120 BPM'
    bpms = [float(t['bpm']) for t in tempos if 'bpm' in t]
    if not bpms:
        return '120 BPM'
    lo, hi = min(bpms), max(bpms)
    if abs(hi - lo) < 0.05:
        val = f'{lo:.1f}'.rstrip('0').rstrip('.')
        return f'{val} BPM'
    return f'{lo:.1f}–{hi:.1f} BPM（{len(bpms)} 处变速）'


def _format_meter_summary(meters: list[dict[str, Any]]) -> str:
    if not meters:
        return '4/4'
    first = meters[0]
    base = f"{int(first.get('numerator', 4))}/{int(first.get('denominator', 4))}"
    return base if len(meters) == 1 else f'{base}（{len(meters)} 处拍号）'


def _has_protected_pitch(fmt, part):
    """Recognize authored pitch even when its native curve cannot be edited."""
    if fmt == 'ustx':
        curves = part.get('curves')
        if isinstance(curves, list):
            return any(isinstance(row, dict) and row.get('abbr') == 'pitd'
                       and isinstance(row.get('xs'), list) and isinstance(row.get('ys'), list)
                       and len(row['xs']) == len(row['ys']) and any(type(y) is int and y for y in row['ys'])
                       for row in curves)
    if fmt in ('vpr', 'vprx', 'vsqx'):
        from vwa.formats.vpr_adapter import PIT
        controllers = part.get('controllers')
        if isinstance(controllers, list):
            return any(isinstance(row, dict) and row.get('name') == PIT
                       and isinstance(row.get('events'), list)
                       and any(isinstance(event, dict) and type(event.get('value')) is int and event['value']
                               for event in row['events'])
                       for row in controllers)
    return False


def _inspect_native_project(path: Path, fmt: str) -> dict[str, Any]:
    """Zero-subprocess inspection using VWA's own verified parsers for SVP/USTX/VPR/VSQX/ACEP/UFData."""
    from vwa.formats.project_io import read_source, score_layout
    from vwa.tuning.tuning_native import at_path
    from vwa.tuning.tuning_native_pitch import has_authored_pitch

    snapshot = read_source(path)
    score, layout = score_layout(snapshot.data, fmt)
    curve_data = layout.sequence if fmt == 'vsqx' else snapshot.data
    if fmt == 'vsqx':
        from vwa.formats.vsqx_adapter import has_pitch_content
    spec = SPECS_BY_ID[fmt]
    ustx_markers = {}
    if fmt == 'ustx':
        from vwa.formats.ustx_adapter import bridge_note_inventory
        try:
            _, ustx_markers = bridge_note_inventory(snapshot.data)
        except ValueError:
            pass  # Invalid note details must not block the exact-copy action.
    clock = layout.clock

    tracks: list[dict[str, Any]] = []
    vocal_index = 0
    max_end_sec = 0.0
    total_notes = 0
    overlap_tracks = 0

    for row, raw_track in zip(layout.tracks, score['tracks']):
        is_inst = bool(row.instrumental)
        note_count = row.note_count
        total_notes += note_count
        has_lyrics = False
        has_pitch = False
        if not is_inst:
            for placement in row.placements:
                part_ref = layout.native.parts.get((row.index, placement.key))
                if part_ref is not None and not has_pitch:
                    try:
                        part_obj = at_path(curve_data, part_ref.path)
                        if (has_authored_pitch(curve_data, fmt, part_obj) or _has_protected_pitch(fmt, part_obj)
                                or fmt == 'vsqx' and has_pitch_content(part_ref.raw, layout.version)):
                            has_pitch = True
                    except (KeyError, TypeError, ValueError, OverflowError):
                        has_pitch = has_pitch
                if fmt in ('vpr', 'vprx') and placement.direct_pitch_spans:
                    has_pitch = True
                for note in placement.notes:
                    if not has_lyrics:
                        lyr = str(note.data.get('lyrics') or '').strip()
                        if lyr and lyr not in ('-', '+', 'sil', 'sp', 'pau', 'R', 'r'):
                            has_lyrics = True
                    try:
                        end_s = float(clock.to_seconds(note.end))
                        if end_s > max_end_sec:
                            max_end_sec = end_s
                    except (TypeError, ValueError, OverflowError):
                        max_end_sec = max_end_sec
            if any('overlap' in k for k in row.issues) or any(getattr(p, 'overlap_spans', None) for p in row.placements):
                overlap_tracks += 1

        media_ref = next((m.reference for m in layout.native.media if m.track == row.index and m.reference), '')
        tracks.append({
            'index': row.index,
            'vocalIndex': None if is_inst else vocal_index,
            'name': str(raw_track.get('name') or (f'伴奏轨 {row.index + 1}' if is_inst else f'演唱轨 {vocal_index + 1}')),
            'kind': 'instrumental' if is_inst else 'vocal',
            'noteCount': note_count,
            'hasPitch': has_pitch,
            'hasLyrics': has_lyrics,
            'audioPath': str(media_ref or ''),
            'selected': not is_inst and note_count > 0,
        })
        if fmt == 'ustx' and not is_inst:
            tracks[-1]['ustxMarkers'] = dict(ustx_markers.get(row.index, {}))
        if not is_inst:
            vocal_index += 1

    # Include VSQX standalone wavParts (not bound to a vsTrack index)
    if fmt == 'vsqx':
        for idx, media in enumerate(layout.native.media):
            if media.track is None and media.reference:
                tracks.append({
                    'index': len(tracks),
                    'vocalIndex': None,
                    'name': Path(media.reference).name or f'伴奏音频 {idx + 1}',
                    'kind': 'instrumental',
                    'noteCount': 0,
                    'hasPitch': False,
                    'hasLyrics': False,
                    'audioPath': str(media.reference),
                    'selected': False,
                })

    sv2 = bool(getattr(layout, 'sv2', False))
    acep2 = fmt == 'acep' and snapshot.data.get('container') == 'acep2'
    has_group_refs = fmt == 'svp' and any(t.native_refs for t in layout.tracks)
    version_text = str(layout.version or '')
    if sv2:
        version_text = f'SV2 ({layout.version})'
    elif acep2:
        version_text = f'ACEP2 ({layout.version})'

    source_notes: list[str] = []
    if sv2:
        source_notes.append('转换 Synthesizer V 2 工程时，会展开音符组和组内音高曲线。')
    elif has_group_refs:
        source_notes.append('检测到 SVP 素材库音符组引用：转换时将展平为独立音符。')
    if acep2:
        source_notes.append('检测到新版 ACEP2（CBOR）工程：已通过 VWA 高保真解码通道完整解析。')
    elif fmt == 'acep':
        source_notes.append('已通过 VWA 高保真解码通道解析 ACEP 工程。')
    if overlap_tracks:
        source_notes.append(f'检测到 {overlap_tracks} 条人声轨含重叠音符，转换至单声部格式时请注意核对。')

    return {
        'path': strip_extended_prefix(snapshot.path),
        'fileName': snapshot.path.name,
        'sizeBytes': snapshot.size,
        'sha256': snapshot.sha256,
        'format': fmt,
        'formatLabel': spec.label,
        'formatShort': spec.short_label,
        'formatVersion': version_text,
        'sv2': sv2,
        'acep2': acep2,
        'hasGroupRefs': has_group_refs,
        'engineSource': 'native',
        'tempoSummary': _format_tempo_summary(score['time'].get('tempo', [])),
        'meterSummary': _format_meter_summary(score['time'].get('meter', [])),
        'durationSeconds': round(max_end_sec, 2),
        'totalNotes': total_notes,
        'vocalTrackCount': vocal_index,
        'instrumentalTrackCount': sum(1 for t in tracks if t['kind'] == 'instrumental'),
        'tracks': tracks,
        'sourceNotes': source_notes,
        'defaultOutputDir': strip_extended_prefix(snapshot.path.parent),
    }


def _inspect_midi_project(path: Path) -> dict[str, Any]:
    """Inspect MIDI using the same score reader as the chorus workbench."""
    from vwa.formats.project_io import read_score

    parsed = read_score(path)
    spec = SPECS_BY_ID['mid']
    notes_by_track: dict[int, list[dict[str, Any]]] = {}
    max_end = 0.0
    for row in parsed['notes']:
        notes_by_track.setdefault(row['track_index'], []).append(row)
        end_s = row.get('end_seconds')
        if isinstance(end_s, (int, float)) and end_s > max_end:
            max_end = float(end_s)

    tracks: list[dict[str, Any]] = []
    vocal_index = 0
    for t in parsed['tracks']:
        t_idx = int(t['track_index'])
        t_notes = notes_by_track.get(t_idx, [])
        if not t_notes:
            continue
        has_lyrics = any(bool((n.get('lyric') or '').strip()) for n in t_notes)
        tracks.append({
            'index': t_idx,
            'vocalIndex': vocal_index,
            'name': str(t.get('name') or f'MIDI 轨道 {vocal_index + 1}'),
            'kind': 'vocal',
            'noteCount': len(t_notes),
            'hasPitch': bool(parsed['event_profile']['tracks'][t_idx]['events'].get('pitchwheel')),
            'hasLyrics': has_lyrics,
            'audioPath': '',
            'selected': True,
        })
        vocal_index += 1

    tempo_rows = parsed['timing']['tempo_events']
    return {
        'path': strip_extended_prefix(path),
        'fileName': path.name,
        'sizeBytes': path.stat().st_size,
        'sha256': parsed['source_sha256'],
        'format': 'mid',
        'formatLabel': spec.label,
        'formatShort': spec.short_label,
        'formatVersion': f"SMF Type {parsed.get('midi_type', 1)} ({parsed.get('ticks_per_beat', 480)} PPQ)",
        'sv2': False,
        'acep2': False,
        'hasGroupRefs': False,
        'engineSource': 'native',
        'tempoSummary': _format_tempo_summary(tempo_rows),
        'meterSummary': _format_meter_summary(sorted(parsed['timing']['meter_events'], key=lambda row: row['tick'])),
        'midiEventProfile': parsed['event_profile'],
        'durationSeconds': round(max_end, 2),
        'totalNotes': sum(t['noteCount'] for t in tracks),
        'vocalTrackCount': vocal_index,
        'instrumentalTrackCount': 0,
        'tracks': tracks,
        'sourceNotes': [],
        'defaultOutputDir': strip_extended_prefix(path.parent),
    }


def _inspect_musicxml_project(path, *, cancel=None):
    from vwa.formats.musicxml_io import bridge_score, part_data, read_score_document

    if cancel and cancel():
        raise InterruptedError('已取消工程互转操作。')
    document = read_score_document(path)
    tracks = []
    for index, (_ident, name, measures) in enumerate(part_data(document.root)):
        notes = [n for measure in measures for n in measure.findall('note')
                 if n.find('pitch') is not None or n.find('unpitched') is not None]
        tracks.append({
            'index': index, 'vocalIndex': index, 'name': name or f'轨道 {index + 1}',
            'kind': 'vocal', 'noteCount': len(notes), 'hasPitch': False, 'audioPath': '',
            'hasLyrics': any((tag.text or '').strip() for n in notes for tag in n.findall('./lyric/text')),
            'selected': bool(notes),
        })
    try:
        _notes, tempos = bridge_score(document.root)
    except ValueError:
        tempos = []
    if cancel and cancel():
        raise InterruptedError('已取消工程互转操作。')
    spec = SPECS_BY_ID['musicxml']
    source_notes = ['MusicXML 预览统计谱面音符，连音的各段分开计数。']
    if path.suffix.lower() == '.mxl' and (document.extra_members or document.has_references):
        source_notes.append('MXL 包含额外附件或外部资源引用；导出将仅提取主乐谱内容。')
    return {
        'path': str(path), 'fileName': path.name, 'sizeBytes': len(document.raw),
        'sha256': hashlib.sha256(document.raw).hexdigest(), 'format': 'musicxml',
        'formatLabel': spec.label, 'formatShort': spec.short_label,
        'formatVersion': document.root.get('version', ''), 'engineSource': 'native',
        'tempoSummary': _format_tempo_summary([{'bpm': bpm} for _, bpm in tempos]) if tempos else '',
        'meterSummary': '', 'durationSeconds': None,
        'totalNotes': sum(row['noteCount'] for row in tracks),
        'vocalTrackCount': len(tracks), 'instrumentalTrackCount': 0, 'tracks': tracks,
        'sourceNotes': source_notes,
        'defaultOutputDir': str(path.parent), 'musicxmlBridgeReady': True,
        'musicxmlCanUnpack': True,
    }


def _worker_script() -> Path:
    candidates = (
        Path(__file__).with_name('project_convert_worker.py'),
        ROOT / 'src/vwa/formats/project_convert_worker.py',
        ROOT / 'src/vwa/formats/project_convert_worker.py',
    )
    for path in candidates:
        if path.is_file():
            return path.resolve()
    raise FileNotFoundError('缺少工程互转工作器：project_convert_worker.py')


def _run_worker(
    command: str,
    payload: dict[str, Any],
    *,
    cancel: Callable[[], bool] | None = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    if not export_runtime_available():
        raise FileNotFoundError('缺少工程互转运行库（dependencies/export），请在完整环境中安装或修复组件。')
    worker = _worker_script()
    with resilient_tempdir(prefix='vwa-convert-') as tmp:
        req_path = tmp / 'request.json'
        res_path = tmp / 'response.json'
        req_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        result = run_worker_process(
            [sys.executable, '-B', str(worker), command, str(req_path), str(res_path)],
            cwd=ROOT,
            cancel=cancel,
            timeout=timeout,
            cancel_message='已取消工程互转操作。',
            timeout_message='工程互转超时，已自动停止。',
        )

        if res_path.is_file():
            data = json.loads(res_path.read_text(encoding='utf-8'))
            if data.get('ok'):
                return data['result']
            raise ValueError(data.get('error') or '工程互转执行失败。')

        err = (result.stderr or result.stdout or '').strip()
        tail = err.splitlines()[-1] if err else f'退出码 {result.returncode}'
        raise ValueError(f'工程互转子进程异常：{tail}')


def inspect_project_file(
    path: str | Path,
    *,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Inspect any supported project file and return a unified preflight summary."""
    resolved = Path(strip_extended_prefix(Path(path).expanduser().resolve()))
    if not resolved.is_file():
        raise ValueError('找不到所选工程文件，请确认文件路径是否存在。')
    fmt = detect_format(resolved)
    spec = SPECS_BY_ID[fmt]
    if not spec.can_read:
        raise ValueError(f'{spec.label} 仅支持作为导出目标，不能作为转换源。')
    try:
        if fmt in NATIVE_INSPECT_FORMATS:
            return _inspect_native_project(resolved, fmt)
        if fmt == 'mid':
            return _inspect_midi_project(resolved)
        if fmt == 'musicxml':
            return _inspect_musicxml_project(resolved, cancel=cancel)
        return _run_worker('inspect', {'path': str(resolved), 'format': fmt}, cancel=cancel, timeout=60.0)
    except InterruptedError:
        raise
    except Exception as exc:
        raise ValueError(friendly_project_error(exc, file_name=resolved.name)) from exc


def _midi_option_warnings(info, target, active):
    profile = info.get('midiEventProfile') or {}
    lanes = profile.get('tracks') or []
    active_ids = {row['index'] for row in active}
    # Include any setup/conductor track plus the selected performance tracks.
    scoped = [lane for i, lane in enumerate(lanes) if i in active_ids or not lane['attacks']]
    if target == 'mid':
        return ['MIDI 同格式保存保留原始事件和无音符轨；音高剥离只删除弯音事件，不改歌词。'], {}
    from collections import Counter

    counts = Counter()
    for lane in scoped:
        counts.update(lane['events'])
    losses = {}
    labels = {
        'velocityLevels': '力度', 'control_change': '控制器（含踏板/RPN）',
        'pitchwheel': '弯音', 'program_change': '音色切换',
        'aftertouch': '通道触后', 'polytouch': '逐音触后',
        'sysex': '系统独占', 'key_signature': '调号',
        'marker': '标记', 'cue_marker': '提示标记', 'midi_port': 'MIDI 端口',
        'channel_prefix': '通道前缀', 'smpte_offset': 'SMPTE 时间偏移',
    }
    velocity_levels = {value for lane in scoped for value in lane['velocities']}
    if velocity_levels:
        losses['velocityLevels'] = len(velocity_levels)
    losses.update({key: counts[key] for key in labels if key != 'velocityLevels' and counts[key]})
    warnings = []
    if losses:
        details = '；'.join(f'{labels[key]} {count} {"档" if key == "velocityLevels" else "条"}' for key, count in losses.items())
        warnings.append('当前跨格式路线不会迁移这些 MIDI 表现事件：' + details)
    if any(len(lane['channels']) > 1 for lane in scoped if lane['attacks']):
        warnings.append('同一 MIDI 轨含多个通道；跨格式按轨导入，不保留通道身份。')
    if profile.get('ppq') and 480 % profile['ppq']:
        warnings.append('跨格式将使用 480 PPQ 作为中间时间基准，音符位置可能量化。')
    return warnings, losses


def _ustx_marker_warning(tracks):
    from collections import Counter

    markers = Counter()
    for row in tracks:
        markers.update(row.get('ustxMarkers') or {})
    if markers:
        details = ', '.join(f'{key} × {value}' for key, value in sorted(markers.items()))
        return f'USTX 的气口或静音标记不会作为独立音符跨格式写出：{details}。'
    return ''


def known_conversion_losses(
    inspection: dict[str, Any] | None, target_format: str, options: dict[str, Any] | None = None,
) -> list[str]:
    """Only confirmed omissions for the inspected selection and exporter options."""
    target = SPECS_BY_ID.get(target_format)
    if not inspection or not target or not target.can_write:
        return []
    if inspection.get('format') == target_format and target_format in ('mid', 'ustx', 'musicxml'):
        return []  # the native path supplies format-specific warnings
    opts = normalize_options(options)
    selected = opts['selected_tracks']
    tracks = [track for track in inspection.get('tracks', []) if track.get('kind') == 'vocal'
              and (selected is None or track.get('vocalIndex') in selected)]
    if not tracks:
        return []
    losses = []
    if target.group == 'lyrics':
        if any(track.get('noteCount', 0) > 0 for track in tracks):
            losses.append('歌词文件只保留歌词及时间，不包含音符音高或演唱参数。')
        if len(tracks) > 1 and not opts['split_tracks']:
            losses.append('本次只导出第一条所选人声轨的歌词；可开启按人声轨拆分。')
    if target.group != 'lyrics' and any(track.get('hasPitch') for track in tracks):
        if opts['pitch_mode'] == 'strip':
            losses.append('已选择剥离音高，检测到的连续音高曲线不会写入。')
        elif not target.supports_pitch:
            losses.append('目标格式不支持连续音高，检测到的音高曲线不会写入。')
    if inspection.get('instrumentalTrackCount', 0) > 0:
        if not opts['include_instrumental']:
            losses.append('已关闭保留伴奏轨，本次不会写入伴奏引用。')
        elif target.group == 'lyrics' or not target.supports_instrumental:
            losses.append('目标格式不支持伴奏轨，本次不会写入伴奏引用。')
    return losses


def build_precheck_warnings(
    inspection: dict[str, Any] | None,
    target_format: str,
    options: dict[str, Any] | None = None,
) -> list[str]:
    """Generate actionable, honest pre-conversion advisories for the user."""
    if not inspection or target_format not in SPECS_BY_ID:
        return []
    opts = normalize_options(options)
    target = SPECS_BY_ID[target_format]
    warnings: list[str] = list(inspection.get('sourceNotes') or ())

    vocals = [t for t in inspection.get('tracks', []) if t.get('kind') == 'vocal']
    selected_ids = opts['selected_tracks']
    active_vocals = (
        [t for t in vocals if t.get('vocalIndex') in selected_ids]
        if selected_ids is not None else vocals
    )
    if not active_vocals:
        warnings.append('当前未勾选任何演唱轨，请至少勾选 1 条含音符的人声轨。')

    if inspection.get('format') == 'mid':
        notes, _ = _midi_option_warnings(inspection, target_format, active_vocals)
        warnings.extend(notes)
    if inspection.get('format') == 'svip3' and target_format not in ('mid', 'ustx'):
        warnings.append('SVIP3 跨格式转换仅迁移可见唱音与时间轴，专有参数请保留原工程核对。')
    if inspection.get('format') == 'ccs':
        warnings.append('CCS 通用转换不迁移朗读轨、专有声库和表情。')
    if inspection.get('format') == 'ustx':
        if target_format == 'ustx':
            if opts['pitch_mode'] == 'strip':
                warnings.append('USTX 同格式保存已启用「剥离音高」，导出副本将清除显式音高线与颤音。')
            warnings.append('原生分轨保留原轨道编号与设置，未选的演唱片段不会写出。')
        else:
            note = _ustx_marker_warning(active_vocals)
            if note:
                warnings.append(note)
    if inspection.get('format') == 'musicxml':
        if target_format == 'musicxml':
            warnings.append('按原谱保存不重建、不拆分声部，也不改写音高或歌词。')
            if (opts['split_tracks'] or opts['pitch_mode'] == 'strip'
                    or any(row['noteCount'] and row not in active_vocals for row in vocals)):
                warnings.append('按原谱保存必须保留所有声部，不拆分，也不剥离音高。')
        else:
            warnings.append('跨格式只转换可映射的音乐数据，不保留完整的排版、表情、歌词延长线或反复记号。')
    if (inspection.get('format') == target_format and target_format not in ('mid', 'ustx', 'musicxml')
            and not opts['split_tracks'] and opts['pitch_mode'] == 'keep'):
        warnings.append('同格式转换会重建工程，可能丢失原有设置。要保留原文件内容，请使用「原样另存」。')

    if target.group == 'lyrics':
        if len(active_vocals) > 1 and not opts['split_tracks']:
            warnings.append(f'已选 {len(active_vocals)} 条人声轨：{target.short_label} 为单轨歌词格式，默认仅导出首条选中轨；如需各轨单独导出请开启「每条人声轨单独存为一个文件」。')
        if active_vocals and not any(t.get('hasLyrics') for t in active_vocals):
            warnings.append('所选轨道未检测到有效歌词文字，导出的歌词文件可能只有占位符或为空。')
    else:
        if not target.supports_multitrack and len(active_vocals) > 1 and not opts['split_tracks']:
            warnings.append(f'{target.short_label} 仅支持单轨工程：建议开启「每条人声轨单独存为一个文件」或仅勾选 1 条主唱轨。')
        if inspection.get('format') != 'mid' and opts['pitch_mode'] == 'keep' and not target.supports_pitch and any(t.get('hasPitch') for t in active_vocals):
            warnings.append(f'{target.short_label} 不承载连续音高曲线，转换时将只保留音符、时值与歌词。')
        if opts['include_instrumental'] and inspection.get('instrumentalTrackCount', 0) > 0 and not target.supports_instrumental:
            warnings.append(f'{target.short_label} 不包含伴奏音轨，原工程中的伴奏引用将被跳过。')

    if target_format == 'acep':
        warnings.append('实验性 ACEP2 导出，专有声库、音素和效果可能不同，请在 ACE Studio 中复核。')
    if target_format == 'ufdata':
        warnings.append('UFData 不含声库与伴奏。部分 ACE Studio 版本可能忽略音高，请尝试直接导出 ACEP2。')
    return warnings


def _publish_verified_native_files(staged_files, check, *, overwrite: bool = False, source_resolved: Path | None = None):
    """Publish one native-save batch; never overwrite the source file itself."""
    from vwa.app.vwa_io import replace_file

    published = []
    try:
        for pending, target in staged_files:
            if check():
                raise InterruptedError('已取消工程互转操作。')
            if source_resolved is not None and target.resolve() == source_resolved:
                raise ValueError('输出文件不能覆盖源工程文件。')
            identity = pending.stat()
            if overwrite:
                replace_file(pending, target)
            elif os.name == 'nt':
                pending.rename(target)
            else:
                os.link(pending, target)
            published.append((target, identity))
    except BaseException:
        for target, identity in reversed(published):
            try:
                if os.path.samestat(identity, target.lstat()):
                    target.unlink()
            except FileNotFoundError:
                pass
        raise


def _save_midi_events(source, plans, info, selected, opts, *, cancel=None):
    """Save an event-level extraction, including setup lanes, without rebuilding a score."""
    from vwa.formats.midi_io import read_midi, select_midi_events, write_midi

    check = cancel or (lambda: False)
    if check():
        raise InterruptedError('已取消 MIDI 保存。')
    raw = source.read_bytes()
    midi = read_midi(raw, strict=False, charset='latin1')
    groups = [[row] for row in selected] if opts['split_tracks'] and len(selected) > 1 else [selected]
    pending_files = []
    receipts = []
    try:
        for plan, group in zip(plans, groups, strict=True):
            if check():
                raise InterruptedError('已取消 MIDI 保存。')
            expected, kept, dropped = select_midi_events(
                midi, [row['index'] for row in group], strip_pitch=opts['pitch_mode'] == 'strip')
            target = Path(plan['path'])
            with tempfile.NamedTemporaryFile(prefix='.vwa-midi-', dir=target.parent, delete=False) as work:
                pending = Path(work.name)
            pending_files.append((pending, target))
            all_events = not dropped and len(kept) == len(midi.tracks)
            if all_events:
                pending.write_bytes(raw)
            else:
                import mido
                output = mido.MidiFile(type=midi.type, ticks_per_beat=midi.ticks_per_beat, charset='latin1')
                output.tracks[:] = [mido.MidiTrack(messages) for messages in expected]
                write_midi(output, pending)
            candidate = pending.read_bytes()
            read_midi(candidate, strict=False, charset='latin1')
            notes = sum(m.type == 'note_on' and m.velocity > 0 for messages in expected for m in messages)
            receipts.append({
                'path': str(target), 'fileName': target.name, 'sourceNotes': sum(row['noteCount'] for row in group),
                'outputNotes': notes, 'sizeBytes': len(candidate), 'sha256': hashlib.sha256(candidate).hexdigest(),
                'verified': True, 'validationLevel': 'midi_events', 'retainedTracks': list(kept),
                'eventCount': sum(len(row) for row in expected), 'removedPitchWheelEvents': dropped,
                'byteIdentical': candidate == raw,
            })
        if check():
            raise InterruptedError('已取消 MIDI 保存。')
        _publish_verified_native_files(pending_files, check, overwrite=opts.get('overwrite', False), source_resolved=source.resolve())
    finally:
        for pending, _target in pending_files:
            pending.unlink(missing_ok=True)
    return {
        'operation': 'midi_events', 'sourcePath': str(source), 'sourceFormat': 'mid',
        'targetFormat': 'mid', 'targetLabel': SPECS_BY_ID['mid'].label, 'targetGroup': 'core',
        'readerEngine': 'mido', 'outputs': receipts, 'outputDir': str(Path(plans[0]['path']).parent),
        'warnings': _midi_option_warnings(info, 'mid', selected)[0], 'canSendToChorus': True,
    }


def _save_ustx_native(source, plans, info, selected, opts, *, cancel=None):
    from vwa.formats.project_exports import remove_pitch_data
    from vwa.formats.ustx_adapter import Layout, USTX_MAX_BYTES, encode, native_copy_document, read_ustx_bytes

    check = cancel or (lambda: False)
    if check():
        raise InterruptedError('已取消工程互转操作。')
    with source.open('rb') as file:
        raw = file.read(USTX_MAX_BYTES + 1)
    data = read_ustx_bytes(raw)
    source_layout = Layout(data)
    groups = [[row] for row in selected] if opts['split_tracks'] and len(selected) > 1 else [selected]
    strip_pitch = opts['pitch_mode'] == 'strip'
    staged, receipts = [], []
    try:
        for plan, group in zip(plans, groups, strict=True):
            if check():
                raise InterruptedError('已取消工程互转操作。')
            target = Path(plan['path'])
            expected, rebased = native_copy_document(
                data, [row['index'] for row in group], source_dir=source.parent, target_dir=target.parent,
                include_instrumental=opts['include_instrumental'],
            )
            with tempfile.NamedTemporaryFile(prefix='.vwa-ustx-', dir=target.parent, delete=False) as file:
                pending = Path(file.name)
            staged.append((pending, target))
            pending.write_bytes(raw if (expected == data and not strip_pitch) else encode(expected, raw))
            if strip_pitch:
                remove_pitch_data(pending, 'ustx')
            saved = pending.read_bytes()
            reread = read_ustx_bytes(saved)
            source_notes = sum(t.note_count for t in source_layout.tracks if any(r['index'] == t.index for r in group))
            output_notes = sum(row.note_count for row in Layout(reread).tracks)
            if source_notes > 0 and output_notes <= 0:
                raise ValueError('USTX 工程输出为空，未写出文件。')
            receipts.append({
                'path': str(target), 'fileName': target.name, 'sourceNotes': source_notes,
                'outputNotes': output_notes, 'sizeBytes': len(saved), 'sha256': hashlib.sha256(saved).hexdigest(),
                'verified': True, 'validationLevel': 'ustx_native', 'byteIdentical': saved == raw,
                'rebasedAudioRefs': rebased,
            })
        if check():
            raise InterruptedError('已取消工程互转操作。')
        _publish_verified_native_files(staged, check, overwrite=opts.get('overwrite', False), source_resolved=source.resolve())
    finally:
        for pending, _ in staged:
            pending.unlink(missing_ok=True)

    warnings = []
    if strip_pitch:
        warnings.append('已清除 USTX 中的显式音高曲线（pitd/pbs）与音符颤音。')
    if opts['split_tracks'] or opts['selected_tracks'] is not None:
        warnings.append('原生分轨保留原轨道编号与设置，未选的演唱片段不会写出。')
    if any(row['rebasedAudioRefs'] for row in receipts):
        warnings.append('已更新伴奏相对路径，音频仍引用原文件，不会复制。')
    return {
        'operation': 'ustx_native', 'sourcePath': str(source), 'sourceFormat': 'ustx', 'targetFormat': 'ustx',
        'targetLabel': SPECS_BY_ID['ustx'].label, 'targetGroup': 'core', 'outputs': receipts,
        'outputDir': str(Path(plans[0]['path']).parent), 'canSendToChorus': True,
        'warnings': warnings,
    }


def _save_musicxml_score(source, plan, info, *, overwrite: bool = False, cancel=None):
    """Publish exactly the source XML (the primary score member for .mxl)."""
    from vwa.formats.musicxml_io import read_score_document

    check = cancel or (lambda: False)
    if check():
        raise InterruptedError('已取消工程互转操作。')
    document = read_score_document(source)
    compressed = source.suffix.lower() == '.mxl'
    target = Path(plan['path'])
    warnings = []
    if compressed and (document.extra_members or document.has_references):
        warnings.append('MXL 容器包含额外附件或外部资源引用，已仅提取主乐谱 XML。')
    elif target.parent != source.parent and document.has_references:
        warnings.append('此乐谱包含相对资源引用，在异目录保存后可能需要手动复制附件。')
    with tempfile.NamedTemporaryFile(prefix='.vwa-score-', dir=target.parent, delete=False) as file:
        pending = Path(file.name)
    try:
        pending.write_bytes(document.score)
        saved = pending.read_bytes()
        if not saved:
            raise ValueError('MusicXML 主谱为空，未保存。')
        if check():
            raise InterruptedError('已取消工程互转操作。')
        _publish_verified_native_files([(pending, target)], check, overwrite=overwrite, source_resolved=source.resolve())
    finally:
        pending.unlink(missing_ok=True)
    spec = SPECS_BY_ID['musicxml']
    return {
        'operation': 'musicxml_score', 'sourcePath': str(source), 'sourceFormat': 'musicxml',
        'targetFormat': 'musicxml', 'targetLabel': spec.label, 'targetGroup': spec.group,
        'outputDir': str(target.parent), 'warnings': warnings, 'canSendToChorus': False,
        'outputs': [{'path': str(target), 'fileName': target.name, 'sizeBytes': len(saved),
                     'sha256': hashlib.sha256(saved).hexdigest(), 'verified': True,
                     'validationLevel': 'musicxml_score', 'unpacked': compressed}],
    }


def publish_new_file(pending: Path, target: Path, *, overwrite: bool = False, source_resolved: Path | None = None) -> None:
    """Commit a staged file, optionally overwriting an existing non-source target."""
    from vwa.app.vwa_io import replace_file

    if source_resolved is not None and target.resolve() == source_resolved:
        raise ValueError('输出文件不能覆盖源工程文件。')
    if overwrite:
        replace_file(pending, target)
    elif os.name == 'nt':
        pending.rename(target)  # Windows rename fails if target already exists.
    else:
        os.link(pending, target)


def save_project_copy(source_path, *, cancel=None):
    """Verified byte-copy, deliberately beside the source to keep relative links."""
    from vwa.app.common import file_hash

    source = Path(strip_extended_prefix(Path(source_path).expanduser().resolve()))
    fmt = detect_format(source)
    spec = SPECS_BY_ID[fmt]
    if not spec.can_read or not source.is_file() or not source.stat().st_size:
        raise ValueError('请选择可读取的非空源工程。')
    target = _unique_non_clobbering_path(source.parent, source.stem, source.suffix, source_resolved=source)
    with tempfile.NamedTemporaryFile(prefix='.vwa-copy-', dir=source.parent, delete=False) as work:
        pending = Path(work.name)
    check = cancel or (lambda: False)
    hasher = hashlib.sha256()
    try:
        with source.open('rb') as src, pending.open('wb') as dst:
            for block in iter(lambda: src.read(1024 * 1024), b''):
                if check():
                    raise InterruptedError('已取消原样另存。')
                dst.write(block)
                hasher.update(block)
        digest = hasher.hexdigest()
        size = pending.stat().st_size
        if check():
            raise InterruptedError('已取消原样另存。')
        if not size or file_hash(source, check=check) != digest or file_hash(pending, check=check) != digest:
            raise ValueError('原样另存时文件校验未通过，未生成副本。')
        if check():
            raise InterruptedError('已取消原样另存。')
        publish_new_file(pending, target)
    finally:
        pending.unlink(missing_ok=True)
    return {
        'operation': 'native_copy', 'sourcePath': str(source), 'sourceFormat': fmt,
        'targetFormat': fmt, 'targetLabel': spec.label, 'targetGroup': spec.group,
        'outputDir': str(source.parent), 'warnings': [],
        'outputs': [{'path': str(target), 'fileName': target.name, 'sizeBytes': size,
                     'sha256': digest, 'verified': True, 'validationLevel': 'byte_identity'}],
    }


def _run_conversion_batch(payload, *, cancel=None, runner=None):
    """The cancellable worker only stages files; the parent owns publication and cleanup."""
    runner = runner or _run_worker
    token = uuid4().hex
    output_dir = Path(payload['output_dir'])
    staged = []
    for index, plan in enumerate(payload['planned_outputs']):
        target = Path(plan['path'])
        # Keep the converter's real parent and extension (some formats use both).
        pending = target.with_name(f'.vwa-stage-{token}-{index}{target.suffix}')
        staged.append((pending, target))
    staged_payload = {
        **payload,
        'planned_outputs': [
            {**plan, 'staged_path': str(pending)}
            for plan, (pending, _) in zip(payload['planned_outputs'], staged, strict=True)
        ],
    }
    companion_dir = None
    published = []
    retain_media = False
    check = cancel or (lambda: False)
    try:
        if check():
            raise InterruptedError('已取消工程互转操作。')
        if ((payload['source_format'] in ('vpr', 'vprx') or payload['target_format'] == 'ccs')
                and payload['options']['include_instrumental']
                and SPECS_BY_ID[payload['target_format']].supports_instrumental):
            companion_dir = Path(tempfile.mkdtemp(prefix='vwa-convert-media-', dir=output_dir))
            staged_payload['audio_dir'] = str(companion_dir)
        receipt = runner('convert', staged_payload, cancel=cancel, timeout=240.0)
        rows = receipt.get('outputs', ())
        if (len(rows) != len(staged)
                or any(Path(row['path']) != target or not row['verified']
                       for row, (_, target) in zip(rows, staged, strict=True))):
            raise ValueError('工程互转结果与计划不一致，未发布文件。')
        companions = sorted(companion_dir.glob('*.wav')) if companion_dir else []
        if companions and payload['target_format'] not in ('vpr', 'vprx'):
            receipt['companionFiles'] = [str(path) for path in companions]
            receipt.setdefault('warnings', []).append(f'导出的工程仍引用 {companion_dir.name} 文件夹中的伴奏，请一起移动或备份。')
        if check():
            raise InterruptedError('已取消工程互转操作。')
        # Commit point: cancellation before this publishes nothing. Once reached,
        # complete the short publication and always return the resulting receipt.
        source_resolved = Path(payload['source_path']).resolve() if payload.get('source_path') else None
        overwrite = bool((payload.get('options') or {}).get('overwrite', False))
        for pending, target in staged:
            identity = pending.stat()
            publish_new_file(pending, target, overwrite=overwrite, source_resolved=source_resolved)
            published.append((target, identity))
        retain_media = bool(receipt.get('companionFiles'))
        return receipt
    except Exception as exc:
        leftovers = []
        for target, identity in reversed(published):
            try:
                # Do not delete a file that replaced ours after it was published.
                if os.path.samestat(target.lstat(), identity):
                    target.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                leftovers.append(str(target))
        if leftovers:
            retain_media = bool(companion_dir)
            raise OSError(f'工程互转未完成，以下文件无法自动撤回：{", ".join(leftovers)}') from exc
        raise
    finally:
        for pending, _ in staged:
            pending.unlink(missing_ok=True)
        if companion_dir is not None and not retain_media:
            # This operation creates the directory. Remove only its known output
            # filenames (including an interrupted extraction), never recurse.
            for entry in companion_dir.iterdir():
                if re.fullmatch(r'vwa-ccs-\d+\.wav|vwa-vprx-[0-9a-f]{20}-\d+-\d+\.wav|\.vwa-vprx-[A-Za-z0-9_]+', entry.name):
                    entry.unlink(missing_ok=True)
            companion_dir.rmdir()


def convert_project_file(
    source_path: str | Path,
    target_format: str,
    output_dir: str | Path | None = None,
    options: dict[str, Any] | None = None,
    *,
    inspection: dict[str, Any] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Run an isolated conversion in a subprocess and return a verified receipt."""
    resolved = Path(strip_extended_prefix(Path(source_path).expanduser().resolve()))
    if not resolved.is_file():
        raise ValueError('找不到所选源工程文件。')
    source_format = detect_format(resolved)
    if not SPECS_BY_ID[source_format].can_read:
        raise ValueError(f'{SPECS_BY_ID[source_format].label} 不支持作为源格式。')
    if target_format not in SPECS_BY_ID or not SPECS_BY_ID[target_format].can_write:
        raise ValueError(f'目标格式 {target_format!r} 不支持导出。')

    opts = normalize_options(options)
    inspected_path = (
        Path(strip_extended_prefix(inspection.get('path', ''))).resolve()
        if inspection and inspection.get('path') else None
    )
    reuse_inspection = (
        inspection is not None
        and inspected_path == resolved
        and (not inspection.get('sha256') or file_hash(resolved, check=cancel) == inspection.get('sha256'))
    )
    info = inspection if reuse_inspection else inspect_project_file(resolved, cancel=cancel)

    vocals = [t for t in info.get('tracks', []) if t.get('kind') == 'vocal']
    if opts['selected_tracks'] is not None:
        chosen_vocals = [t for t in vocals if t.get('vocalIndex') in opts['selected_tracks']]
    else:
        chosen_vocals = [t for t in vocals if t.get('noteCount', 0) > 0] or vocals
    if not chosen_vocals and not source_format == target_format == 'musicxml':
        raise ValueError('请至少选择 1 条人声轨后再开始转换。')

    ustx_warning = ''
    if source_format == 'ustx' and target_format != 'ustx':
        ustx_warning = _ustx_marker_warning(chosen_vocals)
        chosen_vocals = [row for row in chosen_vocals
                         if row['noteCount'] > sum((row.get('ustxMarkers') or {}).values())]
        if not chosen_vocals:
            raise ValueError('选中的 USTX 轨没有可跨格式写出的发声音符。')

    if source_format == target_format == 'musicxml':
        all_active = {row['vocalIndex'] for row in vocals if row['noteCount']}
        chosen = {row['vocalIndex'] for row in chosen_vocals}
        if not all_active.issubset(chosen) or opts['split_tracks'] or opts['pitch_mode'] == 'strip':
            raise ValueError('按原谱保存必须保留所有声部，不拆分，也不剥离音高。')

    out_dir = Path(strip_extended_prefix(Path(output_dir).expanduser().resolve())) if output_dir else resolved.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    planned = plan_output_paths(
        resolved,
        target_format,
        out_dir,
        vocal_track_names=[t['name'] for t in chosen_vocals],
        split_tracks=opts['split_tracks'],
        overwrite=opts['overwrite'],
    )

    if source_format == target_format == 'mid':
        return _save_midi_events(resolved, planned, info, chosen_vocals, opts, cancel=cancel)

    if source_format == target_format == 'ustx':
        return _save_ustx_native(resolved, planned, info, chosen_vocals, opts, cancel=cancel)
    if source_format == target_format == 'musicxml':
        return _save_musicxml_score(resolved, planned[0], info, overwrite=opts['overwrite'], cancel=cancel)
    payload = {
        'source_path': str(resolved),
        'source_format': source_format,
        'source_midi_sha256': info.get('sha256') if source_format == 'mid' else None,
        'source_svip3_sha256': info.get('sha256') if source_format == 'svip3' else None,
        'source_ccs_sha256': info.get('sha256') if source_format == 'ccs' else None,
        'source_musicxml_sha256': info.get('sha256') if source_format == 'musicxml' else None,
        'source_ustx_sha256': info.get('sha256') if source_format == 'ustx' else None,
        'selected_ustx_track_indices': [t['index'] for t in chosen_vocals] if source_format == 'ustx' else None,
        'target_format': target_format,
        'output_dir': str(out_dir),
        'planned_outputs': planned,
        'selected_vocal_indices': [int(t['vocalIndex']) for t in chosen_vocals],
        'expected_source_notes': [int(t.get('noteCount', 0)) for t in chosen_vocals],
        'options': opts,
        'use_high_fidelity_reader': bool(
            info.get('sv2') or info.get('hasGroupRefs') or source_format == 'acep'
        ),
    }
    result = _run_conversion_batch(payload, cancel=cancel)
    if source_format == 'mid':
        notes, losses = _midi_option_warnings(info, target_format, chosen_vocals)
        result['warnings'] = [*notes, *result.get('warnings', [])]
        result['midiUnmappedEvents'] = losses
    elif ustx_warning:
        result['warnings'] = [ustx_warning, *result.get('warnings', [])]
    return result
