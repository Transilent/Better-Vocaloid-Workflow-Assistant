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


if __name__ == '__main__':
    unittest.main()
