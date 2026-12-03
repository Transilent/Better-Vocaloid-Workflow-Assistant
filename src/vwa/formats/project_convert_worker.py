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
import os
from pathlib import Path
import re
import sys
import traceback
from typing import Any


from vwa.app.common import ROOT, file_hash
from vwa.formats.conversion_registry import CONVERTER_REGISTRY, SPECS_BY_ID, converter_class, export_runtime
from vwa.formats.project_convert_compat import (
    detect_tracks_language as _detect_language,
    detect_ust_encoding,
    friendly_project_error,
    patch_ustx_masked_curve,
    prepare_diffsinger_project,
    strip_extended_prefix,
    vsqx_english_dict_available,
)


_SV_QUARTER = 705_600_000
_TICK_FACTOR = _SV_QUARTER // 480


def _bootstrap_libresvip(*, protect_svp=False):
    runtime = export_runtime(ROOT)
    if runtime is None:
        raise FileNotFoundError('工程互转运行库缺失（dependencies/export/libresvip）。')
    settings = ROOT / 'cache/export-app'
    settings.mkdir(parents=True, exist_ok=True)
    os.environ['APPDATA'] = os.environ['LOCALAPPDATA'] = str(settings)
    if str(runtime) not in sys.path:
        sys.path.insert(0, str(runtime))
    if protect_svp:
        from vwa.formats.project_exports import protect_svp_continuations

        protect_svp_continuations()
    # Work around LibreSVIP 2.9.2 upstream bugs in vsqx/vocaloid_controllers.py:
    # 1) `param_def.vsqx_name` typo (actual field is `vsq_name`, mapped via `self.param_names[...].value`)
    # 2) `mctrl_class.__dataclass_fields__["attr"]` fails on Pydantic `Vsq3MCtrl`/`Vsq4MCtrl`.
    try:
        from libresvip.model.vocaloid.controller_registry import VocaloidParameterDef, get_param_def
        from libresvip.plugins.vsqx.model import Vsq3MCtrl, Vsq3TypeParamAttr, Vsq4MCtrl, Vsq4TypeParamAttr
        from libresvip.plugins.vsqx.vocaloid_controllers import VsqxControllerAdapter

        if not hasattr(VocaloidParameterDef, 'vsqx_name'):
            VocaloidParameterDef.vsqx_name = property(lambda self: self.vsq_name)

        if not getattr(VsqxControllerAdapter, '_vwa_patched', False):
            def _patched_create_mctrl_list(self, curve, mctrl_class):
                if curve.is_empty():
                    return []
                param_def = get_param_def(curve.name)
                if param_def is not None and param_def.vsq_name and hasattr(self.param_names, param_def.vsq_name):
                    vsqx_param_id = self.param_names[param_def.vsq_name].value
                elif param_def is not None and param_def.vsq_name:
                    vsqx_param_id = param_def.vsq_name
                else:
                    vsqx_param_id = curve.name
                attr_cls = Vsq4TypeParamAttr if mctrl_class is Vsq4MCtrl else (
                    Vsq3TypeParamAttr if mctrl_class is Vsq3MCtrl else None
                )
                mctrl_list = []
                for event in curve.events:
                    attr_val = (
                        attr_cls(type_param_attr_id=vsqx_param_id, value=event.value)
                        if attr_cls is not None
                        else {'type_param_attr_id': vsqx_param_id, 'value': event.value}
                    )
                    mctrl_list.append(mctrl_class(pos_tick=event.pos, attr=attr_val))
                return mctrl_list

            VsqxControllerAdapter.create_mctrl_list = _patched_create_mctrl_list
            VsqxControllerAdapter._vwa_patched = True
    except ImportError:
        pass


class _MidiConverter:
    """Translate between mido events and the worker's LibreSVIP project model."""

    @staticmethod
    def load(path, _options):
        from libresvip.model.base import Note, Project, SingingTrack, SongTempo, TimeSignature
        from vwa.formats.project_score_reader import _midi_score, _parse_midi

        parsed = _parse_midi(path.read_bytes(), str(path))
        score = _midi_score(parsed)
        factor = 480 / parsed.midi.ticks_per_beat
        tempos = [SongTempo(position=round(event['tick'] * factor), bpm=event['bpm'])
                  for event in score['timing']['tempo_events']]
        if not tempos or tempos[0].position != 0:
            tempos.insert(0, SongTempo(position=0, bpm=120))
        meters = []
        bar, last_tick, bar_ticks = 0, 0, parsed.midi.ticks_per_beat * 4
        ts_events = sorted(
            (event for track in parsed.tracks for event in track.events if event.message.type == 'time_signature'),
            key=lambda e: e.tick,
        )
        for event in ts_events:
            message = event.message
            if event.tick == last_tick and meters:
                meters[-1] = TimeSignature(bar_index=bar, numerator=message.numerator, denominator=message.denominator)
            else:
                bar += math.ceil((event.tick - last_tick) / bar_ticks)
                meters.append(TimeSignature(bar_index=bar, numerator=message.numerator,
                                            denominator=message.denominator))
            bar_ticks = parsed.midi.ticks_per_beat * 4 * message.numerator / message.denominator
            last_tick = event.tick
        if not meters or meters[0].bar_index != 0:
            meters.insert(0, TimeSignature())
        tracks = {}
        for note in score['notes']:
            if note['end_tick'] is None:
                continue
            start = round(note['onset_tick'] * factor)
            end = round(note['end_tick'] * factor)
            key = note['track_index'], note['channel']
            tracks.setdefault(key, []).append(Note(start_pos=start, length=max(1, end - start),
                                                   key_number=note['pitch'], lyric=note['lyric'] or 'a'))
        voices = [SingingTrack(title=parsed.tracks[index].name or f'轨道 {index + 1}', note_list=notes)
                  for (index, _channel), notes in sorted(tracks.items())]
        return Project(song_tempo_list=tempos, time_signature_list=meters, track_list=voices)

    @staticmethod
    def dump(path, project, _options):
        from libresvip.model.base import SingingTrack
        import mido

        from vwa.formats.midi_io import new_midi, write_midi

        def make_track(events):
            track = mido.MidiTrack()
            last = 0
            for tick, _priority, message in sorted(events, key=lambda event: event[:2]):
                track.append(message.copy(time=tick - last))
                last = tick
            return track

        midi = new_midi(type=1, ticks_per_beat=480)
        master = [(max(0, tempo.position), 0, mido.MetaMessage('set_tempo', tempo=mido.bpm2tempo(tempo.bpm)))
                  for tempo in project.song_tempo_list]
        previous_bar, tick, bar_ticks = 0, 0, 1920
        for meter in sorted(project.time_signature_list, key=lambda row: row.bar_index):
            bar = max(0, meter.bar_index)
            tick += (bar - previous_bar) * bar_ticks
            master.append((round(tick), 1, mido.MetaMessage('time_signature', numerator=meter.numerator,
                                                           denominator=meter.denominator)))
            bar_ticks = 1920 * meter.numerator / meter.denominator
            previous_bar = bar
        midi.tracks.append(make_track(master))
        for row in project.track_list:
            if not isinstance(row, SingingTrack):
                continue
            events = [(0, 0, mido.MetaMessage('track_name', name=row.title or ''))]
            for note in row.note_list:
                start = max(0, note.start_pos)
                end = max(start + 1, note.start_pos + note.length)
                if note.lyric:
                    events.append((start, 2, mido.MetaMessage('lyrics', text=note.lyric)))
                events.append((start, 3, mido.Message('note_on', note=note.key_number, velocity=127)))
                events.append((end, 1, mido.Message('note_off', note=note.key_number)))
            midi.tracks.append(make_track(events))
        write_midi(midi, path)


class _VprxConverter:
    @staticmethod
    def load(path, options):
        return _load_high_fidelity_project(path, 'vprx', include_pitch=options.get('import_pitch', True))

    @staticmethod
    def dump(path, project, options):
        from vwa.formats.vprx_adapter import VprxConverter
        VprxConverter.dump(path, project, options)


def _get_converter(fmt: str):

    if fmt == "mid":
        return _MidiConverter
    if fmt not in CONVERTER_REGISTRY:
        raise ValueError(f'未知格式插件：{fmt}')
    return converter_class(fmt)

def _build_libresvip_pitch_curve(pitch_by_tick: dict[int, int], first_bar_tick: int):
    from libresvip.model.base import ParamCurve, Point, Points

    if not pitch_by_tick:
        return ParamCurve()
    sorted_ticks = sorted(pitch_by_tick)
    points: list[Point] = [Point.start_point(-100)]
    run_started = False
    prev_tick = None
    for tick in sorted_ticks:
        if prev_tick is not None and tick - prev_tick > 60:
            points.append(Point(x=prev_tick + first_bar_tick, y=-100))
            run_started = False
        if not run_started:
            points.append(Point(x=tick + first_bar_tick, y=-100))
            run_started = True
        points.append(Point(x=tick + first_bar_tick, y=int(pitch_by_tick[tick])))
        prev_tick = tick
    if prev_tick is not None:
        points.append(Point(x=prev_tick + first_bar_tick, y=-100))
    points.append(Point.end_point(-100))
    return ParamCurve(points=Points(root=points))


def _build_libresvip_expr_curve(values_by_tick: dict[int, int], first_bar_tick: int):
    from libresvip.model.base import ParamCurve, Point, Points

    if not values_by_tick:
        return ParamCurve()
    points: list[Point] = [Point.start_point(0)]
    for tick in sorted(values_by_tick):
        val = max(-1000, min(1000, int(values_by_tick[tick])))
        points.append(Point(x=tick + first_bar_tick, y=val))
    points.append(Point.end_point(0))
    return ParamCurve(points=Points(root=points))


def _collect_hf_expressions(fmt: str, part_obj, placement_offset_ticks: float, expr_maps: dict[str, dict[int, int]]):
    """Extract SVP/ACEP expression curves into LibreSVIP's -1000..1000 coordinate range."""
    if not isinstance(part_obj, dict):
        return
    params = part_obj.get('parameters')
    if not isinstance(params, dict):
        return
    if fmt == 'svp':
        mappings = (
            ('loudness', 'volume', lambda v: round(v / 12.0 * 1000.0) if v >= 0.0 else round(1000.0 * (10.0 ** (v / 20.0)) - 1000.0)),
            ('breathiness', 'breath', lambda v: round(v * 1000.0)),
            ('gender', 'gender', lambda v: round(v * -1000.0)),
            ('tension', 'strength', lambda v: round(v * 1000.0)),
        )
        for svp_key, target_key, mapper in mappings:
            curve = params.get(svp_key)
            raw = curve.get('points') if isinstance(curve, dict) else None
            if not isinstance(raw, list) or len(raw) < 2 or len(raw) % 2 != 0:
                continue
            bucket = expr_maps[target_key]
            for pos, val in zip(raw[::2], raw[1::2]):
                if type(pos) not in (int, float) or type(val) not in (int, float):
                    continue
                if not (math.isfinite(pos) and math.isfinite(val)):
                    continue
                tick = int(round(placement_offset_ticks + float(pos) / _TICK_FACTOR))
                if tick >= 0:
                    bucket[tick] = max(-1000, min(1000, int(mapper(float(val)))))
    elif fmt == 'acep':
        mappings = (
            ('energy', 'volume', lambda v: round(v * 1000.0)),
            ('breathiness', 'breath', lambda v: round(v * 1000.0)),
            ('gender', 'gender', lambda v: round(v * -1000.0)),
            ('tension', 'strength', lambda v: round(v * 1000.0)),
        )
        for ace_key, target_key, mapper in mappings:
            segments = params.get(ace_key)
            if not isinstance(segments, list):
                continue
            bucket = expr_maps[target_key]
            for seg in segments:
                if not isinstance(seg, dict):
                    continue
                if seg.get('type') == 'anchor' and isinstance(seg.get('points'), list) and len(seg['points']) % 2 == 0:
                    for pos, val in zip(seg['points'][::2], seg['points'][1::2]):
                        if type(pos) in (int, float) and type(val) in (int, float) and math.isfinite(pos) and math.isfinite(val):
                            tick = int(round(placement_offset_ticks + float(pos)))
                            if tick >= 0:
                                bucket[tick] = max(-1000, min(1000, int(mapper(float(val)))))
                elif isinstance(seg.get('offset'), (int, float)) and isinstance(seg.get('values'), list):
                    base = int(round(placement_offset_ticks + float(seg['offset'])))
                    vals = seg['values']
                    stride = max(1, len(vals) // 512)
                    for idx in range(0, len(vals), stride):
                        val = vals[idx]
                        if type(val) in (int, float) and math.isfinite(val):
                            tick = base + idx
                            if tick >= 0:
                                bucket[tick] = max(-1000, min(1000, int(mapper(float(val)))))


def _load_high_fidelity_project(path: Path, fmt: str, *, include_pitch: bool = True, audio_dir=None):
    """Build a LibreSVIP Project from VWA's native score and referenced media."""
    import numpy as np
    from libresvip.model.base import (
        InstrumentalTrack, Note, Params,
        Project, SingingTrack, SongTempo, TimeSignature,
    )
    from vwa.formats.project_io import read_source
    from vwa.tuning.tuning_native import at_path
    from vwa.tuning.tuning_native_pitch import _collect, sample_conversion_pitch

    snapshot = read_source(path)
    score, layout = snapshot.score.geometry
    curve_data = layout.sequence if fmt == 'vsqx' else snapshot.data

    tempos = [
        SongTempo(position=max(0, int(round(row['position'] / _TICK_FACTOR))), bpm=float(row['bpm']))
        for row in score['time'].get('tempo', [])
    ] or [SongTempo(position=0, bpm=120.0)]
    if tempos[0].position != 0:
        tempos.insert(0, SongTempo(position=0, bpm=tempos[0].bpm))

    meters = [
        TimeSignature(
            bar_index=max(0, int(row.get('index', 0))),
            numerator=int(row.get('numerator', 4)),
            denominator=int(row.get('denominator', 4)),
        )
        for row in score['time'].get('meter', [])
    ] or [TimeSignature(bar_index=0, numerator=4, denominator=4)]
    if meters[0].bar_index != 0:
        meters.insert(0, TimeSignature(bar_index=0, numerator=4, denominator=4))
    first_bar_tick = int(round(meters[0].bar_length()))

    track_list = []
    for row, raw_track in zip(layout.tracks, score['tracks']):
        title = str(raw_track.get('name') or f'Track {row.index + 1}')
        if row.instrumental:
            if fmt == 'vprx':
                if audio_dir is not None:
                    from vwa.formats.vprx_adapter import extract_wav

                    native = layout.native.tracks[row.index]
                    for index, clip in enumerate(native.get('parts', [])):
                        wav = clip.get('wav') or {}
                        name = wav.get('processedName') or wav.get('name')
                        if not name:
                            continue
                        audio_path = extract_wav(path, name, audio_dir, snapshot.sha256, row.index, index)
                        track_list.append(InstrumentalTrack(
                            title=clip.get('name') or title, audio_file_path=str(audio_path),
                            offset=clip.get('pos', 0), mute=bool(native.get('isMuted') or clip.get('isMuted')),
                            solo=native.get('soloState') == 1,
                        ))
                continue
            media_item = next((m for m in layout.native.media if m.track == row.index and m.reference), None)
            if media_item is not None:
                audio_path = Path(media_item.reference)
                if not audio_path.is_absolute():
                    audio_path = (path.parent / audio_path).resolve()
                raw_offset = getattr(media_item, 'offset', 0) or 0
                offset_ticks = int(round(float(raw_offset) / _TICK_FACTOR)) if abs(float(raw_offset)) > 10000 else int(round(float(raw_offset)))
                track_list.append(InstrumentalTrack(title=title, audio_file_path=str(audio_path), offset=offset_ticks))
            continue

        notes_out: list[Note] = []
        pitch_by_tick: dict[int, int] = {}
        expr_maps: dict[str, dict[int, int]] = {'volume': {}, 'breath': {}, 'gender': {}, 'strength': {}}
        step_native = getattr(layout, 'step', _TICK_FACTOR) or _TICK_FACTOR

        for placement in row.placements:
            part_ref = layout.native.parts.get((row.index, placement.key))
            part_obj = at_path(curve_data, part_ref.path) if part_ref is not None else None
            curves = _collect(curve_data, fmt, part_obj) if (include_pitch and part_obj is not None) else ()
            placement_offset_ticks = float(getattr(placement, 'offset', 0) or 0) / _TICK_FACTOR
            if fmt == 'vprx' and part_obj is not None:
                from vwa.formats.vpr_adapter import CONTROLLERS, DYN, _curve
                _, dynamics = _curve(part_obj, DYN)
                if dynamics is not None:
                    default = CONTROLLERS[DYN][0]
                    for point in dynamics['events']:
                        tick = round(placement_offset_ticks + point['pos'])
                        if tick >= 0:
                            expr_maps['volume'][tick] = round((point['value'] - default) * 1000 / default)
            elif include_pitch and part_obj is not None:
                _collect_hf_expressions(fmt, part_obj, placement_offset_ticks, expr_maps)

            for note in placement.notes:
                if note.pitch is None:
                    continue
                start_tick = int(round(note.start / _TICK_FACTOR))
                end_tick = int(round(note.end / _TICK_FACTOR))
                length = max(1, end_tick - start_tick)
                if start_tick < 0:
                    continue
                key = max(0, min(127, int(round(note.pitch))))
                lyr = str(note.data.get('source_lyric', note.data.get('lyrics', '')) or 'a')
                native_note = layout.native.note(row.index, placement.key, note.index) if fmt == 'vprx' else {}
                notes_out.append(Note(start_pos=start_tick, length=length, key_number=key, lyric=lyr,
                                      pronunciation=native_note.get('phoneme') or None))

                fixed = native_note.get('directPitches')
                if include_pitch and isinstance(fixed, list) and fixed:
                    for point in fixed:
                        local = point.get('pos') if isinstance(point, dict) else None
                        cents = point.get('value') if isinstance(point, dict) else None
                        if (type(local) is int and 0 <= local <= length
                                and type(cents) in (int, float) and math.isfinite(cents)
                                and 0 <= key * 100 + cents <= 12700):
                            pitch_by_tick[start_tick + local] = round(key * 100 + cents)
                elif curves:
                    local_start = note.data['onset'] / step_native
                    local_end = (note.data['onset'] + note.data['duration']) / step_native
                    if fmt == 'svp':
                        local_start = float(note.data['onset'])
                        local_end = float(note.data['onset'] + note.data['duration'])
                    sample_count = max(2, min(200, int(length // 10) + 1))
                    grid_native = np.linspace(local_start, local_end, sample_count)
                    grid_ticks = np.rint(np.linspace(start_tick, start_tick + length, sample_count)).astype(np.int64)
                    abs_cents, valid = sample_conversion_pitch(curves, grid_native, key)
                    if np.any(valid):
                        for t_val, c_val, ok in zip(grid_ticks.tolist(), np.rint(abs_cents).tolist(), valid.tolist()):
                            if ok and 0 <= int(c_val) <= 12700:
                                pitch_by_tick[int(t_val)] = int(c_val)

        notes_out.sort(key=lambda n: (n.start_pos, n.key_number))
        params = Params(
            pitch=_build_libresvip_pitch_curve(pitch_by_tick, first_bar_tick),
            volume=_build_libresvip_expr_curve(expr_maps['volume'], first_bar_tick),
            breath=_build_libresvip_expr_curve(expr_maps['breath'], first_bar_tick),
            gender=_build_libresvip_expr_curve(expr_maps['gender'], first_bar_tick),
            strength=_build_libresvip_expr_curve(expr_maps['strength'], first_bar_tick),
        )
        if fmt == 'vprx':
            native = layout.native.tracks[row.index]
            track_list.append(SingingTrack(title=title, note_list=notes_out, edited_params=params,
                                          mute=bool(native.get('isMuted')), solo=native.get('soloState') == 1))
        else:
            track_list.append(SingingTrack(title=title, note_list=notes_out, edited_params=params))

    return Project(song_tempo_list=tempos, time_signature_list=meters, track_list=track_list)


def _normalize_project_pitch(project, *, source_format: str = ''):
    """Sanitize LibreSVIP-loaded pitch curves before dumping to another format.

    Converts UFData ``y == 0`` segment-break markers to OpenSVIP ``-100``,
    removes duplicate/orphan same-tick break points from VPR/VSQX, and clips
    pre-first-note flat leading points (e.g. USTX) that can zero out VSQX pitch.
    """
    from libresvip.model.base import ParamCurve, Point, Points, SingingTrack

    meters = project.time_signature_list or []
    first_bar_tick = int(round(meters[0].bar_length())) if meters else 1920
    for track in project.track_list:
        if not isinstance(track, SingingTrack) or track.edited_params is None:
            continue
        raw_points = list(track.edited_params.pitch.points.root or [])
        if not raw_points or not track.note_list:
            continue
        first_note_x = min(n.start_pos for n in track.note_list) + first_bar_tick
        last_note_x = max(n.start_pos + n.length for n in track.note_list) + first_bar_tick
        runs: list[list[tuple[int, int]]] = []
        current: list[tuple[int, int]] = []
        for pt in raw_points:
            x, y = int(pt.x), int(pt.y)
            is_break = (y <= -100) or (y == 0 and (source_format == 'ufdata' or bool(current)))
            if is_break:
                if current:
                    runs.append(current)
                    current = []
                continue
            if x < first_note_x or x > last_note_x or not (100 <= y <= 12700):
                continue
            if current and current[-1][0] == x:
                current[-1] = (x, y)
            elif current and x - current[-1][0] > 60:
                runs.append(current)
                current = [(x, y)]
            else:
                current.append((x, y))
        if current:
            runs.append(current)
        clean_runs = [run for run in runs if len(run) >= 2]
        if not clean_runs:
            continue
        out_points: list[Point] = [Point.start_point(-100)]
        for run in clean_runs:
            out_points.append(Point(x=run[0][0], y=-100))
            for x, y in run:
                out_points.append(Point(x=x, y=y))
            out_points.append(Point(x=run[-1][0], y=-100))
        out_points.append(Point.end_point(-100))
        track.edited_params.pitch = ParamCurve(points=Points(root=out_points))


def _strip_project_pitch(project):
    for track in project.track_list:
        if hasattr(track, 'edited_params') and track.edited_params is not None:
            track.edited_params.pitch.points.root.clear()
            for attr in ('volume', 'breath', 'gender', 'strength'):
                curve = getattr(track.edited_params, attr, None)
                if curve is not None and hasattr(curve, 'points'):
                    curve.points.root.clear()
        for note in getattr(track, 'note_list', ()):
            if hasattr(note, 'vibrato'):
                note.vibrato = None


def _build_output_options(fmt: str, *, language: str, lyric_mode: str, source_stem: str) -> dict[str, Any]:
    if fmt == 'vprx':
        return {'default_lang_id': {'ja': 0, 'en': 1, 'zh': 4}.get(language, 4)}
    if fmt == 'svp':
        lang_map = {'zh': 'mandarin', 'ja': 'japanese', 'en': 'english'}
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
    return {}


def _build_input_options(fmt: str, path: Path | None = None) -> dict[str, Any]:
    if fmt == 'ustx':
        return {'import_pitch': True, 'import_instrumental_track': True, 'plus_handling_mode': 'polysyllabic'}
    if fmt == 'mid':
        return {'import_lyrics': True, 'lyric_encoding': 'utf-8', 'multi_channel': 'split'}
    if fmt == 'ust':
        enc = detect_ust_encoding(path) if path is not None else 'utf-8'
        return {'import_pitch': True, 'encoding': enc}
    return {}


def _duration_from_project(project) -> float:
    from libresvip.model.base import SingingTrack

    tempos = sorted(project.song_tempo_list or [], key=lambda t: t.position)
    if not tempos:
        bpm = 120.0
    else:
        bpm = float(tempos[0].bpm) or 120.0
    max_tick = 0
    for track in project.track_list:
        if isinstance(track, SingingTrack):
            for note in track.note_list:
                end = int(note.start_pos) + int(note.length)
                if end > max_tick:
                    max_tick = end
    return round((max_tick / 480.0) * (60.0 / max(1.0, bpm)), 2)


_CCS_FLOAT_PARTITION_RE = re.compile(
    r'(<(?:SongEditor|TalkEditor)\b[^>]*\bPartition=")(\d+\.\d+)(")'
)


def _load_with_converter(converter, path: Path, fmt: str):
    opts = _build_input_options(fmt, path)
    try:
        return converter.load(path, opts)
    except Exception as exc:
        msg = str(exc).lower()
        # Modern OpenUtau projects write `type: MaskedCurve` on rpit/pito expressions,
        # which LibreSVIP 2.9.2's strict Pydantic union rejects.
        if fmt == 'ustx' and 'maskedcurve' in msg:
            raw_text = path.read_text(encoding='utf-8-sig')
            patched, count = patch_ustx_masked_curve(raw_text)
            if count:
                from vwa.app.vwa_io import resilient_tempdir
                with resilient_tempdir(prefix='vwa-ustx-compat-') as tmp:
                    temp_path = tmp / path.name
                    temp_path.write_text(patched, encoding='utf-8')
                    return converter.load(temp_path, opts)
        # Official CeVIO projects can store decimal splitter positions (e.g. Partition="76.8")
        # on SongEditor/TalkEditor UI layout tags, which LibreSVIP's Pydantic int field rejects.
        if fmt == 'ccs' and 'partition' in msg:
            raw_text = path.read_text(encoding='utf-8-sig')
            patched, count = _CCS_FLOAT_PARTITION_RE.subn(
                lambda m: f'{m.group(1)}{round(float(m.group(2)))}{m.group(3)}',
                raw_text,
            )
            if count:
                from vwa.app.vwa_io import resilient_tempdir
                with resilient_tempdir(prefix='vwa-ccs-compat-') as tmp:
                    temp_path = tmp / path.name
                    temp_path.write_text(patched, encoding='utf-8')
                    return converter.load(temp_path, opts)
        # UST encoding fallback: retry alternate encoding (UTF-8 <-> Shift-JIS) if decoding failed
        if fmt == 'ust' and ('codec' in msg or 'decode' in msg or 'encoding' in msg):
            alt = 'SHIFT_JIS' if opts.get('encoding') == 'utf-8' else 'utf-8'
            return converter.load(path, {**opts, 'encoding': alt})
        raise


def _handle_inspect(payload: dict[str, Any]) -> dict[str, Any]:
    _bootstrap_libresvip()
    from libresvip.model.base import InstrumentalTrack, SingingTrack
    from vwa.formats.project_convert_service import SPECS_BY_ID, _format_meter_summary, _format_tempo_summary

    path = Path(payload['path']).resolve()
    fmt = payload['format']
    converter = _get_converter(fmt)
    project = _load_with_converter(converter, path, fmt)
    spec = SPECS_BY_ID[fmt]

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
        'sizeBytes': path.stat().st_size,
        'sha256': file_hash(path),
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
        'instrumentalTrackCount': sum(1 for t in tracks if t['kind'] == 'instrumental'),
        'tracks': tracks,
        'sourceNotes': [f'已通过 LibreSVIP 插件解析 {spec.short_label} 工程。'],
        'defaultOutputDir': strip_extended_prefix(path.parent),
    }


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


def _dump_and_verify_one(
    sub_project,
    target_path: Path,
    target_format: str,
    *,
    language: str,
    options: dict[str, Any],
    source_stem: str,
    source_format: str,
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
    vocal_tracks = [t for t in sub_project.track_list if isinstance(t, SingingTrack)]
    loaded_notes = sum(len(t.note_list) for t in vocal_tracks)
    source_notes = expected_source_notes if (expected_source_notes is not None and expected_source_notes > loaded_notes) else loaded_notes
    track_names = [str(t.title or f'轨道 {i + 1}') for i, t in enumerate(vocal_tracks)]

    # Strip instrumental tracks if disabled or unsupported by target
    if not options['include_instrumental'] or not spec.supports_instrumental:
        sub_project = sub_project.model_copy(
            update={'track_list': [t for t in sub_project.track_list if not isinstance(t, InstrumentalTrack)]}
        )

    if options['pitch_mode'] == 'strip':
        _strip_project_pitch(sub_project)

    draft = sub_project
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

    pending = target_path.with_name(f'.pending-{os.getpid()}-{target_path.name}')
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
                cues = score_cues(((n.start_pos * _TICK_FACTOR, (n.start_pos + n.length) * _TICK_FACTOR, n.lyric)
                                   for n in notes),
                                  clock.to_seconds, ignore_slurs=(options['lyric_mode'] == 'adapt'))
                pending.write_text(render(cues, target_format), encoding='utf-8', newline='\n')
            else:
                converter.dump(pending, draft, out_opts)
        except Exception as exc:
            if target_format == 'ds' and 'dictionary' in str(exc).lower():
                raise ValueError(
                    f'DiffSinger 词典（{out_opts.get("dict_name", "")}）未能匹配部分音节：{exc}。'
                    '建议检查原工程是否存在空歌词、特殊符号或混合语种音符。'
                ) from exc
            raise

        # Apply VWA's proven post-dump fixes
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
        if options['pitch_mode'] == 'strip' and target_format in ('ustx', 'svp', 'vsqx'):
            remove_pitch_data(pending, target_format)

        # Read-back verification before atomic commit
        verified = False
        output_notes = loaded_notes
        line_count = 0
        if spec.group == 'lyrics':
            text = pending.read_text(encoding='utf-8-sig')
            lines = [ln for ln in text.splitlines() if ln.strip()]
            line_count = len(lines)
            if not lines:
                raise ValueError(f'导出的 {spec.short_label} 歌词文件为空，请确认所选轨道包含有效歌词。')
            verified = True
        elif target_format in ('svp', 'ustx', 'vpr', 'vprx', 'vsqx', 'ufdata'):
            if target_format == 'vsqx':
                verify_vsqx_export_lyrics(pending, sub_project, vsqx_lang, **vsqx_options)
            # Use VWA's own lossless native layout reader so breath notes (`br`) are not
            # dropped by LibreSVIP's default SVP import filter during verification.
            from vwa.formats.project_io import read_source
            snap_out = read_source(pending)
            _, lay_out = snap_out.score.geometry
            output_notes = sum(t.note_count for t in lay_out.tracks if not t.instrumental)
            verified = (output_notes == source_notes)
        elif spec.can_read:
            reloaded = _load_with_converter(converter, pending, target_format)
            output_notes = sum(
                len(t.note_list) for t in reloaded.track_list if isinstance(t, SingingTrack)
            )
            # Single-track targets only keep the first vocal track if user didn't split
            base_expected = (
                len(vocal_tracks[0].note_list)
                if (not spec.supports_multitrack and vocal_tracks)
                else source_notes
            )
            expected_notes = max(0, base_expected - ds_skipped_rests)
            verified = (output_notes == expected_notes)
        else:
            verified = pending.is_file() and pending.stat().st_size > 0

        os.replace(pending, target_path)
    finally:
        pending.unlink(missing_ok=True)

    return {
        'path': strip_extended_prefix(target_path),
        'fileName': target_path.name,
        'trackNames': track_names,
        'sourceNotes': source_notes,
        'outputNotes': output_notes,
        'lineCount': line_count,
        'verified': verified,
        'sizeBytes': target_path.stat().st_size,
        'sha256': file_hash(target_path),
    }, item_warnings


def _handle_convert(payload: dict[str, Any]) -> dict[str, Any]:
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

    if use_hf or source_format == 'vprx':
        project = _load_high_fidelity_project(
            source_path, source_format, include_pitch=(options['pitch_mode'] == 'keep'),
            audio_dir=(Path(payload['output_dir']) if source_format == 'vprx'
                       and options['include_instrumental'] and target_spec.supports_instrumental else None),
        )
        reader_engine = 'vwa_high_fidelity'
    else:
        in_converter = _get_converter(source_format)
        project = _load_with_converter(in_converter, source_path, source_format)
        if options['pitch_mode'] == 'keep':
            _normalize_project_pitch(project, source_format=source_format)
        reader_engine = 'libresvip'

    if source_format == 'ustx' and target_format == 'vsqx':
        from vwa.formats.project_exports import read_english_ustx_lyrics

        # LibreSVIP collapses +2 and + to the same marker on import. Restore
        # identities from raw USTX so the VSQX policy (or raw mode) can decide.
        from libresvip.plugins.ustx.options import InputOptions
        input_options = InputOptions.model_validate(_build_input_options('ustx'))
        ignored_lyrics = frozenset(input_options.breath_lyrics.split() + input_options.silence_lyrics.split())
        read_english_ustx_lyrics(source_path, project, ignored_lyrics=ignored_lyrics)

    if source_format == 'mid' and target_format == 'svp' and options['lyric_mode'] == 'adapt':
        from vwa.formats.project_exports import adapt_midi_svp_lyrics
        project = adapt_midi_svp_lyrics(project)

    all_vocals = [t for t in project.track_list if isinstance(t, SingingTrack)]
    all_insts = [t for t in project.track_list if isinstance(t, InstrumentalTrack)]
    chosen_vocals = [t for i, t in enumerate(all_vocals) if i in selected_vocal_indices]
    if not chosen_vocals:
        raise ValueError('源工程中未找到选中的人声轨。')

    language = _detect_language(chosen_vocals)
    inst_tracks = all_insts if (options['include_instrumental'] and target_spec.supports_instrumental) else []

    results = []
    warnings: list[str] = []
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
            expected_source_notes=exp_total,
        )
        results.append(row)
        for w in warns:
            if w not in warnings:
                warnings.append(w)

    # Honest preserved vs omitted summary
    preserved: list[str] = ['速度表与拍号']
    if target_spec.group == 'lyrics':
        preserved.append('按音符时间轴对齐的歌词文本')
    else:
        preserved.append(f'所选 {len(chosen_vocals)} 条人声轨音符、时长与歌词')
        if options['pitch_mode'] == 'keep' and target_spec.supports_pitch:
            preserved.append('音高曲线（按目标格式坐标系换算）')
        if inst_tracks:
            preserved.append(f'{len(inst_tracks)} 条伴奏轨引用')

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

    if not all(r['verified'] for r in results):
        warnings.append('部分输出文件的回读音符数与源轨道存在差异（可能因目标格式合并/截断重叠音符），请在目标软件中复核。')

    return {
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
