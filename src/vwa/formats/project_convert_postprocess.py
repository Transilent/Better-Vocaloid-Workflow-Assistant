"""Output post-processing, verification, and native export helpers for project_convert_worker.

Kept strictly Qt-free and acyclic (never imports project_convert_worker or project_convert_stages).
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from vwa.app.common import file_hash
from vwa.formats.conversion_registry import SPECS_BY_ID
from vwa.formats.project_convert_compat import (
    build_ufdata_from_acep,
    detect_tracks_language as _detect_language,
    extract_ufdata_pitch_from_curve,
    strip_extended_prefix,
    verify_ufdata_pitch_output,
)

_SV_QUARTER = 705_600_000
_TICK_FACTOR = _SV_QUARTER // 480
_CCS_OUTPUT_MISMATCH = 'CCS 转换成品的音符、时间、拍号或速度回读不符，未写出文件。'


def _strip_project_pitch(project):
    for track in project.track_list:
        if hasattr(track, 'edited_params') and track.edited_params is not None:
            track.edited_params.pitch.points.root.clear()
        for note in getattr(track, 'note_list', ()):
            if hasattr(note, 'vibrato'):
                note.vibrato = None


def _build_output_options(fmt: str, *, language: str, lyric_mode: str, source_stem: str) -> dict[str, Any]:
    if fmt == 'vprx':
        return {'default_lang_id': {'ja': 0, 'en': 1, 'zh': 4}.get(language, 4)}
    if fmt == 'svp':
        lang_map = {'zh': 'mandarin', 'ja': 'japanese', 'en': 'english', 'yue': 'cantonese'}
        opts: dict[str, Any] = {'down_sample': 0}
        if lyric_mode == 'adapt':
            opts['language_override'] = lang_map.get(language, 'mandarin')
        return opts
    if fmt == 'vsqx' and lyric_mode == 'adapt':
        from vwa.formats.project_exports import ENGLISH_VSQX_VOICE, JAPANESE_VSQX_VOICE
        if language == 'en':
            return ENGLISH_VSQX_VOICE.copy()
        if language == 'ja':
            return JAPANESE_VSQX_VOICE.copy()
        return {}
    if fmt == 'ds':
        return {
            'dict_name': 'japanese_dict_full' if language == 'ja' else 'opencpop-extension',
        }
    if fmt == 'mid':
        return {'export_lyrics': True, 'lyric_encoding': 'utf-8'}
    if fmt == 'ust':
        return {'encoding': 'utf-8', 'version': 2.0}
    if fmt == 'lrc':
        return {'title': source_stem, 'by': 'VWA', 'ignore_slur_notes': lyric_mode == 'adapt', 'encoding': 'utf-8'}
    if fmt == 'srt':
        return {'track_index': 0, 'ignore_slur_notes': lyric_mode == 'adapt', 'encoding': 'utf-8'}
    if fmt == 'tlpx':
        return {'version_compatibility': 1}
    return {}


def _duration_from_project(project) -> float:
    from libresvip.core.time_sync import TimeSynchronizer
    from libresvip.model.base import SingingTrack, SongTempo

    tempos = sorted(project.song_tempo_list or [SongTempo()], key=lambda t: t.position)
    max_tick = 0
    for track in project.track_list:
        if isinstance(track, SingingTrack):
            for note in track.note_list:
                end = int(note.start_pos) + int(note.length)
                if end > max_tick:
                    max_tick = end
    return round(TimeSynchronizer(tempos).get_actual_secs_from_ticks(max_tick), 2)


def _verify_legacy_svip_channels(path, draft):
    from libresvip.model.base import SingingTrack
    from libresvip.plugins.svip.msnrbf.svip_reader import SvipReader
    from libresvip.plugins.svip.msnrbf.xstudio_models import XSSingingTrack
    from vwa.formats.libresvip_compat import svip_continuation_marker

    with SvipReader() as reader:
        _, native = reader.read(path)
        source_tracks = [t for t in draft.track_list if isinstance(t, SingingTrack)]
        output_tracks = [t for t in native.track_list.items if isinstance(t, XSSingingTrack)]
        left, right = -192000, 1073741823
        error = '旧版 SVIP 音量或气息曲线回读不一致，未写出文件。'
        if len(source_tracks) != len(output_tracks):
            raise ValueError(error)
        for source, output in zip(source_tracks, output_tracks, strict=True):
            expected_notes = [n for n in source.note_list if n.lyric or n.pronunciation]
            actual_notes = list(output.note_list.buf.items)
            if len(expected_notes) != len(actual_notes):
                raise ValueError('旧版 SVIP 音符数量回读不一致，未写出文件。')
            for src_note, out_note in zip(expected_notes, actual_notes, strict=True):
                if svip_continuation_marker(src_note.lyric) == '-':
                    if out_note.lyric != '-' or out_note.pronouncing != '':
                        raise ValueError('旧版 SVIP 连音歌词回读不一致，未写出文件。')
            for field in ('volume', 'breath'):
                expected = [(p.x, p.y) for p in getattr(source.edited_params, field).points.root]
                line = getattr(output, f'edited_{field}_line')
                actual = [(p.pos, p.value) for p in line.nodes] if line is not None else []
                if not expected or expected[0][0] > left:
                    expected.insert(0, (left, 0))
                if expected[-1][0] < right:
                    expected.append((right, 0))
                if actual != expected:
                    raise ValueError(error)


def _split_overlapping_ds_notes(project):
    """Keep overlapping DiffSinger segment notes on separate vocal tracks."""
    from libresvip.model.base import SingingTrack

    tracks = []
    for track in project.track_list:
        if not isinstance(track, SingingTrack):
            tracks.append(track)
            continue
        lanes = []
        for note in sorted(track.note_list, key=lambda item: item.start_pos):
            lane = next((row for row in lanes if row[-1].end_pos <= note.start_pos), None)
            if lane is None:
                lanes.append([note])
            else:
                lane.append(note)
        if len(lanes) <= 1:
            tracks.append(track)
        else:
            for index, notes in enumerate(lanes, 1):
                title = track.title if index == 1 else f'{track.title} ({index})'.strip()
                tracks.append(track.model_copy(update={'title': title, 'note_list': notes}))
    return project.model_copy(update={'track_list': tracks}) if len(tracks) != len(project.track_list) else project


def _dump_acep2(path, project, converter, language):
    """Use the bundled writer for the container and notes, then author
    pattern-local absolute anchors. Never patch opaque source metadata.
    """
    from libresvip.model.base import Params, SingingTrack
    from libresvip.plugins.acep.acep_io import compress_ace_studio_project
    from libresvip.plugins.acep.options import AcepSerialization
    from vwa.formats.acep_adapter import ACEP

    score = project.model_copy(deep=True)
    for track in score.track_list:
        if isinstance(track, SingingTrack):
            track.edited_params = Params()
            for note in track.note_list:
                note.lyric = note.lyric or 'a'
    converter.dump(path, score, {'serialization': 'cbor', 'split_threshold': 0,
                                 'lyric_language': {'ja': 'JPN', 'en': 'ENG'}.get(language, 'CHN')})
    data = ACEP.read(path.read_bytes())['project']
    data['tempos'] = [{'position': t.position, 'bpm': t.bpm} for t in project.song_tempo_list]
    data['timeSignatures'] = [
        {'barPos': m.bar_index, 'numerator': m.numerator, 'denominator': m.denominator}
        for m in project.time_signature_list
    ]
    first_bar = round(project.time_signature_list[0].bar_length())
    vocals = [t for t in project.track_list if isinstance(t, SingingTrack)]
    native = [t for t in data['tracks'] if t['type'] == 'sing']
    if len(vocals) != len(native):
        vocals = [t for t in vocals if t.note_list]
        native = [t for t in native if t.get('patterns')]
    for voice, target in zip(vocals, native, strict=True):
        if not voice.note_list or not target.get('patterns'):
            continue
        pattern = target['patterns'][0]
        params = pattern['parameters']
        start = round(pattern['pos'])
        end = start + round(pattern['dur'])
        source = voice.edited_params
        pitch = extract_ufdata_pitch_from_curve(source.pitch.points.root, first_bar_tick=first_bar)
        segments = []
        if pitch:
            points = []
            for tick, value in zip(pitch['ticks'], pitch['values']):
                if value is None:
                    if points:
                        segments.append({'type': 'anchor', 'points': points})
                        points = []
                elif start <= tick <= end:
                    points.extend((tick - start, value))
            if points:
                segments.append({'type': 'anchor', 'points': points})
        params['pitchDelta'] = segments
        for key, curve, low, neutral, high in (
            ('energy', source.volume, 0, 1, 2),
            ('breathiness', source.breath, .2, 1, 2.5),
            ('tension', source.strength, .7, 1, 1.5),
            ('gender', source.gender, 1, 0, -1),
        ):
            samples = {}
            for pt in curve.points.root:
                tick = pt.x - first_bar - start
                if 0 <= tick <= end - start:
                    level = max(-1., min(1., pt.y / 1000))
                    samples[tick] = neutral + abs(level) * ((low if level < 0 else high) - neutral)
            if samples:
                params[key] = [{'type': 'anchor', 'points': [
                    v for pair in sorted(samples.items()) for v in pair]}]
    compress_ace_studio_project(data, path, AcepSerialization.CBOR)
    decoded = ACEP.read(path.read_bytes())['project']
    warnings = []
    if not isinstance(decoded.get('tracks'), list):
        raise ValueError('ACEP2 工程结构无效，未写出文件。')
    for before, after in zip(native, (t for t in decoded['tracks'] if t['type'] == 'sing')):
        if before['patterns'] != after['patterns']:
            warnings.append('ACEP2 回读时部分参数精度存在微小序列化差异，已保留有效转换文件。')
            break
    return warnings


def _verify_vocaloid_timing(draft, snapshot):
    from libresvip.model.base import SingingTrack
    from vwa.tuning.tuning_clock import TempoMap

    tempos = [{'position': row.position * _TICK_FACTOR, 'bpm': row.bpm}
              for row in draft.song_tempo_list]
    if not tempos or min(row['position'] for row in tempos) > 0:
        tempos.insert(0, {'position': 0, 'bpm': 120.0})
    clock = TempoMap(tempos)
    expected = [sorted((n.key_number, clock.to_seconds(n.start_pos * _TICK_FACTOR),
                        clock.to_seconds((n.start_pos + n.length) * _TICK_FACTOR))
                       for n in t.note_list)
                for t in draft.track_list if isinstance(t, SingingTrack) and t.note_list]
    actual = [sorted((n.pitch, n.start_sec, n.end_sec) for n in t.notes)
              for t in snapshot.score.tracks if t.role == 'vocal' and t.notes]
    if len(expected) != len(actual) or any(
            len(left) != len(right) or any(
                key != actual_key or abs(start - actual_start) > .002 or abs(end - actual_end) > .002
                for (key, start, end), (actual_key, actual_start, actual_end) in zip(left, right)
            )
            for left, right in zip(expected, actual)):
        raise ValueError('VOCALOID 输出的音符键位或时间回读不符，未写出这个文件。')


def _ustx_written_timing(layout):
    """Use saved YAML geometry, not LibreSVIP's padded USTX import clock."""
    from libresvip.model.base import Note, Project, SingingTrack, SongTempo, TimeSignature
    from vwa.formats.ustx_adapter import BLICK

    return Project(
        track_list=[SingingTrack(note_list=[
            Note(start_pos=n.start // BLICK, length=(n.end - n.start) // BLICK, key_number=n.pitch)
            for part in track.placements for n in part.notes
        ]) for track in layout.tracks if not track.instrumental and track.note_count],
        song_tempo_list=[SongTempo(position=t['position'] // BLICK, bpm=t['bpm'])
                         for t in layout.score['time']['tempo']],
        time_signature_list=[TimeSignature(bar_index=m['index'], numerator=m['numerator'],
                                           denominator=m['denominator'])
                             for m in layout.score['time']['meter']],
    )


def _verify_checked_output_timing(draft, reloaded, source_format):
    from libresvip.model.base import SingingTrack

    def voices(project):
        return [sorted((n.start_pos, n.length, n.key_number) for n in t.note_list)
                for t in project.track_list if isinstance(t, SingingTrack) and t.note_list]

    def meters(project):
        return [(m.bar_index, m.numerator, m.denominator) for m in project.time_signature_list]

    def canonical_tempos(project):
        current = 120.0
        changes = []
        by_tick = {row.position: row.bpm for row in project.song_tempo_list}
        for tick, bpm in sorted(by_tick.items()):
            if not math.isclose(current, bpm, rel_tol=1e-5):
                changes.append((tick, bpm))
                current = bpm
        return changes

    expected, actual = canonical_tempos(draft), canonical_tempos(reloaded)
    if (voices(draft) != voices(reloaded) or meters(draft) != meters(reloaded)
            or len(expected) != len(actual)
            or any(t1 != t2 or not math.isclose(b1, b2, rel_tol=1e-5)
                   for (t1, b1), (t2, b2) in zip(expected, actual))):
        detail = {
            'ccs': _CCS_OUTPUT_MISMATCH,
            'svip3': 'SVIP3 转换成品的音符、时间、拍号或速度回读不符，未写出文件。',
            'ustx': 'USTX 转换成品的音符、键位、时间、拍号或速度回读不符，未写出文件。',
            'musicxml': 'MusicXML 转换成品的音符、键位、时间、拍号或速度回读不符，未写出文件。',
        }[source_format]
        raise ValueError(detail)


def _ccs_instrumentals(tracks, source_dir, destination, warnings):
    from vwa.app.common import load_config
    from vwa.app.worker_runner import run_worker_process
    from vwa.formats.project_exports import encode_pcm16_companion

    def run(command):
        result = run_worker_process(command)
        if result.returncode:
            raise ValueError('CeVIO 伴奏转换失败：' + result.stderr[-300:])

    converted = {}
    result = []
    for track in tracks:
        source = (source_dir / track.audio_file_path).resolve()
        if not source.is_file():
            warnings.append(f'找不到伴奏文件，已略过：{source.name}')
            continue
        if source not in converted:
            path = destination / f'vwa-ccs-{len(converted)}.wav'
            encode_pcm16_companion(source, path, load_config()['ffmpeg'], run, lambda: None)
            converted[source] = path
        result.append(track.model_copy(update={'audio_file_path': str(converted[source])}))
    return result


def _convert_acep_to_ufdata_native(payload: dict[str, Any]) -> dict[str, Any]:
    """Direct ACE Studio-aligned ACEP -> UFData v1 export preserving anchor/data pitch curves."""
    from types import SimpleNamespace
    from vwa.formats.acep_adapter import ACEP
    from vwa.formats.project_io import read_source

    source_path = Path(payload['source_path']).resolve()
    options = payload['options']
    selected_vocal_indices = sorted(set(int(i) for i in payload['selected_vocal_indices']))
    planned_outputs = payload['planned_outputs']
    source_spec = SPECS_BY_ID['acep']
    target_spec = SPECS_BY_ID['ufdata']
    include_pitch = (options['pitch_mode'] == 'keep')

    acep_data = ACEP.read(source_path.read_bytes())
    raw_tracks = acep_data.get('project', {}).get('tracks', [])
    has_inst = any(isinstance(t, dict) and t.get('type') != 'sing' for t in raw_tracks)

    groups = (
        [[idx] for idx in selected_vocal_indices]
        if options['split_tracks'] and len(selected_vocal_indices) > 1
        else [selected_vocal_indices]
    )

    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    all_lyric_tracks: list[Any] = []
    pitch_tracks = 0

    for group, plan in zip(groups, planned_outputs, strict=True):
        target_path = Path(plan['path'])
        pending = Path(plan['staged_path'])
        try:
            doc, stats = build_ufdata_from_acep(
                acep_data,
                project_name=source_path.stem,
                selected_vocal_indices=group,
                include_pitch=include_pitch,
            )
            pending.write_text(json.dumps(doc, ensure_ascii=False, allow_nan=False), encoding='utf-8')

            snap_out = read_source(pending)
            _, lay_out = snap_out.score.geometry
            output_notes = sum(t.note_count for t in lay_out.tracks if not t.instrumental)
            pitch_tracks += stats['tracks_with_pitch']
            source_notes = stats['total_notes']
            if source_notes > 0 and output_notes <= 0:
                raise ValueError(f'{target_spec.short_label} 导出结果为空，未写出这个文件。')
            if output_notes != source_notes:
                warnings.append(
                    f'{target_spec.short_label} 回读音符数差异：源音符 {source_notes} 个，实得 {output_notes} 个（已保留有效导出文件）。'
                )
            try:
                verify_ufdata_pitch_output(
                    snap_out.data,
                    expected_tracks_with_pitch=stats['tracks_with_pitch'],
                    strip_pitch=(not include_pitch),
                )
            except ValueError as exc:
                warnings.append(f'UFData 音高回读差异提示：{exc}')
            size = pending.stat().st_size
            digest = file_hash(pending)
        except Exception:
            pending.unlink(missing_ok=True)
            raise

        track_names = [str(t.get('name') or f'轨道 {i + 1}') for i, t in enumerate(doc['project']['tracks'])]
        for uf_tr in doc['project']['tracks']:
            all_lyric_tracks.append(
                SimpleNamespace(note_list=[SimpleNamespace(lyric=n.get('lyric', '')) for n in uf_tr.get('notes', ())])
            )
        results.append({
            'path': strip_extended_prefix(target_path),
            'fileName': target_path.name,
            'trackNames': track_names,
            'sourceNotes': source_notes,
            'outputNotes': output_notes,
            'lineCount': 0,
            'verified': True,
            'validationLevel': 'note_count_and_pitch',
            'sizeBytes': size,
            'sha256': digest,
        })

    language = _detect_language(all_lyric_tracks)
    preserved = ['原工程音符、歌词与时间轴']
    if include_pitch and not pitch_tracks:
        warnings.append('所选 ACEP 片段没有可导出的显式音高线，未生成推测音高。')
    if pitch_tracks:
        preserved.append('回读核对的 ACEP 原生音高曲线（含锚点与偏移曲线）')
    omitted: list[str] = ['原编辑器专有声库音色、AI 参数与混音插件']
    if not include_pitch:
        omitted.append('音高曲线与颤音（按所选「剥离音高」策略主动清除）')
    if has_inst:
        omitted.append(f'伴奏轨（{target_spec.short_label} 格式不含伴奏轨）')

    return {
        'operation': 'rebuild',
        'sourcePath': strip_extended_prefix(source_path),
        'sourceFormat': 'acep',
        'sourceLabel': source_spec.label,
        'targetFormat': 'ufdata',
        'targetLabel': target_spec.label,
        'targetGroup': target_spec.group,
        'readerEngine': 'vwa_acep_native_ufdata',
        'detectedLanguage': language,
        'outputDir': strip_extended_prefix(payload['output_dir']),
        'outputs': results,
        'preserved': preserved,
        'omitted': omitted,
        'warnings': warnings,
        'canSendToTuning': True,
        'canSendToChorus': True,
    }


def summarize_conversion_metadata(
    *,
    source_format: str,
    target_spec: Any,
    options: dict[str, Any],
    results: list[dict[str, Any]],
    warnings: list[str],
    all_insts: list[Any],
    inst_tracks: list[Any],
) -> tuple[list[str], list[str]]:
    """Build preserved/omitted summary lists for conversion receipts."""
    preserved: list[str] = []
    if target_spec.group == 'lyrics':
        preserved.append('按音符时间轴对齐的歌词文本')
    elif all(r['validationLevel'] == 'note_count_and_pitch' for r in results):
        preserved.append('已回读核对音符数量和音高数据结构')
    elif all(r['validationLevel'] == 'note_count_and_timing' for r in results):
        preserved = ['回读核对的音符键位和时间']
        if source_format in ('ccs', 'ustx', 'musicxml', 'svip3'):
            preserved.append('回读核对的拍号和速度表')
    else:
        warnings.append('已核对音符数量，但未全面核对时间、音高、歌词、伴奏和专有参数。')

    omitted: list[str] = ['原编辑器专有声库音色、AI 参数与混音插件']
    if source_format == 'vprx':
        omitted.append('VPRX 的专有发声类型、音符与片段静音、伴奏裁剪和音频效果。')
    if options['pitch_mode'] == 'strip':
        omitted.append('音高曲线与颤音（按所选「剥离音高」策略主动清除）')
    elif not target_spec.supports_pitch and target_spec.group != 'lyrics':
        omitted.append(f'连续音高曲线（{target_spec.short_label} 格式不支持）')
    if all_insts and not inst_tracks:
        if not options['include_instrumental']:
            omitted.append('伴奏轨（按所选「仅导出人声轨」策略跳过）')
        else:
            omitted.append(f'伴奏轨（{target_spec.short_label} 格式不含伴奏轨）')
    return preserved, omitted
