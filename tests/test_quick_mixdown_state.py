from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from vwa.mixdown.mixdown_workspace_state import (
    TELEMETRY_SCHEMA,
    MixdownWorkspaceState,
    classic_default_bands,
    compression_controls,
    default_bands,
    ease_spectrum_display,
    empty_gr_history,
    eq_curve,
    meters_from_telemetry,
    reverb_curve_from_telemetry,
    spectrum_from_telemetry,
    strength_for_compressor,
    telemetry_identity,
    update_gr_history,
)


class MixdownWorkspaceStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path.cwd() / 'tests')
        self.root = Path(self.temp.name)
        self.vocal = self.root / 'vocals.wav'
        self.backing = self.root / 'instrumental.wav'
        self.vocal.write_bytes(b'RIFF-vocal-fixture')
        self.backing.write_bytes(b'RIFF-backing-fixture')
        self.output = self.root / 'mix.wav'

    def tearDown(self):
        self.temp.cleanup()

    def make_state(self):
        state = MixdownWorkspaceState(self.output)
        state.set_source('vocal-1', self.vocal)
        state.set_source('instrumental', self.backing)
        return state

    def test_track_reverb_measures_selected_room_and_predelay(self):
        from unittest.mock import patch

        from vwa.mixdown.mixdown_bus import measure_track_reverb

        with patch('vwa.mixdown.mixdown_bus.load_pedalboard', return_value=None):
            short = measure_track_reverb('small', .35, 0., 20., 11000., 16000, self.root)
            long = measure_track_reverb('plate', .8, 25., 120., 5000., 16000, self.root)
            again = measure_track_reverb('plate', .8, 25., 120., 5000., 16000, self.root)
        curve = reverb_curve_from_telemetry({'reverb': {'kernel_edc': long}})
        self.assertGreater(len(curve), 20)
        self.assertEqual(curve[0]['db'], 0.)
        self.assertLess(curve[-1]['db'], -30.)
        self.assertNotEqual(short['edc_db'], long['edc_db'])
        self.assertTrue(again['cache_hit'])
        self.assertEqual(again['edc_db'], long['edc_db'])

    def test_gr_history_keeps_only_measured_peaks_and_resets_at_discontinuity(self):
        packet = {'schema': TELEMETRY_SCHEMA, 'status': 'ready', 'source': 'realtime_dsp',
                  'position_ms': 152, 'history_epoch': 3, 'parameter_revision': 4,
                  'dynamics': {'compressor': {'enabled': True, 'gr_db': 1.0, 'gr_peak_db': 5.0},
                               'limiter': {'gr_db': 2.0}}}
        history = update_gr_history(empty_gr_history(), packet)
        self.assertEqual(history['compressor'], [{'ms': 100, 'db': 5.0}])
        self.assertEqual(history['limiter'], [])
        self.assertIsNone(meters_from_telemetry(packet, [])['limiter_peak'])
        self.assertEqual(update_gr_history(history, {**packet, 'position_ms': 172}), history)
        next_frame = {**packet, 'position_ms': 240}
        self.assertEqual(len(update_gr_history(history, next_frame)['compressor']), 2)
        self.assertEqual(update_gr_history(history, {**next_frame, 'history_epoch': 4})['compressor'],
                         [{'ms': 200, 'db': 5.0}])
        bypass = {**next_frame, 'dynamics': {'compressor': {'enabled': False, 'gr_peak_db': 0}}}
        self.assertEqual(update_gr_history(history, bypass)['compressor'], [])
        self.assertFalse(meters_from_telemetry(bypass, [])['compressor_enabled'])
        self.assertEqual(update_gr_history(history, {'status': 'pending'}), empty_gr_history())

    def test_request_uses_real_track_and_processing_fields(self):
        state = self.make_state()
        state.set_track('vocal-1', 'gain', -2.5)
        state.set_track('vocal-1', 'send', 0.7)
        state.set_track('instrumental', 'gain', -1.0)
        state.set_option('compressionEnabled', True)
        state.set_option('compressionStrength', 0.4)
        request = state.request(self.root / 'preview.wav')
        self.assertEqual(request['vocals'][0]['gain_db'], -2.5)
        self.assertEqual(request['vocals'][0]['reverb_send'], 0.7)
        self.assertEqual(request['instrumental_db'], -1.0)
        self.assertGreater(request['compression_strength'], 0.0)
        self.assertEqual(request['output_path'], str((self.root / 'preview.wav').resolve()))
        key, fingerprint = state.source_key(), state.render_fingerprint()
        state.set_sample_rate(44100)
        self.assertEqual(state.view(can_export=True, can_register=False, can_play=True)['sampleRate'], 44100)
        self.assertEqual(state.source_key(), key)
        self.assertEqual(state.render_fingerprint(), fingerprint)

    def test_monitor_volume_is_attenuation_and_backing_has_no_send(self):
        state = self.make_state()
        fingerprint = state.render_fingerprint()
        state.set_option('masterGain', 6)
        self.assertEqual(state.master_gain, 0)
        state.set_option('masterGain', -6)
        self.assertEqual(state.master_gain, -6)
        self.assertEqual(state.render_fingerprint(), fingerprint)
        with self.assertRaisesRegex(ValueError, '仅作用于歌声轨'):
            state.set_track('instrumental', 'send', 0.5)
        self.assertEqual(state.render_fingerprint(), fingerprint)

    def test_pan_and_signed_vocal_position_are_applied_in_ab_and_invalidate_export(self):
        state = self.make_state()
        fingerprint = state.render_fingerprint()
        source = state.source_key()
        state.set_track('vocal-1', 'pan', -.42)
        state.set_track('vocal-1', 'offset', -.125)
        state.set_track('instrumental', 'pan', .28)
        for bypass in (False, True):
            request = state.request(self.output, bypass_processing=bypass)
            self.assertEqual(request['vocals'][0]['pan'], -.42)
            self.assertEqual(request['vocals'][0]['offset_seconds'], -.125)
            self.assertEqual(request['instrumental_pan'], .28)
        self.assertEqual(state.source_key(), source)
        self.assertNotEqual(state.render_fingerprint(), fingerprint)
        with self.assertRaisesRegex(ValueError, '伴奏提供时间基准'):
            state.set_track('instrumental', 'offset', .2)

    def test_classic_eq_width_preview_range_and_export_progress_are_editor_state(self):
        state = self.make_state()
        classic = classic_default_bands()
        self.assertEqual(state.bands[0]['freq_hz'], classic[0]['freq_hz'])
        self.assertEqual(state.bands[2]['gain_db'], classic[2]['gain_db'])
        self.assertEqual(state.bands[2]['q'], classic[2]['q'])
        self.assertEqual(state.view(can_export=True, can_register=False, can_play=True)['width'], 1.0)

        render = state.render_fingerprint()
        state.set_option('width', 1.35)
        view = state.view(can_export=True, can_register=False, can_play=True)
        self.assertEqual(view['width'], 1.35)
        self.assertEqual(state.request(self.output)['width'], 1.35)
        self.assertNotEqual(state.render_fingerprint(), render)

        render = state.render_fingerprint()
        self.assertTrue(state.set_preview_range(4.25, 7.5))
        view = state.view(can_export=True, can_register=False, can_play=True)
        self.assertEqual(view['previewStart'], 4.25)
        self.assertEqual(view['previewDuration'], 7.5)
        self.assertEqual(state.preview_range_ms(20000), (4250, 11750))
        self.assertEqual(state.render_fingerprint(), render)

        state.set_export_progress({'fraction': .5, 'phase': 'mix', 'message': 'mixing'})
        self.assertEqual(state.view(can_export=True, can_register=False, can_play=True)['exportProgress'],
                         {'fraction': .5, 'phase': 'mix', 'message': 'mixing'})
        self.assertEqual(state.render_fingerprint(), render)

    def test_existing_preset_eq_values_override_only_the_editor_defaults(self):
        state = self.make_state()
        payload = state.processing_state()
        payload['eq_bands'] = default_bands()
        payload['eq_enabled'] = True
        state.write_processing(payload)
        self.assertEqual([row for row in state.bands], default_bands())
        request = state.request(self.output)
        self.assertEqual(request['eq_low_cut_hz'], default_bands()[0]['freq_hz'])
        self.assertEqual(request['eq_presence_db'], default_bands()[2]['gain_db'])
    def test_factory_band_reset_does_not_touch_other_bands_or_global_bypass(self):
        state = self.make_state()
        state.set_band(0, 'freq_hz', 500)
        state.set_band(1, 'freq_hz', 1150)
        state.reset_band(0)
        self.assertEqual(state.bands[0], default_bands()[0])
        self.assertEqual(state.bands[1]['freq_hz'], 1150)
        self.assertFalse(state.eq_enabled)

    def test_compressor_controls_are_a_derived_single_strength(self):
        derived = compression_controls(0.25)
        self.assertAlmostEqual(derived['threshold'], -11.0)
        self.assertAlmostEqual(derived['ratio'], 1.5)
        self.assertAlmostEqual(strength_for_compressor('compressionThreshold', -11.0), 0.25)
        self.assertAlmostEqual(strength_for_compressor('compressionRatio', 1.5), 0.25)
        self.assertAlmostEqual(strength_for_compressor('compressorAttack', 22.5), 0.25)
        self.assertAlmostEqual(strength_for_compressor('compressorRelease', 140.0), 0.25)

    def test_shared_eq_math_produces_normalized_qml_points(self):
        points = eq_curve(default_bands(), 48000, points=64)
        self.assertEqual(len(points), 64)
        self.assertEqual(points[0]['x'], 0.0)
        self.assertEqual(points[-1]['x'], 1.0)
        self.assertTrue(all(0.0 <= row['x'] <= 1.0 for row in points))
        self.assertTrue(all(isinstance(row['y'], float) for row in points))

    def test_task_stems_replace_mix_and_keep_verification_identity(self):
        job = self.root / 'job'
        audio = job / 'audio'
        audio.mkdir(parents=True)
        vocals = audio / 'lead.wav'
        backing = audio / 'instrumental.wav'
        vocals.write_bytes(b'lead')
        backing.write_bytes(b'back')
        state = MixdownWorkspaceState(self.output)
        state.load_task_sources(job, [
            {'id': 'vocal-1', 'label': '主唱分轨', 'path': str(vocals),
             'artifact': {'id': 'a', 'revision': 'r1', 'sha256': '1' * 64,
                          'provenance': 'task_separation'}},
            {'id': 'instrumental', 'label': '伴奏', 'path': str(backing),
             'artifact': {'id': 'b', 'revision': 'r2', 'sha256': '2' * 64,
                          'provenance': 'task_separation'}},
        ])
        self.assertEqual(state.job, str(job.resolve()))
        self.assertEqual(state.tracks[0]['name'], 'lead.wav')
        self.assertEqual([row['id'] for row in state.task_artifacts()], ['a', 'b'])
        self.assertNotEqual(Path(state.output), self.output)

    def test_submitted_older_parameter_block_is_valid_but_other_clock_is_not(self):
        snapshot = {'native': {'media_frame': 12, 'epoch': 7}, 'parameter_revision': 3}
        telemetry = {
            'schema': TELEMETRY_SCHEMA, 'status': 'ready', 'source': 'realtime_dsp',
            'media_frame': 12, 'parameter_revision': 3, 'history_epoch': 7,
        }
        self.assertEqual(telemetry_identity(telemetry, snapshot), (12, 3, 7, 'realtime_dsp'))
        telemetry['media_frame'] = 11
        with self.assertRaisesRegex(ValueError, 'frame'):
            telemetry_identity(telemetry, snapshot)
        telemetry['media_frame'] = 12
        telemetry['parameter_revision'] = 2
        self.assertEqual(telemetry_identity(telemetry, snapshot), (12, 2, 7, 'realtime_dsp'))
        telemetry['parameter_revision'] = 4
        with self.assertRaisesRegex(ValueError, 'revision'):
            telemetry_identity(telemetry, snapshot)
        telemetry['parameter_revision'] = 3
        telemetry['history_epoch'] = 6
        with self.assertRaisesRegex(ValueError, 'epoch'):
            telemetry_identity(telemetry, snapshot)

    def test_spectrum_display_rises_quickly_and_resets_at_a_gap(self):
        previous = {'freqs': [200.0, 400.0], 'before': [-70.0, -20.0],
                    'after': [-70.0, -20.0], 'source': 'resident'}
        measured = {**previous, 'before': [-20.0, -70.0], 'after': [-18.0, -73.0]}
        display = ease_spectrum_display(measured, previous, .033)
        self.assertGreater(display['before'][0], -25.0)
        self.assertLess(display['before'][0], -20.0)
        self.assertTrue(-55.0 < display['before'][1] < -32.0)
        self.assertGreater(display['after'][0], display['before'][0])
        self.assertEqual(measured['before'], [-20.0, -70.0])
        self.assertIs(ease_spectrum_display(measured, previous, .40), measured)
        self.assertIs(ease_spectrum_display(measured, {**previous, 'freqs': [250., 500.]}, .033), measured)

    def test_measured_meters_spectrum_and_ir_curve_are_separate(self):
        telemetry = {
            'source': 'realtime_dsp',
            'tracks': [
                {'role': 'vocal', 'index': 0, 'rms_dbfs': -18.0, 'peak_dbfs': -9.0},
                {'role': 'backing', 'index': 0, 'rms_dbfs': -20.0, 'peak_dbfs': -11.0},
            ],
            'bus': {'limiter_gr_db': 1.5,
                    'final_output': {'rms_dbfs': -16.0, 'peak_dbfs': -1.1}},
            'dynamics': {'compressor': {'gr_db': 2.25}},
            'reverb': {
                'return_rms_dbfs': -30.0,
                'kernel_edc': {
                    'available': True, 'measured': True,
                    'time_seconds': [0.0, 0.5, 1.0],
                    'edc_db': [0.0, -20.0, -60.0],
                },
            },
            'spectrum': {
                'source': 'dsp_fft_pre_post_eq',
                'freq_hz': [100.0, 1000.0],
                'before_dbfs': [-30.0, -40.0],
                'after_dbfs': [-28.0, -39.0],
            },
        }
        meters = meters_from_telemetry(telemetry, ['vocal-1'])
        self.assertEqual([row['id'] for row in meters['lanes']], ['vocal-1', 'instrumental', 'master'])
        self.assertEqual(meters['gr'], 2.25)
        self.assertEqual(meters['limiter'], 1.5)
        self.assertEqual(meters['tail'], -30.0)
        spectrum = spectrum_from_telemetry(telemetry)
        self.assertEqual(spectrum['freqs'], [100.0, 1000.0])
        curve = reverb_curve_from_telemetry(telemetry)
        self.assertEqual(len(curve), 3)
        self.assertEqual(curve[0]['y'], 1.0)
        self.assertLess(curve[-1]['y'], 0.01)
        telemetry['reverb']['kernel_edc']['measured'] = False
        self.assertEqual(reverb_curve_from_telemetry(telemetry), [])


class QuickMixdownLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path.cwd() / 'tests')
        self.root = Path(self.temp.name)
        self.vocal = self.root / 'vocals.wav'
        self.backing = self.root / 'instrumental.wav'
        self.output = self.root / 'mix.wav'
        self.vocal.write_bytes(b'RIFF-vocal-fixture')
        self.backing.write_bytes(b'RIFF-backing-fixture')

    def tearDown(self):
        self.temp.cleanup()

    def test_actual_measurements_are_not_blocked_by_pending_edits(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from PySide6.QtCore import QCoreApplication
        from vwa.ui.quick_mixdown import QuickMixdown
        from vwa.ui.quick_work import WorkerLane

        app = QCoreApplication.instance() or QCoreApplication([])
        worker = WorkerLane(app, 'mixdown-audible-telemetry-test')
        controller = QuickMixdown(app, worker)
        controller._preview = SimpleNamespace(dirty=True, position_ms=0, pending_seek=None)
        packet = {
            'schema': TELEMETRY_SCHEMA, 'status': 'ready', 'source': 'realtime_dsp',
            'sample_rate': 44100, 'media_frame': 1200, 'parameter_revision': 2, 'history_epoch': 7,
            'position_ms': 27.2, 'render_frame_start': 1024, 'render_frame_end': 1536,
            'tracks': [{'role': 'backing', 'index': 0, 'rms_dbfs': -18, 'peak_dbfs': -7}],
            'bus': {'limiter_gr_db': 1.2, 'final_output': {'rms_dbfs': -15, 'peak_dbfs': -1}},
            'dynamics': {'compressor': {'enabled': True, 'gr_db': 1.5}},
            'spectrum': {'source': 'dsp_fft_pre_post_eq', 'freq_hz': [100, 1000],
                         'before_dbfs': [-21, -40], 'after_dbfs': [-18, -40], 'window_end_frame': 1100},
            'reverb': {'enabled': True, 'send_rms_dbfs': -23, 'return_rms_dbfs': -31},
        }
        live = {'state': 'playing', 'native': {'media_frame': 1200, 'epoch': 7},
                'parameter_revision': 3, 'telemetry': packet}
        try:
            with patch('vwa.ui.quick_mixdown.time.monotonic', return_value=20.0) as clock:
                controller._telemetry(live)
                self.assertEqual(controller.meters['gr'], 1.5)
                self.assertEqual(controller.meters['reverb']['return_rms'], -31)
                self.assertEqual(controller.spectrum['after'], [-18, -40])
                unavailable = {**live, 'telemetry': {**packet, 'status': 'not_submitted'}}
                clock.return_value = 20.07
                controller._telemetry(unavailable)
                self.assertEqual(controller.meters['gr'], 1.5)
                clock.return_value = 20.4
                controller._telemetry(unavailable)
                self.assertFalse(controller.meters['source'])
                self.assertFalse(controller.spectrum['freqs'])
                controller._telemetry(live)
                self.assertEqual(controller.meters['gr'], 1.5)
                self.assertEqual(controller.spectrum['after'], [-18, -40])
        finally:
            controller._preview = None
            controller.close()
            worker.close()

    def test_constructor_is_read_only_until_enter(self):
        try:
            from PySide6.QtCore import QCoreApplication
            from vwa.ui.quick_mixdown import QuickMixdown
            from vwa.ui.quick_work import WorkerLane
        except ImportError as error:
            self.skipTest(str(error))
        app = QCoreApplication.instance() or QCoreApplication([])
        worker = WorkerLane(app, 'quick-mixdown-lifecycle-test')
        controller = QuickMixdown(app, worker)
        try:
            self.assertFalse(controller._initialized)
            self.assertIsNone(controller._player)
            self.assertIsNone(controller._cache_dir)
            self.assertEqual(controller._support_lane.kind, '')
            self.assertFalse(controller.supportVisible)
            self.assertFalse(controller.view['componentMissing'])
            self.assertFalse(controller._poll_timer.isActive())
            controller._notice('登记被拒绝')
            self.assertEqual(controller.view['message'], '登记被拒绝')
        finally:
            controller.close()
            worker.close()


    def test_enter_owns_cache_without_using_shared_lane(self):
        try:
            from unittest.mock import patch
            from PySide6.QtCore import QCoreApplication
            from vwa.ui.quick_mixdown import QuickMixdown
            from vwa.ui.quick_work import WorkerLane
            from vwa.app.common import ROOT
        except ImportError as error:
            self.skipTest(str(error))
        app = QCoreApplication.instance() or QCoreApplication([])
        worker = WorkerLane(app, 'quick-mixdown-enter-test')
        controller = QuickMixdown(app, worker)
        try:
            with patch.object(controller, '_create_player'), patch.object(controller, '_start_support_check'):
                self.assertTrue(controller.enter())
            self.assertTrue(controller._initialized)
            self.assertEqual(worker.kind, '')
            self.assertIsNotNone(controller._cache_dir)
            self.assertTrue(Path(controller._cache_dir).is_relative_to(ROOT / 'cache' / 'mixdown-preview'))
            self.assertFalse(controller._support_lane.kind)
        finally:
            controller.close()
            worker.close()


    def test_accept_task_uses_only_exact_verified_separation_files(self):
        try:
            from unittest.mock import patch
            from PySide6.QtCore import QCoreApplication
            from vwa.ui.quick_mixdown import QuickMixdown
            from vwa.ui.quick_work import WorkerLane
        except ImportError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory(dir=Path.cwd() / 'tests') as temporary:
            job = Path(temporary)
            audio = job / 'audio'
            audio.mkdir()
            (job / 'request.json').write_text('{"voice_mode":"dual"}', encoding='utf-8')
            for name in ('source.wav', 'vocals.wav', 'lead.wav', 'backing.wav', 'instrumental.wav'):
                (audio / name).write_bytes(b'wav:' + name.encode('ascii'))
            rows = []
            for index, name in enumerate(('source.wav', 'vocals.wav', 'lead.wav', 'backing.wav', 'instrumental.wav')):
                rows.append({
                    'id': f'a{index}', 'revision': f'r{index}', 'sha256': str(index + 1) * 64,
                    'role': 'audio', 'state': 'verified', 'available': True,
                    'path': str(audio / name),
                })
            app = QCoreApplication.instance() or QCoreApplication([])
            worker = WorkerLane(app, 'quick-mixdown-task-test')
            controller = QuickMixdown(app, worker)
            try:
                with patch.object(controller, '_ensure_entered', return_value=True):
                    self.assertTrue(controller.accept_task(job, rows))
                names = [Path(row['path']).name for row in controller.tracks]
                self.assertEqual(names, ['lead.wav', 'backing.wav', 'instrumental.wav'])
                self.assertNotIn('source.wav', names)
                self.assertNotIn('vocals.wav', names)
            finally:
                controller.close()
                worker.close()

    def test_ab_selection_auditions_and_loop_uses_the_configured_range(self):
        try:
            from unittest.mock import patch
            from PySide6.QtCore import QCoreApplication, QObject
            from vwa.mixdown.mixdown_preview_controller import MixdownPreviewController
            from vwa.ui.quick_mixdown import QuickMixdown
            from vwa.ui.quick_work import WorkerLane
        except ImportError as error:
            self.skipTest(str(error))

        class Player:
            available = True
            failed = False
            seek_pending = False

            def __init__(self):
                self.ready = True
                self.loading = False
                self.play_intent = False
                self.cursor = 0
                self.length = 20000
                self.loop_range = (0, 0)
                self.commands = []

            def position(self): return self.cursor
            def duration(self): return self.length
            def set_play_intent(self, enabled): self.play_intent = bool(enabled)
            def set_loop(self, enabled): self.loop = bool(enabled)
            def set_loop_range(self, start, end): self.loop_range = (start, end)
            def open(self, request, **options):
                self.cursor = options['position_ms']
                self.play_intent = bool(options['autoplay'])
                self.ready, self.loading = True, False
                self.commands.append(('open', options['key']))
                self.last_request = request
                return True
            def parameters(self, request, **options):
                self.commands.append(('parameters', options['key']))
                self.last_request = request
                return True
            def seek(self, position, autoplay):
                self.cursor = int(position)
                self.play_intent = bool(autoplay)
                self.commands.append(('seek', self.cursor, self.play_intent))
                return True
            def play(self): self.play_intent = True; return True
            def pause(self): self.play_intent = False; return True
            def release(self): self.play_intent = False
            def close(self, timeout=3.0): pass

        app = QCoreApplication.instance() or QCoreApplication([])
        worker = WorkerLane(app, 'quick-mixdown-range-test')
        controller = QuickMixdown(app, worker)
        player = Player()
        try:
            controller._state.set_source('vocal-1', self.vocal)
            controller._state.set_source('instrumental', self.backing)
            controller._support_ready = True
            controller._cache_dir = self.root / 'preview-cache'
            controller._cache_dir.mkdir()
            controller._player = player
            controller._preview = MixdownPreviewController(player)
            with patch.object(controller, '_ensure_entered', return_value=True):
                self.assertTrue(controller.setPreviewRange(4, 6))
                controller.setLoop(True)
                player.commands.clear()
                controller.selectMix('A')
                self.assertTrue(player.play_intent)
                self.assertTrue(controller._refresh_preview(), controller.view['message'])
            self.assertEqual(controller._state.selection, 'A')
            self.assertEqual(player.loop_range, (4000, 10000))
            self.assertEqual(player.commands[-1], ('open', 'before'))
            captured = {}

            def schedule(kind, work, finish, **options):
                captured.update(work=work, finish=finish)
                return True

            with patch.object(controller, '_ensure_entered', return_value=True), \
                    patch.object(controller._match_lane, 'start', side_effect=schedule):
                controller.setTrack('vocal-1', 'deess_enabled', True)
                controller.toggleLoudnessMatch()
                self.assertEqual(controller.view['loudnessMatch']['status'], 'measuring')
                captured['finish']({'status': 'ready', 'trim_db': {'A': -3.6, 'B': 0.0}}, None)
                self.assertTrue(controller._refresh_preview())
                self.assertEqual(player.last_request['monitor_trim_db'], -3.6)
                self.assertNotIn('deess_strength', player.last_request['vocals'][0])
                self.assertTrue(controller._state.request(self.output)['vocals'][0]['deess_strength'])
                self.assertNotIn('monitor_trim_db', controller._state.request(self.output))
                controller.setReductionListen('vocal-1', True)
                original_cursor = player.cursor
                self.assertTrue(controller._refresh_preview())
                self.assertEqual(player.last_request['monitor_reduction_vocal'], 0)
                self.assertNotIn('monitor_trim_db', player.last_request)
                controller.setReductionListen('vocal-1', False)
                self.assertTrue(controller._refresh_preview())
                self.assertEqual(player.cursor, original_cursor)
                self.assertNotIn('monitor_reduction_vocal', player.last_request)
                controller.setPreviewRange(5, 6)
                self.assertEqual(controller.view['loudnessMatch']['status'], 'stale')
                self.assertTrue(controller._refresh_preview())
                self.assertNotIn('monitor_trim_db', player.last_request)
                controller.toggleLoudnessMatch()
                self.assertEqual(controller.view['loudnessMatch']['status'], 'measuring')
                controller.setPreviewRange(6, 6)
                captured['finish']({'status': 'ready', 'trim_db': {'A': -6.1, 'B': 0.0}}, None)
                self.assertEqual(controller.view['loudnessMatch']['status'], 'stale')
        finally:
            controller._preview_timer.stop()
            controller.close()
            worker.close()

    def test_standalone_video_handoff_is_enabled_only_with_a_fresh_verified_export(self):
        try:
            from PySide6.QtCore import QObject, QCoreApplication
            from vwa.ui.quick_mixdown import QuickMixdown
            from vwa.ui.quick_work import WorkerLane
        except ImportError as error:
            self.skipTest(str(error))

        class Parent(QObject):
            def __init__(self):
                super().__init__()
                self.calls = []
            def open_independent_mix(self, path, sha256):
                self.calls.append(('independent', path, sha256))
            def open_registered_mix(self, job, artifact_id, path, sha256):
                self.calls.append(('registered', job, artifact_id, path, sha256))

        app = QCoreApplication.instance() or QCoreApplication([])
        worker = WorkerLane(app, 'quick-mixdown-handoff-test')
        parent = Parent()
        controller = QuickMixdown(parent, worker)
        try:
            export = self.root / 'candidate.wav'
            export.write_bytes(b'fresh export')
            controller._state.result = str(export)
            controller._state.result_stale = False
            controller._export_receipt = {'output': {'sha256': 'a' * 64}}
            controller._recompute_and_emit()
            self.assertTrue(controller.view['canComposeVideo'])
            self.assertEqual(controller.view['videoHandoffMode'], 'independent')
            controller.composeVideo()
            self.assertEqual(parent.calls, [('independent', str(export), 'a' * 64)])

            controller._state.job = str(self.root / 'job')
            controller._registered_mix_id = ''
            controller._recompute_and_emit()
            self.assertFalse(controller.view['canComposeVideo'])
            controller._registered_mix_id = 'artifact-1'
            controller._recompute_and_emit()
            self.assertEqual(controller.view['videoHandoffMode'], 'registered')
            controller.composeVideo()
            self.assertEqual(parent.calls[-1], ('registered', controller._state.job,
                                                'artifact-1', str(export), 'a' * 64))
        finally:
            controller._preview_timer.stop()
            controller.close()
            worker.close()

    def test_export_mix_publishes_backend_progress_to_the_view(self):
        try:
            from types import SimpleNamespace
            from unittest.mock import patch
            from PySide6.QtCore import QCoreApplication
            from vwa.ui.quick_mixdown import QuickMixdown
            from vwa.ui.quick_work import WorkerLane
        except ImportError as error:
            self.skipTest(str(error))
        app = QCoreApplication.instance() or QCoreApplication([])
        worker = WorkerLane(app, 'quick-mixdown-progress-test')
        controller = QuickMixdown(app, worker)
        captured = {}

        def start(kind, work, finish, progress=None):
            captured.update(kind=kind, work=work, finish=finish, progress=progress)
            return True

        state = controller._state
        state.set_source('vocal-1', self.vocal)
        state.set_source('instrumental', self.backing)
        state.set_output(self.output)
        controller._support_ready = True
        plan = SimpleNamespace(receipt_context=lambda: {}, signatures_unchanged=lambda: True,
                               destination=self.output)
        try:
            with patch.object(controller, '_ensure_entered', return_value=True), \
                    patch.object(controller, '_start_owned', side_effect=start), \
                    patch('vwa.ui.quick_mixdown.mixdown_export.plan_export', return_value=plan):
                controller.exportMix()
            self.assertEqual(captured['kind'], 'mixdown-export')
            self.assertTrue(callable(captured['progress']))
            captured['progress']({'fraction': .625, 'phase': 'mix', 'message': 'mixing'})
            self.assertEqual(controller.view['exportProgress'],
                             {'fraction': .625, 'phase': 'mix', 'message': 'mixing'})
        finally:
            controller._preview_timer.stop()
            controller.close()
            worker.close()
    def test_presets_preview_scope_then_confirm_undo_and_reject_a_stale_plan(self):
        try:
            from unittest.mock import patch
            from PySide6.QtCore import QCoreApplication
            from vwa.mixdown.mixdown_preset_documents import make_document
            from vwa.ui.quick_mixdown import QuickMixdown
            from vwa.ui.quick_work import WorkerLane
        except ImportError as error:
            self.skipTest(str(error))
        app = QCoreApplication.instance() or QCoreApplication([])
        worker = WorkerLane(app, 'quick-mixdown-preset-test')
        controller = QuickMixdown(app, worker)
        try:
            state = controller._state
            voice2 = state.add_vocal()  # Unfilled rows are valid targets for a track template.
            state.set_track('vocal-1', 'gain', -4)
            state.set_track('vocal-1', 'offset', .25)
            state.set_track('vocal-1', 'pan', .1)
            before = state.preset_state()
            payload = state.processing_state()
            payload.update(width=1.5, eq_enabled=True,
                           track_template={'pan_mode': 'alternate', 'pan': .15, 'harmony_pan': .35,
                                           'reverb_send': .6})
            preset = make_document(payload, 'Scope test', include_width=True, identifier='user.audit.mixdown')
            with patch.object(controller, '_ensure_entered', return_value=True), \
                    patch.object(controller, '_resolve_preset', return_value=(preset, {'name': 'Scope test'})):
                self.assertTrue(controller.previewPreset('audit', False, False))
                self.assertEqual(controller._state.preset_state(), before)
                self.assertTrue(controller.confirmPreset(), controller.view['message'])
                self.assertTrue(controller._state.eq_enabled)
                self.assertEqual(controller._state.width, 1.0)
                self.assertEqual(controller._state.tracks[0]['pan'], .1)
                self.assertTrue(controller.undoPreset())
                self.assertEqual(controller._state.preset_state(), before)
                self.assertTrue(controller.previewPreset('audit', True, True))
                self.assertTrue(controller.confirmPreset(), controller.view['message'])
                self.assertEqual(controller._state.width, 1.5)
                rows = {row['id']: row for row in controller.tracks}
                self.assertEqual(rows[voice2]['pan'], .35)
                self.assertEqual(rows['vocal-1']['pan'], -.35)
                self.assertEqual(rows['vocal-1']['offset'], .25)
                self.assertEqual(rows['vocal-1']['gain'], -4)
                self.assertTrue(controller.undoPreset())
                self.assertEqual(controller._state.preset_state(), before)
                self.assertTrue(controller.previewPreset('audit', True, True))
                controller.setTrack('vocal-1', 'gain', -5)
                self.assertFalse(controller.confirmPreset())
                self.assertEqual(controller._state.tracks[0]['gain'], -5)
                self.assertEqual(controller._state.preset_state(), before)
        finally:
            controller.close()
            worker.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
