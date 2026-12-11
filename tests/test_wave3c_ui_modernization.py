"""Wave 3C UI modernization, QUndoStack, typed list models, and controller decomposition tests."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'
for entry in (str(APP), str(SRC)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


class Wave3CUiBaseTests(unittest.TestCase):
    """Static & pure-Python verification of 3C-1 UI base unification and RouteSpec."""

    def test_workspace_theme_clone_removed(self):
        self.assertFalse((SRC / 'quick_ui' / 'core' / 'WorkspaceTheme.qml').exists())
        for qml in (SRC / 'quick_ui').rglob('*.qml'):
            text = qml.read_text(encoding='utf-8')
            self.assertNotIn('WorkspaceTheme', text, f'Stale WorkspaceTheme reference in {qml.name}')

    def test_main_qml_uses_hibernation_not_45s_pruner(self):
        main_qml = (SRC / 'quick_ui' / 'Main.qml').read_text(encoding='utf-8')
        self.assertNotIn('pagePruner', main_qml)
        self.assertNotIn('prunePages', main_qml)
        self.assertNotIn('45000', main_qml)
        self.assertIn('active: visited', main_qml)
        self.assertIn('pageActive', main_qml)
        self.assertIn('property: "translator"', main_qml)

    def test_uislider_uses_qt6_binding_restore_mode(self):
        slider_qml = (SRC / 'quick_ui' / 'UiSlider.qml').read_text(encoding='utf-8')
        self.assertIn('restoreMode: Binding.RestoreBinding', slider_qml)
        self.assertNotIn('adjustmentStep', slider_qml)

    def test_tuning_timeline_eliminated_json_binding_churn(self):
        timeline_qml = (SRC / 'quick_ui' / 'TuningTimeline.qml').read_text(encoding='utf-8')
        self.assertNotIn('JSON.stringify', timeline_qml)
        self.assertNotIn('JSON.parse', timeline_qml)

    def test_typed_route_spec_registry(self):
        from vwa.state.workspace_routes import (
            PAGE_SPECS,
            ROUTE_BY_ID,
            ROUTE_SPECS,
            RouteSpec,
            canonical_route,
            is_stage_tool,
            resolve_route,
            restorable_routes,
            same_section,
        )

        self.assertEqual(len(ROUTE_SPECS), len(PAGE_SPECS))
        self.assertIsInstance(ROUTE_BY_ID['processing'], RouteSpec)
        self.assertEqual(canonical_route('workflow'), 'processing')
        self.assertEqual(canonical_route('subtitles'), 'processing')
        self.assertEqual(canonical_route('storage'), 'updates')
        self.assertEqual(canonical_route('unknown_route', default='processing'), 'processing')
        self.assertTrue(is_stage_tool('components'))
        self.assertFalse(is_stage_tool('audio_mixdown'))
        self.assertTrue(same_section('publishing', 'video_mixdown'))
        self.assertTrue(same_section('workflow', 'processing'))
        self.assertFalse(same_section('tuning', 'chorus'))
        self.assertIsNotNone(resolve_route(ROUTE_BY_ID['audio_mixdown']))
        restorable = restorable_routes()
        self.assertIn('audio_mixdown', restorable)
        self.assertNotIn('components', restorable)

    def test_vertical_controller_decomposition_bounds(self):
        facades = {
            'quick_tuning.py': 2200,
            'quick_bridge.py': 1700,
            'quick_chorus.py': 1500,
            'quick_mixdown.py': 1500,
        }
        for name, ceiling in facades.items():
            lines = len((SRC / 'vwa' / 'ui' / name).read_text(encoding='utf-8').splitlines())
            self.assertLessEqual(lines, ceiling, f'{name} has {lines} lines > {ceiling}')

        slices = (
            'quick_tuning_studio.py',
            'quick_tuning_review.py',
            'quick_tuning_edits.py',
            'quick_tuning_presets.py',
            'quick_bridge_preparation.py',
            'quick_bridge_tasks.py',
            'quick_chorus_edits.py',
            'quick_chorus_playback.py',
            'quick_mixdown_controls.py',
            'quick_mixdown_presets.py',
            'quick_undo.py',
            'quick_models.py',
        )
        for name in slices:
            self.assertTrue((SRC / 'vwa' / 'ui' / name).is_file(), f'Missing Wave 3C slice {name}')


class Wave3CQtRuntimeTests(unittest.TestCase):
    """Qt6 offscreen verification of QUndoStack, TypedDictListModel, UiSlider bindings, and controller MRO."""

    @classmethod
    def _qt_available(cls) -> bool:
        try:
            import PySide6  # noqa: F401
            return True
        except ImportError:
            return False

    def test_qt_undo_history_snapshot_and_command_modes(self):
        if not self._qt_available():
            self.skipTest('PySide6 not provisioned in this light environment')
        from PySide6.QtGui import QGuiApplication, QUndoStack
        from vwa.ui.quick_undo import QtUndoHistory

        _app = QGuiApplication.instance() or QGuiApplication([])
        history = QtUndoHistory(limit=2)
        self.assertIsInstance(history.stack, QUndoStack)
        self.assertFalse(history.can_undo)
        self.assertFalse(history.can_redo)

        state = {'v': 0}
        undo_signals: list[bool] = []
        history.canUndoChanged.connect(undo_signals.append)

        # Record 3 edits against limit=2 -> oldest (v=0) is evicted by QUndoStack
        for nxt in (1, 2, 3):
            history.record(state['v'])
            state['v'] = nxt
        self.assertTrue(history.can_undo)
        self.assertEqual(history.count, 2)
        self.assertIn(True, undo_signals)

        # Undo 3 -> 2 -> 1, then further undo returns False
        self.assertTrue(history.undo(state['v'], lambda prev: state.__setitem__('v', prev)))
        self.assertEqual(state['v'], 2)
        self.assertTrue(history.can_redo)
        self.assertTrue(history.undo(state['v'], lambda prev: state.__setitem__('v', prev)))
        self.assertEqual(state['v'], 1)
        self.assertFalse(history.undo(state['v'], lambda prev: state.__setitem__('v', prev)))

        # Redo 1 -> 2 -> 3
        self.assertTrue(history.redo(state['v'], lambda nxt: state.__setitem__('v', nxt)))
        self.assertEqual(state['v'], 2)
        self.assertTrue(history.redo(state['v'], lambda nxt: state.__setitem__('v', nxt)))
        self.assertEqual(state['v'], 3)
        self.assertFalse(history.can_redo)

        # Explicit QUndoCommand callback mode
        history.clear()
        self.assertEqual(history.count, 0)
        box = [10]
        history.push_command('Add 5', lambda: box.__setitem__(0, box[0] - 5), lambda: box.__setitem__(0, box[0] + 5))
        self.assertEqual(box[0], 15)
        self.assertEqual(history.undo_text, 'Add 5')
        self.assertTrue(history.undo())
        self.assertEqual(box[0], 10)
        self.assertTrue(history.redo())
        self.assertEqual(box[0], 15)

    def test_typed_list_model_incremental_diff_and_proxy_filter(self):
        if not self._qt_available():
            self.skipTest('PySide6 not provisioned in this light environment')
        from PySide6.QtGui import QGuiApplication
        from vwa.ui.quick_models import FilteredListProxyModel, TypedDictListModel

        _app = QGuiApplication.instance() or QGuiApplication([])
        model = TypedDictListModel(
            None,
            (('id', 'id'), ('title', 'title'), ('state', 'state')),
            key_field='id',
        )
        resets = []
        inserts = []
        updates = []
        model.modelReset.connect(lambda: resets.append(1))
        model.rowsInserted.connect(lambda _p, first, last: inserts.append((first, last)))
        model.dataChanged.connect(lambda tl, br, _r: updates.append((tl.row(), br.row())))

        model.replace_rows([
            {'id': 'a', 'title': 'Song Alpha', 'state': 'done'},
            {'id': 'b', 'title': 'Song Beta', 'state': 'running'},
        ])
        self.assertEqual(model.count, 2)
        self.assertEqual(model.rowAt(0)['title'], 'Song Alpha')

        # Incremental update + append should NOT trigger full modelReset
        resets.clear()
        inserts.clear()
        updates.clear()
        model.replace_rows([
            {'id': 'a', 'title': 'Song Alpha', 'state': 'done'},
            {'id': 'b', 'title': 'Song Beta v2', 'state': 'done'},
            {'id': 'c', 'title': 'Song Gamma', 'state': 'failed'},
        ])
        self.assertEqual(len(resets), 0)
        self.assertTrue(inserts or updates)
        self.assertEqual(model.count, 3)

        proxy = FilteredListProxyModel(search_fields=('title', 'state'))
        proxy.setSourceModel(model)
        self.assertEqual(proxy.rowCount(), 3)
        proxy.setQuery('gamma')
        self.assertEqual(proxy.rowCount(), 1)
        proxy.setQuery('')
        proxy.set_predicate(lambda row: row.get('state') == 'done')
        self.assertEqual(proxy.rowCount(), 2)

    def test_uislider_preserves_external_binding_on_edit(self):
        if not self._qt_available():
            self.skipTest('PySide6 not provisioned in this light environment')
        from PySide6.QtCore import QObject, QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtTest import QTest

        _app = QGuiApplication.instance() or QGuiApplication([])
        engine = QQmlApplicationEngine()
        engine.addImportPath(str(SRC / 'quick_ui'))
        qml = '''
        import QtQuick
        import QtQuick.Window
        import VwaTheme

        Window {
            id: win
            width: 320; height: 120; visible: true
            property real modelGain: 0.25
            property real lastMoved: -1
            UiSlider {
                id: boundSlider
                objectName: "boundSlider"
                width: 280
                from: 0; to: 1; stepSize: 0.01
                value: win.modelGain
                onMoved: {
                    win.lastMoved = value
                    win.modelGain = value
                }
            }
        }
        '''
        engine.loadData(qml.encode('utf-8'), QUrl.fromLocalFile(str(SRC / 'quick_ui' / '_bound_slider_test.qml')))
        roots = engine.rootObjects()
        self.assertTrue(roots, 'Failed to load bound UiSlider scene')
        win = roots[0]
        try:
            QTest.qWait(30)
            slider = win.findChild(QObject, 'boundSlider')
            self.assertIsNotNone(slider)
            # Trigger editValue through QML meta-object
            slider.editValue(0.75, True)
            QTest.qWait(20)
            self.assertAlmostEqual(win.property('lastMoved'), 0.75, places=3)
            self.assertAlmostEqual(slider.property('value'), 0.75, places=3)
            # Verify external binding is STILL intact after editValue!
            win.setProperty('modelGain', 0.40)
            QTest.qWait(20)
            self.assertAlmostEqual(slider.property('value'), 0.40, places=3)
        finally:
            win.close()

    def test_decomposed_controllers_expose_mixin_slots_on_metaobject(self):
        if not self._qt_available():
            self.skipTest('PySide6 not provisioned in this light environment')
        from vwa.ui.quick_bridge import QuickBridge
        from vwa.ui.quick_bridge_preparation import QuickBridgePreparationMixin
        from vwa.ui.quick_bridge_tasks import QuickBridgeTasksMixin
        from vwa.ui.quick_chorus import QuickChorus
        from vwa.ui.quick_chorus_edits import QuickChorusEditsMixin
        from vwa.ui.quick_chorus_playback import QuickChorusPlaybackMixin
        from vwa.ui.quick_mixdown import QuickMixdown
        from vwa.ui.quick_mixdown_controls import QuickMixdownControlsMixin
        from vwa.ui.quick_mixdown_presets import QuickMixdownPresetsMixin
        from vwa.ui.quick_tuning import QuickTuning
        from vwa.ui.quick_tuning_edits import QuickTuningEditsMixin
        from vwa.ui.quick_tuning_presets import QuickTuningPresetsMixin
        from vwa.ui.quick_tuning_review import QuickTuningReviewMixin
        from vwa.ui.quick_tuning_studio import QuickTuningStudioMixin

        self.assertTrue(issubclass(QuickTuning, (QuickTuningStudioMixin, QuickTuningReviewMixin, QuickTuningEditsMixin, QuickTuningPresetsMixin)))
        self.assertTrue(issubclass(QuickBridge, (QuickBridgePreparationMixin, QuickBridgeTasksMixin)))
        self.assertTrue(issubclass(QuickChorus, (QuickChorusEditsMixin, QuickChorusPlaybackMixin)))
        self.assertTrue(issubclass(QuickMixdown, (QuickMixdownControlsMixin, QuickMixdownPresetsMixin)))

        for cls, expected_slots in (
            (QuickTuning, ('applyStudioStyle', 'applyReviewFix', 'undoRegions', 'exportCandidate')),
            (QuickBridge, ('startPreparation', 'refreshTasks', 'installSelected', 'deleteSelectedTask')),
            (QuickChorus, ('autoAlignScore', 'analyze', 'exportStems', 'togglePlay')),
            (QuickMixdown, ('setBand', 'alignStudioTrack', 'exportMix', 'undoPreset')),
        ):
            meta = cls.staticMetaObject
            method_names = {bytes(meta.method(i).name()).decode('utf-8') for i in range(meta.methodCount())}
            for slot_name in expected_slots:
                self.assertIn(slot_name, method_names, f'{cls.__name__} missing Qt meta-object slot {slot_name}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
