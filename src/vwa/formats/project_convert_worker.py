"""Isolated subprocess worker for project format inspection & conversion.

Runs outside the Qt GUI process so importing LibreSVIP never slows cold startup
or mutates process-wide YAML / plugin state in the desktop application.
"""
from __future__ import annotations

if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import json
import math
from pathlib import Path
import sys
import traceback
from typing import Any

from vwa.app.common import DATA_ROOT, ROOT, file_hash
from vwa.formats.conversion_registry import CONVERTER_REGISTRY, SPECS_BY_ID, converter_class
from vwa.formats.project_convert_compat import (
    _acep_tempo_ticks_to_secs,
    _extract_acep_track_pitch,
    build_ufdata_from_acep,
    detect_tracks_language as _detect_language,
    detect_ust_encoding,
    extract_ufdata_pitch_from_curve,
    friendly_project_error,
    normalize_ufdata_pitch,
    patch_ustx_masked_curve,
    prepare_ccs_project,
    prepare_diffsinger_project,
    strip_extended_prefix,
    verify_ufdata_pitch_output,
    vsqx_english_dict_available,
)
from vwa.formats.project_convert_postprocess import (
    _CCS_OUTPUT_MISMATCH,
    _build_output_options,
    _ccs_instrumentals,
    _convert_acep_to_ufdata_native,
    _dump_acep2,
    _duration_from_project,
    _split_overlapping_ds_notes,
    _strip_project_pitch,
    _ustx_written_timing,
    _verify_checked_output_timing,
    _verify_legacy_svip_channels,
    _verify_vocaloid_timing,
    summarize_conversion_metadata,
)
from vwa.formats.project_convert_stages import (
    SOURCE_LOAD_HANDLERS,
    SourceLoadContext,
    _CCS_FLOAT_PARTITION_RE,
    _CCS_TIMING_UNSUPPORTED,
    _SVIP3_INVALID,
    _SVIP3_REBUILD_LIMIT,
    _SV_QUARTER,
    _TICK_FACTOR,
    _LegacySvipConverter,
    _MidiConverter,
    _VprConverter,
    _VprxConverter,
    _VsqxConverter,
    _build_input_options,
    _build_libresvip_expr_curve,
    _build_libresvip_pitch_curve,
    _ccs_song_clock,
    _ccs_tick,
    _collect_hf_expressions,
    _get_converter,
    _load_ccs,
    _load_high_fidelity_project,
    _load_svip3,
    _normalize_project_pitch,
    load_conversion_source,
)

__all__ = [
    'CONVERTER_REGISTRY',
    'SOURCE_LOAD_HANDLERS',
    'SPECS_BY_ID',
    '_CCS_FLOAT_PARTITION_RE',
    '_CCS_OUTPUT_MISMATCH',
    '_CCS_TIMING_UNSUPPORTED',
    '_SOURCE_LOADERS',
    '_SVIP3_INVALID',
    '_SVIP3_REBUILD_LIMIT',
    '_SV_QUARTER',
    '_TICK_FACTOR',
    '_USTX_PARAMS',
    '_LegacySvipConverter',
    '_MidiConverter',
    '_VprConverter',
    '_VprxConverter',
    '_VsqxConverter',
    '_acep_tempo_ticks_to_secs',
    '_bootstrap_libresvip',
    '_build_input_options',
    '_build_libresvip_expr_curve',
    '_build_libresvip_pitch_curve',
    '_build_output_options',
    '_ccs_instrumentals',
    '_ccs_song_clock',
    '_ccs_tick',
    '_collect_hf_expressions',
    '_convert_acep_to_ufdata_native',
    '_detect_language',
    '_dump_acep2',
    '_dump_and_verify_one',
    '_duration_from_project',
    '_extract_acep_track_pitch',
    '_get_converter',
    '_handle_convert',
    '_handle_inspect',
    '_load_ccs',
    '_load_high_fidelity_project',
    '_load_svip3',
    '_load_ustx_source',
    '_load_with_converter',
    '_normalize_project_pitch',
    '_run_conversion',
    '_split_overlapping_ds_notes',
    '_strip_project_pitch',
    '_ustx_written_timing',
    '_verify_checked_output_timing',
    '_verify_legacy_svip_channels',
    '_verify_vocaloid_timing',
    '_write_ustx_expressions',
    'build_ufdata_from_acep',
    'converter_class',
    'detect_ust_encoding',
    'extract_ufdata_pitch_from_curve',
    'main',
]

_SOURCE_LOADERS = SOURCE_LOAD_HANDLERS
_USTX_PARAMS = {'dyn': 'volume', 'brec': 'breath', 'tenc': 'strength'}


def _bootstrap_libresvip(*, protect_svp=False):
    from vwa.formats.libresvip_compat import bootstrap_libresvip

    return bootstrap_libresvip(root=ROOT, data_root=DATA_ROOT, protect_svp=protect_svp)


def _load_with_converter(converter, path: Path, fmt: str):
    opts = _build_input_options(fmt, path)
    if fmt == 'ufdata':
        from libresvip.model.base import ParamCurve, Point, Points
        from libresvip.plugins.ufdata.ufdata_converter import UFData, UFDataParser

        class ExchangeParser(UFDataParser):
            def parse_pitch(self, pitch, note_list, tick_prefix):
                if not pitch.is_absolute:
                    return super().parse_pitch(pitch, note_list, tick_prefix)
                points = [Point.start_point(-100)]
                offset = tick_prefix + self.first_bar_length
                for tick, value in zip(pitch.ticks, pitch.values, strict=True):
                    x = tick + offset
                    if points[-1].y != -100 and x > points[-1].x + 1:
                        points.append(Point(x - 1, points[-1].y))
                    if value is None or value <= 0:
                        if points[-1].y != -100:
                            points.append(Point(points[-1].x, -100))
                    else:
                        if points[-1].y == -100:
                            points.append(Point(x, -100))
                        points.append(Point(x, round(value * 100)))
                if points[-1].y != -100:
                    end = max((n.end_pos for n in note_list), default=0) + self.first_bar_length
                    if end > points[-1].x:
                        points.append(Point(end, points[-1].y))
                    points.append(Point(points[-1].x, -100))
                points.append(Point.end_point(-100))
                return ParamCurve(points=Points(root=points))

        model = UFData.model_validate_json(path.read_text(encoding='utf-8-sig'))
        return ExchangeParser(converter.input_option_cls(**opts)).parse_project(model)
    if fmt == 'ccs':
        return _load_ccs(path, opts)[0]
    if fmt == 'svp':
        from libresvip.core.tick_counter import skip_tempo_list
        from libresvip.plugins.svp.synthv_studio_converter import SVProject, SynthVParser, SynthVStudioConverter
        from vwa.formats.svp_adapter import json_payload

        options = SynthVStudioConverter.input_option_cls.model_validate(opts)
        model = SVProject.model_validate_json(json_payload(path.read_bytes()).decode('utf-8-sig'), context={'path': path})
        if options.instant and model.instant_mode_enabled is not None:
            options.instant = model.instant_mode_enabled
        parsed = SynthVParser(options).parse_project(model)
        # SynthVParser shifts non-zero tempo events by +first_bar_tick; normalize to
        # unshifted song-time so SV1 matches SV2/USTX/ACEP/MIDI/CCS/SVIP3 loaders.
        if parsed.time_signature_list and parsed.song_tempo_list:
            first_bar = round(parsed.time_signature_list[0].bar_length())
            if first_bar > 0:
                parsed = parsed.model_copy(update={
                    'song_tempo_list': skip_tempo_list(parsed.song_tempo_list, first_bar),
                })
        return parsed
    try:
        return converter.load(path, opts)
    except Exception as exc:
        msg = str(exc).lower()
        if fmt == 'ustx' and 'maskedcurve' in msg:
            raw_text = path.read_text(encoding='utf-8-sig')
            patched, count = patch_ustx_masked_curve(raw_text)
            if count:
                from vwa.app.vwa_io import resilient_tempdir
                with resilient_tempdir(prefix='vwa-ustx-compat-') as tmp:
                    temp_path = tmp / path.name
                    temp_path.write_text(patched, encoding='utf-8')
                    return converter.load(temp_path, opts)
        if fmt == 'ust' and ('codec' in msg or 'decode' in msg or 'encoding' in msg):
            alt = 'SHIFT_JIS' if opts.get('encoding') == 'utf-8' else 'utf-8'
            return converter.load(path, {**opts, 'encoding': alt})
        raise


def _load_ustx_source(path, *, digest, include_pitch, include_audio):
    """Bridge one authenticated native snapshot, preserving physical track identity."""
    from libresvip.model.base import SingingTrack, SongTempo, TimeSignature
    from libresvip.plugins.ustx.ustx_converter import OpenUtauConverter, USTXProject, UstxParser
    from vwa.formats.project_io import read_source
    from vwa.formats.ustx_adapter import (
        BLICK, Layout, USTX_BRIDGE_BREATH, USTX_BRIDGE_SILENCE, _native_curve, bridge_note_inventory,
    )

    snapshot = read_source(path)
    layout = Layout(snapshot.data)
    expected, _markers = bridge_note_inventory(snapshot.data)
    opts = OpenUtauConverter.input_option_cls.model_validate({
        **_build_input_options('ustx', path), 'import_pitch': include_pitch,
        'import_instrumental_track': include_audio, 'breath_lyrics': ' '.join(USTX_BRIDGE_BREATH),
        'silence_lyrics': ' '.join(USTX_BRIDGE_SILENCE),
    })
    native = snapshot.data
    expressions = native.get('expressions')
    if isinstance(expressions, dict):
        native = {**native, 'expressions': {
            key: ({**row, 'type': 'Curve'} if isinstance(row, dict) and row.get('type') == 'MaskedCurve' else row)
            for key, row in expressions.items()
        }}
    model = USTXProject.model_validate(native, context={'path': path})
    project = UstxParser(opts).parse_project(model)
    physical_indices = sorted(expected)
    voices = [t for t in project.track_list if isinstance(t, SingingTrack)]
    if len(voices) != len(physical_indices):
        raise ValueError('USTX 跨格式导入的声部数量不一致，未生成文件。')
    for track in voices:
        track.note_list.sort(key=lambda n: (n.start_pos, n.key_number, n.length))
    project.song_tempo_list = [
        SongTempo(position=row['position'] // BLICK, bpm=row['bpm']) for row in layout.score['time']['tempo']
    ]
    project.time_signature_list = [
        TimeSignature(bar_index=row['index'], numerator=row['numerator'], denominator=row['denominator'])
        for row in layout.score['time']['meter']
    ] or [TimeSignature()]
    width = round(project.time_signature_list[0].bar_length())
    by_index = dict(zip(physical_indices, voices, strict=True))
    maps = {i: {key: {} for key in _USTX_PARAMS} for i in by_index}
    for part in native.get('voice_parts', []):
        index = part.get('track_no', 0)
        if index not in maps:
            continue
        for key in _USTX_PARAMS:
            _, curve, reason = _native_curve(snapshot.data, part, key)
            if reason:
                continue
            for x, y in zip(curve['xs'], curve['ys']):
                tick = part.get('position', 0) + x
                if key == 'dyn':
                    value = y / 120 if y >= 0 else 10 ** (y / 200) - 1
                else:
                    value = y / 100
                maps[index][key][tick] = round(value * 1000)
    for index, track in by_index.items():
        if width != 1920:
            curve = track.edited_params.pitch.points
            curve.root = [pt._replace(x=pt.x + width - 1920) if 0 <= pt.x < 1073741823 else pt
                          for pt in curve.root]
        for key, channel in _USTX_PARAMS.items():
            if maps[index][key]:
                setattr(track.edited_params, channel, _build_libresvip_expr_curve(maps[index][key], width))
    return project, by_index, snapshot.data


def _write_ustx_expressions(path, project):
    from libresvip.model.base import SingingTrack
    from vwa.formats.ustx_adapter import declare_reference_curve, encode, read

    raw = path.read_bytes()
    data = read(raw)
    width = round(project.time_signature_list[0].bar_length())
    changed = False
    for part in data.get('voice_parts', []):
        track_no = part.get('track_no')
        if not isinstance(track_no, int) or not 0 <= track_no < len(project.track_list):
            continue
        track = project.track_list[track_no]
        if not isinstance(track, SingingTrack) or getattr(track, 'edited_params', None) is None:
            continue
        for abbr, channel in _USTX_PARAMS.items():
            points = {}
            for p in getattr(track.edited_params, channel).points.root:
                tick = p.x - width - part.get('position', 0)
                if tick < 0 or p.x >= 1073741823:
                    continue
                value = max(-1.0, min(1.0, p.y / 1000))
                if abbr == 'dyn':
                    points[tick] = round(120 * value if value >= 0 else 200 * math.log10(max(0.0631, 1 + value)))
                else:
                    points[tick] = round(100 * value)
            if points and any(points.values()):
                declare_reference_curve(data, abbr)
                xs = sorted(points)
                part.setdefault('curves', []).append({'abbr': abbr, 'xs': xs, 'ys': [points[x] for x in xs]})
                changed = True
    if changed:
        path.write_bytes(encode(data, raw))


def _handle_inspect(payload: dict[str, Any]) -> dict[str, Any]:
    _bootstrap_libresvip()
    from libresvip.model.base import InstrumentalTrack, SingingTrack
    from vwa.formats.project_convert_service import SPECS_BY_ID as SERVICE_SPECS, _format_meter_summary, _format_tempo_summary

    path = Path(payload['path']).resolve()
    fmt = payload['format']
    svip3_profile, svip3_audio = None, None
    if fmt == 'svip3':
        project, digest, size, svip3_profile, svip3_audio = _load_svip3(path)
    elif fmt == 'ccs':
        project, digest, size = _load_ccs(path, _build_input_options(fmt, path))
    else:
        converter = _get_converter(fmt)
        project = _load_with_converter(converter, path, fmt)
        digest, size = file_hash(path), path.stat().st_size
    spec = SERVICE_SPECS[fmt]

    tracks = []
    vocal_idx = 0
    total_notes = 0
    for idx, track in enumerate(project.track_list):
        if isinstance(track, SingingTrack):
            note_count = len(track.note_list)
            total_notes += note_count
            pitch_pts = getattr(getattr(getattr(track, 'edited_params', None), 'pitch', None), 'points', None)
            has_pitch = bool(pitch_pts and any(p.y != -100 for p in pitch_pts.root))
            has_lyrics = any(
                str(n.lyric or '').strip() not in ('', '-', '+', 'R', 'r', 'sil')
                for n in track.note_list
            )
            tracks.append({
                'index': idx,
                'vocalIndex': vocal_idx,
                'name': str(track.title or f'演唱轨 {vocal_idx + 1}'),
                'kind': 'vocal',
                'noteCount': note_count,
                'hasPitch': has_pitch,
                'hasLyrics': has_lyrics,
                'audioPath': '',
                'selected': note_count > 0,
            })
            vocal_idx += 1
        elif isinstance(track, InstrumentalTrack):
            tracks.append({
                'index': idx,
                'vocalIndex': None,
                'name': str(track.title or f'伴奏轨 {idx + 1}'),
                'kind': 'instrumental',
                'noteCount': 0,
                'hasPitch': False,
                'hasLyrics': False,
                'audioPath': str(track.audio_file_path or ''),
                'selected': False,
            })

    tempos = [{'bpm': float(t.bpm)} for t in (project.song_tempo_list or [])]
    meters = [{'numerator': m.numerator, 'denominator': m.denominator} for m in (project.time_signature_list or [])]
    return {
        'path': strip_extended_prefix(path),
        'fileName': path.name,
        'sizeBytes': size,
        'sha256': digest,
        'format': fmt,
        'formatLabel': spec.label,
        'formatShort': spec.short_label,
        'formatVersion': str(getattr(project, 'version', '') or ''),
        'sv2': False,
        'acep2': False,
        'hasGroupRefs': False,
        'engineSource': 'libresvip',
        'tempoSummary': _format_tempo_summary(tempos),
        'meterSummary': _format_meter_summary(meters),
        'durationSeconds': _duration_from_project(project),
        'totalNotes': total_notes,
        'vocalTrackCount': vocal_idx,
        'instrumentalTrackCount': (svip3_audio if svip3_audio is not None
                                   else sum(1 for t in tracks if t['kind'] == 'instrumental')),
        'tracks': tracks,
        'sourceNotes': ([_SVIP3_REBUILD_LIMIT] if svip3_profile is not None
                        else [f'已通过 LibreSVIP 插件解析 {spec.short_label} 工程。']),
        'svip3Profile': svip3_profile,
        'defaultOutputDir': strip_extended_prefix(path.parent),
    }


def _dump_and_verify_one(
    sub_project,
    target_path: Path,
    target_format: str,
    *,
    language: str,
    options: dict[str, Any],
    source_stem: str,
    source_format: str,
    pending: Path,
    expected_source_notes: int | None = None,
) -> tuple[dict[str, Any], list[str]]:
    from libresvip.model.base import InstrumentalTrack, SingingTrack
    from vwa.formats.project_exports import (
        english_svp_project,
        remove_pitch_data,
        restore_english_ustx_lyrics,
        restore_vsqx_lyrics,
        verify_vsqx_export_lyrics,
    )

    spec = SPECS_BY_ID[target_format]
    converter = None if spec.group == 'lyrics' else _get_converter(target_format)
    item_warnings: list[str] = []
    if source_format == 'ds' and target_format in ('svp', 'vpr', 'vprx', 'vsqx'):
        split = _split_overlapping_ds_notes(sub_project)
        if split is not sub_project:
            sub_project = split
            item_warnings.append('DiffSinger 的重叠音符已分到独立人声轨，保留原起点和时长。')
    vsqx_safety = None
    if target_format == 'vsqx':
        from vwa.formats.vocaloid_pitch import prepare_vsqx_notes
        sub_project, vsqx_safety = prepare_vsqx_notes(sub_project)
        if vsqx_safety['adjusted_count']:
            item_warnings.append(
                f"VSQX 导出前已自动缩短 {vsqx_safety['adjusted_count']} 处微重叠音符（≤{vsqx_safety['max_overlap_ticks']} tick），保留原起音与歌词。"
            )
        if vsqx_safety['conflict_count']:
            item_warnings.append(
                f"VSQX 导出检测到 {vsqx_safety['conflict_count']} 处同刻或大跨度重叠音符，已保持原样，建议拆轨或在编辑器内核对。"
            )
    vocal_tracks = [t for t in sub_project.track_list if isinstance(t, SingingTrack)]
    loaded_notes = sum(len(t.note_list) for t in vocal_tracks)
    source_notes = expected_source_notes if (expected_source_notes is not None and expected_source_notes > loaded_notes) else loaded_notes
    track_names = [str(t.title or f'轨道 {i + 1}') for i, t in enumerate(vocal_tracks)]

    if not options['include_instrumental'] or not spec.supports_instrumental:
        sub_project = sub_project.model_copy(
            update={'track_list': [t for t in sub_project.track_list if not isinstance(t, InstrumentalTrack)]}
        )

    if options['pitch_mode'] == 'strip':
        _strip_project_pitch(sub_project)

    draft = prepare_ccs_project(sub_project, language) if target_format == 'ccs' else sub_project
    if options['lyric_mode'] == 'adapt' and language == 'en' and target_format == 'svp':
        draft, _ = english_svp_project(draft)
    out_opts = _build_output_options(
        target_format,
        language=language,
        lyric_mode=options['lyric_mode'],
        source_stem=source_stem,
    )

    ds_skipped_rests = 0
    if target_format == 'ds':
        draft, dict_name, ds_skipped_rests, ds_warns = prepare_diffsinger_project(draft, language=language)
        out_opts['dict_name'] = dict_name
        item_warnings.extend(ds_warns)

    try:
        try:
            if converter is None:
                from vwa.formats.lyrics_io import render, score_cues
                from vwa.tuning.tuning_clock import TempoMap

                tempos = [{'position': tempo.position * _TICK_FACTOR, 'bpm': tempo.bpm}
                          for tempo in draft.song_tempo_list]
                if not tempos or min(tempo['position'] for tempo in tempos) > 0:
                    tempos.insert(0, {'position': 0, 'bpm': 120.0})
                clock = TempoMap(tempos)
                notes = vocal_tracks[0].note_list if vocal_tracks else ()
                cues = score_cues(
                    ((n.start_pos * _TICK_FACTOR, (n.start_pos + n.length) * _TICK_FACTOR, n.lyric)
                     for n in notes),
                    clock.to_seconds, ignore_slurs=(options['lyric_mode'] == 'adapt'),
                )
                pending.write_text(render(cues, target_format), encoding='utf-8', newline='\n')
            else:
                writer_input = draft
                if target_format in ('svp', 'ustx', 'ufdata') and draft.time_signature_list and draft.song_tempo_list:
                    from libresvip.core.tick_counter import shift_tempo_list
                    width = round(draft.time_signature_list[0].bar_length())
                    if width > 0:
                        writer_input = draft.model_copy(update={
                            'song_tempo_list': shift_tempo_list(draft.song_tempo_list, width),
                        })
                if target_format == 'acep':
                    item_warnings.extend(_dump_acep2(pending, writer_input, converter, language) or ())
                else:
                    converter.dump(pending, writer_input, out_opts)
        except Exception as exc:
            if target_format == 'ds' and 'dictionary' in str(exc).lower():
                raise ValueError(
                    f'DiffSinger 词典（{out_opts.get("dict_name", "")}）未能匹配部分音节：{exc}。'
                    '建议检查原工程是否存在空歌词、特殊符号或混合语种音符。'
                ) from exc
            raise

        ufdata_pitch_stats = None
        if target_format == 'ustx':
            _write_ustx_expressions(pending, draft)
        if options['lyric_mode'] == 'adapt' and language == 'en' and target_format == 'ustx':
            restore_english_ustx_lyrics(pending, sub_project)
        elif target_format == 'vsqx':
            adapt = options['lyric_mode'] == 'adapt'
            vsqx_lang = language if adapt else 'zh'
            english_phones = vsqx_lang != 'en' or vsqx_english_dict_available(ROOT)
            if not english_phones:
                item_warnings.append(
                    '当前环境未安装可选英文音素词典（vocal2midi），已跳过英文 VSQX 自动音素补写；延音符仍按 VSQX 格式写入。'
                )
            vsqx_options = dict(adapt_continuations=adapt, english_phones=english_phones)
            restore_vsqx_lyrics(pending, sub_project, vsqx_lang, **vsqx_options)
        elif target_format == 'ufdata':
            ufdata_pitch_stats = normalize_ufdata_pitch(
                pending,
                writer_input,
                strip_pitch=(options['pitch_mode'] == 'strip'),
            )
        if options['pitch_mode'] == 'strip' and target_format in ('ustx', 'svp', 'vsqx'):
            remove_pitch_data(pending, target_format)

        verified = False
        output_notes = loaded_notes
        expected_notes = source_notes
        line_count = 0
        validation = 'note_count'
        if spec.group == 'lyrics':
            text = pending.read_text(encoding='utf-8-sig')
            lines = [ln for ln in text.splitlines() if ln.strip()]
            line_count = len(lines)
            if not lines:
                raise ValueError(f'导出的 {spec.short_label} 歌词文件为空，请确认所选轨道包含有效歌词。')
            verified = True
        elif target_format in ('svp', 'ustx', 'vpr', 'vprx', 'vsqx', 'ufdata', 'acep'):
            if target_format == 'vsqx':
                try:
                    verify_vsqx_export_lyrics(pending, sub_project, vsqx_lang, **vsqx_options)
                except ValueError as exc:
                    item_warnings.append(f'VSQX 歌词回读差异提示：{exc}')
            from vwa.formats.project_io import read_source
            snap_out = read_source(pending)
            _, lay_out = snap_out.score.geometry
            output_notes = sum(t.note_count for t in lay_out.tracks if not t.instrumental)
            if expected_notes > 0 and output_notes <= 0:
                raise ValueError(f'{spec.short_label} 导出结果为空，未写出这个文件。')
            verified = True
            if output_notes != source_notes:
                item_warnings.append(
                    f'{spec.short_label} 回读音符数差异：源音符 {source_notes} 个，实得 {output_notes} 个（已保留有效导出文件，请核对）。'
                )
            if target_format in ('vsqx', 'vpr', 'vprx'):
                try:
                    _verify_vocaloid_timing(draft, snap_out)
                    validation = 'note_count_and_timing'
                except ValueError as exc:
                    item_warnings.append(f'VOCALOID 时间回读差异提示：{exc}')
            elif target_format == 'ustx' and source_format in ('ccs', 'musicxml', 'svip3'):
                try:
                    _verify_checked_output_timing(draft, _ustx_written_timing(lay_out), source_format)
                    validation = 'note_count_and_timing'
                except ValueError as exc:
                    item_warnings.append(f'USTX 时间回读差异提示：{exc}')
            elif target_format == 'acep':
                validation = 'note_count_and_pitch'
            elif target_format == 'ufdata' and ufdata_pitch_stats is not None:
                try:
                    verify_ufdata_pitch_output(
                        snap_out.data,
                        expected_tracks_with_pitch=ufdata_pitch_stats['expected_tracks_with_pitch'],
                        strip_pitch=(options['pitch_mode'] == 'strip'),
                    )
                    validation = 'note_count_and_pitch'
                except ValueError as exc:
                    item_warnings.append(f'UFData 音高回读差异提示：{exc}')
        elif spec.can_read:
            reloaded = _load_with_converter(converter, pending, target_format)
            output_notes = sum(
                len(t.note_list) for t in reloaded.track_list if isinstance(t, SingingTrack)
            )
            base_expected = (
                len(vocal_tracks[0].note_list)
                if (not spec.supports_multitrack and vocal_tracks)
                else source_notes
            )
            expected_notes = max(0, base_expected - ds_skipped_rests)
            if expected_notes > 0 and output_notes <= 0:
                raise ValueError(f'{spec.short_label} 导出结果为空，未写出这个文件。')
            verified = True
            if output_notes != expected_notes:
                item_warnings.append(
                    f'{spec.short_label} 回读音符数差异：源音符 {expected_notes} 个，实得 {output_notes} 个（已保留有效导出文件，请核对）。'
                )
            if (source_format in ('ccs', 'musicxml', 'ustx', 'svip3') and target_format == 'mid'
                    or source_format == target_format == 'ccs'):
                try:
                    _verify_checked_output_timing(draft, reloaded, source_format)
                    validation = 'note_count_and_timing'
                except ValueError as exc:
                    item_warnings.append(f'{spec.short_label} 时间回读差异提示：{exc}')
        else:
            verified = pending.is_file() and pending.stat().st_size > 0

        if target_format == 'svip':
            try:
                _verify_legacy_svip_channels(pending, draft)
                item_warnings.append('旧版 SVIP 已分别回读核对音量与气息曲线。')
            except ValueError as exc:
                item_warnings.append(f'旧版 SVIP 回读差异提示：{exc}')
        if not verified:
            raise ValueError(f'{spec.short_label} 未生成有效输出文件。')
        size = pending.stat().st_size
        digest = file_hash(pending)
    except Exception:
        pending.unlink(missing_ok=True)
        raise

    return {
        'path': strip_extended_prefix(target_path),
        'fileName': target_path.name,
        'trackNames': track_names,
        'sourceNotes': source_notes,
        'outputNotes': output_notes,
        'lineCount': line_count,
        'verified': verified,
        'validationLevel': 'subtitle_text' if spec.group == 'lyrics' else validation,
        'sizeBytes': size,
        'sha256': digest,
        **({'vsqxNoteSafety': vsqx_safety} if vsqx_safety and (vsqx_safety['adjusted_count'] or vsqx_safety['conflict_count']) else {}),
    }, item_warnings


def _handle_convert(payload: dict[str, Any]) -> dict[str, Any]:
    if (payload['source_format'] in ('vpr', 'vprx') and payload['target_format'] in ('vpr', 'vprx', 'ccs')
            and payload['options']['include_instrumental']):
        from vwa.app.vwa_io import resilient_tempdir
        with resilient_tempdir(prefix='vwa-vocaloid-media-') as scratch:
            return _run_conversion(payload, draft_media_dir=scratch)
    return _run_conversion(payload)


def _run_conversion(payload, *, draft_media_dir=None):
    if payload['source_format'] == 'acep' and payload['target_format'] == 'ufdata':
        return _convert_acep_to_ufdata_native(payload)
    _bootstrap_libresvip(protect_svp=payload['target_format'] == 'svp')
    from libresvip.model.base import InstrumentalTrack, SingingTrack

    source_path = Path(payload['source_path']).resolve()
    source_format = payload['source_format']
    target_format = payload['target_format']
    options = payload['options']
    selected_vocal_indices = set(payload['selected_vocal_indices'])
    planned_outputs = payload['planned_outputs']
    use_hf = bool(payload.get('use_high_fidelity_reader'))

    source_spec = SPECS_BY_ID[source_format]
    target_spec = SPECS_BY_ID[target_format]
    audio_dir = (
        (draft_media_dir if draft_media_dir is not None else (Path(payload['audio_dir']) if payload.get('audio_dir') else None))
        if options['include_instrumental'] and target_spec.supports_instrumental else None
    )

    loaded = load_conversion_source(SourceLoadContext(
        source_path=source_path,
        source_format=source_format,
        target_format=target_format,
        target_spec=target_spec,
        options=options,
        payload=payload,
        selected_vocal_indices=selected_vocal_indices,
        audio_dir=audio_dir,
        use_hf=use_hf,
        load_with_converter=_load_with_converter,
        load_ustx_source=_load_ustx_source,
    ))
    project = loaded.project
    reader_engine = loaded.reader_engine

    if source_format == 'ustx' and target_format == 'vsqx':
        from vwa.formats.project_exports import read_english_ustx_lyrics
        from vwa.formats.ustx_adapter import USTX_BRIDGE_BREATH, USTX_BRIDGE_SILENCE
        read_english_ustx_lyrics(
            source_path, project,
            ignored_lyrics=USTX_BRIDGE_BREATH + USTX_BRIDGE_SILENCE,
            source_data=loaded.ustx_data,
        )

    if source_format == 'mid' and target_format == 'svp' and options['lyric_mode'] == 'adapt':
        from vwa.formats.project_exports import adapt_midi_svp_lyrics
        project = adapt_midi_svp_lyrics(project)

    all_vocals = [t for t in project.track_list if isinstance(t, SingingTrack)]
    all_insts = [t for t in project.track_list if isinstance(t, InstrumentalTrack)]
    if source_format == 'ustx':
        indices = payload.get('selected_ustx_track_indices') or []
        ustx_voices = loaded.ustx_voices or {}
        if not indices or any(i not in ustx_voices for i in indices):
            raise ValueError('选中的 USTX 轨没有可跨格式写出的发声音符。')
        chosen_vocals = [ustx_voices[i] for i in indices]
    else:
        chosen_vocals = [t for i, t in enumerate(all_vocals) if i in selected_vocal_indices]
    if not chosen_vocals:
        raise ValueError('源工程中未找到选中的人声轨。')

    language = _detect_language(chosen_vocals)
    inst_tracks = all_insts if (options['include_instrumental'] and target_spec.supports_instrumental) else []

    results = []
    warnings: list[str] = []
    if target_format == 'ccs' and inst_tracks:
        inst_tracks = _ccs_instrumentals(inst_tracks, source_path.parent, Path(payload['audio_dir']), warnings)
    if source_format == 'svip3':
        neg_notes = [n for t in chosen_vocals for n in t.note_list if n.start_pos < 0]
        if neg_notes:
            shift = -min(n.start_pos for n in neg_notes)
            for t in chosen_vocals:
                for n in t.note_list:
                    n.start_pos += shift
            warnings.append(f'SVIP3 包含零点前唱音，已自动整体右移 {shift} ticks 以兼容目标格式。')
        warnings.append(_SVIP3_REBUILD_LIMIT)
        svip3_inventory = loaded.svip3_inventory or []
        selected_profiles = [svip3_inventory[i] for i in selected_vocal_indices]
        counts = [sum(p.get(key, 0) for p in selected_profiles) for key in ('rests', 'trimmed', 'muted')]
        if any(counts):
            warnings.append(f'SVIP3 未写作发声音符：休止 {counts[0]}，裁剪范围外 {counts[1]}，静音片段 {counts[2]}。')
    if source_format == 'ccs':
        warnings.append('CCS 通用转换不迁移朗读轨、专有声库和表情。')
        if getattr(project, '_vwa_ccs_clock_warning', False):
            warnings.append('CCS 多条歌唱轨存在不同时间轴，已采用主轨速度与拍号作为全局时间基准。')
    if source_format == 'ustx':
        expected_list = [len(track.note_list) for track in chosen_vocals]
        warnings.append('跨格式不保证保留 USTX 的掩码曲线、音素器设置或伴奏裁剪。')
    elif source_format == 'musicxml':
        expected_list = loaded.expected_list or []
        warnings.append('跨格式只转换可映射的音乐数据，不保留完整的排版、表情、歌词延长线或反复记号。')
    else:
        expected_list = payload.get('expected_source_notes') or []

    if options['split_tracks'] and len(chosen_vocals) > 1:
        for idx, (vocal, plan) in enumerate(zip(chosen_vocals, planned_outputs, strict=True)):
            sub = project.model_copy(update={'track_list': [vocal, *inst_tracks]})
            exp_n = expected_list[idx] if idx < len(expected_list) else None
            row, warns = _dump_and_verify_one(
                sub,
                Path(plan['path']),
                target_format,
                language=language,
                options=options,
                source_stem=source_path.stem,
                source_format=source_format,
                pending=Path(plan['staged_path']),
                expected_source_notes=exp_n,
            )
            results.append(row)
            for w in warns:
                if w not in warnings:
                    warnings.append(w)
    else:
        sub = project.model_copy(update={'track_list': [*chosen_vocals, *inst_tracks]})
        exp_total = sum(expected_list) if expected_list else None
        row, warns = _dump_and_verify_one(
            sub,
            Path(planned_outputs[0]['path']),
            target_format,
            language=language,
            options=options,
            source_stem=source_path.stem,
            source_format=source_format,
            pending=Path(planned_outputs[0]['staged_path']),
            expected_source_notes=exp_total,
        )
        results.append(row)
        for w in warns:
            if w not in warnings:
                warnings.append(w)

    preserved, omitted = summarize_conversion_metadata(
        source_format=source_format,
        target_spec=target_spec,
        options=options,
        results=results,
        warnings=warnings,
        all_insts=all_insts,
        inst_tracks=inst_tracks,
    )
    return {
        'operation': 'rebuild',
        'sourcePath': strip_extended_prefix(source_path),
        'sourceFormat': source_format,
        'sourceLabel': source_spec.label,
        'targetFormat': target_format,
        'targetLabel': target_spec.label,
        'targetGroup': target_spec.group,
        'readerEngine': reader_engine,
        'detectedLanguage': language,
        'outputDir': strip_extended_prefix(payload['output_dir']),
        'outputs': results,
        'preserved': preserved,
        'omitted': omitted,
        'warnings': warnings,
        'canSendToTuning': target_format in ('svp', 'ustx', 'vpr', 'vprx', 'vsqx', 'ufdata'),
        'canSendToChorus': target_format in ('svp', 'ustx', 'vpr', 'vprx', 'vsqx', 'ufdata', 'mid'),
    }


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[1] not in ('inspect', 'convert'):
        sys.stderr.write('Usage: project_convert_worker.py <inspect|convert> <request.json> <response.json>\n')
        return 2
    command, req_path, res_path = argv[1], Path(argv[2]), Path(argv[3])
    try:
        payload = json.loads(req_path.read_text(encoding='utf-8'))
        result = _handle_inspect(payload) if command == 'inspect' else _handle_convert(payload)
        res_path.write_text(json.dumps({'ok': True, 'result': result}, ensure_ascii=False), encoding='utf-8')
        return 0
    except Exception as exc:
        src_name = Path(payload.get('path') or payload.get('source_path') or '').name if 'payload' in locals() else ''
        res_path.write_text(
            json.dumps(
                {'ok': False, 'error': friendly_project_error(exc, file_name=src_name), 'traceback': traceback.format_exc()},
                ensure_ascii=False,
            ),
            encoding='utf-8',
        )
        return 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
