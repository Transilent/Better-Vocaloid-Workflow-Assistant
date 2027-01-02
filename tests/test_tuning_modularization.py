"""Regression tests for Track D3b modularization of tuning_workflow.py and quick_tuning.py."""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

_HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None


class TuningModularizationStructureTests(unittest.TestCase):
    def test_module_line_bounds_and_qt_isolation(self):
        bounds = {
            'src/vwa/tuning/tuning_workflow.py': 1000,
            'src/vwa/tuning/tuning_workflow_expression.py': 1000,
            'src/vwa/tuning/tuning_workflow_handoff.py': 1000,
            'src/vwa/ui/quick_tuning.py': 1200,
            'src/vwa/ui/quick_tuning_loader.py': 1000,
            'src/vwa/ui/quick_tuning_view.py': 1000,
        }
        for rel, limit in bounds.items():
            path = ROOT / rel
            self.assertTrue(path.is_file(), f'Missing modularized file: {rel}')
            count = len(path.read_text(encoding='utf-8').splitlines())
            self.assertLessEqual(count, limit, f'{rel} has {count} lines > {limit}')

        # Domain helpers and pure view helpers must remain completely Qt-free.
        for rel in (
            'src/vwa/tuning/tuning_workflow.py',
            'src/vwa/tuning/tuning_workflow_expression.py',
            'src/vwa/tuning/tuning_workflow_handoff.py',
            'src/vwa/ui/quick_tuning_view.py',
        ):
            tree = ast.parse((ROOT / rel).read_text(encoding='utf-8'), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split('.')[0], ('PySide6', 'PyQt6', 'PyQt5'), rel)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split('.')[0], ('PySide6', 'PyQt6', 'PyQt5'), rel)

    def test_tuning_workflow_reexports_all_extracted_symbols(self):
        from vwa.tuning import tuning_workflow as tw
        from vwa.tuning import tuning_workflow_expression as twe
        from vwa.tuning import tuning_workflow_handoff as twh

        expr_symbols = (
            'EXPRESSION_CHANNELS',
            '_USTX_EXPRESSION',
            '_USTX_EXPRESSION_META',
            '_VPR_EXPRESSION',
            '_ACEP_EXPRESSION',
            '_interp_gesture_points',
            '_simplify_gesture_points',
            '_compact_expression_gestures',
            'normalize_expression_gestures',
            '_acep_to_norm',
            '_norm_to_acep',
            '_acep_curve_from_segments',
            '_paint_acep_curve_segments',
            '_ustx_expression',
            '_vpr_controller_entry',
            '_vpr_curve_from_events',
            '_expression_parts',
            '_expression_points',
            'studio_expression',
            'studio_blend_amounts',
            'blend_studio_expression',
            '_curve_sample',
            '_paint_native_curve',
            'paint_studio_expression',
        )
        for name in expr_symbols:
            self.assertIs(getattr(tw, name), getattr(twe, name), f'tuning_workflow.{name} mismatch')

        handoff_symbols = (
            'PREPARED_REFERENCE_CONTROLS',
            'PREPARED_BASE_UNAVAILABLE',
            'canonical_kind',
            '_candidate_payload',
            '_verify_roundtrip_structure',
            '_relocate_media',
            'job_projects',
            'prepared_reference_handoff',
            '_reference_base',
            '_requested_native_reference_channels',
            '_clear_requested_native_channels',
            '_prepared_pitch_inputs',
            '_GEOMETRY_EDIT_FIELDS',
            '_GEOMETRY_EDIT_OPS',
            '_is_geometry_edit',
            '_geometry_edits',
            '_prepared_edited_pitch',
            '_BACKUP_STAMP_RE',
            '_backup_project_inplace',
        )
        for name in handoff_symbols:
            self.assertIs(getattr(tw, name), getattr(twh, name), f'tuning_workflow.{name} mismatch')

        for wrapper in ('_reference_inputs', 'reference_score_geometry', 'reference_snapshot'):
            self.assertTrue(callable(getattr(tw, wrapper)))


class TuningWorkflowHelperTests(unittest.TestCase):
    def test_expression_gesture_validation_and_compaction(self):
        from vwa.tuning import tuning_workflow_expression as twe

        rows = [{'track': 0, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.0, 0.25], [1.0, 0.75]]}]
        normalized = twe.normalize_expression_gestures(rows)
        self.assertEqual(normalized, rows)
        self.assertIsNot(normalized, rows)

        with self.assertRaises(ValueError):
            twe.normalize_expression_gestures([{'track': -1, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.0, 0.0]]}])

        # Latest stroke overwrites overlapped range during compaction.
        overlapping = [
            {'track': 0, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.0, 0.2], [2.0, 0.2]]},
            {'track': 0, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.5, 0.8], [1.5, 0.8]]},
        ]
        compacted = twe._compact_expression_gestures(overlapping)
        self.assertEqual(len(compacted), 3)
        self.assertEqual(compacted[1]['points'], [[0.5, 0.8], [1.5, 0.8]])

        self.assertAlmostEqual(twe._acep_to_norm(1.5, 1.0, 0.0, 2.0), 0.5)
        self.assertAlmostEqual(twe._norm_to_acep(-0.5, 1.0, 0.0, 2.0), 0.5)
        self.assertEqual(
            twe.studio_blend_amounts({'expression_mode': 'reference'}, {'loudness': 0.4, 'tension': 0.7}),
            {'loudness': 1.0, 'tension': 0.7},
        )

    def test_handoff_helpers_and_rolling_backup(self):
        from vwa.tuning import tuning_workflow as tw
        from vwa.tuning import tuning_workflow_handoff as twh

        self.assertEqual(twh.canonical_kind('bvwa.tuning-result'), 'vwa.tuning-result')
        self.assertFalse(twh._is_geometry_edit({'note_id': 'n1', 'lyric': 'la'}))
        self.assertTrue(twh._is_geometry_edit({'note_id': 'n1', 'pitch': 64}))
        self.assertEqual(
            twh._requested_native_reference_channels('acep', {'reference_dynamics': True, 'reference_falsetto': True}),
            {'energy', 'falsetto'},
        )

        # Monkeypatching tuning_workflow._reference_base & read_source still controls reference_snapshot.
        class _FakeSnap:
            format = 'svp'
            sha256 = 'abc'
            data = {'tracks': [{'mainGroup': {'parameters': {'loudness': {'points': [0, 1]}}, 'notes': []}}]}

        class _FakeClean:
            sha256 = 'base-sha'
            data = {'tracks': [{'mainGroup': {'parameters': {}, 'notes': []}}]}

        handoff = {
            'base': (Path('clean.svp'), 'base-sha'),
            'source_sha256': 'abc',
            'applied': {0: ('loudness',)},
            'note_details': {},
            'measured_pitch': {},
        }
        with patch.object(tw, '_reference_base', return_value=(handoff['base'], {0: ('loudness',)})), \
             patch.object(tw, 'read_source', return_value=_FakeClean()), \
             patch.object(twh, 'replace', side_effect=lambda snap, **kw: kw['data']):
            restored = tw.reference_snapshot(_FakeSnap(), {}, handoff)
        self.assertEqual(restored['tracks'][0]['mainGroup']['parameters'], {})

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            src = Path(tmp) / 'demo.svp'
            src.write_text('{"version": 1}', encoding='utf-8')
            created = [twh._backup_project_inplace(src, max_backups=2) for _ in range(4)]
            self.assertTrue(all(created))
            backups = sorted((Path(tmp) / '.vwa-backups').glob('demo-*.svp'))
            self.assertEqual(len(backups), 2)


class QuickTuningPureViewTests(unittest.TestCase):
    def test_pure_view_projection_helpers_without_qt(self):
        from types import SimpleNamespace
        from vwa.ui import quick_tuning_view as qtv

        brush = {'preset': 'pop', 'strength': 0.6, 'style_recipe': None}
        self.assertEqual(qtv._view_brush(brush), {'preset': 'pop', 'strength': 0.6})

        project = SimpleNamespace(
            project={'format': 'svp', 'format_version': 130, 'path': 'demo.svp', 'sha256': 'deadbeef'},
            tracks={'t0': {'name': 'Lead', 'index': 0}},
            editable=['t0'],
            minimum=0.0,
            maximum=12.0,
            note_edits=[],
            pitch_strokes=[],
            score_editor=SimpleNamespace(clock=object()),
            reference_controls=lambda _indices: ('loudness',),
        )
        regions = [{
            'id': 'r1',
            'track_id': 't0',
            'recipe': {'preset': 'none', 'technique': 'none', 'start': 1.0, 'end': 3.5, 'strength': 0.5, 'pitch': True},
        }]
        info = qtv.build_selected_region_info(regions[0], project, set())
        self.assertEqual(info['trackName'], 'Lead')
        self.assertTrue(info['enabled'])

        rows = qtv.build_region_rows(project, regions, {'r1'})
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]['enabled'])

        batch = qtv.build_lyric_batch_view(
            {
                'rows': [{'before': 'a', 'changed': True, 'preserved': False, 'reason': ''}],
                'extra': [],
                'reason': '',
                'track': 't0',
            },
            scope_current=True,
            score_block='',
            editing_blocked=False,
            can_realign=False,
        )
        self.assertTrue(batch['canApply'])
        self.assertEqual(batch['changes'], 1)


@unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 unavailable')
class QuickTuningQtModularizationTests(unittest.TestCase):
    def test_quick_tuning_loader_mixin_mro_slots_and_zero_race_load(self):
        from PySide6.QtCore import QObject, Signal
        from PySide6.QtGui import QGuiApplication
        from vwa.ui import quick_tuning as qt
        from vwa.ui.quick_tuning_loader import QuickTuningLoaderMixin
        from vwa.ui import quick_tuning_view as qtv

        _app = QGuiApplication.instance() or QGuiApplication([])
        self.assertTrue(issubclass(qt.QuickTuning, QuickTuningLoaderMixin))
        self.assertIs(qt.build_view, qtv.build_view)
        self.assertIs(qt._view_brush, qtv._view_brush)

        meta = qt.QuickTuning.staticMetaObject
        method_names = {bytes(meta.method(i).name()).decode('utf-8') for i in range(meta.methodCount())}
        for slot_name in (
            'resolveDraftRecovery',
            'reloadLatestDraft',
            'saveDraftRevision',
            'reloadProject',
            'clearProject',
            'canDropProject',
            'chooseProject',
            'copyNotesAsCommonNote',
            'pasteNotesFromCommonNote',
            'pasteNotesFromCommonNoteAt',
        ):
            self.assertIn(slot_name, method_names, f'QuickTuning missing slot {slot_name}')

        # Verify ui.zero_race_navigation: in-flight _load supersedes via _pending_load + cancel.
        class _FakeWorker(QObject):
            changed = Signal()
            kind = 'tuning-loading'

            def __init__(self, parent=None):
                super().__init__(parent)
                self.cancelled = False

            def cancel(self):
                self.cancelled = True

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            parent = QObject()
            worker = _FakeWorker(parent)
            tuning = qt.QuickTuning(parent, worker, root=Path(tmp))
            try:
                queued = tuning._load('next.svp', 'job-dir')
                self.assertTrue(queued)
                self.assertTrue(worker.cancelled)
                self.assertIsNotNone(tuning._pending_load)
                self.assertEqual(tuning._pending_load[0], 'next.svp')
            finally:
                tuning.close()
                parent.deleteLater()


if __name__ == '__main__':
    unittest.main()
