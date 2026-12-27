"""Pure-Python & guarded-Qt regressions for P0-P2 UX contradictions and Batch 1B fixes (PM-029..PM-040)."""
from __future__ import annotations

import ast
import importlib.util
import re
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT), str(ROOT / 'tests')]
_HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None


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
        island_qml = (ROOT / 'src/quick_ui/ShellActivityIsland.qml').read_text(encoding='utf-8')
        exit_dialogs_qml = (ROOT / 'src/quick_ui/ShellExitDialogs.qml').read_text(encoding='utf-8')
        results_qml = (ROOT / 'src/quick_ui/ResultsPage.qml').read_text(encoding='utf-8')
        recovery_qml = (ROOT / 'src/quick_ui/RecoveryBanner.qml').read_text(encoding='utf-8')
        prep_qml = (ROOT / 'src/quick_ui/PreparationPage.qml').read_text(encoding='utf-8')
        settings_qml = (ROOT / 'src/quick_ui/SettingsStorageTab.qml').read_text(encoding='utf-8')

        # P0-1: UiToastStack must render inside Overlay.overlay above modals
        self.assertIn('parent: Overlay.overlay ? Overlay.overlay : null', toast_qml)
        self.assertIn('z: 10000', toast_qml)

        # P0-4: ShellActivityIsland issueRow only shows diagnostics button for error notices
        self.assertIn('isErrorNotice', island_qml)
        self.assertIn('diagnosticLabel: isErrorNotice ? island.shell.t("本机诊断") : ""', island_qml)

        # P0-6: Exit dialogs only set discardChorusOnExit when safeSaveAndClose() succeeds
        calls = re.findall(r'root\.controller\.safeSaveAndClose\s*\(\s*\)', exit_dialogs_qml)
        guarded = re.findall(
            r'if\s*\(\s*root\.controller\.safeSaveAndClose\s*\(\s*\)\s*\)\s*\{?\s*'
            r'root\.shell\.discardChorusOnExit\s*=\s*true\b', exit_dialogs_qml)
        self.assertTrue(calls)
        self.assertEqual(len(calls), len(guarded))
        self.assertNotRegex(exit_dialogs_qml, r'discardChorusOnExit\s*=\s*true\s*;?\s*root\.controller\.safeSaveAndClose')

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
        methods = {n.name: n for n in ast.walk(ast.parse(bridge_src)) if isinstance(n, ast.FunctionDef)}
        guards = [n for n in ast.walk(methods['_start_task_mutation'])
                  if isinstance(n, ast.If) and ast.unparse(n.test) == 'self._notice == message']
        self.assertTrue(guards)
        for guard in guards:
            self.assertIn("self._notice = ''", [ast.unparse(stmt) for stmt in guard.body])
        close = methods['safeSaveAndClose']
        self.assertEqual([arg.arg for arg in close.args.args], ['self'])
        self.assertIn('Slot(result=bool)', [ast.unparse(d) for d in close.decorator_list])
        self.assertIn('not self._save_all_and_flush(notify=False)',
                      [ast.unparse(n.test) for n in ast.walk(close) if isinstance(n, ast.If)])

    def test_runtime_hard_locks_include_tuning_dirty_and_playback(self):
        from vwa.state.task_actions_service import task_reference_groups

        dirty_tune = type('T', (), {'view': {'job': 'C:/jobs/a', 'busy': False, 'draftDirty': True}})()
        preview = type('P', (), {'playing': True})()
        playing_tune = type('T', (), {'view': {'job': 'C:/jobs/b', 'busy': False}, '_review_preview': preview})()

        hard_dirty = task_reference_groups(tuning=dirty_tune, hard_only=True)
        hard_play = task_reference_groups(tuning=playing_tune, hard_only=True)
        self.assertEqual(len(hard_dirty), 1)
        self.assertIn('未保存或试听中', hard_dirty[0]['label'])
        self.assertEqual(len(hard_play), 1)
        self.assertIn('未保存或试听中', hard_play[0]['label'])

    @unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 unavailable in --ci-l0')
    def test_runtime_release_idle_references_and_safe_save_failure_propagation(self):
        from vwa.ui.quick_bridge import QuickBridge
        from vwa.ui.quick_delivery import QuickDelivery
        from vwa.ui.quick_mixdown import QuickMixdown
        from vwa.ui.quick_tuning import QuickTuning

        # Confirm real panel classes expose the exact release methods invoked by _release_idle_references
        self.assertTrue(hasattr(QuickMixdown, 'clearTracks'))
        self.assertTrue(hasattr(QuickTuning, 'clearProject'))
        self.assertTrue(hasattr(QuickDelivery, 'clearProject'))

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = (Path(tmp) / 'job1').resolve()
            job.mkdir()
            called = []

            class FakeMixdown:
                view = {'playing': False, 'busy': False, 'job': str(job), 'result': ''}
                tracks = []
                def clearTracks(self):
                    called.append('mixdown.clearTracks')

            class FakeChorus:
                dirty = False
                _intent = False
                worker = type('W', (), {'kind': ''})()
                source_paths = (str(job / 'audio.wav'),)
                def newProject(self, replace_dirty=False):
                    called.append(('chorus.newProject', replace_dirty))

            class FakeTuning:
                view = {'busy': False, 'draftDirty': False, 'job': str(job), 'source': '', 'candidate': '', 'savedCopy': ''}
                _dirty = False
                def clearProject(self):
                    called.append('tuning.clearProject')

            job_str = str(job)

            class FakeDelivery:
                view = {'busy': False, 'job': job_str}
                job = job_str
                pending = {}
                def clearProject(self):
                    called.append('delivery.clearProject')

            panels = {'mixdown': FakeMixdown(), 'chorus': FakeChorus(), 'tuning': FakeTuning(), 'delivery': FakeDelivery()}
            fake_songs = type('S', (), {
                'current': {'id': str(job)},
                '_set_job': staticmethod(lambda val, persist=False: called.append(('songs._set_job', val, persist))),
            })()
            fake_bridge = type('B', (), {
                'loaded_panel': staticmethod(lambda name: panels.get(name)),
                'songs': fake_songs,
            })()
            QuickBridge._release_idle_references(fake_bridge, [str(job)])
            self.assertEqual(called, [
                'mixdown.clearTracks',
                ('chorus.newProject', False),
                'tuning.clearProject',
                'delivery.clearProject',
                ('songs._set_job', None, False),
            ])

            # Confirm _save_all_and_flush treats recovery/delivery False returns as failure and uses 'success' when ok
            toasts = []
            ok_bridge = type('B', (), {
                '_preparation_writes': type('PW', (), {'flush': staticmethod(lambda _t: True)})(),
                '_recovery': type('R', (), {'flush_all': staticmethod(lambda: False)})(),
                'loaded_panel': staticmethod(lambda _n: None),
                'pushToast': staticmethod(lambda msg, kind: toasts.append((msg, kind))),
            })()
            self.assertFalse(QuickBridge._save_all_and_flush(ok_bridge, notify=True))
            self.assertEqual(toasts[-1][1], 'warning')

            ok_bridge2 = type('B', (), {
                '_preparation_writes': type('PW', (), {'flush': staticmethod(lambda _t: True)})(),
                '_recovery': type('R', (), {'flush_all': staticmethod(lambda: True)})(),
                'loaded_panel': staticmethod(lambda _n: None),
                'pushToast': staticmethod(lambda msg, kind: toasts.append((msg, kind))),
            })()
            self.assertTrue(QuickBridge._save_all_and_flush(ok_bridge2, notify=True))
            self.assertEqual(toasts[-1][1], 'success')

    @unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 unavailable in --ci-l0')
    def test_runtime_chorus_save_project_supports_zero_arg_slot_and_recovery_skip_song_apply(self):
        from vwa.ui.quick_chorus import QuickChorus
        from vwa.ui.quick_recovery import QuickRecoveryBridge

        # Zero-arg saveProject() slot must exist for Ctrl+S shortcut in ChorusPage.qml
        mo = QuickChorus.staticMetaObject
        sigs = [mo.method(i).methodSignature().data().decode('utf-8') for i in range(mo.methodCount())]
        self.assertIn('saveProject()', sigs)
        self.assertIn('saveProject(QUrl)', sigs)

        # RecoveryBanner must not call unguarded controller.navigate before restore*Draft
        recovery_qml = (ROOT / 'src/quick_ui/RecoveryBanner.qml').read_text(encoding='utf-8')
        self.assertNotIn('banner.controller.navigate(', recovery_qml)

        # QuickRecoveryBridge.restoreMixdownDraft must navigate with skip_song_apply=True and guard busy
        nav_calls = []
        toasts = []
        busy_mix = type('M', (), {'view': {'busy': True}, '_state': object()})()
        fake_rec = type('R', (), {
            '_mixdown': busy_mix,
            '_root': Path('.'),
            '_navigate_without_song_apply': lambda self, r: nav_calls.append(r),
            'toastRequested': type('Sig', (), {'emit': staticmethod(lambda m, k: toasts.append((m, k)))})(),
        })()
        QuickRecoveryBridge.restoreMixdownDraft(fake_rec)
        self.assertEqual(nav_calls, [])
        self.assertEqual(toasts[-1][1], 'warning')

    def test_runtime_single_voice_preset_roundtrip_preserves_duality_and_note_edit_add_boundary(self):
        from vwa.preparation.preparation_commands import PreparationDraft, apply_preset, make_preset_document
        from vwa.tuning.edit_policy import EditPolicy, HardBoundaryError
        from vwa.tuning.note_edit_engine import NoteEditEngine

        draft = PreparationDraft().edit('voice_mode', 'single').edit('separator_model', 'duality')
        doc = make_preset_document(draft, '单轨高质预设')
        self.assertEqual(doc['payload']['options']['voice_mode'], 'single')
        self.assertEqual(doc['payload']['options']['single_separator'], 'duality')
        restored = apply_preset(PreparationDraft(), doc['payload'])
        self.assertEqual(restored.voice_mode, 'single')
        self.assertEqual(restored.separator_model, 'duality')

        # Missing duration/pitch on add raises HardBoundaryError('INVALID_GEOMETRY'), never raw KeyError
        fake_engine = object.__new__(NoteEditEngine)
        fake_engine.policy = EditPolicy()
        fake_engine.placement = lambda pid, structural=False: None
        fake_engine.timed_patch = lambda pid, note, start: dict(note)
        with self.assertRaises(HardBoundaryError) as ctx:
            NoteEditEngine.run(fake_engine, 'add', {'placement_id': 'p0', 'note': {'onset': 0}})
        self.assertEqual(ctx.exception.code, 'INVALID_GEOMETRY')

    def test_runtime_data_migration_preserves_legacy_jobs_root_and_pending_velopack_prunes_stale(self):
        from vwa.app.data_migration import migrate_legacy_data
        from vwa.app.velopack_bridge import VELOPACK_PENDING_REL, pending_velopack_update
        from vwa.app.vwa_config import load_validated_config

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            legacy = root / 'legacy'
            dst = root / 'data'
            (legacy / 'jobs' / 'song1').mkdir(parents=True)
            (legacy / 'config.json').write_text(json.dumps({'schema_version': 4}), encoding='utf-8')
            migrate_legacy_data(legacy, dst, copy_jobs=False)
            migrated_cfg, _ = load_validated_config(dst, persist_migration=False)
            roots = migrated_cfg['network_storage']['registered_job_roots']
            self.assertIn(str((legacy / 'jobs').resolve()), [str(Path(r).resolve()) for r in roots])
            self.assertEqual(
                Path(migrated_cfg['network_storage']['default_jobs_dir']).resolve(),
                (legacy / 'jobs').resolve(),
            )

            # Stale pending Velopack marker matching installed version must be auto-cleared
            marker = dst / VELOPACK_PENDING_REL
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(json.dumps({'kind': 'velopack', 'version': '4.2.0-beta.2'}), encoding='utf-8')
            self.assertIsNone(pending_velopack_update(dst, installed_version='4.2.0-beta.2'))
            self.assertFalse(marker.exists())

    @unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 unavailable in --ci-l0')
    def test_runtime_recovery_triggers_lazy_panel_and_jizura_uses_qobject_receiver(self):
        from vwa.ui.quick_recovery import QuickRecoveryBridge

        # When _mixdown starts as None (lazy-loaded in QuickBridge), restoreMixdownDraft accesses bridge.mixdown
        attached = []
        busy_mix = type('M', (), {'view': {'busy': True}, '_state': object()})()
        toasts = []

        class FakeBridge:
            @property
            def mixdown(self):
                attached.append('mixdown')
                rec._mixdown = busy_mix
                return busy_mix

        rec = type('R', (), {
            '_mixdown': None,
            '_root': Path('.'),
            'parent': staticmethod(lambda: FakeBridge()),
            '_navigate_without_song_apply': lambda self, r: None,
            'toastRequested': type('Sig', (), {'emit': staticmethod(lambda m, k: toasts.append((m, k)))})(),
        })()
        QuickRecoveryBridge.restoreMixdownDraft(rec)
        self.assertEqual(attached, ['mixdown'])
        self.assertEqual(toasts[-1][1], 'warning')

        # JIZURA callbacks must pass self as QTimer receiver for cross-thread delivery
        dlv_src = (ROOT / 'src/vwa/ui/quick_delivery.py').read_text(encoding='utf-8')
        self.assertIn('QTimer.singleShot(0, self, _apply)', dlv_src)
        self.assertNotIn('QTimer.singleShot(0, _apply)', dlv_src)

    def test_pm043_preparation_qml_exposes_one_click_core_fix_and_guards_empty_missing(self):
        prep_qml = (ROOT / 'src/quick_ui/PreparationPage.qml').read_text(encoding='utf-8')
        self.assertIn('missingItems.length > 0 && (', prep_qml)
        prep_qml = (ROOT / 'src/quick_ui/PreparationActionDock.qml').read_text(encoding='utf-8')
        self.assertIn('controller.installMissingPreparationComponents()', prep_qml)
        self.assertIn('objectName: "preparationFixComponents"', prep_qml)
        self.assertIn('page.task.recovery_action === "components"', prep_qml)

    @unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 unavailable in --ci-l0')
    def test_pm043_core_missing_components_preflight_and_batch_install(self):
        from vwa.preparation.preparation_commands import PreparationDraft
        from vwa.state.workspace_controller import WorkspaceController
        from vwa.ui.quick_bridge import QuickBridge

        state = WorkspaceController()
        state.draft = PreparationDraft().edit('language', 'zh').edit('separator_model', 'dual')
        rows = [
            {'id': 'builtin', 'title': '内置快速分离（Karaoke 2）', 'status': 'ready', 'can_use': False, 'can_install': False, 'download_bytes': 0},
            {'id': 'uvr_inst', 'title': '人声伴奏基础分离（UVR Inst HQ 3）', 'status': 'missing', 'can_use': False, 'can_install': True, 'download_bytes': 64_000_000},
            {'id': 'game', 'title': '人声自动扒谱（GAME）', 'status': 'missing', 'can_use': False, 'can_install': True, 'download_bytes': 220_000_000},
            {'id': 'rmvpe', 'title': '音高曲线提取（RMVPE）', 'status': 'ready', 'can_use': True, 'can_install': False, 'download_bytes': 0},
            {'id': 'ffmpeg', 'title': 'FFmpeg', 'status': 'ready', 'can_use': True, 'can_install': False, 'download_bytes': 0},
            {'id': 'tifa', 'title': 'TiFA', 'status': 'ready', 'can_use': True, 'can_install': False, 'download_bytes': 0},
            {'id': 'chinese', 'title': 'Qwen3-ASR', 'status': 'ready', 'can_use': True, 'can_install': False, 'download_bytes': 0},
            {'id': 'export_engine', 'title': 'LibreSVIP', 'status': 'ready', 'can_use': True, 'can_install': False, 'download_bytes': 0},
        ]
        state.set_catalog(state.runtime, rows)

        opened = []
        advanced = []
        single_installed = []

        class FakeBridge:
            componentBusy = False
            loading = False
            _closed = False
            _bundle_state = None

            def __init__(self, app_state):
                self.state = app_state

            @property
            def componentTaskPlan(self):
                return QuickBridge.componentTaskPlan.fget(self)

            def openStageTool(self, route, stage):
                opened.append((route, stage))

            def installPreparationComponent(self, cid):
                single_installed.append(cid)

            def _advance_bundle_queue(self):
                advanced.append(list((self._bundle_state or {}).get('pending') or ()))

        bridge = FakeBridge(state)
        plan = bridge.componentTaskPlan
        # Redundant ready 'builtin' must be suppressed when 'uvr_inst' is the actual missing file
        self.assertEqual(plan['missingIds'], ['uvr_inst', 'game'])
        self.assertTrue(all(item['canInstall'] for item in plan['missingComponents']))

        QuickBridge.installMissingPreparationComponents(bridge)
        self.assertEqual(opened, [('components', 'processing')])
        self.assertEqual(advanced, [['uvr_inst', 'game']])

        # Single missing installable component dispatches directly without batch bundle state
        rows[1] = {**rows[1], 'status': 'ready', 'can_use': True, 'can_install': False}
        rows[0] = {**rows[0], 'can_use': True}
        state.set_catalog(state.runtime, rows)
        bridge._bundle_state = None
        QuickBridge.installMissingPreparationComponents(bridge)
        self.assertEqual(single_installed, ['game'])


if __name__ == '__main__':
    unittest.main()
