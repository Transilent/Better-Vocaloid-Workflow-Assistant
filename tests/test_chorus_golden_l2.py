import json
import tempfile
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from tools import golden_l2_regression as golden


class GoldenReceiptTests(unittest.TestCase):
    def test_synthetic_receipt(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            path = Path(tmp) / 'runs/result.json'
            result = golden.run(path)
            self.assertEqual(json.loads(path.read_text(encoding='utf8')), result)
        self.assertEqual((result['schema_version'], result['tier'], result['material']), (1, 'L2', 'synthetic'))
        checks = result['checks']
        self.assertEqual(set(checks), {'chorus', 'curves', 'mcp', 'svp', 'vsqx', 'vpr', 'ustx', 'acep'})
        self.assertTrue(result['passed'], checks)
        self.assertEqual(set(checks['curves']['channels']), {'voicing', 'tension', 'loudness'})
        self.assertIn('song_ops', checks['mcp']['tools'])


if __name__ == '__main__':
    unittest.main()
