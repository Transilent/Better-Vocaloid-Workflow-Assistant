"""L0 governance & wiring guard tests (invariants registry + QML/Python bindings)."""
from __future__ import annotations

import json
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

    def test_guard_references_resolve_without_importing_modules(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            registry = root / 'docs/invariants.json'
            registry.parent.mkdir()
            source = root / 'tests/check.py'
            source.parent.mkdir()
            source.write_text(
                'raise RuntimeError("must not import")\n'
                'def check():\n    def nested(): pass\n'
                'class Suite:\n    async def test_case(self): pass\n', encoding='utf-8',
            )
            row = dict(id='demo', area=['tests'], severity='must', rule='demo', anchor='tests/check.py')

            def verify(guard):
                registry.write_text(json.dumps({'invariants': [dict(row, guard=guard)]}), encoding='utf-8')
                return verify_invariants.verify(root)

            valid = 'tests/check.py::check'
            self.assertEqual(verify(valid), 1)
            self.assertEqual(verify([valid, 'tests/check.py::Suite.test_case']), 1)
            for bad in (None, [], [valid, 1], [valid, 'tests/check.py::missing'], 'tests/check.py::nested',
                        'tests/check.py::Suite.missing', 'tests/check.py::test_case', 'tests/check.py::Suite',
                        'tests/missing.py::check', 'tests/../tests/check.py::check', 'tests//check.py::check',
                        'tests/./check.py::check', r'tests\check.py::check', '/tests/check.py::check',
                        'C:/tests/check.py::check', 'tests/check.py', 'docs/invariants.json::check'):
                with self.subTest(guard=bad), self.assertRaisesRegex(ValueError, 'guard'):
                    verify(bad)

    def test_qml_bindings_shortcuts_and_icon_glyphs_are_valid(self):
        stats = verify_qml_bindings.verify(APP)
        self.assertGreater(stats['glyphs'], 20)
        self.assertGreater(stats['shortcuts'], 15)
        self.assertGreater(stats['controller_refs'], 50)
        self.assertGreater(stats['visible_bindings'], 50)

    def test_parent_child_visible_deadlock_detector_catches_regression(self):
        with tempfile.TemporaryDirectory(prefix='vwa-qml-guard-', ignore_cleanup_errors=True) as tmp:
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
