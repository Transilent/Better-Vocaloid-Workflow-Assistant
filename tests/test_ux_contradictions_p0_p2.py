"""Pure-Python regressions for P0-P2 modal/toast/notice/lock/exit UX contradictions (PM-029..PM-032)."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT), str(ROOT / 'tests')]


class UxContradictionGuardsTests(unittest.TestCase):
    def test_hard_only_task_reference_groups_ignore_idle_loaded_panels(self):
        from vwa.state.task_actions_service import task_reference_groups

        idle_mix = type('M', (), {'view': {'job': 'C:/jobs/a', 'playing': False, 'busy': False}})()
        idle_tune = type('T', (), {'view': {'job': 'C:/jobs/a', 'busy': False}})()
        busy_mix = type('M', (), {'view': {'job': 'C:/jobs/b', 'playing': True, 'busy': False}})()

        # Idle loaded panels are included when hard_only=False, excluded when hard_only=True
        soft = task_reference_groups(mixdown=idle_mix, tuning=idle_tune, hard_only=False)
        hard = task_reference_groups(mixdown=idle_mix, tuning=idle_tune, hard_only=True)
        self.assertTrue(soft)
        self.assertEqual(hard, [])

        # Actively playing mixdown remains a hard blocker under hard_only=True
        hard_busy = task_reference_groups(mixdown=busy_mix, hard_only=True)
        self.assertEqual(len(hard_busy), 1)
        self.assertIn('正在播放', hard_busy[0]['label'])

    def test_qml_toast_overlay_and_modal_inline_error_contracts(self):
        toast_qml = (ROOT / 'src/quick_ui/UiToastStack.qml').read_text(encoding='utf-8')
        main_qml = (ROOT / 'src/quick_ui/Main.qml').read_text(encoding='utf-8')
        results_qml = (ROOT / 'src/quick_ui/ResultsPage.qml').read_text(encoding='utf-8')
        recovery_qml = (ROOT / 'src/quick_ui/RecoveryBanner.qml').read_text(encoding='utf-8')
        prep_qml = (ROOT / 'src/quick_ui/PreparationPage.qml').read_text(encoding='utf-8')
        settings_qml = (ROOT / 'src/quick_ui/SettingsPage.qml').read_text(encoding='utf-8')

        # P0-1: UiToastStack must render inside Overlay.overlay above modals
        self.assertIn('parent: Overlay.overlay ? Overlay.overlay : null', toast_qml)
        self.assertIn('z: 10000', toast_qml)

        # P0-4: Main.qml issueRow only shows diagnostics button for error notices
        self.assertIn('isErrorNotice', main_qml)
        self.assertIn('diagnosticLabel: isErrorNotice ? window.t("本机诊断") : ""', main_qml)

        # P0-6: Exit dialogs only set discardChorusOnExit when safeSaveAndClose() succeeds
        self.assertIn('if (window.controller.safeSaveAndClose())', main_qml)
        self.assertNotIn('window.discardChorusOnExit = true\n                        window.controller.safeSaveAndClose()', main_qml)

        # P0-2 / P0-5 / P1-1: ResultsPage tracks workBusy, shows inline cleanup errors, and supports skip-blocked
        self.assertIn('controller.workBusy', results_qml)
        self.assertIn('objectName: "resultsCleanupInlineError"', results_qml)
        self.assertIn('objectName: "resultsCleanupSkipBlocked"', results_qml)
        self.assertIn('page.history.preflightClear', results_qml)

        # P1-4: RecoveryBanner requires confirmation dialog before discarding crash draft
        self.assertIn('objectName: "recoveryDiscardDialog"', recovery_qml)
        self.assertIn('objectName: "recoveryDiscardConfirmButton"', recovery_qml)

        # P2-1 / P2-3: PreparationPage preserves redo through missingComponentDialog; SettingsPage guards workBusy
        self.assertIn('_pendingRedo', prep_qml)
        self.assertIn('!page.workspace.workBusy', settings_qml)

    def test_start_task_mutation_clears_notice_and_safe_save_checks_ok(self):
        bridge_src = (ROOT / 'src/vwa/ui/quick_bridge.py').read_text(encoding='utf-8')
        self.assertIn('if self._notice == message:\n                self._notice = \'\'', bridge_src)
        self.assertIn('if not self._save_all_and_flush(notify=False):', bridge_src)
        self.assertIn('@Slot(result=bool)\n    def safeSaveAndClose(self):', bridge_src)


if __name__ == '__main__':
    unittest.main()
