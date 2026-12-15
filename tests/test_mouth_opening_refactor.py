"""Regression tests for refactored SV2 mouthOpening extraction, vowel conditioning, and cubic export."""
from __future__ import annotations

import unittest
import numpy as np

from vwa.tuning.tuning_expression_helpers import finalize_expression
from vwa.tuning.vocal_expression import TempoMap, automation
from vwa.tuning.vocal_timbre import _SPECTRAL_CUE_SCHEMA, map_features


def _make_frames(duration_s: float = 4.0, hop: float = 0.01, pitch_midi: float = 60.0):
    t = np.arange(0.0, duration_s, hop)
    n = len(t)
    frames = np.zeros((n, 7), dtype=np.float64)
    frames[:, 0] = t
    frames[:, 1] = -8.0   # tilt
    frames[:, 2] = -25.0  # breath
    frames[:, 3] = 0.92   # periodicity
    frames[:, 4] = -18.0  # level dB
    frames[:, 5] = pitch_midi
    frames[:, 6] = 1.0    # voiced
    return t, frames


class MouthOpeningRefactorTests(unittest.TestCase):
    def test_spectral_cue_schema_bumped_to_invalidate_inverted_cache(self):
        self.assertGreaterEqual(_SPECTRAL_CUE_SCHEMA, 2)

    def test_open_positive_polarity_conservative_cap_and_sparse_knots(self):
        t, frames = _make_frames(duration_s=4.0, pitch_midi=60.0)
        intervals = [(0.1, 1.8), (2.0, 3.8)]
        pitches = [60.0, 60.0]
        # Second phrase has clearly wider F1 openness (+12 dB equivalent) than first (-6 dB)
        f1 = np.where(t < 1.9, -6.0, 12.0)
        res = map_features(
            frames, intervals, 1.0, ('mouthOpening',),
            pitches=pitches, preserve_samples=True, f1_ratio=f1,
        )['mouthOpening']
        self.assertEqual(res['status'], 'applied')
        pts = np.asarray(res['points'])
        # Sparse cubic knots even when preserve_samples=True (far fewer than 400 raw frames)
        self.assertLess(len(pts), 80)
        self.assertFalse(res['samples_preserved'])
        # Conservative safe bounds within [-0.24, +0.24]
        self.assertGreaterEqual(float(pts[:, 1].min()), -0.2401)
        self.assertLessEqual(float(pts[:, 1].max()), 0.2401)
        # Positive polarity: second (wider) phrase > first (narrower) phrase
        v1 = float(np.interp(0.95, pts[:, 0], pts[:, 1]))
        v2 = float(np.interp(2.90, pts[:, 0], pts[:, 1]))
        self.assertGreater(v2, v1 + 0.15)

    def test_vowel_conditioning_removes_intrinsic_vowel_difference(self):
        # 4 alternating phrases of /a/ (intrinsic +6) vs /i/ (intrinsic -6),
        # with one expressive belted /a/ at the end (+14 -> +8 above /a/ baseline).
        t, frames = _make_frames(duration_s=8.0, pitch_midi=60.0)
        intervals = [
            (0.2, 0.9), (1.1, 1.8),
            (2.2, 2.9), (3.1, 3.8),
            (4.2, 4.9), (5.1, 5.8),
            (6.2, 6.9), (7.1, 7.8),
        ]
        pitches = [60.0] * 8
        nuclei = ['mandarin:a', 'mandarin:i'] * 4
        f1 = np.zeros(len(t))
        for idx, (a, b) in enumerate(intervals):
            mask = (t >= a) & (t <= b)
            if idx == 6:
                f1[mask] = 14.0  # Expressively wide /a/ (+8 above normal /a/)
            else:
                f1[mask] = 6.0 if (idx % 2 == 0) else -6.0
        res = map_features(
            frames, intervals, 1.0, ('mouthOpening',),
            nuclei=nuclei, pitches=pitches, preserve_samples=True, f1_ratio=f1,
        )['mouthOpening']
        self.assertEqual(res['status'], 'applied')
        self.assertEqual(res['vowel_conditioning']['status'], 'applied')
        pts = np.asarray(res['points'])
        # Normal /a/ vs /i/ in earlier phrases should be heavily flattened near 0,
        # while the expressively wide /a/ in [6.2, 6.9] stands out cleanly positive.
        early_a = np.interp(0.55, pts[:, 0], pts[:, 1])
        early_i = np.interp(1.45, pts[:, 0], pts[:, 1])
        belted_a = np.interp(6.55, pts[:, 0], pts[:, 1])
        self.assertLess(abs(early_a - early_i), 0.12)
        self.assertGreater(belted_a, early_a + 0.08)

    def test_high_f0_damping_prevents_wild_swings_on_high_notes(self):
        t_lo, frames_lo = _make_frames(duration_s=4.0, pitch_midi=60.0)   # C4 = 261.6 Hz
        t_hi, frames_hi = _make_frames(duration_s=4.0, pitch_midi=78.0)   # F#5 = 740.0 Hz
        intervals = [(0.1, 1.2), (1.4, 2.5), (2.7, 3.8)]
        f1 = np.where(t_lo < 1.3, -4.5, np.where(t_lo < 2.6, 0.0, 4.5))
        lo = map_features(frames_lo, intervals, 1.0, ('mouthOpening',), pitches=[60.0, 60.0, 60.0], f1_ratio=f1)['mouthOpening']
        hi = map_features(frames_hi, intervals, 1.0, ('mouthOpening',), pitches=[78.0, 78.0, 78.0], f1_ratio=f1)['mouthOpening']
        lo_span = float(lo['value_max'] - lo['value_min'])
        hi_span = float(hi['value_max'] - hi['value_min'])
        self.assertGreater(lo_span, hi_span * 2.5)

    def test_cubic_mode_is_preserved_by_finalize_expression(self):
        clock = TempoMap([{'position': 0, 'bpm': 120.0}])
        pts = [[0.5, 0.0], [1.0, 0.16], [1.5, -0.08], [2.0, 0.0]]
        curve = automation(pts, clock, 0, mode='cubic')
        self.assertEqual(curve['mode'], 'cubic')
        self.assertEqual(len(curve['points']), 8)
        svp = {
            'version': 204,
            'time': {'tempo': [{'position': 0, 'bpm': 120.0}]},
            'tracks': [{
                'name': 'Lead',
                'mainRef': {'blickOffset': 0, 'isInstrumental': False},
                'mainGroup': {
                    'notes': [{'onset': 0, 'duration': 2822400000, 'pitch': 60, 'lyrics': '啊'}],
                    'parameters': {'mouthOpening': curve},
                },
            }],
        }
        receipt = finalize_expression(svp, mode='dense')
        self.assertEqual(svp['tracks'][0]['mainGroup']['parameters']['mouthOpening']['mode'], 'cubic')
        self.assertEqual(len(svp['tracks'][0]['mainGroup']['parameters']['mouthOpening']['points']), 8)
        self.assertEqual(receipt['tracks'][0]['controls']['mouthOpening']['status'], 'preserved_nonlinear')


if __name__ == '__main__':
    unittest.main()
