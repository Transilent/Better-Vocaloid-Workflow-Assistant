"""Regression: legacy reference-expression rerun must accept numpy scalar automation anchors.

v3/draft legacy request.json can carry reference_dynamics/tension/breathiness/voicing=true.
When the analyzed vocal ends while still active, report points were rounded from numpy
scalars and _automation_anchors rejected them with a false "not finite" ValueError,
crashing the exports stage of a one-click legacy rerun (matrix C-3 P0).
"""
import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(APP), str(APP / 'src')]

try:
    import numpy as np
except ImportError:  # pragma: no cover - numpy is part of the shipped runtime
    np = None

from vwa.tuning.vocal_expression import _automation_anchors


class LegacyExpressionNumpyAnchorTests(unittest.TestCase):
    @unittest.skipUnless(np is not None, "numpy required")
    def test_numpy_scalar_anchors_normalize(self):
        self.assertEqual(
            _automation_anchors([[np.float64(8.0), 0.0]]),
            [{'seconds': 8.0, 'value': 0.0, 'sample_index': 0}],
        )
        self.assertEqual(_automation_anchors([[8.0, np.float32(0.0)]])[0]['value'], 0.0)

    def test_non_real_or_non_finite_values_still_rejected(self):
        for bad in ([["8.0", 0.0]], [[True, 0.0]], [[float("nan"), 0.0]],
                    [[float("inf"), 0.0]], [[0.0, float("nan")]]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                _automation_anchors(bad)

    def test_duplicate_and_out_of_order_still_rejected(self):
        with self.assertRaises(ValueError):
            _automation_anchors([[1.0, 0.0], [1.0, 0.1]])
        with self.assertRaises(ValueError):
            _automation_anchors([[2.0, 0.0], [1.0, 0.1]])


if __name__ == '__main__':
    unittest.main(verbosity=2)
