"""Shared content keys, feature agreement, and model invalidation without a real model."""
from dataclasses import dataclass
import os
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf

from vwa.analysis import vocal_analyzer as analyzer
from vwa.app.vwa_io import resilient_tempdir
from vwa.chorus.chorus_analysis import feature_track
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


if __name__ == '__main__':
    unittest.main()
