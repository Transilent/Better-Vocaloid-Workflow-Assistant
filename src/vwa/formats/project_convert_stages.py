"""Source-format converters, loaders, and declarative conversion stage dispatch.

Kept strictly Qt-free and acyclic (never imports project_convert_worker).
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
import re
from typing import Any, Callable

from vwa.app.common import file_hash
from vwa.formats.conversion_registry import CONVERTER_REGISTRY, converter_class
from vwa.formats.project_convert_compat import (
    _acep_tempo_ticks_to_secs,
    _extract_acep_track_pitch,
    detect_ust_encoding,
)

_SV_QUARTER = 705_600_000
_TICK_FACTOR = _SV_QUARTER // 480

_SVIP3_INVALID = '无法读取有效的 X Studio 3 工程，请选择原始 .svip3 文件。'
_SVIP3_REBUILD_LIMIT = 'SVIP3 跨格式仅迁移可见唱音和时间轴；请保留含原生参数、片段配置和伴奏的原工程。'

_CCS_FLOAT_PARTITION_RE = re.compile(
    r'(<(?:SongEditor|TalkEditor)\b[^>]*\bPartition=")(\d+\.\d+)(")'
)
_CCS_TIMING_UNSUPPORTED = 'CCS 含不同步的歌唱轨时间轴、非小节边界拍号或无法无损转换的时钟；请保留完整工程。'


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
        from libresvip.model.base import InstrumentalTrack, SingingTrack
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
                meters.extend(TimeSignature(bar_index=bar - measure_prefix, numerator=n, denominator=d)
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


def _get_converter(fmt: str):
    if fmt == 'mid':
        return _MidiConverter
    if fmt == 'vsqx':
        return _VsqxConverter
    if fmt == 'svip':
        return _LegacySvipConverter
    if fmt not in CONVERTER_REGISTRY:
        raise ValueError(f'未知格式插件：{fmt}')
    return converter_class(fmt)


def _build_input_options(fmt: str, path: Path | None = None) -> dict[str, Any]:
    if fmt == 'ustx':
        return {'import_pitch': True, 'import_instrumental_track': True, 'plus_handling_mode': 'polysyllabic'}
    if fmt == 'mid':
        return {'import_lyrics': True, 'lyric_encoding': 'utf-8', 'multi_channel': 'split'}
    if fmt == 'ust':
        enc = detect_ust_encoding(path) if path is not None else 'utf-8'
        return {'import_pitch': True, 'encoding': enc}
    return {}


def _load_svip3(path, *, expected_sha=None):
    from collections import Counter
    from libresvip.model.base import Project, SongTempo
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
    if any(not 0 < bpm <= 1000 or (i and tick <= tempos[i - 1][0])
           for i, (tick, bpm) in enumerate(tempos)):
        raise ValueError(_SVIP3_INVALID)
    for i, beat in enumerate(native.beat_list):
        if (beat.beat_size is None or not 1 <= beat.beat_size.numerator <= 255
                or beat.beat_size.denominator not in (1, 2, 4, 8, 16, 32, 64, 128)
                or (i and beat.pos <= native.beat_list[i - 1].pos)):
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
    project = Project(version=native.version, track_list=voices,
                      song_tempo_list=parser.song_tempo_list, time_signature_list=meters)
    return project, digest, len(raw), inventory, audio_tracks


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
    """Sanitize LibreSVIP-loaded pitch curves before dumping to another format."""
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


# ---------------------------------------------------------------------------
# Declarative source-format loading stages for _run_conversion
# ---------------------------------------------------------------------------

@dataclass
class SourceLoadContext:
    source_path: Path
    source_format: str
    target_format: str
    target_spec: Any
    options: dict[str, Any]
    payload: dict[str, Any]
    selected_vocal_indices: set[int]
    audio_dir: Path | None
    use_hf: bool
    load_with_converter: Callable
    load_ustx_source: Callable


@dataclass
class SourceLoadResult:
    project: Any
    reader_engine: str
    expected_list: list[int] | None = None
    svip3_inventory: list[dict[str, int]] | None = None
    ustx_voices: dict[int, Any] | None = None
    ustx_data: dict[str, Any] | None = None


def _stage_load_vpr(ctx: SourceLoadContext) -> SourceLoadResult:
    project = _VprConverter.load(ctx.source_path, _build_input_options('vpr'), audio_dir=ctx.audio_dir)
    if ctx.options['pitch_mode'] == 'keep':
        _normalize_project_pitch(project, source_format='vpr')
    return SourceLoadResult(project=project, reader_engine='vwa_vpr_archive')


def _stage_load_mid(ctx: SourceLoadContext) -> SourceLoadResult:
    project = _MidiConverter.load(ctx.source_path, {'source_midi_sha256': ctx.payload.get('source_midi_sha256')})
    return SourceLoadResult(project=project, reader_engine='mido')


def _stage_load_svip3(ctx: SourceLoadContext) -> SourceLoadResult:
    project, _, _, svip3_inventory, _ = _load_svip3(
        ctx.source_path, expected_sha=ctx.payload.get('source_svip3_sha256'),
    )
    return SourceLoadResult(
        project=project,
        reader_engine='libresvip_svip3_checked',
        svip3_inventory=svip3_inventory,
    )


def _stage_load_ccs(ctx: SourceLoadContext) -> SourceLoadResult:
    project, _, _ = _load_ccs(
        ctx.source_path,
        {
            **_build_input_options('ccs', ctx.source_path),
            'import_pitch': ctx.options['pitch_mode'] == 'keep' and ctx.target_spec.supports_pitch,
        },
        ctx.payload.get('source_ccs_sha256'),
    )
    return SourceLoadResult(project=project, reader_engine='libresvip_ccs_checked')


def _stage_load_ustx(ctx: SourceLoadContext) -> SourceLoadResult:
    project, ustx_voices, ustx_data = ctx.load_ustx_source(
        ctx.source_path,
        digest=ctx.payload.get('source_ustx_sha256'),
        include_pitch=ctx.options['pitch_mode'] == 'keep' and ctx.target_spec.supports_pitch,
        include_audio=ctx.options['include_instrumental'] and ctx.target_spec.supports_instrumental,
    )
    if ctx.options['pitch_mode'] == 'keep' and ctx.target_spec.supports_pitch:
        _normalize_project_pitch(project, source_format='ustx')
    return SourceLoadResult(
        project=project,
        reader_engine='libresvip_ustx_checked',
        ustx_voices=ustx_voices,
        ustx_data=ustx_data,
    )


def _stage_load_musicxml(ctx: SourceLoadContext) -> SourceLoadResult:
    from xml.etree.ElementTree import ElementTree
    from libresvip.model.base import SingingTrack, SongTempo
    from vwa.app.vwa_io import resilient_tempdir
    from vwa.formats.musicxml_io import bridge_score, read_score_document

    document = read_score_document(ctx.source_path)
    bridge_used = False
    tempos = None
    try:
        _, tempos = bridge_score(document.root, repair_cursor=True)
        bridge_used = True
    except ValueError:
        bridge_used = False
    with resilient_tempdir(prefix='vwa-musicxml-') as tmp:
        snapshot = tmp / 'score.musicxml'
        ElementTree(document.root).write(snapshot, encoding='utf-8', xml_declaration=True)
        project = _get_converter(ctx.source_format).load(snapshot, {
            **_build_input_options(ctx.source_format, ctx.source_path),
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
    expected_list = [len(tracks[i].note_list) for i in sorted(ctx.selected_vocal_indices) if i < len(tracks)]
    return SourceLoadResult(
        project=project,
        reader_engine='libresvip_musicxml_checked' if bridge_used else 'libresvip_musicxml_direct',
        expected_list=expected_list,
    )


def _stage_load_high_fidelity(ctx: SourceLoadContext) -> SourceLoadResult:
    project = _load_high_fidelity_project(
        ctx.source_path,
        ctx.source_format,
        include_pitch=(ctx.options['pitch_mode'] == 'keep'),
        audio_dir=ctx.audio_dir if ctx.source_format == 'vprx' else None,
    )
    return SourceLoadResult(project=project, reader_engine='vwa_high_fidelity')


def _stage_load_default(ctx: SourceLoadContext) -> SourceLoadResult:
    in_converter = _get_converter(ctx.source_format)
    project = ctx.load_with_converter(in_converter, ctx.source_path, ctx.source_format)
    if ctx.options['pitch_mode'] == 'keep':
        _normalize_project_pitch(project, source_format=ctx.source_format)
    return SourceLoadResult(project=project, reader_engine='libresvip')


SOURCE_LOAD_HANDLERS: dict[str, Callable[[SourceLoadContext], SourceLoadResult]] = {
    'vpr': _stage_load_vpr,
    'mid': _stage_load_mid,
    'svip3': _stage_load_svip3,
    'ccs': _stage_load_ccs,
    'ustx': _stage_load_ustx,
    'musicxml': _stage_load_musicxml,
    'vprx': _stage_load_high_fidelity,
}


def load_conversion_source(ctx: SourceLoadContext) -> SourceLoadResult:
    """Dispatch source-project loading via the declarative SOURCE_LOAD_HANDLERS table."""
    handler = SOURCE_LOAD_HANDLERS.get(ctx.source_format)
    if handler is not None:
        return handler(ctx)
    if ctx.use_hf:
        return _stage_load_high_fidelity(ctx)
    return _stage_load_default(ctx)
