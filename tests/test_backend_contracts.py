"""Backend contracts regression tests."""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, closing, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT), str(ROOT / 'tests')]


class MixdownContracts(unittest.TestCase):
    RATE = 48000

    @classmethod
    def setUpClass(cls):
        from vwa.mixdown.mixdown_native_core import mixdown_core_available, resolve_mixdown_backend

        ffmpeg = (os.environ.get('VWA_TEST_FFMPEG') or os.environ.get('VWA_MIXDOWN_FFMPEG')
                  or shutil.which('ffmpeg') or ROOT / 'dependencies/ffmpeg/ffmpeg.exe')
        cls.ffmpeg = Path(ffmpeg).resolve()
        if not cls.ffmpeg.is_file():
            raise unittest.SkipTest('Full mixdown contract requires FFmpeg')
        portable = cls.ffmpeg.parents[2] if len(cls.ffmpeg.parents) > 2 else ROOT
        cls.native = portable / 'components/native-audio/vwa_native_output.dll'
        if not mixdown_core_available(root=ROOT):
            raise unittest.SkipTest('Full mixdown contract requires MIT vwa_mixdown_core.dll')
        cls.effects_backend, cls.backend_name = resolve_mixdown_backend(root=ROOT)
        import numpy as np

        cls.np = np

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.cache = self.root / 'cache'

    def request(self, mode):
        import wave

        np = self.np
        frames = 96000
        t = np.arange(frames, dtype=np.float64) / self.RATE
        tracks = []
        for index in range(4):
            path = self.root / f'source-{index}.wav'
            signal = (.17 * np.sin(2 * np.pi * (197 + 47 * index) * t)
                      + .045 * np.sin(2 * np.pi * (1437 + 233 * index) * t))
            signal *= .65 + .35 * np.cos(2 * np.pi * (3 + index) * t)
            with wave.open(str(path), 'wb') as wav:
                wav.setparams((1, 2, self.RATE, 0, 'NONE', 'not compressed'))
                wav.writeframes(np.rint(signal * 32767).astype('<i2').tobytes())
            tracks.append(dict(path=str(path), gain_db=-3. - index,
                               pan=.2 * index - .3, offset_seconds=index * .003, reverb_send=.5))
        counts = {'single': 1, 'multi': 3, 'room': 2}
        request = dict(vocals=tracks[:counts[mode]], output_path=str(self.root / 'output.wav'),
                       width=1.1, compression_strength=.6, instrumental_db=-10.,
                       eq_low_cut_hz=0., eq_presence_db=0., eq_bands=self.eq(2.),
                       reverb_enabled=mode == 'room', reverb_mix=.23,
                       reverb_profile='natural', reverb_predelay_ms=13.)
        if mode == 'multi':
            request['instrumental_path'] = tracks[3]['path']
        if mode == 'room':
            tracks[1]['track_fx'] = dict(compression=True, gate=-48., room='small', wet=.25,
                                       decay=.52, predelay=9., lowCut=130., highCut=7300.)
        return request

    @staticmethod
    def eq(gain):
        return [dict(type='bell', freq_hz=347., gain_db=gain, q=.8, enabled=True)]

    def graph(self, request, cache_dir=None, *, ffmpeg=None):
        from vwa.mixdown.graph_engine import MixGraph

        return MixGraph(request, cache_dir or self.cache, ffmpeg=ffmpeg or self.ffmpeg,
                        pedalboard=self.effects_backend, measure_reverb=False)

    def test_export_block_sizes_and_pre_wave_golden_pcm(self):
        np = self.np
        for mode in ('single', 'multi', 'room'):
            with self.subTest(mode=mode):
                request = self.request(mode)
                renders = []
                for block_frames in (8192, 512, 8192):
                    with closing(self.graph(request)) as graph:
                        self.assertEqual(graph.effects_backend, 'native')
                        renders.append(np.concatenate([
                            graph.render_block(block_frames, capture_telemetry=False)
                            for _ in range(8192 // block_frames)
                        ]))
                whole, split, repeat = renders
                self.assertLessEqual(float(np.max(np.abs(whole - split))), 1e-6)
                self.assertEqual(hashlib.sha256(whole.tobytes()).digest(),
                                 hashlib.sha256(repeat.tobytes()).digest())
                self.assertGreater(float(np.max(np.abs(whole))), 1e-3)
                with closing(self.graph(request)) as graph:
                    graph.seek(52000)
                    after_seek = graph.render_block(8192, capture_telemetry=False)
                    graph.seek(52000)
                    chunks = [graph.render_block(512, capture_telemetry=False) for _ in range(16)]
                    self.assertLessEqual(float(np.max(np.abs(after_seek - np.concatenate(chunks)))), 1e-6)

    def test_prewarms_only_the_changed_slot_and_crossfades(self):
        np = self.np
        request = self.request('room')
        with closing(self.graph(request)) as graph, closing(self.graph(request)) as reference:
            bus, previous = graph._pre, reference._pre
            bus.seek(80000)
            previous.seek(80000)
            plugins = {key: slot.plugin for key, slot in bus._slots.items()}
            reverb = bus._reverb_stage
            self.assertIsNotNone(reverb)
            self.assertIsNotNone(plugins[1, 'track_room'])
            self.assertIsNotNone(plugins[1, 'compressor'])
            initial_count = bus.effect_rebuild_count
            initial_slots = bus.slot_rebuild_count

            edit = copy.deepcopy(request)
            edit['vocals'][0]['eq_bands'] = self.eq(8.)
            read_track = bus._read_track_block

            def read_off_lock(*args):
                self.assertFalse(bus._lock._is_owned())
                return read_track(*args)

            with mock.patch.object(bus, '_read_track_block', side_effect=read_off_lock) as reads:
                plan = bus.prepare_parameters(edit)
            self.assertEqual(set(plan.slots), {(0, 'eq')})
            self.assertEqual(plan.warmup_frames, 8640)
            self.assertTrue(reads.call_args_list)
            for args, _ in reads.call_args_list:
                self.assertNotIn(args[0], bus._handles)
                self.assertTrue(args[0].closed)
                self.assertEqual(args[1].path, Path(edit['vocals'][0]['path']))
            with mock.patch.object(bus, '_warm_slots', side_effect=AssertionError('warmup held the audio lock')):
                start = time.perf_counter()
                bus.apply_parameters(plan)
                self.assertLess(time.perf_counter() - start, .05)
            self.assertEqual(bus.slot_rebuild_count, initial_slots + 1)
            self.assertEqual(bus.effect_rebuild_count, initial_count + 1)
            self.assertIs(bus._reverb_stage, reverb)
            for key, plugin in plugins.items():
                with self.subTest(slot=key):
                    if key == (0, 'eq'):
                        self.assertIsNot(bus._slots[key].plugin, plugin)
                    else:
                        self.assertIs(bus._slots[key].plugin, plugin)
            self.assertEqual(len(bus._slot_fade), 240)
            left = bus.render_without_telemetry(128)
            old = previous.render_without_telemetry(128)
            np.testing.assert_array_equal(left[0], old[0])
            self.assertEqual(bus._slot_transitions[0, 'eq'].frames_done, 128)
            bus.render_without_telemetry(128)
            self.assertFalse(bus._slot_transitions)
            edit['vocals'][0].update(gain_db=-7., pan=.25, mute=True, reverb_send=.2)
            edit['vocals'][1]['solo'] = True
            edit.update(reverb_mix=.5, width=.7)
            bus.set_parameters(edit)
            self.assertEqual(bus.effect_rebuild_count, initial_count + 1)
            self.assertEqual(bus.slot_rebuild_count, initial_slots + 1)
            self.assertIs(bus._reverb_stage, reverb)

    def test_stale_and_drifted_plans_recover_without_rebuilding_other_slots(self):
        request = self.request('room')
        with closing(self.graph(request)) as graph:
            bus = graph._pre
            bus.seek(80000)
            bus_reverb = bus._reverb_stage
            unchanged = bus.prepare_parameters(request)
            edit = copy.deepcopy(request)
            edit['vocals'][0]['eq_bands'] = self.eq(8.)
            plan = bus.prepare_parameters(edit)
            bus.render_without_telemetry(4096)
            bus.apply_parameters(plan)
            self.assertEqual(bus.last_warmup['strategy'], 'fallback_slot_history')
            self.assertEqual(bus.last_warmup['warmup_frames'], 8640)
            rebuilt = bus.slot_rebuild_count
            bus.apply_parameters(unchanged)
            self.assertEqual(bus.last_warmup['strategy'], 'fallback_slot_history')
            self.assertEqual(bus.slot_rebuild_count, rebuilt + 1)
            self.assertIs(bus._reverb_stage, bus_reverb)

    def test_deesser_and_reverb_use_their_own_warmup_budgets(self):
        request = self.request('room')
        with closing(self.graph(request)) as graph:
            bus = graph._pre
            bus.seek(80000)
            self.assertEqual(bus.last_warmup['warmup_frames'], 72000)
            reverb = bus._reverb_stage

            request['vocals'][0]['deess_strength'] = .35
            plan = bus.prepare_parameters(request)
            self.assertEqual(set(plan.slots), {(0, 'deesser')})
            self.assertEqual(plan.warmup_frames, 21600)
            bus.apply_parameters(plan)

            request['vocals'][1]['track_fx']['decay'] = .31
            plan = bus.prepare_parameters(request)
            self.assertEqual(set(plan.slots), {(1, 'track_room')})
            self.assertEqual(plan.warmup_frames, 72000)
            bus.apply_parameters(plan)
            self.assertIs(bus._reverb_stage, reverb)

            request['reverb_profile'] = 'wide'
            plan = bus.prepare_parameters(request)
            self.assertEqual(set(plan.slots), {(-1, 'bus_reverb')})
            self.assertEqual(plan.warmup_frames, 72000)
            bus.apply_parameters(plan)
            self.assertIsNot(bus._reverb_stage, reverb)

    def test_realtime_service_keeps_native_null_ring_fed_during_eq_drag(self):
        if not self.native.is_file():
            self.skipTest('Native null audio output DLL is required for the realtime device contract')
        from tests.factories import wait_state
        from vwa.mixdown.mixdown_native_output import NativeOutput
        from vwa.mixdown.mixdown_realtime_service import _RealtimeWorkerServer
        from vwa.mixdown.mixdown_realtime_session import RealtimeAuditionSession

        request = self.request('room')
        outputs, events = [], []

        def output_factory(graph, _spec):
            def open_output():
                output = NativeOutput(self.native, sample_rate=graph.sample_rate, channels=graph.channels,
                                      mode='null', capacity_frames=4096, period_frames=256)
                outputs.append(output)
                return output
            return open_output

        def create_session(graph, output, *, block_frames, silent):
            return RealtimeAuditionSession(graph, output, block_frames=block_frames, silent=silent,
                                           target_queue_frames=3072, numpy=self.np)

        stop = threading.Event()
        server = _RealtimeWorkerServer(
            graph_factory=self.graph, session_factory=create_session, output_factory_factory=output_factory,
            ffmpeg_resolver=lambda: self.ffmpeg, event_sink=events.append, silent_probe=True,
        )
        server.start()
        consumer = None
        consumer_errors = []
        generation = 'wave3-drag'
        try:
            server.handle_command(dict(cmd='open', request_id=generation, request=request,
                                       cache_dir=str(self.cache), dll_path=str(self.native),
                                       position_ms=700., autoplay=True, volume=72))

            def consume():
                try:
                    while not stop.wait(256 / self.RATE):
                        outputs[0].pull(256)
                except Exception as error:
                    consumer_errors.append(error)

            ready = wait_state(events, generation, lambda row: row.get('state') == 'playing')
            consumer = threading.Thread(target=consume)
            consumer.start()
            initial = ready['native']['underrun_frames']
            self.assertEqual(initial, 0)
            for revision in range(10):
                request['vocals'][0]['eq_bands'] = self.eq(3. + revision / 3.)
                control_id = f'eq-{revision}'
                server.handle_command(dict(cmd='parameters', request_id=generation,
                                           control_id=control_id, request=request))
                state = wait_state(events, generation, lambda row: row.get('parameter_control_id') == control_id)
                self.assertLess(state['parameter_processing_ms'], 50.)
                self.assertEqual(state['native']['underrun_frames'], initial)
            self.assertGreater(state['media_frame'], ready['media_frame'])
            self.assertFalse(consumer_errors)
            self.assertFalse([event for event in events if event['type'] == 'error'])
        finally:
            stop.set()
            if consumer is not None:
                consumer.join(timeout=2.)
            server._request_stop()
            server._worker_thread.join(timeout=5.)
            server._ticker_thread.join(timeout=2.)


class FormatContracts(unittest.TestCase):
    BLICK = 705600000 // 480
    NOTES = ((0, 240, 60, 'la'), (240, 480, 62, 'mi'), (480, 960, 64, 'so'))
    TEMPOS = ((0, 120.), (480, 100.))

    def canonical_score(self):
        from vwa.formats import svp_adapter
        from vwa.formats.score_ir import ScoreProject

        return ScoreProject.from_native({
            'version': 122,
            'time': {'tempo': [{'position': tick * self.BLICK, 'bpm': bpm} for tick, bpm in self.TEMPOS]},
            'tracks': [{'name': 'Lead', 'mainRef': {'isInstrumental': False, 'blickOffset': 0}, 'mainGroup': {
                'notes': [svp_adapter.score_note(start * self.BLICK, (end - start) * self.BLICK, pitch, lyric)
                          for start, end, pitch, lyric in self.NOTES],
            }}],
        }, 'svp', svp_adapter)

    def check_score(self, score):
        self.assertEqual(len(score.tracks), 1)
        notes = tuple((note.start_tick // self.BLICK, note.end_tick // self.BLICK, note.pitch, note.lyric)
                      for note in score.tracks[0].notes)
        self.assertEqual(notes, self.NOTES)
        for note, (start, end, _, _) in zip(score.tracks[0].notes, self.NOTES, strict=True):
            self.assertEqual((note.start_tick, note.end_tick), (start * self.BLICK, end * self.BLICK))
        tempos = tuple((tick // self.BLICK, bpm) for tick, bpm in score.tempo_map)
        self.assertEqual(tempos, self.TEMPOS)

    def test_native_score_adapters_round_trip(self):
        from vwa.formats import acep_adapter, vpr_adapter
        from vwa.formats.project_io import native_adapter, read_source

        canonical = self.canonical_score()
        self.check_score(canonical)
        notes = [(note.start_tick // self.BLICK, (note.end_tick - note.start_tick) // self.BLICK,
                  int(note.pitch), note.lyric) for note in canonical.tracks[0].notes]
        tempos = [(tick // self.BLICK, bpm) for tick, bpm in canonical.tempo_map]

        vsqx_notes = ''.join(f'<note><t>{tick}</t><dur>{length}</dur><n>{pitch}</n>'
                             f'<v>64</v><y>{lyric}</y><p>l a</p></note>'
                             for tick, length, pitch, lyric in notes)
        vsqx_tempos = ''.join(f'<tempo><t>{tick}</t><v>{round(bpm * 100)}</v></tempo>' for tick, bpm in tempos)
        vsqx = (
            '<vsq4 xmlns="http://www.yamaha.co.jp/vocaloid/schema/vsq4/">'
            f'<masterTrack><resolution>480</resolution><preMeasure>0</preMeasure>{vsqx_tempos}</masterTrack>'
            f'<vsTrack><tNo>0</tNo><name>Lead</name><vsPart><t>0</t><playTime>960</playTime>{vsqx_notes}'
            '</vsPart></vsTrack></vsq4>'
        )
        documents = {
            'svp': canonical.geometry[0],
            'ustx': {'ustx_version': '0.6', 'resolution': 480, 'tracks': [{'track_name': 'Lead'}],
                     'tempos': [{'position': tick, 'bpm': bpm} for tick, bpm in tempos],
                     'voice_parts': [{'track_no': 0, 'position': 0,
                                      'notes': [native_adapter('ustx').score_note(*note) for note in notes]}]},
            'vsqx': {'xml': vsqx},
            'acep': {'container': 'acep-plain', 'project': {
                'version': 9, 'beatsPerBar': 4, 'tempos': [{'position': tick, 'bpm': bpm} for tick, bpm in tempos],
                'tracks': [{'type': 'sing', 'name': 'Lead', 'patterns': [{
                    'pos': 0, 'dur': 960, 'notes': [acep_adapter.score_note(*note) for note in notes],
                }]}],
            }},
        }
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            home = Path(tmp)
            for fmt, document in documents.items():
                with self.subTest(format=fmt):
                    adapter = native_adapter(fmt)
                    first, second = home / f'first.{fmt}', home / f'second.{fmt}'
                    original = b'{"version":122}' if fmt == 'svp' else b''
                    first.write_bytes(adapter.encode(document, original))
                    parsed = read_source(first)
                    self.check_score(parsed.score)
                    payload = copy.deepcopy(parsed.data)
                    if fmt == 'svp':
                        payload['tracks'][0]['name'] = 'Second write'
                    elif fmt == 'ustx':
                        payload['name'] = 'Second write'
                    second.write_bytes(adapter.encode(payload, first.read_bytes()))
                    self.check_score(read_source(second).score)

            first, second = home / 'first.vpr', home / 'second.vpr'
            vpr = {
                'version': {'major': 5, 'minor': 0, 'revision': 0},
                'masterTrack': {'tempo': {'events': [{'pos': tick, 'value': round(bpm * 100)}
                                                     for tick, bpm in tempos]}},
                'tracks': [{'type': 0, 'name': 'Lead', 'parts': [{
                    'pos': 0, 'duration': 960, 'notes': [vpr_adapter.score_note(*note, 1, 'l a') for note in notes],
                }]}],
            }
            with ZipFile(first, 'w') as archive:
                archive.writestr('Project/sequence.json', json.dumps(vpr))
            parsed = read_source(first)
            self.check_score(parsed.score)
            edited = copy.deepcopy(parsed.data)
            edited['tracks'][0]['name'] = 'Second write'
            with second.open('w+b') as target:
                receipt = vpr_adapter.write_candidate(first, target, edited, parsed.data, cancel=lambda: None)
            self.assertFalse(receipt['copied_archive_bytes'])
            self.check_score(read_source(second).score)

    def test_midi_and_musicxml_round_trip(self):
        import mido

        from vwa.formats import midi_io, musicxml_io
        from vwa.formats.project_score_reader import read_score

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            midi = midi_io.new_midi(ticks_per_beat=480)
            tempo_track = midi.add_track()
            last = 0
            for tick, bpm in self.TEMPOS:
                tempo_track.append(mido.MetaMessage('set_tempo', tempo=mido.bpm2tempo(bpm), time=tick - last))
                last = tick
            vocal = midi.add_track()
            last = 0
            for start, end, pitch, lyric in self.NOTES:
                vocal.extend([mido.MetaMessage('lyrics', text=lyric, time=start - last),
                              mido.Message('note_on', note=pitch, velocity=64),
                              mido.Message('note_off', note=pitch, time=end - start)])
                last = end
            for index in range(2):
                path = root / f'score-{index}.mid'
                midi_io.write_midi(midi, path)
                midi = midi_io.read_midi(path)
                score = read_score(path)
                self.assertEqual(tuple((note['onset_tick'], note['end_tick'], note['pitch'], note['lyric'])
                                       for note in score['notes']), self.NOTES)
                self.assertEqual(tuple((row['tick'], row['bpm']) for row in score['timing']['tempo_events']),
                                 self.TEMPOS)

            notes = []
            for (start, end, _, lyric), step in zip(self.NOTES, 'CDE', strict=True):
                if start in dict(self.TEMPOS):
                    notes.append(f'<direction><sound tempo="{dict(self.TEMPOS)[start]}"/></direction>')
                notes.append(f'<note><pitch><step>{step}</step><octave>4</octave></pitch>'
                             f'<duration>{end - start}</duration><lyric><text>{lyric}</text></lyric></note>')
            xml = ('<score-partwise><part-list><score-part id="P1"><part-name>Lead</part-name></score-part>'
                   '</part-list><part id="P1"><measure number="1"><attributes><divisions>480</divisions>'
                   f'</attributes>{"".join(notes)}</measure></part></score-partwise>').encode()
            for index in range(2):
                path = root / f'score-{index}.musicxml'
                path.write_bytes(xml)
                document = musicxml_io.read_score_document(path)
                rows, tempos = musicxml_io.bridge_score(document.root)
                lyrics = [note.findtext('lyric/text') for note in document.root.findall('.//note')]
                self.assertEqual(tuple((start, start + length, pitch, lyric)
                                       for (start, length, pitch), lyric in zip(rows[0], lyrics, strict=True)),
                                 self.NOTES)
                self.assertEqual(tuple(tempos), self.TEMPOS)
                xml = ElementTree.tostring(document.root, encoding='utf-8', xml_declaration=True)


class ConfigContracts(unittest.TestCase):
    def test_malformed_json_and_non_object_roots_recover(self):
        from vwa.app.vwa_config import CONFIG_SCHEMA_VERSION, load_validated_config, validate_and_migrate

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            for index, raw in enumerate(('{broken', '[]', '123', 'null', '""')):
                with self.subTest(raw=raw):
                    folder = root / str(index)
                    folder.mkdir()
                    (folder / 'config.json').write_text(raw, encoding='utf-8')
                    clean, warnings = load_validated_config(folder)
                    self.assertEqual(clean['schema_version'], CONFIG_SCHEMA_VERSION)
                    self.assertTrue(any('config_root_invalid' in warning for warning in warnings))
                    self.assertEqual(any('config_parse_error' in warning for warning in warnings), index == 0)
                    self.assertEqual(clean, validate_and_migrate(clean)[0])

    def test_migration_is_idempotent_and_preserves_legacy_and_extension_fields(self):
        from vwa.app import vwa_config as config

        self.assertEqual(len(config._ALIASES), len(set(config._ALIASES.values())))
        self.assertNotIn('chorus_pitch_engine', config._ALIASES)
        self.assertNotIn('chorus_pitch_engine', config._SECTIONS['hardware'])
        self.assertNotIn('chorus_pitch_engine', config.validate_and_migrate({})[0]['hardware'])
        for version in range(1, 5):
            for invalid in (-1, 10**400, float('nan'), float('inf'), float('-inf')):
                with self.subTest(version=version, invalid=invalid):
                    raw = {
                        'schema_version': version, 'chorus_pitch_engine': 'legacy-flat',
                        'hardware': {'chorus_pitch_engine': 'legacy-nested', 'custom_driver': True},
                        'user_extension': {'arbitrary': [1, 'custom', None]},
                        'network_proxy_url': 'http://old.example:8080',
                        'proxy_url': 'http://new.example:8080',
                        'download_workers': invalid, 'mdx_overlap': invalid, 'ui_scale': invalid,
                    }
                    clean, warnings, migrated = config.validate_and_migrate(raw)
                    self.assertEqual(clean['schema_version'], 4)
                    self.assertEqual(migrated, version < 4)
                    self.assertEqual(clean['user_extension'], raw['user_extension'])
                    self.assertEqual(clean['hardware']['custom_driver'], True)
                    self.assertEqual(clean['chorus_pitch_engine'], 'legacy-flat')
                    self.assertEqual(clean['hardware']['chorus_pitch_engine'], 'legacy-nested')
                    self.assertEqual(clean['proxy_url'], raw['proxy_url'])
                    self.assertEqual(clean['network_proxy_url'], clean['network_storage']['proxy_url'])
                    self.assertEqual(clean['download_workers'], config.CONFIG_DEFAULTS['download_workers'])
                    self.assertEqual(clean['mdx_overlap'], .5)
                    self.assertEqual(clean['ui_scale'], 100)
                    self.assertTrue(any('config_invalid_mdx_overlap' in warning for warning in warnings))
                    self.assertEqual(config.validate_and_migrate(clean), (clean, [], False))


class PreparationContracts(unittest.TestCase):
    def test_cancel_and_pause_checkpoints_persist_terminal_state_and_remove_markers(self):
        from vwa.app.vwa_io import PausedError
        from vwa.preparation import artifact_cache, pipeline
        from vwa.state import progress_state, project_state, task_contract

        real_check = pipeline.cancelled
        token = 'a' * 32
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, ExitStack() as stack:
            root = Path(tmp)
            stack.enter_context(redirect_stdout(StringIO()))
            stack.enter_context(mock.patch.dict(os.environ, {'VWA_RUN_CANCEL_TOKEN': token}))
            stack.enter_context(mock.patch.object(pipeline, 'load_preparation_request',
                                                  return_value={'tools': {}, 'voice_mode': 'single'}))
            stack.enter_context(mock.patch.object(pipeline, 'resolve_tools', return_value=dict.fromkeys(
                ('python', 'ffmpeg', 'vocal2midi', 'mdx_model', 'mdx_metadata'), sys.executable)))
            stack.enter_context(mock.patch.object(pipeline, 'validate_dependencies'))
            stack.enter_context(mock.patch.object(pipeline, 'requirements', return_value=['unused.wav']))
            stack.enter_context(mock.patch('vwa.app.dependency_profiles.task_features'))
            stack.enter_context(mock.patch.object(artifact_cache, 'receipt', return_value={}))
            stack.enter_context(mock.patch.object(progress_state, 'publish'))
            for name in ('read', 'begin_stage', 'index_stage', 'fail_stage', 'reconcile'):
                stack.enter_context(mock.patch.object(task_contract, name))

            def work(job, _request):
                pipeline.cancelled(job)

            steps = [(key, title, work) for key, title, _ in pipeline.STEPS]
            last = steps[-1][0]
            stack.enter_context(mock.patch.object(pipeline, 'planned_steps', return_value=(steps, last, last)))
            for state, marker, exception in (('cancelled', 'cancel', InterruptedError), ('paused', 'pause', PausedError)):
                for stage, (key, _, _) in enumerate(steps):
                    for edge, label in enumerate(('before', 'within', 'after')):
                        with self.subTest(state=state, stage=key, checkpoint=label):
                            job = root / f'{marker}-{stage}-{edge}'
                            job.mkdir()
                            trigger = stage * 3 + edge
                            reached = 0

                            def checkpoint(directory):
                                nonlocal reached
                                if reached == trigger:
                                    (directory / f'.{marker}-{token}.flag').touch()
                                reached += 1
                                real_check(directory)

                            with mock.patch.object(pipeline, 'cancelled', side_effect=checkpoint):
                                with self.assertRaises(exception) as caught:
                                    pipeline.run(job)
                            self.assertIs(type(caught.exception), exception)
                            self.assertEqual(reached, trigger + 1)
                            status = json.loads((job / 'status.json').read_bytes())
                            self.assertEqual(status['state'], state)
                            self.assertEqual(project_state.read_preparation_status(job)['state'], state)
                            for previous, _, _ in steps[:stage]:
                                self.assertEqual(status['steps'][previous]['state'], 'done')
                            if label == 'within':
                                self.assertEqual(status['steps'][key]['state'], state)
                            if label == 'after':
                                self.assertEqual(status['steps'][key]['state'], 'done')
                            for pattern in ('.cancel-*.flag', '.pause-*.flag'):
                                self.assertFalse(list(job.glob(pattern)))


class PackagingContracts(unittest.TestCase):
    def test_portable_bytecode_inventory_and_runtime_relocation(self):
        from tools import build_portable as portable, verify_packaging_safety as safety

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            (root / 'src').mkdir()
            (root / 'dependencies').mkdir()
            (root / 'dependencies/manifest.json').write_text('{}', encoding='utf-8')
            shutil.copyfile(ROOT / 'src/launch.py', root / 'src/launch.py')
            (root / 'src/wave3_cache_probe.py').write_text('VALUE = 3\n', encoding='utf-8')
            sources = {name: name for name in ('src/launch.py', 'src/wave3_cache_probe.py')}
            full = root / 'VWA-Windows-x64.zip'
            seeded = root / 'seeded' / full.name
            seeded.parent.mkdir()
            with (mock.patch.object(portable, 'ROOT', root),
                  mock.patch.object(portable, '_require_packaging_safety'),
                  mock.patch.object(portable, '_quick_runtime_files', return_value={}),
                  mock.patch.object(portable, 'package_selection', return_value=(sources, {}, [])),
                  mock.patch.object(portable, '_desktop_identity', return_value=None),
                  mock.patch('tools.verify_source_layout.verify'),
                  redirect_stdout(StringIO())):
                portable.build(full, root, precompile_pycache=True)
                portable.update_from_zip(seeded, full, precompile_pycache=True)
            for package in (full, seeded):
                with self.subTest(package=package), ZipFile(package) as archive:
                    layout, entries = safety.read_archive(archive)
                    inventory = archive.read(layout + '/release-inventory.json')
                    data = json.loads(inventory)
                    self.assertEqual(inventory, json.dumps(data, separators=(',', ':'), ensure_ascii=False).encode())
                    self.assertLess(len(inventory), len(json.dumps(data, indent=2, ensure_ascii=False).encode()))
                    cache_names = [name for name in entries if name.startswith('cache/pycache/')]
                    self.assertEqual({portable.portable_bytecode_source(name) for name in cache_names}, set(sources))
                    self.assertFalse(any(name.endswith('.pyc') for name in entries if name.startswith('src/')))
                    archive.extractall(root / 'relocated')
            self.assertFalse(list((root / 'src').rglob('*.pyc')))
            restored = root / 'relocated/VWA'
            program = (
                'import importlib.machinery, importlib.util, runpy, sys\n'
                'from pathlib import Path\n'
                'home = Path(sys.argv[1])\n'
                'sys.pycache_prefix = str(home / "cache/pycache")\n'
                'launch = runpy.run_path(str(home / "src/launch.py"))\n'
                'sys.dont_write_bytecode = False\n'
                'launch["_activate_portable_bytecode"]()\n'
                'def reject_compilation(*args):\n'
                '    raise AssertionError("portable seed missed the relocated cache path")\n'
                'importlib.machinery.SourceFileLoader.source_to_code = reject_compilation\n'
                'import wave3_cache_probe\n'
                'assert wave3_cache_probe.VALUE == 3\n'
                'assert Path(wave3_cache_probe.__cached__).is_file()\n'
            )
            completed = subprocess.run([sys.executable, '-B', '-c', program, str(restored)],
                                       capture_output=True, text=True, timeout=15)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertFalse(list((restored / 'src').rglob('*.pyc')))


class ExceptionBoundaryContracts(unittest.TestCase):
    def test_base_exception_handlers_re_raise_control_flow(self):
        def check_body(handler):
            def visits(nodes, ordinary_only=False):
                for node in nodes:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        continue
                    if isinstance(node, ast.If):
                        # A guarded ordinary exception can be replaced by a
                        # domain error while control-flow exceptions propagate.
                        test = node.test
                        ordinary_branch = (
                            isinstance(test, ast.Call) and isinstance(test.func, ast.Name)
                            and test.func.id == 'isinstance' and len(test.args) == 2
                            and isinstance(test.args[0], ast.Name) and test.args[0].id == handler.name
                            and isinstance(test.args[1], ast.Name) and test.args[1].id == 'Exception'
                        )
                        if not visits(node.body, ordinary_only or ordinary_branch) or not visits(node.orelse, ordinary_only):
                            return False
                        continue
                    if isinstance(node, (ast.Return, ast.Break, ast.Continue)):
                        return False
                    if isinstance(node, ast.Raise) and node.exc is not None and not ordinary_only:
                        return False
                    if not visits(ast.iter_child_nodes(node), ordinary_only):
                        return False
                return True

            return (isinstance(handler.body[-1], ast.Raise) and handler.body[-1].exc is None
                    and visits(handler.body))

        violations = []
        for folder in (ROOT / 'src/vwa', ROOT / 'tools'):
            for path in folder.rglob('*.py'):
                tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ExceptHandler):
                        catches_base = node.type is None or any(
                            isinstance(part, ast.Name) and part.id == 'BaseException'
                            or isinstance(part, ast.Attribute) and part.attr == 'BaseException'
                            for part in ast.walk(node.type)
                        )
                        if catches_base and not check_body(node):
                            violations.append(f'{path.relative_to(ROOT)}:{node.lineno}')
        self.assertEqual(violations, [])


import sqlite3


if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from vwa.analysis import audio_primitives
from vwa.app import cache_manager, component_engine, error_recovery, runtime_deps, vwa_errors, vwa_schemas
from vwa.formats import midi_bridge, score_model
from vwa.state import preset_sqlite_store, project_state, task_contract
from vwa.tuning import curve_follow


class Wave3BPrimitivesErrorsAndCacheTest(unittest.TestCase):
    def test_vwa_error_bridges_error_recovery_and_dynamic_telemetry_allowlist(self):
        err = vwa_errors.VwaError(
            "gpu_oom",
            "显存不足，请切换 CPU 重试。",
            {"device": "dml"},
            title="显存不足",
            stage="separate",
            action="cpu",
        )
        explained = error_recovery.explain(err)
        self.assertEqual(explained["code"], "gpu_oom")
        self.assertEqual(explained["action"], "cpu")
        self.assertEqual(explained["title"], "显存不足")

        allowlist = vwa_errors.dynamic_telemetry_allowlist(root=ROOT)
        self.assertIn("roformer_onnx", allowlist)
        self.assertIn("component:chinese", allowlist)
        clean = vwa_errors.sanitize_telemetry_payload(
            {"stage": "mixdown", "roformer_onnx": "ready", "secret_user_path": "C:/Users/secret"},
            root=ROOT,
        )
        self.assertIn("stage", clean)
        self.assertIn("roformer_onnx", clean)
        self.assertNotIn("secret_user_path", clean)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            handler = vwa_errors.configure_rotating_file_handler(Path(tmp) / "logs" / "vwa.log")
            try:
                self.assertEqual(handler.backupCount, vwa_errors.DEFAULT_LOG_BACKUP_COUNT)
            finally:
                handler.close()

    def test_cache_manager_enforces_ttl_and_lru_and_respects_protected(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            mgr = cache_manager.CacheManager(data_root=tmp)
            ns = mgr.namespace_dir("analysis")
            ns.mkdir(parents=True, exist_ok=True)
            now = time.time()

            old_file = ns / "expired.npz"
            mid_file = ns / "mid.npz"
            new_file = ns / "fresh.npz"
            lock_file = ns / "active.lock"
            for p, size, age in (
                (old_file, 1000, 40 * 86400),
                (mid_file, 1000, 100),
                (new_file, 1000, 10),
                (lock_file, 16, 40 * 86400),
            ):
                p.write_bytes(b"x" * size)
                os.utime(p, (now - age, now - age))

            report = mgr.enforce("analysis", now=now, max_bytes=1200, max_age_seconds=30 * 86400)
            self.assertFalse(old_file.exists(), "TTL expired file must be evicted")
            self.assertFalse(mid_file.exists(), "Oldest LRU file must be evicted to meet quota")
            self.assertTrue(new_file.exists(), "Newest file should remain within budget")
            self.assertTrue(lock_file.exists(), "Active .lock sidecar must never be evicted")
            self.assertEqual(report["removed_files"], 2)

    def test_audio_primitives_and_curve_follow_mixed_list_tuple(self):
        self.assertAlmostEqual(audio_primitives.midi_to_hz(69.0), 440.0, places=6)
        self.assertAlmostEqual(audio_primitives.hz_to_midi(440.0), 69.0, places=6)
        self.assertAlmostEqual(audio_primitives.hz_to_midi(audio_primitives.midi_to_hz(60.5)), 60.5, places=6)

        # Regression test for launcher.log bug: mixed list/tuple points in follow_points
        pts = [[0.0, 1.0], (10.0, 2.0), [5.0, 1.5]]
        res = curve_follow.follow_points(pts, [])
        self.assertEqual(res, [(0.0, 1.0), (5.0, 1.5), (10.0, 2.0)])


class Wave3BSchemasSqliteAndSingleLockTest(unittest.TestCase):
    def test_pydantic_v2_config_and_create_job_spec(self):
        if not runtime_deps.runtime_dependency_report(root=ROOT)["pydantic_v2_available"]:
            self.skipTest("Pydantic v2 export runtime unavailable in minimal CI")
        cfg = vwa_schemas.validate_config_model({
            "schema_version": 4,
            "general": {"language": "ja", "ui_scale": 1.25},
            "future_unknown_flag": True,
        })
        self.assertEqual(cfg["general"]["language"], "ja")
        self.assertTrue(cfg["future_unknown_flag"], "Unknown future keys must be preserved")

        schema = vwa_schemas.export_config_json_schema()
        self.assertIn("properties", schema)
        self.assertIn("general", schema["properties"])
        example = vwa_schemas.export_config_example()
        self.assertEqual(example["schema_version"], 4)

        spec = vwa_schemas.build_create_job_spec(source="BV1xx411c7mD", language="yue", midi_steps=24)
        self.assertEqual(spec.language, "yue")
        self.assertEqual(spec.midi_steps, 24)
        with self.assertRaises(Exception):
            vwa_schemas.build_create_job_spec(unknown_field_xyz=1)

    def test_preset_sqlite_store_wal_and_lossless_migration(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            legacy_entries = [
                {
                    "id": "user.vocal-bright",
                    "version": "1.0.0",
                    "type": "mixdown",
                    "name": "清亮人声",
                    "alias": "bright",
                    "sha256": "a" * 64,
                    "tags": ["pop", "vocal"],
                },
                {
                    "id": "user.tuning-soft",
                    "version": "1.2.0",
                    "type": "tuning",
                    "name": "柔和调音",
                    "alias": "soft",
                    "sha256": "b" * 64,
                    "tags": ["ballad"],
                },
            ]
            (root / "library.json").write_text(json.dumps({"entries": legacy_entries}), encoding="utf-8")

            store = preset_sqlite_store.PresetSqliteStore(root)
            mig = store.ensure_migrated_from_legacy_json()
            self.assertTrue(mig["migrated"])
            self.assertEqual(mig["count"], 2)
            # Idempotent second call
            mig2 = store.ensure_migrated_from_legacy_json()
            self.assertFalse(mig2["migrated"])
            self.assertEqual(mig2["reason"], "already_migrated")

            # Verify WAL journal mode
            conn = sqlite3.connect(str(store.db_path))
            try:
                mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
                self.assertEqual(str(mode).lower(), "wal")
            finally:
                conn.close()

            self.assertEqual(len(store.list_entries(kind="mixdown")), 1)
            self.assertEqual(len(store.list_entries(query="ballad")), 1)
            self.assertEqual(store.get_entry("user.vocal-bright", "1.0.0")["name"], "清亮人声")
            self.assertTrue(store.delete_entry("user.vocal-bright", "1.0.0"))
            self.assertEqual(store.count(), 1)

    def test_single_reentrant_job_state_lock_unifies_project_and_contract(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / "song-1"
            job.mkdir()
            # Nested project_state + task_contract locking on the same thread must NOT deadlock
            with project_state.job_state_lock(job):
                with task_contract._locked(job):
                    self.assertTrue((job / "project.vwa.json.lock").is_file())
                    self.assertFalse((job / "contract.lock").exists(), "Legacy separate contract.lock must not be created")


class Wave3BComponentEngineAndScoreIRTest(unittest.TestCase):
    def test_component_catalog_pydantic_validation_and_strategy_mapping(self):
        if not runtime_deps.runtime_dependency_report(root=ROOT)["pydantic_v2_available"]:
            self.skipTest("Pydantic v2 export runtime unavailable in minimal CI")
        cat = component_engine.load_component_catalog(root=ROOT)
        self.assertEqual(len(cat.components), 18)
        self.assertEqual(cat.components["builtin"].strategy, "repair_archive")
        self.assertEqual(cat.components["chinese"].strategy, "raw_files")
        self.assertEqual(cat.components["jizura_pv"].strategy, "raw_files")
        self.assertEqual(cat.components["pv_jianying"].strategy, "raw_files")
        self.assertEqual(cat.components["pv_midivisualizer"].strategy, "raw_files")
        self.assertEqual(cat.components["roformer"].strategy, "wheel_venv")
        self.assertNotIn("pedalboard", cat.components)

    def test_score_ir_pydantic_roundtrip_and_conversion_service(self):
        if not runtime_deps.runtime_dependency_report(root=ROOT)["pydantic_v2_available"]:
            self.skipTest("Pydantic v2 export runtime unavailable in minimal CI")
        proj = score_model.score_project_from_notes(
            [
                {"start_tick": 0, "duration_tick": 480, "pitch": 60, "lyric": "la"},
                {"start_tick": 480, "duration_tick": 480, "pitch": 64, "lyric": "mi"},
            ],
            title="Demo",
            source_format="svp",
        )
        self.assertEqual(proj.total_notes(), 2)
        dumped = proj.model_dump_json()
        restored = score_model.score_project_from_json(dumped)
        self.assertEqual(restored.tracks[0].notes[1].lyric, "mi")
        self.assertEqual(score_model.spec_for_format_id("svp").short_label, "SVP")
        self.assertEqual(score_model.spec_for_path("song.ustx").id, "ustx")
        with self.assertRaises(Exception):
            score_model.score_project_from_dict({
                "tracks": [{"notes": [{"start_tick": 0, "duration_tick": 480, "pitch": 200}]}]
            })

    def test_midi_bridge_configparser_qsettings_reader(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            ini = Path(tmp) / "vocal2midi.ini"
            ini.write_text("device=cuda\nLanguage=zh\n[Other]\nignored=1\n", encoding="utf-8")
            parsed = midi_bridge._read_qsettings_ini(ini)
            self.assertEqual(parsed["device"], "cuda")
            self.assertEqual(parsed["Language"], "zh")
            self.assertNotIn("ignored", parsed)


if __name__ == '__main__':
    unittest.main()
