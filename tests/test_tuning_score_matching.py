from types import SimpleNamespace
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from vwa.analysis.score_matching import match_vocal_to_score, _pair_score


class ScoreMatchingTests(unittest.TestCase):
    vocal = SimpleNamespace(start=0., end=.5, center_midi=60.)
    note = SimpleNamespace(start=.03, end=.53, pitch=60, lyric='La!')

    def test_empty_lane_marks_each_vocal_for_review(self):
        self.assertEqual(match_vocal_to_score([], [self.note]), ())
        result = match_vocal_to_score([self.vocal], [])[0]
        self.assertTrue(result.review)
        self.assertIsNone(result.target_pitch)

    def test_mismatched_lyric_does_not_discard_good_alignment(self):
        result = match_vocal_to_score([self.vocal], [self.note], phrase_texts=[(0, 1, 'do')])[0]
        self.assertEqual(result.target_pitch, 60)
        self.assertFalse(result.review)
        self.assertGreater(_pair_score(0, .5, 60, self.note, 'la'), _pair_score(0, .5, 60, self.note, 'do'))

    def test_reversed_mapping_and_outside_window(self):
        def match(a, b):
            return match_vocal_to_score([self.vocal], [self.note], time_to_output=lambda *_: (a, b))[0]
        self.assertIs(match(.5, 0).score_note, self.note)
        self.assertIsNone(match(1., 1.5).score_note)

    def test_conflicting_pitches_require_review(self):
        other = SimpleNamespace(start=.03, end=.53, pitch=61, lyric='la')
        vocal = SimpleNamespace(start=0., end=.5, center_midi=60.5)
        result = match_vocal_to_score([vocal], [self.note, other])[0]
        self.assertEqual(result.alternatives, (60, 61))
        self.assertTrue(result.review)


if __name__ == '__main__':
    unittest.main()
