"""Wave U2 regression tests: Chorus & Mixdown zero-interrupt workflow unlocks (CM-1..CM-7)."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

try:
    import PySide6  # noqa: F401
    _HAS_PYSIDE6 = True
except ImportError:
    _HAS_PYSIDE6 = False

from vwa.chorus import chorus_audio, chorus_gain, chorus_precision, chorus_project, chorus_restoration
from vwa.mixdown import (
    audio_device_recovery,
    mixdown_bus,
    mixdown_contract,
    mixdown_export,
    mixdown_handoff_service,
    mixdown_loudness,
    mixdown_nodes,
    mixdown_realtime_core,
    mixdown_realtime_session,
    mixdown_request,
    mixdown_sources,
    mixdown_workspace_state,
    reaper_rpp,
)


def _write_wav(path: Path, seconds: float = 0.6, rate: int = 44100, freq: float = 220.0,
               amp: float = 0.25, channels: int = 1) -> Path:
    t = np.arange(int(round(seconds * rate)), dtype=np.float32) / float(rate)
    mono = (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    data = mono[:, None] if channels == 1 else np.repeat(mono[:, None], channels, axis=1)
    sf.write(str(path), data, rate, subtype='FLOAT')
    return path


def _write_simple_midi(path: Path, pitch: int = 60) -> Path:
    import mido

    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage('set_tempo', tempo=500000, time=0))
    track.append(mido.Message('note_on', note=pitch, velocity=80, time=0))
    track.append(mido.Message('note_off', note=pitch, velocity=0, time=480))
    mid.save(str(path))
    return path


class CM1ChorusExternalEditsTests(unittest.TestCase):
    def test_external_wav_and_score_edits_auto_refresh_and_clamp(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            wav = _write_wav(root / 'lead.wav', seconds=1.0, freq=220.0)
            midi = _write_simple_midi(root / 'guide.mid', pitch=60)

            rec = chorus_project.Recording.read(wav, 'vocal', identity='v1')
            score = chorus_project.Score.read(midi)
            proj = chorus_project.ChorusProject.fresh('U2Test').add((rec,))
            proj = replace(
                proj,
                score=score,
                edits=(
                    chorus_project.Edit('v1', 'pitch', 0.1, 0.9, 50.0, manual=True),
                    chorus_project.Edit('v1', 'pitch', 0.85, 0.95, 25.0, manual=True),
                ),
            )
            proj_file = proj.save(root / 'song.vwachorus')

            # Externally edit both WAV (shorter 0.5s!) and MIDI score
            _write_wav(wav, seconds=0.5, freq=330.0)
            _write_simple_midi(midi, pitch=64)

            # check_source() returns False instead of hard-locking with ValueError
            self.assertFalse(rec.check_source())

            # Opening project refreshes metadata, clamps out-of-range edits, and reports notices
            notices: list[str] = []
            reopened = chorus_project.ChorusProject.open(proj_file, notices=notices)
            self.assertTrue(notices)
            self.assertAlmostEqual(reopened.track('v1').duration, 0.5, places=3)
            self.assertEqual(reopened.score.lanes[0].notes[0].pitch, 64)
            # First edit clamped to 0.5; second edit [0.85, 0.95] dropped because beyond 0.5
            pitch_edits = reopened.edits_for('v1', 'pitch')
            self.assertEqual(len(pitch_edits), 1)
            self.assertAlmostEqual(pitch_edits[0].end, 0.5, places=4)

            # Live refresh_external_sources works in place on an already-open project
            refreshed, changed_ids, changed_labels = proj.refresh_external_sources()
            self.assertEqual(changed_ids, ('v1',))
            self.assertIn('乐谱', changed_labels)
            self.assertAlmostEqual(refreshed.track('v1').duration, 0.5, places=3)

    def test_chorus_page_qml_includes_ufdata_in_score_picker(self):
        qml = (ROOT / 'src/quick_ui/ChorusPage.qml').read_text(encoding='utf-8')
        self.assertIn('*.ufdata', qml)


class CM2MixdownExportOverwriteTests(unittest.TestCase):
    def test_can_export_stays_true_after_export_and_bucket_c_blocks_input_overwrite(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vocal = _write_wav(root / 'v.wav')
            backing = _write_wav(root / 'b.wav')
            out = root / 'mix.wav'
            out.write_bytes(b'previous-export')

            state = mixdown_workspace_state.MixdownWorkspaceState(output=out)
            state.set_source('vocal-1', vocal)
            state.set_source('instrumental', backing)

            # Decoupled from output.exists()
            self.assertEqual(state.validate_output(), out.resolve())
            with self.assertRaises(FileExistsError):
                state.validate_output(allow_overwrite=False)

            # Bucket C: output matching any active source is ALWAYS forbidden
            state.set_output(vocal)
            with self.assertRaises(ValueError):
                state.validate_output()
            state.set_output(out)

            # recompute_view keeps canExport=True when output already exists
            class _FakePlayer:
                available = True
                ready = True
                loading = False
                play_intent = False
                failed = False
                def duration(self): return 1000

            view = mixdown_handoff_service.recompute_view(
                state, player=_FakePlayer(), preview=object(),
                support={'installerAvailable': False}, support_ready=True,
                support_probe_busy=False, initialized=True, active_kind='',
                source_edit_pending=False, match_busy=False, match_state={'status': 'off'},
                listen_reduction='', export_receipt=None, registered_mix_id='',
                preset_plan=None, preset_undo=False,
            )
            self.assertTrue(view['canExport'])

            # mixdown_request._settings allows overwrite=True by default, blocks overwrite=False and input==output
            req = state.request(out)
            self.assertEqual(mixdown_request._settings(req, validate_output=True).output_path, out.resolve())
            with self.assertRaises(FileExistsError):
                mixdown_request._settings(req, validate_output=True, overwrite=False)
            bad_req = dict(req, output_path=str(vocal))
            with self.assertRaises(ValueError):
                mixdown_request._settings(bad_req, validate_output=True)


class CM3RealtimeCeilingAndQueueTests(unittest.TestCase):
    def test_soft_clip_finite_peaks_and_hard_abort_non_finite_and_queue_coalesce(self):
        class _FakeOutput:
            def __init__(self, *, backend='fake'):
                self.backend = backend
                self.epoch = 1
                self.playing = False
                self.accepted = 0
                self.closed = 0
                self.blocks = []

            def snapshot(self):
                return {
                    'epoch': self.epoch, 'media_frame': 0, 'queued_frames': 0,
                    'sample_rate': 8000, 'channels': 2, 'capacity_frames': 256,
                    'period_frames': 32, 'device_error': None, 'backend': self.backend,
                    'callback_count': 7, 'clock_quality': 'fake',
                }

            def set_playing(self, playing):
                self.playing = bool(playing)

            def seek(self, *, frame, epoch):
                self.epoch = epoch

            def write(self, data, *, epoch, start_frame):
                self.blocks.append(data.copy())
                self.accepted += len(data)
                return len(data)

            def close(self):
                self.closed += 1

        class _LoudRenderer:
            sample_rate = 8000
            channels = 2
            duration_frames = 1000
            position_frame = 0
            def __init__(self, val=0.98):
                self.val = val
            def set_parameters(self, req): pass
            def set_volume(self, vol): pass
            def seek(self, frame): self.position_frame = frame
            def render_block(self, frames):
                self.position_frame += frames
                return np.full((frames, 2), self.val, dtype=np.float32)
            def close(self): pass

        # Finite 0.98 (Chorus monitor at 100% vol) soft-clips cleanly without aborting
        out = _FakeOutput()
        session = mixdown_realtime_session.RealtimeAuditionSession(_LoudRenderer(0.98), out, block_frames=64)
        self.addCleanup(session.close)
        # Queue coalescing: 100 bursts of parameters, seek, and volume never overflow the 64-entry queue
        session.seek(-50)
        session.seek(99999)
        for i in range(100):
            session.set_parameters({'k': i})
            session.seek((i % 5) * 64)
            session.set_volume(float(i % 101))
        session.start()
        deadline = time.monotonic() + 3.0
        while session.snapshot()['accepted_frames'] == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        snap = session.snapshot()
        self.assertNotEqual(snap['state'], 'failed')
        self.assertGreater(snap['accepted_frames'], 0)
        self.assertLessEqual(snap['sample_peak'], mixdown_nodes.PEAK_CEILING + 1e-6)
        session.close()

        # Bucket C: NaN still hard-aborts before writing
        bad_out = _FakeOutput()
        bad_session = mixdown_realtime_session.RealtimeAuditionSession(_LoudRenderer(np.nan), bad_out, block_frames=64)
        self.addCleanup(bad_session.close)
        bad_session.start()
        deadline = time.monotonic() + 3.0
        while bad_session.snapshot()['state'] != 'failed' and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(bad_session.snapshot()['state'], 'failed')
        self.assertEqual(bad_out.accepted, 0)
        bad_session.close()

        # Paused WASAPI does NOT false-trigger stall watchdog (uses output factory per Bucket C affinity)
        paused_out = _FakeOutput(backend='wasapi-shared')
        paused_session = mixdown_realtime_session.RealtimeAuditionSession(
            _LoudRenderer(0.2), lambda: paused_out, block_frames=64,
        )
        self.addCleanup(paused_session.close)
        paused_session.start()
        time.sleep(0.2)
        self.assertNotEqual(paused_session.snapshot()['state'], 'failed')
        paused_session.close()

    def test_reconnect_guard_and_audition_pcm_length_change_and_dll_cache(self):
        t = [0.0]
        guard = audio_device_recovery.DeviceReconnectGuard(clock=lambda: t[0])
        self.assertEqual(guard.max_attempts, 3)
        backoffs = []
        for _ in range(3):
            self.assertTrue(guard.should_attempt('WASAPI device disconnected'))
            guard.mark_attempt()
            backoffs.append(guard.backoff_ms)
            t[0] += 2.0
        self.assertEqual(backoffs, [300, 600, 1200])
        self.assertFalse(guard.should_attempt('WASAPI device disconnected'))

        # AuditionPCM adapts cleanly to shorter/longer buffers
        a = np.zeros((4000, 2), dtype=np.float32)
        b = np.full((1500, 2), 0.1, dtype=np.float32)
        pcm = chorus_audio.AuditionPCM(44100, a, position=3000)
        pcm.set_parameters({'pcm': chorus_audio.MonitorBuffer(b)})
        self.assertEqual(pcm.duration_frames, 1500)
        self.assertEqual(pcm.position_frame, 1500)
        pcm.seek(1000)
        block = pcm.render_block(512)
        self.assertEqual(block.shape[1], 2)

        # native_output_path caches verified DLL without re-reading bytes on second call
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            comp = root / 'components/native-audio'
            comp.mkdir(parents=True)
            dll = comp / 'vwa_native_output.dll'
            dll.write_bytes(b'fake-dll-bytes')
            import hashlib
            digest = hashlib.sha256(b'fake-dll-bytes').hexdigest()
            (comp / 'native-audio.json').write_text(json.dumps({'dll_sha256': digest}), encoding='utf-8')
            mixdown_realtime_core._NATIVE_OUTPUT_CACHE.clear()
            first = mixdown_realtime_core.native_output_path(root=root, environment={})
            self.assertEqual(first, dll)
            with patch.object(Path, 'read_bytes', side_effect=AssertionError('should use stat cache')):
                second = mixdown_realtime_core.native_output_path(root=root, environment={})
            self.assertEqual(second, dll)


class CM4MixdownDeliveryAndBusMtimeTests(unittest.TestCase):
    def test_stale_result_keeps_open_folder_and_deliver_to_pv_and_partial_task_sources(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vocal = _write_wav(root / 'v.wav')
            out = _write_wav(root / 'mix.wav')
            state = mixdown_workspace_state.MixdownWorkspaceState(output=out)
            state.set_source('vocal-1', vocal)
            state.result = str(out)
            state.result_stale = True

            class _FakePlayer:
                available = True
                ready = True
                loading = False
                play_intent = False
                failed = False
                def duration(self): return 1000

            receipt = {'output': {'sha256': 'a' * 64}}
            view = mixdown_handoff_service.recompute_view(
                state, player=_FakePlayer(), preview=object(),
                support={'installerAvailable': False}, support_ready=True,
                support_probe_busy=False, initialized=True, active_kind='',
                source_edit_pending=False, match_busy=False, match_state={'status': 'off'},
                listen_reduction='', export_receipt=receipt, registered_mix_id='',
                preset_plan=None, preset_undo=False,
            )
            self.assertTrue(view['canComposeVideo'])

            # QML transport dock never hides folder / PV delivery on resultStale
            dock_qml = (ROOT / 'src/quick_ui/MixdownTransportDock.qml').read_text(encoding='utf-8')
            self.assertNotIn('&& !page.view.resultStale', dock_qml)

            # resolve_task_sources accepts unchecked & partial dual-voice stems
            job = root / 'job1'
            (job / 'audio').mkdir(parents=True)
            (job / 'request.json').write_text(json.dumps({'voice_mode': 'dual'}), encoding='utf-8')
            lead = _write_wav(job / 'audio/lead.wav')
            _, sources = mixdown_handoff_service.resolve_task_sources(job, [
                {'id': 'a1', 'role': 'audio', 'state': 'unchecked', 'path': str(lead)},
            ])
            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0]['path'], str(lead.resolve()))

    def test_vocal_bus_prepare_parameters_does_not_restat_disk_files(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vocal = _write_wav(root / 'v.wav')
            req = {
                'vocals': [{'path': str(vocal), 'gain_db': 0.0, 'offset_seconds': 0.0,
                            'mute': False, 'solo': False, 'pan': 0.0, 'reverb_send': 0.0}],
                'instrumental_path': None,
                'output_path': str(root / 'out.wav'),
                'instrumental_db': 0.0,
                'eq_low_cut_hz': 0.0, 'eq_presence_db': 0.0,
                'compression_strength': 0.0, 'reverb_mix': 0.0,
            }
            bus = object.__new__(mixdown_bus.VocalBus)
            import threading
            bus._lock = threading.RLock()
            bus._closed = False
            bus._source_paths = (mixdown_request._normal_path(vocal),)
            bus.source_token = 'frozen-token'
            bus.channels = 2
            bus._ffmpeg = Path('ffmpeg')
            bus._parameter_owner = object()
            bus._effects_signature = {}
            bus._measure_reverb = False
            bus.position_frame = 0
            bus._effect_structure = lambda options, settings: {}
            bus._source_end = lambda settings: 44100
            bus._duration = lambda settings, options, end: 44100
            bus._build_slots = lambda keys, structure, settings: {}
            bus._warm_slots = lambda slots, settings, pos, dur: 0

            with patch.object(mixdown_sources, '_source_rows', side_effect=AssertionError('must not re-stat disk')):
                prepared = bus.prepare_parameters(req)
            self.assertEqual(prepared.duration, 44100)


class CM5NonWavMultichannelDuplicateAndReaperTests(unittest.TestCase):
    def test_non_wav_vocals_duplicate_tracks_and_reaper_non_wav_overwrite(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            flac = root / 'vocal.flac'
            t = np.arange(8000, dtype=np.float32) / 16000.0
            sf.write(str(flac), (0.2 * np.sin(2.0 * np.pi * 220.0 * t))[:, None], 16000, format='FLAC')
            mp3 = root / 'backing.mp3'
            mp3.write_bytes(b'ID3-fake')

            state = mixdown_workspace_state.MixdownWorkspaceState(output=root / 'mix.wav')
            v2 = state.add_vocal()
            state.set_source('vocal-1', flac)
            # Duplicate source path for ADT / parallel compression
            state.set_source(v2, flac)
            state.set_source('instrumental', mp3)
            vocals, backing = state.validate_sources()
            self.assertEqual(len(vocals), 2)
            self.assertEqual(backing['path'], str(mp3.resolve()))

            # plan_export accepts duplicate tracks, still blocks output == input
            req = state.request(root / 'mix.wav')
            plan = mixdown_export.plan_export(req)
            self.assertEqual(len(plan.sources), 3)
            with self.assertRaises(ValueError):
                mixdown_export.plan_export(dict(req, output_path=str(flac)))

            # MixdownPage.qml unified audio filter on sourcePicker
            qml = (ROOT / 'src/quick_ui/MixdownPage.qml').read_text(encoding='utf-8')
            picker_block = qml.split('id: sourcePicker', 1)[1].split('}', 1)[0]
            self.assertIn('*.flac', picker_block)
            self.assertIn('*.mp3', picker_block)
            self.assertNotIn('["WAV (*.wav)"]', picker_block)

            # REAPER export supports FLAC + MP3 (via ffprobe fallback) & overwrites *_stems/ atomically
            rpp = root / 'proj.rpp'
            fake_probe = type('Probe', (), {'has_audio': True, 'duration': 1.25})()
            with patch('vwa.analysis.audio_primitives.probe_media_json', return_value=fake_probe):
                res1 = reaper_rpp.export_reaper_project(
                    {'vocals': [{'id': 'v1', 'path': str(flac)}],
                     'instrumental_path': str(mp3)},
                    rpp, stem_mode='copy_dry_stems', overwrite=True,
                )
                self.assertEqual(res1['track_count'], 2)
                text = rpp.read_text(encoding='utf-8')
                self.assertIn('<SOURCE FLAC', text)
                self.assertIn('<SOURCE MP3', text)
                # Overwrite existing *_stems/ succeeds by default, fails when overwrite=False
                reaper_rpp.export_reaper_project(
                    {'vocals': [{'id': 'v1', 'path': str(flac)}]},
                    rpp, stem_mode='copy_dry_stems', overwrite=True,
                )
                with self.assertRaises(FileExistsError):
                    reaper_rpp.export_reaper_project(
                        {'vocals': [{'id': 'v1', 'path': str(flac)}]},
                        rpp, stem_mode='copy_dry_stems', overwrite=False,
                    )

            # Chorus export_stems overwrite=True replaces existing stems directory in-place
            wav = _write_wav(root / 'v_chorus.wav', seconds=0.4)
            rec = chorus_project.Recording.read(wav, 'vocal', identity='v1')
            proj = chorus_project.ChorusProject.fresh('SongA').add((rec,))
            out_dir = root / 'exports'
            out_dir.mkdir()
            d1, _ = chorus_audio.export_stems(
                proj, out_dir, 'original', (0.0, 0.4), lambda: None, lambda *_: None, overwrite=True,
            )
            d2, _ = chorus_audio.export_stems(
                proj, out_dir, 'original', (0.0, 0.4), lambda: None, lambda *_: None, overwrite=True,
            )
            self.assertEqual(d1, d2)


class CM6DecouplingLocksTests(unittest.TestCase):
    def test_overlapping_phrase_auto_clips_and_loading_not_blocking_busy_and_role_preserves_edits(self):
        proj = chorus_project.ChorusProject.fresh()
        p1 = chorus_precision.update_phrase(
            proj, (0.0, 2.0), line=chorus_project.Lyric('', 'hello world', 'en', True),
        )
        # Overlapping sub-range auto-clips existing phrase instead of hard-failing
        p2 = chorus_precision.update_phrase(
            p1, (0.5, 1.5), line=chorus_project.Lyric('', 'mid', 'en', True),
        )
        self.assertEqual(len(p2.phrases), 3)
        self.assertAlmostEqual(p2.phrases[0].end, 0.5, places=4)
        self.assertAlmostEqual(p2.phrases[1].start, 0.5, places=4)
        self.assertAlmostEqual(p2.phrases[2].start, 1.5, places=4)

        # Preview loading is decoupled from blocking busy
        state = mixdown_workspace_state.MixdownWorkspaceState()

        class _LoadingPlayer:
            available = True
            ready = False
            loading = True
            play_intent = False
            failed = False
            def duration(self): return 0

        view = mixdown_handoff_service.recompute_view(
            state, player=_LoadingPlayer(), preview=object(),
            support={'installerAvailable': False}, support_ready=True,
            support_probe_busy=False, initialized=True, active_kind='',
            source_edit_pending=False, match_busy=False, match_state={'status': 'off'},
            listen_reduction='', export_receipt=None, registered_mix_id='',
            preset_plan=None, preset_undo=False,
        )
        self.assertTrue(view['loading'])
        self.assertFalse(view['busy'])

        # Role toggle preserves edits: non-vocal skips edits during render; toggling back restores them
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            wav = _write_wav(Path(tmp) / 'v.wav', seconds=0.4, amp=0.2)
            rec = chorus_project.Recording.read(wav, 'vocal', identity='v1')
            p = chorus_project.ChorusProject.fresh().add((rec,))
            p = p.replace_region('v1', 'gain', 0.0, 0.4, (chorus_project.Edit('v1', 'gain', 0.0, 0.4, 6.0, manual=True),))
            louder = chorus_audio.render_track(p, p.track('v1'), 'processed')
            as_guide = p.update_track('v1', role='guide')
            dry_guide = chorus_audio.render_track(as_guide, as_guide.track('v1'), 'processed')
            self.assertGreater(float(np.max(np.abs(louder))), float(np.max(np.abs(dry_guide))) * 1.5)
            back_vocal = as_guide.update_track('v1', role='vocal')
            restored = chorus_audio.render_track(back_vocal, back_vocal.track('v1'), 'processed')
            np.testing.assert_allclose(louder, restored, atol=1e-6)


class CM7RelaxArtificialCapsTests(unittest.TestCase):
    def test_mixdown_caps_relaxed_eq8_float32_loop600_offset_template_limiter(self):
        self.assertEqual(mixdown_contract.MAX_EQ_BANDS, 8)
        self.assertEqual(len(mixdown_workspace_state.default_bands()), 4)
        eight_bands = [
            {'type': 'bell', 'freq_hz': 100.0 * (i + 1), 'gain_db': 1.0, 'q': 1.0, 'enabled': True}
            for i in range(8)
        ]
        self.assertEqual(len(mixdown_contract.normalize_eq_bands(eight_bands)), 8)
        with self.assertRaises(ValueError):
            mixdown_contract.normalize_eq_bands([*eight_bands, eight_bands[0]])

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            v1 = _write_wav(root / 'v1.wav')
            state = mixdown_workspace_state.MixdownWorkspaceState(output=root / 'out.wav')
            state.set_source('vocal-1', v1)
            # Loop duration up to 600s, compare cap 600s
            self.assertTrue(state.set_preview_range(0.0, 240.0))
            self.assertEqual(state.preview_duration, 240.0)
            self.assertEqual(mixdown_loudness.MAX_COMPARE_MS, 600_000)
            # Offset beyond ±30s and allowed on instrumental
            state.set_track('vocal-1', 'offset', 120.0)
            state.set_track('instrumental', 'offset', -45.0)
            self.assertEqual(state._find_track('vocal-1')['offset'], 120.0)
            self.assertEqual(state.instrumental()['offset'], -45.0)
            # Export limiter options configurable while monitor limiter stays locked
            state.set_option('exportLimiterEnabled', False)
            state.set_option('exportLimiterCeiling', -0.3)
            self.assertFalse(state.export_limiter_enabled)
            self.assertAlmostEqual(state.export_limiter_ceiling_dbtp, -0.3)
            with self.assertRaises(ValueError):
                state.set_option('limiterEnabled', False)
            # N-track template mapping never fails on track count mismatch
            state.add_vocal()
            state.add_vocal()
            state.write_track_template([{'pan': -0.25, 'reverb_send': 0.4}])
            self.assertEqual([t['pan'] for t in state.tracks if t['id'] != 'instrumental'], [-0.25, -0.25, -0.25])
            # 32-bit float & export limiter accepted in mixdown_request._settings
            req = state.request(root / 'out.wav')
            req['bit_depth'] = 'float32'
            req['eq_bands'] = eight_bands
            parsed = mixdown_request._settings(req, validate_output=True)
            self.assertEqual(parsed.bit_depth, 32)
            self.assertFalse(parsed.export_limiter_enabled)
            self.assertAlmostEqual(parsed.export_limiter_ceiling_dbtp, -0.3)

    def test_chorus_negative_syllable_gain_and_wide_declick_and_qml_ranges(self):
        # Negative syllable gain [-12, +6] dB
        shape = ((0.1, 0.0), (0.15, 1.0), (0.25, 1.0), (0.3, 0.0))
        row = chorus_gain.SyllableGain('a', 0.1, 0.3, -14.0, 4.0, -6.0, shape)
        edit = row.edit('v1')
        self.assertEqual(edit.value, -6.0)
        proj = chorus_project.ChorusProject.fresh()
        applied = chorus_gain.apply_syllables(proj, 'v1', (row,))
        self.assertEqual(len(applied.edits_for('v1', chorus_project.SYLLABLE_GAIN)), 1)

        rate = 44100
        pcm = np.full((rate, 1), 0.5, dtype=np.float32)
        chorus_gain.render_syllable_gains(pcm, rate, (edit,), lambda: None)
        self.assertLess(float(np.abs(pcm[int(0.2 * rate), 0])), 0.30)

        # Wide declick selection auto-locates and removes impulse click
        t = np.arange(rate, dtype=np.float32) / rate
        clean = (0.15 * np.sin(2.0 * np.pi * 220.0 * t))[:, None].astype(np.float32)
        damaged = clean.copy()
        click_idx = int(0.30 * rate)
        damaged[click_idx:click_idx + 2, 0] = 0.95
        wide_edit = chorus_project.Edit('v1', 'repair', 0.20, 0.40, 1.0, manual=True, basis='declick')
        chorus_restoration.repair(damaged, rate, (wide_edit,), 0, lambda: None)
        self.assertLess(float(np.max(np.abs(damaged[click_idx - 5:click_idx + 5]))), 0.35)

        qml = (ROOT / 'src/quick_ui/ChorusInspectorPane.qml').read_text(encoding='utf-8')
        self.assertIn('from: -60000; to: 60000', qml)
        self.assertIn('from: -12;', qml)


@unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 not available in bare CI L0')
class WaveU2QtControllerTests(unittest.TestCase):
    def test_quick_chorus_and_quick_mixdown_unlocks(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QGuiApplication
        from tests.qt_harness import pump
        from vwa.ui.quick_chorus import QuickChorus
        from vwa.ui.quick_mixdown import QuickMixdown
        from vwa.ui.quick_work import WorkerLane

        app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            wav = _write_wav(root / 'v1.wav', seconds=0.5)
            wav2 = _write_wav(root / 'v2.wav', seconds=0.5, freq=330.0)
            midi = _write_simple_midi(root / 'prep.mid', pitch=62)

            # QuickChorus unlocks
            chorus = QuickChorus(None)
            self.addCleanup(chorus.close)
            chorus.importAudio('vocal', [QUrl.fromLocalFile(str(wav)), QUrl.fromLocalFile(str(wav2))])
            deadline = time.monotonic() + 10.0
            while chorus.worker.kind and time.monotonic() < deadline:
                pump(app, 20)
            self.assertEqual(len(chorus.project.tracks), 2)
            t1, t2 = chorus.project.tracks

            # CM-6: _tracks_compatible remains True when another track is muted or renamed
            snap = chorus.project
            chorus.mute(t2.id)
            chorus.trackName(t2.id, 'Renamed Harmony')
            self.assertTrue(chorus._tracks_compatible(snap, (t1.id,)))

            # CM-6: trackRole preserves edits across vocal -> guide -> vocal
            chorus.selectRange(0.05, 0.40)
            chorus.editSelection('gain', 3.0)
            self.assertEqual(len(chorus.project.edits_for(t1.id, 'gain')), 1)
            chorus.trackRole(t1.id, 'guide')
            self.assertEqual(len(chorus.project.edits_for(t1.id, 'gain')), 1)
            chorus.trackRole(t1.id, 'vocal')
            self.assertEqual(len(chorus.project.edits_for(t1.id, 'gain')), 1)

            # CM-1: re-importing an existing audio path refreshes in place instead of rejecting
            _write_wav(wav, seconds=0.6, freq=260.0)
            old_sha = chorus.project.track(t1.id).sha
            chorus.importAudio('vocal', [QUrl.fromLocalFile(str(wav))])
            deadline = time.monotonic() + 10.0
            while chorus.worker.kind and time.monotonic() < deadline:
                pump(app, 20)
            self.assertNotEqual(chorus.project.track(t1.id).sha, old_sha)
            self.assertEqual(len(chorus.project.tracks), 2)

            # CM-1: importPreparationScore accepts 'verified' preparation scores without rejecting
            chorus._prep_scores = ({'jobId': 'job-x', 'artifactId': 'art-1', 'path': str(midi)},)
            chorus.importPreparationScore(str(midi), 'preparation_draft', 'prep.mid')
            deadline = time.monotonic() + 10.0
            while chorus.worker.kind and time.monotonic() < deadline:
                pump(app, 20)
            self.assertIsNotNone(chorus.project.score)

            # CM-1: newProject auto-saves recovery draft instead of silently refusing when dirty
            with patch('vwa.state.draft_recovery.write_chorus_draft') as write_draft:
                self.assertTrue(chorus.dirty)
                chorus.newProject(False)
                self.assertTrue(write_draft.called)
                self.assertEqual(len(chorus.project.tracks), 0)

            # QuickMixdown unlocks
            worker = WorkerLane(None, 'test-mixdown')
            mix = QuickMixdown(None, worker)
            self.addCleanup(mix.close)
            mix._initialized = True
            mix._support_ready = True
            mix._state.set_source('vocal-1', wav)
            # CM-7: continuous target LUFS
            mix.setTargetLoudness(-11.5)
            self.assertAlmostEqual(mix._state.target_lufs, -11.5)
            # CM-7: preset confirm/undo survives sample-rate change & track mute
            mix._load_presets()
            preset_key = next((row['key'] for row in mix._presets if row['key'] != 'custom'), '')
            if preset_key:
                self.assertTrue(mix.previewPreset(preset_key, False, False))
                mix._state.set_sample_rate(48000.0)
                mix._state.set_track('vocal-1', 'muted', True)
                self.assertTrue(mix.confirmPreset())
                mix._state.set_track('vocal-1', 'muted', False)
                self.assertTrue(mix.undoPreset())


if __name__ == '__main__':
    unittest.main()
