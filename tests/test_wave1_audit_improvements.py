"""Wave 1 preparation, review and publication regressions."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from vwa.analysis.tempo_estimator import estimate_tempo
from vwa.analysis.transcription_quality import build_transcription_review_items
from vwa.formats.midi_bridge import _write_empty_midi
from vwa.formats.midi_io import inspect_midi
from vwa.preparation.lyrics_sources import is_credit
from vwa.preparation.pipeline import _silent_backing
from vwa.preparation.score_vocal_injection import _alignment_warnings
from vwa.preparation.workflow import REFERENCE_FLAGS, requires_world
from vwa.state.song_whitebox_ops import _validate_reference_alignment


class WaveOneTests(unittest.TestCase):
    def test_four_thirds_alias(self):
        # Isolate lag scoring. The 21-frame alias wins the single-lag comparison.
        def correlation(onset, reverse, mode):
            result = np.zeros(2 * len(onset) - 1)
            positive = result[len(onset) - 1:]
            positive[[0, 21, 28, 56, 112]] = [1., .55, .51, .49, .46]
            positive[27] = .33
            return result

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = Path(folder) / 'beats.wav'
            samples = np.zeros(11025 * 6)
            samples[1000:1100] = .5
            sf.write(path, samples, 11025)
            with patch('scipy.signal.fftconvolve', correlation):
                self.assertAlmostEqual(estimate_tempo(path)['effective_bpm'], 93., delta=.5)

    def splits(self, values, key):
        result = SimpleNamespace(midi_pitch=np.asarray(values), voiced_mask=None, time_step_seconds=.01)
        review = build_transcription_review_items(
            [dict(start=0., end=len(values) * .01, pitch=key)], pitch_result=result,
            pitch_spike_hints=[dict(reason='sustained_large_offset_review', note_index=0, seconds=.1)])
        return [item['suggested_action'] for item in review['items'] if item['category'] == 'under_segmented']

    def test_scoops_and_redundant_splits(self):
        self.assertFalse(self.splits([57.] * 10 + [60.6] * 21, 60))
        self.assertFalse(self.splits([63.] * 22 + [60.] * 28, 60))
        self.assertFalse(self.splits([60.] * 15 + [61.] * 16, 60))
        self.assertFalse(self.splits([57.] * 14 + [60.] * 8, 57))

    def test_off_center_step(self):
        action, = self.splits([57.] * 11 + [60.] * 20, 57)
        self.assertAlmostEqual(action['split_time'], .11)
        self.assertEqual(action['second_pitch'], 60)

    def test_d_major_tail(self):
        notes = [dict(start=i, end=i + .4, pitch=p)
                 for i, p in enumerate([66, 62, 64, 66, 67, 69, 71, 73, 74, 76, 78])]
        result = SimpleNamespace(midi_pitch=np.array([66.] * 20 + [69.6] * 20),
                                 voiced_mask=None, time_step_seconds=.01)
        items = build_transcription_review_items(notes, pitch_result=result)['items']
        action, = [item['suggested_action'] for item in items if item['category'] == 'under_segmented']
        self.assertEqual(action['second_pitch'], 69)

    def test_world_requirements(self):
        project = {'project_formats': ['svp']}
        for tier in ('notes_only', 'pitch_only'):
            self.assertFalse(requires_world(dict(project, expression_tier=tier)))
        self.assertTrue(requires_world(dict(project, expression_tier='full_reference')))
        for flag in (*REFERENCE_FLAGS, 'reference_mouth_opening'):
            self.assertTrue(requires_world({**project, flag: True}))
            self.assertFalse(requires_world({flag: True}))
            self.assertFalse(requires_world({**project, flag: True, 'target': 'separation'}))

    def test_silent_backing_and_sustained_exception(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            job = Path(folder)
            (job / 'audio').mkdir()
            backing = job / 'audio/backing.wav'
            tone = np.sin(2 * np.pi * 440 * np.arange(16000) / 16000)
            sf.write(backing, tone * .002, 16000)
            self.assertTrue(_silent_backing(job))
            _write_empty_midi(job / 'backing.mid', 93.)
            self.assertEqual(inspect_midi(job / 'backing.mid', allow_empty=True)['notes'], 0)
            sf.write(job / 'audio/lead.wav', tone * .8, 16000)
            sf.write(backing, tone * .01 * (np.arange(16000) < 3200), 16000)
            self.assertTrue(_silent_backing(job))
            sf.write(backing, tone * .01, 16000)
            self.assertFalse(_silent_backing(job))

    def test_disclaimers(self):
        for line in ('版权声明', '未经授权请勿转载', '著作权人保留权利', '禁止用于人工智能', '禁止AI模型训练'):
            self.assertTrue(is_credit(line))
        self.assertFalse(is_credit('我在风中等你'))

    def test_score_coverage_boundaries(self):
        self.assertIn('score coverage', _alignment_warnings(.99, 100, 100, .349)[0])
        self.assertFalse(_alignment_warnings(.99, 100, 100, .35))
        good = dict(confidence=.99, score_coverage=.1)
        _validate_reference_alignment([good])
        with self.assertRaisesRegex(ValueError, 'score coverage'):
            _validate_reference_alignment([good, dict(good, score_coverage=.099)])


if __name__ == '__main__':
    unittest.main()
