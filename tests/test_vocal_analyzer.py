"""Shared vocal features, content cache and optional real-audio regression."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
from shutil import copyfile
from time import perf_counter
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf

from vwa.analysis import vocal_analyzer as analyzer
from vwa.app.vwa_io import resilient_tempdir
from vwa.chorus.chorus_analysis import feature_track
from vwa.delivery.video_mixdown import ALIGNMENT_RESOLUTION, estimate_offset
from vwa.tuning.vocal_expression import energy_frames


@dataclass
class Pitch:
    time_step_seconds: float
    midi_pitch: np.ndarray
    voiced_mask: np.ndarray


class VocalAnalyzerTests(unittest.TestCase):
    def test_loudness_and_chorus_share_one_analysis_even_after_rename(self):
        with resilient_tempdir(prefix='analysis-') as folder:
            root = Path(folder)
            source = root / 'dry.wav'
            other = root / 'same content.wav'
            rate = 16000
            time = np.arange(rate) / rate
            wave = .2 * np.sin(2 * np.pi * 220 * time)
            sf.write(source, wave, rate)
            copyfile(source, other)
            with (patch.dict(os.environ, {'VWA_CAS_CACHE_DIR': str(root / 'cache')}),
                  patch.object(analyzer, '_measure', wraps=analyzer._measure) as measure):
                times, levels, info = energy_frames(source)
                track = SimpleNamespace(path=other, name=other.stem, role='vocal', check_source=lambda: None)
                features = feature_track(track, lambda: None)
                saved, _ = analyzer.analyze(other)
                self.assertEqual(measure.call_count, 1)
                np.testing.assert_array_equal(saved['rms_db'], levels)
                np.testing.assert_array_equal(saved['time'], times)
                np.testing.assert_array_equal(saved['energy'], features.energy)
                self.assertEqual(info['samplerate'], rate)
                self.assertFalse(features.wet_warning)
                files = list((root / 'cache/analysis').glob('*.npz'))
                self.assertEqual(len(files), 1)
                sf.write(other, wave * .5, rate)
                self.assertGreater(np.median(levels) - np.median(energy_frames(other)[1]), 5.9)
                self.assertEqual(measure.call_count, 2)

    def test_preparation_pitch_writes_shared_features_and_changes_model_key(self):
        with resilient_tempdir(prefix='analysis-') as folder:
            root = Path(folder)
            source = root / 'dry.wav'
            model = root / 'dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx'
            model.parent.mkdir(parents=True)
            (root / 'dependencies/vocal2midi2').mkdir()
            wave = np.zeros(1600, dtype=np.float32)
            sf.write(source, wave, 16000)
            model.write_bytes(b'first model')
            runner = SimpleNamespace(model_path=model)
            original = Pitch(.01, np.array([69., 69., np.nan, 71.]), np.array([True, True, False, True]))
            infer = Mock(return_value=original)
            with patch.dict(os.environ, {'VWA_CAS_CACHE_DIR': str(root / 'cache')}):
                analyzer.analyze(source)
                analyzer.prepared_pitch(source, wave, 16000, runner, infer, None)
                result = analyzer.prepared_pitch(source, wave, 16000, runner, infer, None)
                self.assertEqual(infer.call_count, 1)
                np.testing.assert_array_equal(result.midi_pitch, original.midi_pitch)
                track = SimpleNamespace(id='lead', path=source, name='lead', check_source=lambda: None)
                with (patch.object(analyzer, 'ROOT', root),
                      patch('vwa.chorus.chorus_model_worker.model_batch', side_effect=AssertionError('Repeated F0 work'))):
                    tuned = analyzer.infer_pitch(source, lambda: None, lambda _: None)
                    repaired = analyzer.estimate_many((track,), root, lambda: None, lambda *_: None)
                np.testing.assert_array_equal(tuned.midi_pitch, original.midi_pitch)
                np.testing.assert_array_equal(repaired['lead'][0], original.midi_pitch)
                data, _ = analyzer.analyze(source)
                np.testing.assert_allclose(data['f0'][:3], [440., 440., 0.])
                np.testing.assert_array_equal(data['confidence'], original.voiced_mask.astype(float))
                self.assertIn('note_bounds', data)
                self.assertIn('syllable_bounds', data)
                model.write_bytes(b'a different model')
                analyzer.prepared_pitch(source, wave, 16000, runner, infer, None)
                self.assertEqual(infer.call_count, 2)

    def test_real_recording_analysis_cache_and_known_sync_offset(self):
        folder = os.environ.get('VWA_TEST_REAL_DSP_DIR')
        recordings = sorted(path for path in Path(folder).glob('*.wav') if path.name[:2].isdigit()) if folder else []
        if folder:
            self.assertTrue(recordings, folder)
        recording = recordings[-1] if recordings else None
        runtime = Path(os.environ['VWA_TEST_REAL_DSP_RUNTIME']).resolve(strict=True) if recording else analyzer.ROOT
        with resilient_tempdir(prefix='real-analysis-') as temporary:
            root = Path(temporary)
            source = root / 'reference.wav'
            delayed = root / 'delayed.wav'
            start = float(os.environ.get('VWA_TEST_REAL_DSP_START', '0'))
            if recording:
                with sf.SoundFile(recording) as stream:
                    rate = stream.samplerate
                    stream.seek(round(start * rate))
                    audio = stream.read(8 * rate, dtype='float32', always_2d=True)
            else:
                rate = 16000
                t = np.arange(8 * rate) / rate
                envelope = sum(np.exp(-((t - midpoint) / width) ** 2)
                               for midpoint, width in ((.7, .3), (2.1, .5), (4.3, .45), (6.8, .7)))
                audio = (.2 * envelope * np.sin(2 * np.pi * (190 * t + 3 * t * t)))[:, None]
            self.assertEqual(len(audio), 8 * rate)
            delay = .37
            delay_frames = round(delay * rate)
            sf.write(source, audio, rate, subtype='FLOAT')
            sf.write(delayed, np.pad(.65 * audio, ((delay_frames, 0), (0, 0))), rate, subtype='FLOAT')
            with (patch.dict(os.environ, {'VWA_CAS_CACHE_DIR': str(root / 'cache')}),
                  patch.object(analyzer, 'ROOT', runtime),
                  patch.object(analyzer, '_measure', wraps=analyzer._measure) as measure):
                clock = perf_counter()
                data, info = analyzer.analyze(source)
                analyze_seconds = perf_counter() - clock
                latest, _ = analyzer.analyze(source)
                self.assertEqual(measure.call_count, 1)
                if recording:
                    pitch, pitch_seconds = self.measure_real_pitch(source, root)
            self.assertGreater(np.count_nonzero(data['active']), 50)
            self.assertGreater(len(data['syllable_bounds']), 2)
            self.assertTrue(np.isfinite(data['rms_db']).all())
            np.testing.assert_array_equal(data['rms_db'], latest['rms_db'])
            alignment = estimate_offset(source, delayed, max_shift=1.)
            self.assertTrue(alignment['accepted'], alignment)
            offset_error = abs(alignment['offset_seconds'] + delay)
            self.assertLessEqual(offset_error, ALIGNMENT_RESOLUTION)
            if not recording:
                return
            print('DSP_ANALYSIS ' + json.dumps({
                'recording': recording.name, 'fixture_start_seconds': start,
                'seconds': info.duration, 'sample_rate': rate, 'rms_frames': len(data['rms_db']),
                'activity_boundaries': len(data['syllable_bounds']), 'side_mid_db': data['side_mid_db'],
                'voiced_pitch_frames': int(np.count_nonzero(pitch.voiced_mask)),
                'median_voiced_midi': float(np.nanmedian(pitch.midi_pitch)),
                'analysis_wall_seconds': analyze_seconds, 'pitch_wall_seconds': pitch_seconds,
                'cache_pcm_features_equal': True, 'cache_pitch_equal': True,
                'expected_offset_seconds': -delay, 'offset_error_seconds': offset_error, 'alignment': alignment,
            }, ensure_ascii=False))

    def measure_real_pitch(self, source, root):
        clock = perf_counter()
        pitch = analyzer._estimate({source: 'Vocal pitch'}, root, lambda: None, lambda *_: None)[source]
        pitch_seconds = perf_counter() - clock
        with patch('vwa.chorus.chorus_model_worker.model_batch',
                   side_effect=AssertionError('Cached pitch should not need a worker')):
            cached = analyzer._estimate({source: 'Vocal pitch'}, root, lambda: None, lambda *_: None)[source]
        self.assertGreater(np.count_nonzero(pitch.voiced_mask), 100)
        self.assertTrue(np.isfinite(pitch.midi_pitch[pitch.voiced_mask]).all())
        self.assertGreaterEqual(float(np.nanmedian(pitch.midi_pitch)), 36.)
        self.assertLessEqual(float(np.nanmedian(pitch.midi_pitch)), 88.)
        np.testing.assert_array_equal(pitch.midi_pitch, cached.midi_pitch)
        return pitch, pitch_seconds


if __name__ == '__main__':
    unittest.main()
