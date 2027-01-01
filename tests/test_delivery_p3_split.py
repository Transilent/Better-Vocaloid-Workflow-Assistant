"""PV and publishing share a draft while retaining independent navigation."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.qt_harness import QmlHarness, has_qt6, visual_items
from vwa.state.workspace_routes import resolve_route, same_section


class DeliverySplitTests(unittest.TestCase):
    def test_routes(self):
        self.assertFalse(same_section('video_mixdown', 'publishing'))
        for route, title, index, order in (
            ('video_mixdown', 'PV 制作', 8, 5), ('publishing', '投稿打包', 3, 6),
        ):
            spec = resolve_route(route)
            self.assertEqual((spec.section, spec.title, spec.legacy_index, spec.sidebar_order),
                             (route, title, index, order))
            self.assertTrue(spec.restorable)

    @unittest.skipUnless(has_qt6(), 'Qt unavailable')
    def test_shared_draft_and_pages(self):
        os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        from PySide6.QtCore import QCoreApplication, QEvent, QUrl, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication, QImage
        from PySide6.QtTest import QTest
        from vwa.state.project_state import read_project, update_project
        from vwa.ui.quick_app import create_workspace

        type(self).app = app = QGuiApplication.instance() or QGuiApplication([])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, patch.dict(
            os.environ, VWA_DATA_DIR=folder, VWA_JOBS_DIR=str(Path(folder) / 'jobs'),
        ):
            video = Path(folder) / 'finished.mp4'
            video.touch()
            cover = Path(folder) / 'art.png'
            self.assertTrue(QImage(32, 32, QImage.Format_RGB32).save(str(cover)))
            warnings = []
            previous = qInstallMessageHandler(lambda _, ctx, msg: warnings.append(msg) if '.qml' in msg else None)
            self.addCleanup(qInstallMessageHandler, previous)
            engine, window, bridge, modes = create_workspace(app, root=Path.cwd(), show=True, viewport=(1040, 680))
            ui = QmlHarness(window, warnings)

            def visible(name):
                ui.wait(lambda: ui.find(name) and ui.find(name).isVisible(), name)

            try:
                job = Path(folder) / 'jobs' / 'song'
                job.mkdir(parents=True, exist_ok=True)
                update_project(job, {'delivery': {'title': 'Initial'}})
                bridge.songs._job = job
                bridge.songs._project = read_project(job)
                bridge.songs.changed.emit()
                bridge.navigate('video_mixdown', skip_song_apply=True)
                visible('deliveryStagePanel')
                panel = bridge.delivery
                node = next(iter(visual_items(window.contentItem(), 'pipeline_delivery')))
                self.assertEqual(node.property('text'), 'PV')
                window.resize(1280, 800)
                ui.wait(lambda: node.property('text') != 'PV', 'full pipeline label')
                self.assertGreaterEqual(node.width(), node.implicitWidth())
                panel.edit('pv_mode', 'jizura')
                QTest.qWait(30)
                panel.edit('pv_mode', 'still')
                visible('deliveryPreviewCard')
                panel.edit('delivery_task', 'handoff')
                visible('deliveryHandoffPanel')
                self.assertFalse(ui.find('deliveryStagePanel').isVisible())
                panel.openPublishing()
                visible('publishingSummaryPanel')
                visible('deliveryPublicationPanel')
                self.assertTrue(node.property('currentStage'))
                panel.pickFinishedVideo(QUrl.fromLocalFile(str(video)))
                panel.pick('cover_path', QUrl.fromLocalFile(str(cover)))
                panel.edit('title', 'Song')
                field = ui.find('deliveryReference')
                field.setProperty('text', ' BV1234567890 ')
                field.textEdited.emit()
                panel.openPvStudio()
                visible('deliveryHandoffPanel')
                panel.edit('delivery_task', 'render')
                visible('deliveryStagePanel')
                panel.openPublishing()
                visible('deliveryPublicationPanel')
                QTest.qWait(100)
                self.assertIs(bridge.delivery, panel)
                ui.wait(lambda: not bridge._navigation_work.kind, 'navigation flush')
                self.assertTrue(panel.flush())
                saved = read_project(job)['delivery']
                for key, value in dict(reference_bv='BV1234567890', title='Song', cover_path=str(cover),
                                       last_mp4_path=str(video)).items():
                    self.assertEqual(panel.view[key], value)
                    self.assertEqual(saved[key], value)
                self.assertFalse(warnings, warnings)
            finally:
                window.hide()
                modes.close()
                bridge.close()
                engine.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == '__main__':
    unittest.main()
