"""Isolated subprocess worker for project format inspection & conversion.

Runs outside the Qt GUI process so importing LibreSVIP never slows cold startup
or mutates process-wide YAML / plugin state in the desktop application.
"""
from __future__ import annotations

if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import hashlib
import json
import math
from pathlib import Path
import re
import sys
import traceback
from typing import Any


from vwa.app.common import DATA_ROOT, ROOT, file_hash
from vwa.formats.conversion_registry import CONVERTER_REGISTRY, SPECS_BY_ID, converter_class
from vwa.formats.project_convert_compat import (
    _acep_tempo_ticks_to_secs,
    _extract_acep_track_pitch,
    extract_ufdata_pitch_from_curve,
    build_ufdata_from_acep,
    detect_tracks_language as _detect_language,
    detect_ust_encoding,
    friendly_project_error,
    normalize_ufdata_pitch,
    patch_ustx_masked_curve,
    prepare_ccs_project,
    prepare_diffsinger_project,
    strip_extended_prefix,
    verify_ufdata_pitch_output,
    vsqx_english_dict_available,
)


_SV_QUARTER = 705_600_000
_TICK_FACTOR = _SV_QUARTER // 480


def _bootstrap_libresvip(*, protect_svp=False):
    from vwa.formats.libresvip_compat import bootstrap_libresvip

    return bootstrap_libresvip(root=ROOT, data_root=DATA_ROOT, protect_svp=protect_svp)


class _MidiConverter:
    """Translate between mido events and the worker's LibreSVIP project model."""

    @staticmethod
    def load(path, options):
        from libresvip.model.base import Note, Project, SingingTrack, SongTempo, TimeSignature
        from vwa.formats.project_score_reader import _midi_score, _parse_midi

        parsed = _parse_midi(path.read_bytes(), str(path))
        expected = options.get('source_midi_sha256')
        if expected and parsed.source_sha256 != expected:
            raise ValueError('MIDI 源文件已更改，请重新载入后转换。')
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
            key = note['track_index']
            tracks.setdefault(key, []).append(Note(start_pos=start, length=max(1, end - start),
                                                   key_number=note['pitch'], lyric=note['lyric'] or 'a'))
        voices = [SingingTrack(title=parsed.tracks[index].name or f'轨道 {index + 1}', note_list=notes)
                  for index, notes in sorted(tracks.items())]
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


class _VprConverter:
    @staticmethod
    def load(path, options, *, audio_dir=None):
        from libresvip.model.base import InstrumentalTrack
        from libresvip.plugins.vpr.model import VocaloidProject
        from libresvip.plugins.vpr.options import InputOptions
        from libresvip.plugins.vpr.vpr_parser import VocaloidParser
        from vwa.formats import vpr_adapter
        from vwa.formats.vprx_adapter import extract_wav

        data = vpr_adapter.read(path)
        # Resolve Yamaha's effective tempo (global, if enabled) before plugin
        # pitch math runs. Do not let LibreSVIP extract into the source directory.
        data['masterTrack']['tempo']['events'] = [
            {'pos': row['position'] // _TICK_FACTOR, 'value': round(row['bpm'] * 100, 6)}
            for row in vpr_adapter._tempo(data)
        ]
        model = VocaloidProject.model_validate(data)
        parser_options = InputOptions.model_validate({**options, 'import_instrumental_track': audio_dir is not None})
        project = VocaloidParser(parser_options, path).parse_project(model)
        from libresvip.model.base import SingingTrack

        native = vpr_adapter.Layout(data)
        native_voices = [row for row in native.tracks if not row.instrumental]
        imported = [row for row in project.track_list if isinstance(row, SingingTrack)]
        if not imported and native_voices:
            raise ValueError('VPR 的演唱片段无法解析，未生成文件。')
        if audio_dir is not None:
            entries = [(i, j, clip['wav']) for i, track in enumerate(data['tracks']) if track.get('type') == 1
                       for j, clip in enumerate(track.get('parts', ())) if clip.get('wav') is not None]
            sha = file_hash(path) if entries else None
            wav_tracks = [row for row in project.track_list if isinstance(row, InstrumentalTrack)]
            for row, (i, j, wav) in zip(wav_tracks, entries, strict=True):
                row.audio_file_path = str(extract_wav(path, wav.get('processedName') or wav.get('name'), audio_dir, sha, i, j))
        return project

    @staticmethod
    def dump(path, project, options):
        from vwa.formats.vprx_adapter import VprxConverter
        VprxConverter.dump(path, project, options, version=5)


class _VsqxConverter:
    @staticmethod
    def load(path, options):
        from libresvip.model.base import TimeSignature
        from libresvip.plugins.vsqx.vsqx_converter import VsqxConverter, VsqxParser, XmlParser
        from vwa.formats.vocaloid_pitch import pre_measure_ticks

        class BoundedMeterParser(VsqxParser):
            def parse_time_signatures(self, time_signatures, measure_prefix):
                signatures = sorted((row.pos_mes, row.nume, row.denomi) for row in time_signatures)
                prefix = pre_measure_ticks(signatures, 480, measure_prefix)
                effective = next(((n, d) for bar, n, d in reversed(signatures) if bar <= measure_prefix), (4, 4))
                meters = [TimeSignature(bar_index=0, numerator=effective[0], denominator=effective[1])]
                meters.extend(TimeSignature(bar_index=bar-measure_prefix, numerator=n, denominator=d)
                              for bar, n, d in signatures if bar > measure_prefix)
                self.first_bar_length = round(meters[0].bar_length())
                return prefix, meters

        if path.stat().st_size > 64 * 1024**2:
            raise ValueError('VSQX 工程超过 64 MiB。')
        model = XmlParser().from_bytes(path.read_bytes())
        orig_res = int(getattr(model.master_track, 'resolution', 480) or 480)
        if orig_res <= 0:
            raise ValueError('VSQX 节拍分辨率无效。')
        scale = 480.0 / orig_res if orig_res != 480 else 1.0
        if orig_res != 480:
            model.master_track.resolution = 480
            for tempo in getattr(model.master_track, 'tempo', ()) or ():
                if getattr(tempo, 'pos_tick', None) is not None:
                    tempo.pos_tick = round(tempo.pos_tick * scale)
            for track in getattr(model, 'vs_track', ()) or ():
                for part in getattr(track, 'vs_part', ()) or ():
                    if getattr(part, 'pos_tick', None) is not None:
                        part.pos_tick = round(part.pos_tick * scale)
                    if getattr(part, 'play_time', None) is not None:
                        part.play_time = max(1, round(part.play_time * scale))
                    for note in getattr(part, 'note', ()) or ():
                        if getattr(note, 'pos_tick', None) is not None:
                            note.pos_tick = round(note.pos_tick * scale)
                        if getattr(note, 'dur_tick', None) is not None:
                            note.dur_tick = max(1, round(note.dur_tick * scale))
                    for ctrl in getattr(part, 'm_ctrl', ()) or ():
                        if getattr(ctrl, 'pos_tick', None) is not None:
                            ctrl.pos_tick = round(ctrl.pos_tick * scale)
        return BoundedMeterParser(VsqxConverter.input_option_cls.model_validate(options), path).parse_project(model)

    @staticmethod
    def dump(path, project, options):
        converter_class('vsqx').dump(path, project, options)


class _LegacySvipConverter:
    """Keep legacy binary SVIP's volume and breath channels independent."""

    @staticmethod
    def load(path, options):
        from libresvip.plugins.svip.binsvip_parser import BinarySvipParser
        from libresvip.plugins.svip.msnrbf.svip_reader import SvipReader
        from libresvip.plugins.svip.options import InputOptions

        class Parser(BinarySvipParser):
            def parse_params(self, track):
                # The bundled parser mistakenly writes volume into params.breath.
                # Run all other channel mappings upstream with that branch disabled.
                without_volume = self.options.model_copy(update={'import_volume': False})
                params = BinarySvipParser(without_volume).parse_params(track)
                if self.options.import_volume and track.edited_volume_line is not None:
                    params.volume = self.parse_param_curve(track.edited_volume_line)
                return params

        with SvipReader() as reader:
            version, native = reader.read(path)
            return Parser(InputOptions.model_validate(options)).parse_project(version, native)

    @staticmethod
    def dump(path, project, options):
        from vwa.formats.libresvip_compat import apply_svip_compat_patches

        apply_svip_compat_patches()
        converter_class('svip').dump(path, project, options)


_SVIP3_INVALID = '无法读取有效的 X Studio 3 工程，请选择原始 .svip3 文件。'
_SVIP3_REBUILD_LIMIT = 'SVIP3 跨格式仅迁移可见唱音和时间轴；请保留含原生参数、片段配置和伴奏的原工程。'


def _load_svip3(path, *, expected_sha=None):
    from collections import Counter
    from libresvip.model.base import SongTempo
    from libresvip.plugins.svip3.constants import TYPE_URL_BASE, Svip3TrackType
    from libresvip.plugins.svip3.model import Svip3Project, Svip3SingingTrack
    from libresvip.plugins.svip3.options import InputOptions
    from libresvip.plugins.svip3.svip3_parser import Svip3Parser

    limit = 64 * 1024**2
    with path.open('rb') as file:
        raw = file.read(limit + 1)
    digest = hashlib.sha256(raw).hexdigest()
    if not 0 < len(raw) <= limit:
        raise ValueError(_SVIP3_INVALID)
    try:
        native = Svip3Project.from_binary(raw)
    except Exception as exc:
        raise ValueError(_SVIP3_INVALID) from exc
    if (not re.fullmatch(r'3\.\d+\.\d+', str(native.version or ''))
            or not native.beat_list or not native.tempo_list
            or native.beat_list[0].pos != 0 or native.tempo_list[0].pos != 0):
        raise ValueError(_SVIP3_INVALID)
    tempos = [(t.pos, t.tempo / 100) for t in native.tempo_list]
    if any(not 0 < bpm <= 1000 or (i and tick <= tempos[i-1][0])
           for i, (tick, bpm) in enumerate(tempos)):
        raise ValueError(_SVIP3_INVALID)
    for i, beat in enumerate(native.beat_list):
        if (beat.beat_size is None or not 1 <= beat.beat_size.numerator <= 255
                or beat.beat_size.denominator not in (1, 2, 4, 8, 16, 32, 64, 128)
                or (i and beat.pos <= native.beat_list[i-1].pos)):
            raise ValueError(_SVIP3_INVALID)

    tracks, expected, inventory = [], [], []
    audio_tracks = 0
    for envelope in native.track_list:
        if envelope.type_url == TYPE_URL_BASE + Svip3TrackType.AUDIO_TRACK:
            audio_tracks += 1
        if envelope.type_url != TYPE_URL_BASE + Svip3TrackType.SINGING_TRACK:
            continue
        try:
            track = Svip3SingingTrack.from_binary(envelope.value)
        except Exception as exc:
            raise ValueError(_SVIP3_INVALID) from exc
        tracks.append(track)
        rows = Counter()
        profile = Counter()
        for part in track.pattern_list:
            for note in part.note_list:
                if note.width_pos <= 0 or not 0 <= note.key_index <= 127:
                    raise ValueError(_SVIP3_INVALID)
                if part.is_mute:
                    profile['muted'] += 1
                elif (note.start_pos < part.play_pos or
                      note.start_pos + note.width_pos > part.play_pos + part.play_dur):
                    profile['trimmed'] += 1
                elif note.lyric == '-':
                    profile['rests'] += 1
                else:
                    rows[(note.start_pos + part.real_pos, note.width_pos, note.key_index, note.lyric)] += 1
            for attr in ('edited_pitch_line', 'edited_volume_line', 'edited_power_line',
                         'edited_ap_coef_line', 'edited_energy_value_line', 'edited_spec_trans_coef_line'):
                profile[attr] += len(getattr(part, attr))
        expected.append(rows)
        inventory.append(dict(profile))
        # Only modify the temporary projection. Never serialize this object as a native copy.
        track.pattern_list[:] = [p for p in track.pattern_list if not p.is_mute]
        for part in track.pattern_list:
            part.note_list[:] = [n for n in part.note_list if n.lyric != '-']

    if not tracks:
        raise ValueError(_SVIP3_INVALID)
    parser = Svip3Parser(InputOptions(import_pitch=False, import_instrumental_track=False))
    meters = parser.parse_time_signatures(native.beat_list)
    parser.first_bar_length = int(meters[0].bar_length())
    parser.song_tempo_list = [SongTempo(position=tick, bpm=bpm) for tick, bpm in tempos]
    voices = [parser.parse_singing_track(track) for track in tracks]
    if not any(v.note_list for v in voices) and any(expected):
        raise ValueError('SVIP3 的唱音为空，未生成转换文件。')
    for voice in voices:
        voice.note_list.sort(key=lambda note: (note.start_pos, note.key_number, note.length))
    from libresvip.model.base import Project
    project = Project(version=native.version, track_list=voices,
                      song_tempo_list=parser.song_tempo_list, time_signature_list=meters)
    return project, digest, len(raw), inventory, audio_tracks


def _verify_legacy_svip_channels(path, draft):
    from libresvip.model.base import SingingTrack
    from libresvip.plugins.svip.msnrbf.svip_reader import SvipReader
    from libresvip.plugins.svip.msnrbf.xstudio_models import XSSingingTrack
    from vwa.formats.libresvip_compat import svip_continuation_marker

    # Read the two raw fields separately. A symmetrical import/export bug
    # cannot accidentally pass this check through the common curve parser.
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
                # Add only the two implicit zero edges that the binary writer supplies.
                if not expected or expected[0][0] > left:
                    expected.insert(0, (left, 0))
                if expected[-1][0] < right:
                    expected.append((right, 0))
                if actual != expected:
                    raise ValueError(error)


def _get_converter(fmt: str):

    if fmt == "mid":
        return _MidiConverter
    if fmt == 'vsqx':
        return _VsqxConverter
    if fmt == 'svip':
        return _LegacySvipConverter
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
            ('energy', 'volume', lambda v: round((v - 1) * 1000)),
            ('breathiness', 'breath', lambda v: round((v - 1) * (1250 if v < 1 else 1000 / 1.5))),
            ('gender', 'gender', lambda v: round(v * -1000.0)),
            ('tension', 'strength', lambda v: round((v - 1) * (1000 / .3 if v < 1 else 2000))),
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
            curves = _collect(curve_data, fmt, part_obj) if (include_pitch and fmt != 'acep' and part_obj is not None) else ()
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
            elif part_obj is not None:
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
        pitch_curve = _build_libresvip_pitch_curve(pitch_by_tick, first_bar_tick)
        if fmt == 'acep' and include_pitch and notes_out:
            # Decode once per track with the same cropping, VUV and Hermite
            # rules as native UFData, including explicit sub-60-tick gaps.
            from libresvip.model.base import Point
            ace_track = snapshot.data['project']['tracks'][row.index]
            curve = _extract_acep_track_pitch(
                ace_track, _acep_tempo_ticks_to_secs([(t.position, t.bpm) for t in tempos]))
            if curve:
                points = [Point.start_point(-100)]
                left = notes_out[0].start_pos
                right = max(note.end_pos for note in notes_out)
                for tick, value in zip(curve['ticks'], curve['values']):
                    if not left <= tick <= right and value is not None:
                        continue
                    if value is None:
                        if points[-1].y != -100:
                            points.append(Point(points[-1].x, -100))
                        continue
                    if points[-1].y == -100:
                        points.append(Point(tick + first_bar_tick, -100))
                    points.append(Point(tick + first_bar_tick, round(value * 100)))
                if points[-1].y != -100:
                    points.append(Point(points[-1].x, -100))
                points.append(Point.end_point(-100))
                pitch_curve.points.root = points
        params = Params(
            pitch=pitch_curve,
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
            elif current and source_format != 'ufdata' and x - current[-1][0] > 60:
                runs.append(current)
                current = [(x, y)]
            else:
                current.append((x, y))
        if current:
            runs.append(current)
        clean_runs = [run for run in runs if len(run) >= 2 or source_format == 'ufdata']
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

    from libresvip.core.time_sync import TimeSynchronizer
    from libresvip.model.base import SongTempo

    tempos = sorted(project.song_tempo_list or [SongTempo()], key=lambda t: t.position)
    max_tick = 0
    for track in project.track_list:
        if isinstance(track, SingingTrack):
            for note in track.note_list:
                end = int(note.start_pos) + int(note.length)
                if end > max_tick:
                    max_tick = end
    return round(TimeSynchronizer(tempos).get_actual_secs_from_ticks(max_tick), 2)


_CCS_FLOAT_PARTITION_RE = re.compile(
    r'(<(?:SongEditor|TalkEditor)\b[^>]*\bPartition=")(\d+\.\d+)(")'
)


_CCS_TIMING_UNSUPPORTED = 'CCS 含不同步的歌唱轨时间轴、非小节边界拍号或无法无损转换的时钟；请保留完整工程。'
_CCS_OUTPUT_MISMATCH = 'CCS 转换成品的音符、时间、拍号或速度回读不符，未写出文件。'


def _ccs_tick(clock):
    if not isinstance(clock, (int, float)) or isinstance(clock, bool) or clock < 0:
        raise ValueError(_CCS_TIMING_UNSUPPORTED)
    return int(round(clock / 2))


def _ccs_song_clock(song):
    from fractions import Fraction

    def add(table, position, value):
        table[position] = value

    bpm = {}
    for node in song.tempo.sound if song.tempo is not None else ():
        if node.tempo is None or not 0 < float(node.tempo) <= 1000:
            continue
        add(bpm, _ccs_tick(node.clock), float(node.tempo))
    bpm.setdefault(0, 120.0)

    signatures = {}
    for node in song.beat.time if song.beat is not None else ():
        if not 1 <= (node.beats or 0) <= 255 or node.beat_type not in (1, 2, 4, 8, 16, 32, 64, 128):
            continue
        add(signatures, _ccs_tick(node.clock), (node.beats, node.beat_type))
    signatures.setdefault(0, (4, 4))
    meters = []
    last_tick = bar = 0
    previous = None
    for tick, current in sorted(signatures.items()):
        if previous is not None:
            step = Fraction((tick - last_tick) * previous[1], 1920 * previous[0])
            bar += max(1, round(float(step))) if step > 0 else 0
        if current != previous:
            meters.append((bar, *current))
        last_tick, previous = tick, current

    return sorted(bpm.items()), meters


def _load_ccs(path, opts, expected_sha=None):
    from libresvip.model.base import SingingTrack, SongTempo, TimeSignature
    from libresvip.model.point import Point
    from libresvip.plugins.ccs.cevio_converter import CeVIOCreativeStudioProject, CeVIOParser, ParserConfig, XmlParser
    from libresvip.plugins.ccs.model import CeVIOBeat, CeVIOSound, CeVIOTempo, CeVIOTime

    limit = 64 * 1024**2
    with path.open('rb') as fh:
        raw = fh.read(limit + 1)
    digest = hashlib.sha256(raw).hexdigest()
    if not 0 < len(raw) <= limit:
        raise ValueError('CCS 工程为空或超过 64 MiB。')

    parser = XmlParser(config=ParserConfig(fail_on_unknown_properties=False))
    try:
        source = parser.from_bytes(raw, CeVIOCreativeStudioProject)
    except Exception as exc:
        if 'partition' not in str(exc).lower():
            raise
        patched, count = _CCS_FLOAT_PARTITION_RE.subn(
            lambda m: f'{m.group(1)}{round(float(m.group(2)))}{m.group(3)}', raw.decode('utf-8-sig'))
        if not count:
            raise
        source = parser.from_bytes(patched.encode('utf-8'), CeVIOCreativeStudioProject)

    expected, global_clock = [], None
    unit_offsets: list[int] = []
    clock_mismatch = False
    for unit in source.sequence.scene.units.unit:
        if unit.category != 'SingerSong':
            continue
        if unit.song is None:
            continue
        offset_ticks = 0
        if unit.start_time is not None and getattr(unit.start_time, 'duration', 0):
            # Convert non-zero unit start_time offset to 480-PPQ ticks using primary BPM (or 120 BPM).
            base_bpm = global_clock[0][0][1] if global_clock else 120.0
            try:
                offset_sec = float(unit.start_time.duration)
                if abs(offset_sec) > 1e-6:
                    offset_ticks = max(0, round(offset_sec * base_bpm * 480.0 / 60.0))
            except (TypeError, ValueError):
                offset_ticks = 0
        unit_offsets.append(offset_ticks)
        song = unit.song
        clock = _ccs_song_clock(song)
        if global_clock is None:
            global_clock = clock
        elif clock != global_clock:
            clock_mismatch = True
        tempos, meters = global_clock
        # Give the plugin sorted clocks and explicit defaults for audio/pitch sync.
        song.tempo = CeVIOTempo(sound=[CeVIOSound(clock=tick * 2, tempo=bpm) for tick, bpm in tempos])
        tick, prev_bar, prev_n, prev_d = 0, 0, 4, 4
        time_nodes = []
        for bar, n, d in meters:
            tick += (bar - prev_bar) * (1920 * prev_n // prev_d)
            time_nodes.append(CeVIOTime(clock=tick * 2, beats=n, beat_type=d))
            prev_bar, prev_n, prev_d = bar, n, d
        song.beat = CeVIOBeat(time=time_nodes)

        notes = []
        for note in song.score.note:
            pitch = (note.pitch_octave + 1) * 12 + note.pitch_step if (
                note.pitch_octave is not None and note.pitch_step is not None) else -1
            start, duration = _ccs_tick(note.clock) + offset_ticks, max(1, _ccs_tick(note.duration))
            if 0 <= pitch <= 127:
                notes.append((start, duration, pitch))
        expected.append(sorted(notes))

    options = converter_class('ccs').input_option_cls.model_validate(opts)
    project = CeVIOParser(options).parse_project(source)
    if global_clock is None:
        return project, digest, len(raw)
    voices = [track for track in project.track_list if isinstance(track, SingingTrack)]
    if not any(v.note_list for v in voices) and any(expected):
        raise ValueError(_CCS_TIMING_UNSUPPORTED)

    tempos, meters = global_clock
    project.song_tempo_list = [SongTempo(position=tick, bpm=bpm) for tick, bpm in tempos]
    project.time_signature_list = [TimeSignature(bar_index=bar, numerator=n, denominator=d) for bar, n, d in meters]
    # LibreSVIP's CCS reader always emits pitch on a 1920-tick base.
    # The interchange model's pitch base is one actual first bar.
    shift = int(project.time_signature_list[0].bar_length()) - 1920
    for idx, voice in enumerate(voices):
        extra_offset = unit_offsets[idx] if idx < len(unit_offsets) else 0
        if extra_offset:
            for n in voice.note_list:
                n.start_pos += extra_offset
        voice.note_list.sort(key=lambda n: (n.start_pos, n.key_number, n.length))
        if shift or extra_offset:
            voice.edited_params.pitch.points.root = [
                Point(p.x + shift + extra_offset, p.y) if 0 <= p.x < Point.end_point().x else p
                for p in voice.edited_params.pitch.points.root
            ]
    if clock_mismatch:
        setattr(project, '_vwa_ccs_clock_warning', True)
    return project, digest, len(raw)


def _load_with_converter(converter, path: Path, fmt: str):
    opts = _build_input_options(fmt, path)
    if fmt == 'ufdata':
        from libresvip.model.base import ParamCurve, Point, Points
        from libresvip.plugins.ufdata.ufdata_converter import UFData, UFDataParser

        class ExchangeParser(UFDataParser):
            def parse_pitch(self, pitch, note_list, tick_prefix):
                if not pitch.is_absolute:
                    return super().parse_pitch(pitch, note_list, tick_prefix)
                # The bundled parser repeats the previous point on JSON null.
                # Preserve sparse held values and delimit each run explicitly.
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
        from libresvip.plugins.svp.synthv_studio_converter import SynthVStudioConverter, SVProject, SynthVParser
        from vwa.formats.svp_adapter import json_payload

        # Keep the original path in the parser so relative WAV refs still resolve.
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
        # UST encoding fallback: retry alternate encoding (UTF-8 <-> Shift-JIS) if decoding failed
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
        BLICK, Layout, USTX_BRIDGE_BREATH, USTX_BRIDGE_SILENCE, bridge_note_inventory,
    )

    snapshot = read_source(path)
    layout = Layout(snapshot.data)
    expected, _markers = bridge_note_inventory(snapshot.data)
    opts = OpenUtauConverter.input_option_cls.model_validate({
        **_build_input_options('ustx', path), 'import_pitch': include_pitch,
        'import_instrumental_track': include_audio, 'breath_lyrics': ' '.join(USTX_BRIDGE_BREATH),
        'silence_lyrics': ' '.join(USTX_BRIDGE_SILENCE),
    })
    # LibreSVIP 2.9.2 doesn't recognize the modern expression descriptor.
    # Downgrade only its in-memory projection; the native format keeps all masks.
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
    # LibreSVIP pads non-zero USTX tempo events with 1920 ticks for pitch
    # handling. The interchange score needs the actual song-time positions.
    project.song_tempo_list = [
        SongTempo(position=row['position'] // BLICK, bpm=row['bpm']) for row in layout.score['time']['tempo']
    ]
    project.time_signature_list = [
        TimeSignature(bar_index=row['index'], numerator=row['numerator'], denominator=row['denominator'])
        for row in layout.score['time']['meter']
    ] or [TimeSignature()]
    from vwa.formats.ustx_adapter import _native_curve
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


def _handle_inspect(payload: dict[str, Any]) -> dict[str, Any]:
    _bootstrap_libresvip()
    from libresvip.model.base import InstrumentalTrack, SingingTrack
    from vwa.formats.project_convert_service import SPECS_BY_ID, _format_meter_summary, _format_tempo_summary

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


_USTX_PARAMS = {'dyn': 'volume', 'brec': 'breath', 'tenc': 'strength'}


def _write_ustx_expressions(path, project):
    from vwa.formats.ustx_adapter import declare_reference_curve, encode, read

    from libresvip.model.base import SingingTrack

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
                value = max(-1., min(1., p.y / 1000))
                if abbr == 'dyn':
                    points[tick] = round(120 * value if value >= 0 else 200 * math.log10(max(.0631, 1 + value)))
                else:
                    points[tick] = round(100 * value)
            if points and any(points.values()):
                declare_reference_curve(data, abbr)
                xs = sorted(points)
                part.setdefault('curves', []).append({'abbr': abbr, 'xs': xs, 'ys': [points[x] for x in xs]})
                changed = True
    if changed:
        path.write_bytes(encode(data, raw))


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

    # Strip instrumental tracks if disabled or unsupported by target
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
                cues = score_cues(((n.start_pos * _TICK_FACTOR, (n.start_pos + n.length) * _TICK_FACTOR, n.lyric)
                                   for n in notes),
                                  clock.to_seconds, ignore_slurs=(options['lyric_mode'] == 'adapt'))
                pending.write_text(render(cues, target_format), encoding='utf-8', newline='\n')
            else:
                writer_input = draft
                if target_format in ('svp', 'ustx', 'ufdata') and draft.time_signature_list and draft.song_tempo_list:
                    # SynthVGenerator, UstxGenerator and UFDataGenerator all call
                    # skip_tempo_list(..., first_bar_tick) on write; pre-shift uniformly.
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

        # Apply VWA's proven post-dump fixes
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

        # Read-back verification before atomic commit (structural sanity + transparent diff warnings)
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
            # Use VWA's own lossless native layout reader so breath notes (`br`) are not
            # dropped by LibreSVIP's default SVP import filter during verification.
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
            # Single-track targets only keep the first vocal track if user didn't split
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


def _handle_convert(payload: dict[str, Any]) -> dict[str, Any]:
    if (payload['source_format'] in ('vpr', 'vprx') and payload['target_format'] in ('vpr', 'vprx', 'ccs')
            and payload['options']['include_instrumental']):
        # The destination embeds or transcodes its media. No need to
        # expose internal WAVs in the user's output folder, even on failures.
        from vwa.app.vwa_io import resilient_tempdir
        with resilient_tempdir(prefix='vwa-vocaloid-media-') as scratch:
            return _run_conversion(payload, draft_media_dir=scratch)
    return _run_conversion(payload)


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

    audio_dir = ((draft_media_dir if draft_media_dir is not None else (Path(payload['audio_dir']) if payload.get('audio_dir') else None))
                 if options['include_instrumental'] and target_spec.supports_instrumental else None)
    if source_format == 'vpr':
        project = _VprConverter.load(source_path, _build_input_options('vpr'), audio_dir=audio_dir)
        if options['pitch_mode'] == 'keep':
            _normalize_project_pitch(project, source_format='vpr')
        reader_engine = 'vwa_vpr_archive'
    elif source_format == 'mid':
        project = _MidiConverter.load(source_path, {'source_midi_sha256': payload.get('source_midi_sha256')})
        reader_engine = 'mido'
    elif source_format == 'svip3':
        project, _, _, svip3_inventory, _ = _load_svip3(source_path, expected_sha=payload.get('source_svip3_sha256'))
        reader_engine = 'libresvip_svip3_checked'
    elif source_format == 'ccs':
        project, _, _ = _load_ccs(source_path, {
            **_build_input_options('ccs', source_path),
            'import_pitch': options['pitch_mode'] == 'keep' and target_spec.supports_pitch,
        }, payload.get('source_ccs_sha256'))
        reader_engine = 'libresvip_ccs_checked'
    elif source_format == 'ustx':
        project, ustx_voices, ustx_data = _load_ustx_source(
            source_path, digest=payload.get('source_ustx_sha256'),
            include_pitch=options['pitch_mode'] == 'keep' and target_spec.supports_pitch,
            include_audio=options['include_instrumental'] and target_spec.supports_instrumental,
        )
        if options['pitch_mode'] == 'keep' and target_spec.supports_pitch:
            _normalize_project_pitch(project, source_format='ustx')
        reader_engine = 'libresvip_ustx_checked'
    elif source_format == 'musicxml':
        from vwa.app.vwa_io import resilient_tempdir
        from vwa.formats.musicxml_io import bridge_score, read_score_document
        from xml.etree.ElementTree import ElementTree
        from libresvip.model.base import SongTempo

        document = read_score_document(source_path)
        bridge_used = False
        score_notes, tempos = None, None
        try:
            score_notes, tempos = bridge_score(document.root, repair_cursor=True)
            bridge_used = True
        except ValueError:
            bridge_used = False
        # LibreSVIP always receives the XXE/zip-slip-validated score XML tree (never raw ZIP/DTD).
        with resilient_tempdir(prefix='vwa-musicxml-') as tmp:
            snapshot = tmp / 'score.musicxml'
            ElementTree(document.root).write(snapshot, encoding='utf-8', xml_declaration=True)
            project = _get_converter(source_format).load(snapshot, {
                **_build_input_options(source_format, source_path),
                'apply_fermata_stretch': False,
                'import_tempo': not bridge_used,
                'import_dynamics': False,
            })
        tracks = [t for t in project.track_list if isinstance(t, SingingTrack)]
        if bridge_used and tempos is not None:
            if not tempos or tempos[0][0] != 0:
                tempos.insert(0, (0, 120.0))
            project.song_tempo_list = [SongTempo(position=pos, bpm=bpm) for pos, bpm in tempos]
        elif not project.song_tempo_list:
            project.song_tempo_list = [SongTempo(position=0, bpm=120.0)]
        expected_list = [len(tracks[i].note_list) for i in sorted(selected_vocal_indices) if i < len(tracks)]
        reader_engine = 'libresvip_musicxml_checked' if bridge_used else 'libresvip_musicxml_direct'
    elif use_hf or source_format == 'vprx':
        project = _load_high_fidelity_project(
            source_path, source_format, include_pitch=(options['pitch_mode'] == 'keep'),
            audio_dir=audio_dir if source_format == 'vprx' else None,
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
        from vwa.formats.ustx_adapter import USTX_BRIDGE_BREATH, USTX_BRIDGE_SILENCE
        read_english_ustx_lyrics(source_path, project,
                                 ignored_lyrics=USTX_BRIDGE_BREATH + USTX_BRIDGE_SILENCE,
                                 source_data=ustx_data)

    if source_format == 'mid' and target_format == 'svp' and options['lyric_mode'] == 'adapt':
        from vwa.formats.project_exports import adapt_midi_svp_lyrics
        project = adapt_midi_svp_lyrics(project)

    all_vocals = [t for t in project.track_list if isinstance(t, SingingTrack)]
    all_insts = [t for t in project.track_list if isinstance(t, InstrumentalTrack)]
    if source_format == 'ustx':
        indices = payload.get('selected_ustx_track_indices') or []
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
