import unittest

import numpy as np

from vwa.formats.edit_ir import SplineAnchor
from vwa.tuning.curve_edit_engine import CurveEditEngine
from vwa.tuning.curve_evaluator import evaluate_anchors
from vwa.tuning.curve_fit import FIT_TOLERANCES, fit_editable_curve


class SparseTests(unittest.TestCase):
    def test_native_readback(self):
        x = np.arange(401)*.005
        spans = [(i/2, (i+1)/2) for i in range(4)]
        for channel, (peak, rms) in FIT_TOLERANCES.items():
            y = np.sin(2*np.pi*x)*peak*2/.12
            fit = fit_editable_curve(x, y, channel=channel, note_spans=spans,
                                     quantizer=round if channel == 'vocaloid_7bit' else None)
            error = evaluate_anchors(fit.anchors, x, mode=fit.target_mode)-y
            self.assertLessEqual(np.max(abs(error)), peak)
            self.assertLessEqual(np.sqrt(np.mean(error**2)), rms)
            if channel == 'loudness':
                self.assertTrue(.8 <= fit.reduction_ratio <= .98)
                self.assertTrue(2 <= fit.median_handles_per_note <= 6)

    def test_protected_vibrato(self):
        x = np.arange(401)
        y = 50*np.sin(2*np.pi*x/32)
        pin = SplineAnchor('artist', 29, y[29], pinned=True)
        fit = fit_editable_curve(x, y, channel='pitch', max_anchors=10, pinned_anchors=[pin],
                                 protected_times=[62, 63], note_spans=[(0, 201), (201, 400)])
        self.assertIn(pin, fit.anchors)
        self.assertTrue({8, 24, 62, 63, 201} <= {a.time for a in fit.anchors})
        self.assertTrue(fit.vibrato_budget_expanded and fit.receipt['reason'])

    def test_patch(self):
        for mode in ('linear', 'cubic'):
            lane = dict(mode=mode, points=[0, 0, 100, 1, 150, 0])
            before = lane.copy()
            receipt = CurveEditEngine.patch_region(lane, 20, 50, samples=[(20, 1), (49, 2)])
            self.assertEqual(lane['mode'], mode)
            if mode == 'linear':
                self.assertEqual(receipt.status, 'applied')
                grid = np.r_[0:20, 50:151]
                np.testing.assert_allclose(*[np.interp(grid, p[::2], p[1::2])
                                             for p in (before['points'], lane['points'])])
            else:
                self.assertEqual(receipt.status, 'conflict')
                self.assertEqual(lane, before)

    def test_editable_fit_preserves_subtle_variation_and_resists_guard_starvation(self):
        from vwa.tuning.tuning_clock import SV_QUARTER
        from vwa.tuning.tuning_expression_helpers import finalize_expression
        from vwa.tuning.vocal_expression import curve_statistics

        # 1) Subtle voicing/tension/loudness below legacy 0.04 / 0.45 thresholds must never flatten.
        x = np.arange(0, 1200, dtype=np.float64) * 7056000.0
        notes = [{'onset': int(i * SV_QUARTER), 'duration': int(SV_QUARTER * 0.8), 'pitch': 60, 'lyrics': 'a'}
                 for i in range(6)]
        envelope = np.exp(-0.5 * ((np.arange(len(x)) - 600.0) / 45.0) ** 2)
        voicing_y = 1.0 - 0.025 * envelope
        tension_y = 0.022 * envelope
        loudness_y = -0.30 * envelope
        svp = {
            'version': 135,
            'time': {
                'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
                'tempo': [{'position': 0, 'bpm': 120.0}],
            },
            'library': [],
            'tracks': [{
                'name': 'Lead Vocal',
                'mainGroup': {
                    'name': 'main',
                    'notes': notes,
                    'parameters': {
                        'voicing': {'mode': 'linear', 'points': [v for pair in zip(x.astype(np.int64).tolist(), voicing_y.tolist()) for v in pair]},
                        'tension': {'mode': 'linear', 'points': [v for pair in zip(x.astype(np.int64).tolist(), tension_y.tolist()) for v in pair]},
                        'loudness': {'mode': 'linear', 'points': [v for pair in zip(x.astype(np.int64).tolist(), loudness_y.tolist()) for v in pair]},
                    },
                },
                'mainRef': {'isInstrumental': False, 'blickOffset': 0},
            }],
        }
        report = finalize_expression(svp, mode='editable')
        self.assertEqual(report['status'], 'editable')
        params = svp['tracks'][0]['mainGroup']['parameters']
        for name in ('voicing', 'tension', 'loudness'):
            stats = curve_statistics(params, name, require_variation=True)
            self.assertGreaterEqual(stats['point_count'], 3)
            self.assertTrue(all(type(pos) is int for pos in params[name]['points'][::2]))

        # 2) Excess neutral protected_times (e.g. sparse harmony rests) must not starve real peaks.
        dense_x = np.arange(0, 2000, dtype=np.float64)
        dense_y = np.ones_like(dense_x)
        dense_y[900:1100] = 1.0 - 0.14 * np.sin(np.linspace(0, np.pi, 200))
        many_neutral_guards = [float(i) for i in range(10, 850, 4)]
        fit = fit_editable_curve(
            dense_x, dense_y, channel='voicing', note_spans=[(900, 1000), (1000, 1100)],
            protected_times=many_neutral_guards, enforce_budget=True, max_anchors=32,
        )
        vals = [a.value for a in fit.anchors]
        self.assertGreater(max(vals) - min(vals), 0.10)
        self.assertLessEqual(len(fit.anchors), 32)


if __name__ == '__main__':
    unittest.main()
