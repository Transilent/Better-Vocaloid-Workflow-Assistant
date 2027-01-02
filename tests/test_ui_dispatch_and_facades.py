"""Tests for declarative UI drop/cancel dispatch tables and public controller facades."""
from __future__ import annotations

import ast
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' if (ROOT / 'src').is_dir() else ROOT
for candidate in (SRC, ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

_HAS_PYSIDE6 = os.environ.get('BVWA_TEST_CI_L0') != '1' and importlib.util.find_spec('PySide6') is not None


def _max_elif_depth(path: Path, func_name: str) -> int:
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    target = next(
        (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == func_name),
        None,
    )
    assert target is not None, f'{func_name} not found in {path.name}'

    def _chain_len(if_node: ast.If) -> int:
        depth = 1
        cur = if_node
        while len(cur.orelse) == 1 and isinstance(cur.orelse[0], ast.If):
            depth += 1
            cur = cur.orelse[0]
        return depth

    return max((_chain_len(node) for node in ast.walk(target) if isinstance(node, ast.If)), default=0)


class DeclarativeDispatchStructureTests(unittest.TestCase):
    """Pure-Python AST checks that always run even in --ci-l0 without PySide6."""

    def test_drop_and_cancel_dispatch_chains_stay_flat(self):
        ux_path = SRC / 'vwa' / 'ui' / 'quick_ux_hub.py'
        bridge_path = SRC / 'vwa' / 'ui' / 'quick_bridge.py'
        self.assertLessEqual(_max_elif_depth(ux_path, 'routeDroppedFiles'), 2)
        self.assertLessEqual(_max_elif_depth(bridge_path, 'cancelActiveOperation'), 2)
        ux_text = ux_path.read_text(encoding='utf-8')
        bridge_text = bridge_path.read_text(encoding='utf-8')
        self.assertIn('_DROP_ROUTE_RULES', ux_text)
        self.assertIn('_CANCEL_HANDLERS', bridge_text)


@unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 unavailable in --ci-l0')
class UiDispatchAndFacadesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtGui import QGuiApplication

        cls.app = QCoreApplication.instance() or QGuiApplication([])

    def _make_fake_bridge(self):
        from PySide6.QtCore import QObject, Signal

        class _FakeWorker(QObject):
            changed = Signal()

            def __init__(self):
                super().__init__()
                self.kind = ''

        class _FakeBridge(QObject):
            activityChanged = Signal()

            def __init__(self):
                super().__init__()
                self.nav_calls: list[tuple[str, dict]] = []
                self.toasts: list[tuple[str, str]] = []
                self.accepted_prep: list[list[str]] = []
                self.chorus = MagicMock()
                self.chorus.dirty = False
                self.chorus._closed = False
                self.chorus.worker = _FakeWorker()
                self.tuning = MagicMock()
                self.converter = MagicMock()
                self.converter.worker = _FakeWorker()
                self.mixdown = MagicMock()
                self.delivery = MagicMock()

            def loaded_panel(self, _name):
                return None

            def navigate(self, route, **kwargs):
                self.nav_calls.append((route, kwargs))

            def pushToast(self, msg, kind='info'):
                self.toasts.append((msg, kind))

            def acceptPreparationFiles(self, paths):
                self.accepted_prep.append(list(paths))

        return _FakeBridge()

    def test_route_dropped_files_declarative_table_all_targets_and_guards(self):
        from vwa.ui.quick_ux_hub import QuickUxHub, _DROP_ROUTE_RULES

        self.assertEqual(len(_DROP_ROUTE_RULES), 10)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            style_f = root / 'voice.vwastyle'
            chorus_f = root / 'session.vwachorus'
            wav_f = root / 'lead.wav'
            mid_f = root / 'score.mid'
            svp_f = root / 'song.svp'
            mp4_f = root / 'video.mp4'
            for p in (style_f, chorus_f, wav_f, mid_f, svp_f, mp4_f):
                p.write_bytes(b'test')

            bridge = self._make_fake_bridge()
            hub = QuickUxHub(bridge, root=root)
            self.addCleanup(hub.deleteLater)
            self.addCleanup(bridge.deleteLater)

            cases = [
                ('style_import', [str(style_f)], 'tuning_workshop', lambda: bridge.tuning.styleBoard.importBoardStyle.assert_called_once()),
                ('chorus_project', [str(chorus_f)], 'chorus', lambda: bridge.chorus.openProject.assert_called_once()),
                ('chorus_audio', [str(wav_f)], 'chorus', lambda: bridge.chorus.importAudio.assert_called_once()),
                ('chorus_score', [str(wav_f), str(mid_f)], 'chorus', lambda: self.assertTrue(bridge.chorus.importScore.call_args.args[0].toLocalFile().endswith('score.mid'))),
                ('tuning_project', [str(svp_f)], 'tuning', lambda: bridge.tuning.chooseProject.assert_called_once()),
                ('convert_project', [str(svp_f)], 'project_convert', lambda: bridge.converter.loadSource.assert_called_once()),
                ('prep_audio', [str(wav_f)], 'processing', lambda: self.assertEqual(bridge.accepted_prep, [[str(wav_f)]])),
                ('mixdown_vocal', [str(wav_f)], 'audio_mixdown', lambda: bridge.mixdown.chooseSource.assert_called_once()),
                ('video_source', [str(mp4_f)], 'video_mixdown', lambda: bridge.delivery.pick.assert_called_once()),
            ]
            for target_id, files, expected_route, verify_fn in cases:
                with self.subTest(target_id=target_id):
                    bridge.nav_calls.clear()
                    bridge.toasts.clear()
                    hub.routeDroppedFiles(target_id, files)
                    self.assertEqual(bridge.nav_calls, [(expected_route, {'skip_song_apply': True})])
                    verify_fn()
                    self.assertEqual(len(bridge.toasts), 1)
                    self.assertEqual(bridge.toasts[0][1], 'success')

            # Mixed audio + MIDI chains score import once audio worker finishes
            bridge.nav_calls.clear()
            bridge.chorus.importAudio.reset_mock()
            bridge.chorus.importScore.reset_mock()
            bridge.chorus.worker.kind = ''
            hub.routeDroppedFiles('chorus_audio_and_score', [str(wav_f), str(mid_f)])
            self.assertEqual(bridge.nav_calls, [('chorus', {'skip_song_apply': True})])
            bridge.chorus.importAudio.assert_called_once()
            bridge.chorus.worker.changed.emit()
            bridge.chorus.importScore.assert_called_once()

            # Dirty chorus blocks chorus_project without skip_song_apply
            bridge.nav_calls.clear()
            bridge.toasts.clear()
            bridge.chorus.openProject.reset_mock()
            bridge.chorus.dirty = True
            hub.routeDroppedFiles('chorus_project', [str(chorus_f)])
            self.assertEqual(bridge.nav_calls, [('chorus', {})])
            bridge.chorus.openProject.assert_not_called()
            self.assertEqual(bridge.toasts[0][1], 'warning')
            bridge.chorus.dirty = False

            # Busy converter blocks convert_project
            bridge.nav_calls.clear()
            bridge.toasts.clear()
            bridge.converter.loadSource.reset_mock()
            bridge.converter.worker.kind = 'project-convert-run'
            hub.routeDroppedFiles('convert_project', [str(svp_f)])
            self.assertEqual(bridge.nav_calls, [('project_convert', {})])
            bridge.converter.loadSource.assert_not_called()
            self.assertEqual(bridge.toasts[0][1], 'warning')
            bridge.converter.worker.kind = ''

            # Unknown target and missing file are no-ops
            bridge.nav_calls.clear()
            bridge.toasts.clear()
            hub.routeDroppedFiles('unknown_target', [str(wav_f)])
            hub.routeDroppedFiles('prep_audio', [str(root / 'nonexistent.wav')])
            self.assertEqual(bridge.nav_calls, [])
            self.assertEqual(bridge.toasts, [])

    def test_cancel_active_operation_declarative_table(self):
        from vwa.ui.quick_bridge import QuickBridge

        class _StubLane:
            def __init__(self, op_id, kind, *, cancelling=False):
                self.activity = {'id': op_id, 'kind': kind, 'cancelling': cancelling}
                self.cancelled = False

            def cancel(self):
                self.cancelled = True

        bridge = SimpleNamespace(
            _activities=[],
            cancelOperation=MagicMock(),
            cancelPreparation=MagicMock(),
            support=MagicMock(),
            chorus=MagicMock(),
            converter=MagicMock(),
            tuning=MagicMock(),
            mixdown=MagicMock(),
        )
        lanes = [
            _StubLane('op-comp', 'component'),
            _StubLane('op-prep', 'preparation'),
            _StubLane('op-upd', 'update-download'),
            _StubLane('op-deliv', 'delivery-export'),
            _StubLane('op-style', 'style-board-source'),
            _StubLane('op-chorus', 'chorus-import'),
            _StubLane('op-conv', 'project-convert-run'),
            _StubLane('op-tune', 'tuning-loading'),
            _StubLane('op-mix', 'mixdown-export'),
            _StubLane('op-fallback', 'lyrics'),
            _StubLane('op-already', 'preparation', cancelling=True),
        ]
        bridge._activities = lanes

        for lane in lanes:
            QuickBridge.cancelActiveOperation(bridge, lane.activity['id'])

        bridge.cancelOperation.assert_called_once_with()
        bridge.cancelPreparation.assert_called_once_with()
        bridge.support.cancelUpdate.assert_called_once_with()
        self.assertTrue(lanes[3].cancelled)
        self.assertTrue(lanes[4].cancelled)
        bridge.chorus.cancel.assert_called_once_with()
        bridge.converter.cancel.assert_called_once_with()
        bridge.tuning.cancel.assert_called_once_with()
        bridge.mixdown.cancel.assert_called_once_with()
        self.assertTrue(lanes[9].cancelled)

    def test_quick_tuning_public_facades_for_phrases_and_style_board(self):
        from tests import qt_harness

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            parent, _lane, tuning = qt_harness.make_tuning(root)
            try:
                # qt_harness.make_tuning loads a sample project so we exercise live project facades
                self.assertIsNotNone(tuning.project)
                self.assertIn(tuning.active_track, tuning.project.tracks)
                self.assertIsInstance(tuning.display_source, str)
                self.assertFalse(tuning.editing_blocked)
                self.assertIsNotNone(tuning.preset_library)
                self.assertEqual(tuning.region_records, [])
                self.assertEqual(tuning.selected_notes, ())
                self.assertTrue(bool(tuning.selected_tracks))
                self.assertIsInstance(tuning.tuning_options, dict)
                self.assertIsNotNone(tuning.curve_worker)
                self.assertTrue(tuning.can_edit_regions())
                self.assertTrue(tuning.flush_draft())
                self.assertFalse(tuning.has_phrase_reference_audio())
                self.assertFalse(tuning.has_unsaved_local_edits())
                self.assertEqual(tuning.reference_pitch_series(), (None, []))

                status = tuning.curve_preview_status()
                self.assertEqual(set(status), {
                    'busy', 'hasStylePitch', 'hasOriginalPitch', 'hasLoudness', 'hasTension', 'hasBreathiness',
                })
                self.assertEqual(tuning.phrases.curvePreviewStatus, status)

                target = tuning.style_board_target()
                self.assertTrue(target['canApply'])
                self.assertTrue(target['hasTargets'])
                self.assertEqual(target['targetTracks'], len(tuning.selected_tracks))
                self.assertEqual(tuning.styleBoard.board['canApply'], target['canApply'])
                self.assertEqual(tuning.styleBoard.board['targetTitle'], target['targetTitle'])

                tuning.notify_review_blocked('测试提示')
                self.assertEqual(tuning.reviewNotice, '测试提示')
                tuning.clear_review_notice()
                self.assertEqual(tuning.reviewNotice, '')

                export_opts, amounts, gestures = tuning.studio_export_state()
                self.assertIsNone(export_opts)
                self.assertIsInstance(amounts, dict)
                self.assertEqual(gestures, [])

                # Also verify unloaded-project facade defaults after clearProject()
                tuning.clearProject()
                self.assertIsNone(tuning.project)
                self.assertEqual(tuning.display_source, '')
                self.assertFalse(tuning.can_edit_regions())
                self.assertFalse(tuning.style_board_target()['canApply'])
            finally:
                tuning.close()
                parent.deleteLater()

    def test_quick_feedback_bridge_derives_context_via_public_owner_properties(self):
        from PySide6.QtCore import QObject
        from vwa.ui.quick_feedback import QuickFeedbackBridge

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            owner = SimpleNamespace(
                route='tuning',
                shellStatus={'accelerator': 'NVIDIA CUDA · RTX 4060'},
                preparation={'project_formats': ['svp'], 'svp_version': 'sv2_native', 'music_path': 'secret_song.wav'},
                songs=SimpleNamespace(current={'title': 'MyPrivateTitle'}),
                loaded_panel=lambda _name: None,
            )

            class _MinimalSupport(QObject):
                def __init__(self):
                    super().__init__()
                    self.version = '4.3.1'
                    self.owner = owner
                    self.state = SimpleNamespace(values={'ui_language': 'zh-CN'})
                    self.journal = MagicMock()
                    self.opened_urls: list[str] = []

                def _open_external_url(self, url):
                    self.opened_urls.append(url)
                    return True

            support = _MinimalSupport()
            fb = QuickFeedbackBridge(support, data_root=root)
            self.addCleanup(fb.deleteLater)
            self.addCleanup(support.deleteLater)

            self.assertEqual(fb._feedback_backend(), 'cuda')
            self.assertEqual(fb._feedback_host(), 'Synthesizer V 2')
            self.assertEqual(fb._active_area(), 'tuning')
            terms = fb._issue_private_terms()
            self.assertIn('MyPrivateTitle', terms)
            self.assertIn('secret_song', terms)
            fb.openWebFallback()
            self.assertEqual(len(support.opened_urls), 1)
            self.assertNotIn('MyPrivateTitle', support.opened_urls[0])


if __name__ == '__main__':
    unittest.main()
