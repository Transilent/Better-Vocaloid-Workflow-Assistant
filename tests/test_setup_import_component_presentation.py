"""UI integration for reviewed imports and clipboard-only component failure reports."""
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QObject, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from tests.qt_harness import visual_items
from vwa.app import component_operations as operations
from vwa.state.project_state import update_project
from vwa.ui.quick_app import create_workspace
from vwa.ui.quick_song_workspace import _song_files


def wav(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as f:
        f.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        f.writeframes(b'\x00' * 3200)
    return path.resolve()


class ReviewAndDiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.job = Path(temp.name) / 'song'
        self.engine, self.window, self.bridge, _ = create_workspace(
            self.app, root=Path.cwd(), show=True, viewport=(1040, 680), scale=125)

    def tearDown(self):
        self.bridge.songs._job = None
        self.bridge.close()
        self.window.close()
        self.engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def route(self, route):
        self.bridge.navigate(route, skip_song_apply=True)
        loader = self.window.findChild(QObject, 'shellLoader_' + route)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if loader.property('item') is not None and loader.property('visible'):
                break
            QTest.qWait(10)
        self.assertIsNotNone(loader.property('item'), route)
        # Let the short reveal transition settle before locating controls.
        QTest.qWait(220)

    def item(self, name):
        hits = list(visual_items(self.window.contentItem(), name))
        self.assertEqual(len(hits), 1, name)
        return hits[0]

    def test_mixdown_dialog_shows_resolved_sources_and_rejects_changed_list(self):
        self.route('audio_mixdown')
        lead = wav(self.job / 'audio' / 'lead.wav')
        instrumental = wav(self.job / 'audio' / 'instrumental.wav')
        fixed = wav(self.job / 'chorus' / 'lead_fixed.wav')
        update_project(self.job, {'title': 'Review session',
                                  'preparation': {'stems': {'lead': str(lead), 'instrumental': str(instrumental)}},
                                  'chorus': {'last_export_paths': [str(fixed)]}})
        self.bridge.songs._job = self.job
        self.bridge.songs._project = {'title': 'Review session'}
        mix = self.bridge.mixdown
        with patch.object(mix, '_after_render_change'), patch.object(mix, '_refresh_alignment'):
            self.item('mixdownImportSong').clicked.emit()
            QTest.qWait(70)
            self.assertIn('Review session', self.item('preparedImportProject').property('text'))
            rows = [x.property('text') for x in visual_items(self.window.contentItem(), 'preparedImportFile')]
            self.assertTrue(any('伴奏' in row and 'instrumental.wav' in row and '准备' in row for row in rows), rows)
            self.assertTrue(any('人声' in row and 'lead_fixed.wav' in row and '修音' in row for row in rows), rows)
            self.assertFalse(mix._state.has_media())
            fixed.unlink()
            self.item('confirmPreparedImport').clicked.emit()
            self.assertFalse(mix._state.has_media())
            self.item('mixdownImportSong').clicked.emit()
            QTest.qWait(50)
            self.item('confirmPreparedImport').clicked.emit()
            self.assertEqual({Path(row['path']) for row in mix._state.tracks if row['path']}, {lead, instrumental})

    def test_chorus_reviews_reference_score_and_refuses_removed_files(self):
        self.route('chorus')
        lead = wav(self.job / 'audio' / 'lead.wav')
        inst = wav(self.job / 'audio' / 'instrumental.wav')
        score = self.job / 'voices.mid'
        score.write_bytes(b'fixture')
        self.bridge.songs._job = self.job
        self.bridge.songs._project = {'title': 'Chorus session', 'preparation': {
            'stems': {'lead': str(lead), 'instrumental': str(inst)}, 'score_path': str(score)}}
        self.bridge.songs._files = _song_files(self.job, self.bridge.songs._project)
        chorus = self.bridge.chorus
        plan = chorus.previewPreparedSong()
        self.assertEqual(plan['title'], 'Chorus session')
        self.assertEqual({item['name']: item['role'] for item in plan['files']},
                         {'lead.wav': 'vocal', 'instrumental.wav': 'instrumental', 'voices.mid': 'score'})
        score.unlink()
        with patch.object(chorus, '_start') as start:
            chorus.importPreparedSong()
            start.assert_not_called()
            self.assertEqual([f['name'] for f in chorus.previewPreparedSong()['files']], ['lead.wav', 'instrumental.wav'])
            chorus.importPreparedSong()
            start.assert_called_once()

    def test_mixdown_cancel_leaves_song_unchanged_and_discards_review(self):
        self.route('audio_mixdown')
        lead = wav(self.job / 'audio' / 'lead.wav')
        update_project(self.job, {'title': 'Keep project untouched',
                                  'preparation': {'stems': {'lead': str(lead)}}})
        self.bridge.songs._job = self.job
        self.bridge.songs._project = {'title': 'Keep project untouched'}
        before = {f: f.read_bytes() for f in self.job.rglob('*') if f.is_file()}
        self.item('mixdownImportSong').clicked.emit()
        self.item('cancelPreparedImport').clicked.emit()
        QTest.qWait(70)
        mix = self.bridge.mixdown
        self.assertIsNone(mix._prepared_import_preview)
        mix.importPreparedSong()
        self.assertFalse(mix._state.has_media())
        self.assertEqual({f: f.read_bytes() for f in self.job.rglob('*') if f.is_file()}, before)

    def test_core_starter_visibility_install_queue_and_dismissal(self):
        bridge = self.bridge
        messages = []
        previous = qInstallMessageHandler(lambda kind, context, msg: messages.append(msg))
        self.addCleanup(qInstallMessageHandler, previous)
        ids = ('duality_kara2', 'game', 'rmvpe')
        rows = [operations._row(cid, 'missing', detail='', download=100, required=200, can_install=True,
                                health={'volume': {'free_bytes': 599}}) for cid in ids]

        def update():
            bridge.state.set_catalog(bridge.state.runtime, rows)
            bridge.componentCardsChanged.emit()
            QTest.qWait(60)

        with patch.object(operations, 'catalog', return_value=rows), \
                patch('vwa.ui.quick_bridge._component_result', return_value=('succeeded', '', None)) as worker:
            self.route('processing')
            for _ in range(60):
                if not bridge.loading and not bridge._route_refresh_timer.isActive():
                    break
                QTest.qWait(50)
            update()
            card = self.item('coreStarterCard')
            self.assertTrue(card.isVisible(), messages)
            self.assertGreater(card.height(), 0)
            for name in ('starter_zh', 'starter_ja', 'starter_minimal'):
                self.assertTrue(self.item('coreStarterScenario_' + name).isVisible())
            with patch.object(bridge, 'pushToast') as toast:
                bridge.installComponentBundle('starter_minimal')
                toast.assert_called_once()
                self.assertEqual(toast.call_args.args[1], 'warning')
            worker.assert_not_called()
            for row in rows:
                row['health']['volume']['free_bytes'] = 600
            update()
            button = self.item('coreStarterInstall_starter_minimal')
            self.assertTrue(button.isEnabled())
            button.clicked.emit()
            self.assertEqual(bridge.activeBundleOperation['id'], 'starter_minimal')
            self.assertTrue(self.item('coreStarterCancel').isVisible())
            self.assertTrue(self.item('coreStarterCancel').isEnabled())
            for _ in range(100):
                QTest.qWait(30)
                if not bridge.activeBundleOperation['active'] and not bridge.loading:
                    break
            self.assertEqual(tuple(call.args[0].component_id for call in worker.call_args_list), ids)
            self.assertFalse(bridge.activeBundleOperation['active'])
            for row in rows:
                row['status'] = 'ready'
            rows.append(operations._row('chinese', 'missing', detail='', can_install=True))
            update()
            self.assertFalse(card.isVisible())
            self.assertEqual(card.height(), 0)
            rows[1]['status'] = 'missing'
            update()
            self.assertTrue(card.isVisible())
            self.item('coreStarterDismiss').clicked.emit()
            update()
            self.assertFalse(card.isVisible())
            self.assertEqual(card.height(), 0)
        self.assertFalse([msg for msg in messages if '.qml' in msg or 'QQml' in msg])

    def test_component_failure_button_copies_only_structured_fields(self):
        bridge = self.bridge
        row = operations._row('roformer', 'missing', detail='', can_install=True)
        row['download_sources'] = (('Official', 'direct'),)
        other = operations._row('builtin', 'ready', detail='', can_verify=True)
        secret = r'HTTP 403 https://example.test/download?token=private-token C:\Users\private-account\private-project'
        def failed(request, _stop, send):
            send(dict(operation_id=request.operation_id, done=0, total=10, message=secret, phase='download'))
            raise OSError(secret)
        with patch.object(operations, 'catalog', return_value=[row, other]), \
                patch('vwa.ui.quick_bridge._component_result', side_effect=failed) as request:
            self.route('components')
            for _ in range(60):
                if not bridge._route_refresh_timer.isActive() and not bridge.loading and bridge.state.rows:
                    break
                QTest.qWait(50)
            self.assertFalse(bridge._route_refresh_timer.isActive())
            self.assertFalse(bridge.loading)
            self.assertTrue(bridge.state.rows)
            bridge.selectComponent('roformer')
            bridge.retryComponentFrom('direct')
            for _ in range(60):
                if not bridge.componentBusy and not bridge.loading:
                    break
                QTest.qWait(50)
            request.assert_called_once()
            button = self.item('copyComponentFailure')
            self.assertTrue(button.property('visible'))
            button.clicked.emit()
            content = self.app.clipboard().text()
            for line in ('component: roformer', 'phase: download', 'code: http', 'requested_source: direct', 'http: 403'):
                self.assertIn(line, content)
            for marker in ('private-', 'https:', 'Users'):
                self.assertNotIn(marker, content)
            bridge.selectComponent('builtin')
            QTest.qWait(50)
            self.assertFalse(button.property('visible'))


if __name__ == '__main__':
    unittest.main()
