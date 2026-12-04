"""L0 governance & wiring guard tests (invariants registry + QML/Python bindings)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

APP = Path(__file__).resolve().parents[1]
for candidate in (APP / 'src', APP):
    text = str(candidate)
    if text not in sys.path:
        sys.path.insert(0, text)

os.environ.setdefault('BVWA_TESTING', '1')
os.environ.setdefault('VWA_TESTING', '1')

from tools import verify_invariants, verify_qml_bindings


class GovernanceGuardTests(unittest.TestCase):
    def test_invariants_registry_valid_and_zero_broken_anchors(self):
        count = verify_invariants.verify(APP)
        self.assertGreaterEqual(count, 10)

    def test_qml_bindings_shortcuts_and_icon_glyphs_are_valid(self):
        stats = verify_qml_bindings.verify(APP)
        self.assertGreater(stats['glyphs'], 20)
        self.assertGreater(stats['shortcuts'], 15)
        self.assertGreater(stats['controller_refs'], 50)
        self.assertGreater(stats['visible_bindings'], 50)

    def test_parent_child_visible_deadlock_detector_catches_regression(self):
        with tempfile.TemporaryDirectory(prefix='vwa-qml-guard-') as tmp:
            qml = Path(tmp) / 'src/quick_ui/Broken.qml'
            qml.parent.mkdir(parents=True, exist_ok=True)
            qml.write_text(
                'RowLayout {\n'
                '    visible: childBtn.visible\n'
                '    Button { id: childBtn; visible: true }\n'
                '}\n',
                encoding='utf-8',
            )
            _checked, errs = verify_qml_bindings.check_parent_child_visible_deadlocks(Path(tmp))
            self.assertEqual(len(errs), 1)
            self.assertIn('childBtn', errs[0])


if __name__ == '__main__':
    unittest.main()
