"""One source-to-device and source-to-WAV render contract."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from time import perf_counter
import unittest

import numpy as np
import soundfile as sf

from vwa.app.vwa_io import resilient_tempdir
from vwa.mixdown.graph_engine import MixGraph
from vwa.mixdown.mixdown_export import execute, plan_export, render_wav
from vwa.mixdown.mixdown_ffmpeg import MixdownCancelled
from vwa.mixdown.mixdown_nodes import PEAK_CEILING, PeakGuard
from vwa.mixdown.mixdown_workspace_state import MixdownWorkspaceState


class MixGraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = os.environ.get('VWA_TEST_MIXDOWN_BACKEND')
        if cls.backend == 'pedalboard':
            packages = Path(os.environ['VWA_MIXDOWN_COMPONENT_PACKAGES']).resolve(strict=True)
            sys.path.insert(0, str(packages))
            cls.addClassCleanup(sys.path.remove, str(packages))

    def setUp(self):
        self.temp = resilient_tempdir(prefix='graph-')
        self.root = Path(self.temp.__enter__())
        self.addCleanup(self.temp.__exit__, None, None, None)
        self.rate = 48000
        self.excerpts = {}
        self.excerpt_starts = {}

    def request(self, count=1, seconds=.65, *, recordings=None):
        t = np.arange(round(self.rate * seconds)) / self.rate
        backing = self.root / 'backing.wav'
        bed, bed_rate = (self.excerpt(recordings[0], seconds) if recordings
                         else (.14 * np.sin(2 * np.pi * 310 * t), self.rate))
        self.rate = bed_rate
        sf.write(backing, bed, bed_rate, subtype='FLOAT')
        vocals = []
        for i in range(count):
            path = self.root / f'voice-{i}.wav'
            if recordings:
                audio, source_rate = self.excerpt(recordings[(i + 1) % len(recordings)], seconds)
            else:
                source_rate = self.rate
                audio = .20 * np.sin(2 * np.pi * (300 + 43 * i) * t)
                audio += .1 * np.sin(2 * np.pi * (5500 + 43 * i) * t) * ((t > .13) & (t < .25))
            sf.write(path, audio, source_rate, subtype='FLOAT')
            vocals.append(dict(path=str(path), gain_db=-4., pan=(-1) ** i * .35,
                               offset_seconds=((-1) ** i) * i * .002,
                               reverb_send=.5, deess_strength=.4, bypass=i % 3 == 2))
        return dict(vocals=vocals, instrumental_path=str(backing), instrumental_db=-9.,
                    output_path=str(self.root / 'mix.wav'), width=1.15,
                    eq_bands=[dict(type='highpass', freq_hz=75., gain_db=0., q=.707, enabled=True),
                              dict(type='lowshelf', freq_hz=250., gain_db=-2., q=.8, enabled=True),
                              dict(type='bell', freq_hz=2700., gain_db=3., q=.9, enabled=True),
                              dict(type='highshelf', freq_hz=7000., gain_db=-2., q=.8, enabled=True)],
                    compression_strength=.55, reverb_enabled=True, reverb_mix=.22,
                    reverb_profile='natural', reverb_predelay_ms=16.)

    def real_recordings(self):
        folder = os.environ.get('VWA_TEST_REAL_DSP_DIR')
        if not folder:
            return ()
        recordings = sorted(path for path in Path(folder).glob('*.wav') if path.name[:2].isdigit())
        self.assertGreaterEqual(len(recordings), 3, folder)
        return recordings

    def excerpt(self, path, seconds):
        key = path, seconds
        if key in self.excerpts:
            return self.excerpts[key]
        with sf.SoundFile(path) as source:
            rate = source.samplerate
            preferred = round(float(os.environ.get('VWA_TEST_REAL_DSP_START', '0')) * rate)
            frames = round(seconds * rate)
            # The score contains rests in different parts. Each stress track
            # must actually carry signal, so use another passage when needed.
            starts = (preferred, *range(0, source.frames - frames + 1, frames))
            for start in starts:
                if not 0 <= start <= source.frames - frames:
                    continue
                source.seek(start)
                audio = source.read(frames, dtype='float32')
                if len(audio) == frames and float(np.max(np.abs(audio))) > .01:
                    self.excerpts[key] = audio, rate
                    self.excerpt_starts[path.name] = start / rate
                    return self.excerpts[key]
        self.fail(f'No active recording excerpt: {path}')

    def render_stream(self, request, pattern=(333, 257, 1024, 91), *, meters=False):
        graph = MixGraph(request, self.root / 'cache', measure_reverb=False)
        chunks = []
        try:
            self.assertEqual(graph.sample_rate, self.rate)
            if self.backend:
                self.assertEqual(graph.effects_backend, self.backend)
            while graph.position_frame < graph.duration_frames:
                size = min(pattern[len(chunks) % len(pattern)], graph.duration_frames - graph.position_frame)
                chunks.append(graph.render_block(size, capture_telemetry=meters))
            return np.concatenate(chunks), graph.loudness()
        finally:
            graph.close()

    def test_vocal_only_preview_and_export_ignore_an_empty_backing_slot(self):
        request = self.request(2)
        request.pop('instrumental_path')
        request['instrumental_solo'] = True
        live, _ = self.render_stream(request)
        plan = plan_export(request)
        self.assertEqual(len(plan.source_paths), 2)
        self.assertIsNone(plan.receipt_context()['inputs']['instrumental_path'])
        execute(plan)
        exported, _ = sf.read(plan.destination, dtype='float32', always_2d=True)
        self.assertGreater(float(np.max(np.abs(live))), .01)
        np.testing.assert_allclose(live, exported, atol=1e-5)

    def test_callback_and_pcm24_export_match(self):
        recordings = self.real_recordings()
        request = self.request(2, seconds=8. if recordings else .65, recordings=recordings)
        live, live_meter = self.render_stream(request, meters=True)
        plan = plan_export(request)
        report = execute(plan)
        exported, rate = sf.read(plan.destination, dtype='float32', always_2d=True)
        difference = float(np.max(np.abs(live - exported)))
        self.assertEqual(rate, self.rate)
        if self.backend:
            self.assertEqual(report['effects_backend'], self.backend)
        self.assertLess(difference, 1e-5)
        self.assertLess(abs(live_meter['integrated_lufs'] - report['integrated_lufs']), .35)
        self.assertLess(abs(live_meter['true_peak_dbtp'] - report['true_peak_dbtp']), .35)
        self.assertEqual(report['export_guard_warnings'], {
            'has_solo_tracks': False, 'global_bypass_active': False})
        for source in plan.sources:
            self.assertTrue(source.unchanged())
        print('DSP_PARITY ' + json.dumps({
            'backend': report['effects_backend'], 'max_abs_error': difference, 'frames': len(exported),
            'sample_rate': rate, 'export_lufs': report['integrated_lufs'],
            'export_true_peak_dbtp': report['true_peak_dbtp'],
            'stream_lufs': live_meter['integrated_lufs'],
            'stream_true_peak_dbtp': live_meter['true_peak_dbtp'],
            'recordings': self.excerpt_starts, 'fixture': 'recorded' if recordings else 'synthetic',
        }))

    def test_sixteen_track_pressure_and_track_count_beyond_sixteen(self):
        recordings = self.real_recordings()
        request = self.request(15, seconds=3. if recordings else 1., recordings=recordings)
        start = perf_counter()
        live, meter = self.render_stream(request, pattern=(512,))
        elapsed = perf_counter() - start
        self.assertTrue(np.isfinite(live).all())
        self.assertLessEqual(float(np.max(np.abs(live))), PEAK_CEILING + 1e-6)
        self.assertTrue(np.isfinite(meter['integrated_lufs']))
        print('DSP_PRESSURE ' + json.dumps({
            'backend': self.backend, 'tracks': 16, 'audio_seconds': len(live) / self.rate,
            'wall_seconds': elapsed, 'lufs': meter['integrated_lufs'],
            'true_peak_dbtp': meter['true_peak_dbtp'], 'max_sample_peak': float(np.max(np.abs(live))),
            'recordings': self.excerpt_starts, 'fixture': 'recorded' if recordings else 'synthetic',
        }))
        extended = self.request(19, seconds=.55)
        extended['reverb_enabled'] = False
        result, _ = self.render_stream(extended)
        self.assertEqual(result.shape, (round((.55 + .036) * self.rate), 2))
        state = MixdownWorkspaceState(output=self.root / 'outside.wav')
        initial = len(state.tracks)
        for _ in range(24):
            state.add_vocal()
        self.assertEqual(len(state.tracks), initial + 24)

    def test_bypass_solo_16bit_and_cancellation(self):
        request = self.request(2)
        request['vocals'][1]['solo'] = True
        request.update(bypass_processing=True, bit_depth=16)
        plan = plan_export(request)
        self.assertEqual(plan.export_guard_warnings, {
            'has_solo_tracks': True, 'global_bypass_active': True})
        dry, _ = self.render_stream(request)
        wet = deepcopy(request)
        wet['bypass_processing'] = False
        processed, _ = self.render_stream(wet)
        self.assertGreater(float(np.max(np.abs(dry - processed[:len(dry)]))), .01)
        with self.assertRaises(MixdownCancelled):
            render_wav(request, cancel=lambda: True)
        self.assertFalse(plan.destination.exists())
        report = render_wav(request)
        self.assertEqual(sf.info(report['output_path']).subtype, 'PCM_16')
        # Wave U2 (CM-2): explicit overwrite=False refuses overwrite; default overwrite=True replaces atomically.
        with self.assertRaises(FileExistsError):
            render_wav(request, overwrite=False)
        replaced = render_wav(request)
        self.assertEqual(sf.info(replaced['output_path']).subtype, 'PCM_16')

    def test_individual_track_effects_share_the_export_graph(self):
        request = self.request(2)
        request['reverb_enabled'] = False
        request['vocals'][0]['track_fx'] = {
            'compression': True, 'threshold': -23., 'ratio': 3., 'attack': 14.,
            'release': 135., 'gate': -58., 'room': 'plate', 'wet': .22,
            'decay': .45, 'predelay': 12., 'lowCut': 180., 'highCut': 8600.,
        }
        reference, _ = self.render_stream({**request, 'bypass_processing': True}, pattern=(512,))
        live, live_meter = self.render_stream(request, pattern=(512,), meters=True)
        report = render_wav(request)
        pcm, _ = sf.read(report['output_path'], dtype='float32', always_2d=True)
        self.assertEqual(live.shape, pcm.shape)
        self.assertGreater(float(np.max(np.abs(live[:len(reference)] - reference))), 1e-3)
        self.assertLess(float(np.max(np.abs(live - pcm))), 1e-5)
        self.assertIsNotNone(live_meter['true_peak_time_ms'])
        self.assertIsNotNone(report['quality']['true_peak_time_ms'])

    def test_limiter_is_stereo_linked_and_chunk_invariant(self):
        source = np.column_stack((np.sin(np.arange(8192) / 13.) * 4.,
                                  np.sin(np.arange(8192) / 29.))).astype(np.float32)
        whole = PeakGuard(self.rate).process(source)
        limiter = PeakGuard(self.rate)
        split = np.concatenate([limiter.process(source[i:i + 127]) for i in range(0, len(source), 127)])
        np.testing.assert_allclose(split, whole, atol=2e-7)
        self.assertLessEqual(float(np.max(np.abs(split))), PEAK_CEILING + 1e-6)

    def test_backing_track_has_its_own_offset_and_processing(self):
        request = self.request()
        request.update(instrumental_solo=True, instrumental_offset_seconds=.04,
                       instrumental_eq_bands=request['eq_bands'], reverb_enabled=False)
        wet, _ = self.render_stream(request)
        request['instrumental_bypass'] = True
        dry, _ = self.render_stream(request)
        self.assertEqual(len(dry), round(.69 * self.rate))
        self.assertFalse(np.any(dry[:round(.04 * self.rate)]))
        self.assertGreater(np.max(np.abs(dry - wet)), .005)


if __name__ == '__main__':
    unittest.main()
