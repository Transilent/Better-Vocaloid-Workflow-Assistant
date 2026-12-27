"""Delivery summary and project disambiguation through the actual Quick workspace."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('VWA_TESTING', '1')
os.environ.setdefault('BVWA_TESTING', '1')
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from vwa.ui.quick_app import create_workspace
from vwa.ui.quick_history import _same_title_locations


from tests.qt_harness import visual_items


class DeliveryHistoryPresentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        from vwa.app import vwa_paths
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._env_patch = patch.dict(
            os.environ,
            VWA_DATA_DIR=self._tmp.name,
            VWA_JOBS_DIR=str(Path(self._tmp.name) / 'jobs'),
        )
        self._data_patch = patch.object(vwa_paths, 'DATA_ROOT', Path(self._tmp.name))
        self._env_patch.start()
        self._data_patch.start()
        self.engine, self.window, self.bridge, _ = create_workspace(
            self.app, root=Path.cwd(), show=True, viewport=(1040, 680), scale=125)

    def tearDown(self):
        try:
            self.bridge.songs._job = None
            self.bridge.close()
            self.window.close()
            self.engine.deleteLater()
            self.app.processEvents()
        finally:
            self._data_patch.stop()
            self._env_patch.stop()
            self._tmp.cleanup()

    def page(self, route):
        # PageLoader is asynchronous now: wait for the cold target page instead of
        # assuming the old synchronous setSource contract.
        self.bridge.navigate(route, skip_song_apply=True)
        loader = self.window.findChild(QObject, 'shellLoader_' + route)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and loader.property('item') is None:
            QTest.qWait(10)
        item = loader.property('item')
        self.assertIsNotNone(item)
        return item

    def one(self, item, name):
        hits = list(visual_items(item, name))
        self.assertEqual(len(hits), 1, name)
        return hits[0]

    def test_delivery_distinguishes_suggestion_current_and_stale_output(self):
        panel = self.bridge.delivery
        video, audio, mp4 = (str(Path.cwd() / name) for name in ('source.mp4', 'mix.wav', 'previous.mp4'))
        panel._probed = video
        panel.draft.update(video_path=video, mix_audio_path=audio, offset_ms=20, last_mp4_path=mp4)
        panel._suggested_offset = ((video, audio), 500)
        panel.draft['export_provenance'] = dict(format=1, output_path=mp4, video_path=video,
                                               mix_audio_path=audio, offset_ms=20)
        page = self.page('video_mixdown')
        summary = self.one(page, 'deliveryOffsetSummary')
        self.assertTrue(summary.property('visible'))
        text = [item.property('text') for item in summary.childItems()]
        self.assertTrue(any(value and '500' in value and '20' in value for value in text))
        input_text = self.one(page, 'deliveryExportInputs').property('text')
        self.assertIn('source.mp4', input_text)
        self.assertIn('mix.wav', input_text)
        status = self.one(page, 'deliveryExportStatus')
        stale = self.one(page, 'deliveryExportStale')
        self.assertIn('previous.mp4', status.property('text'))
        self.assertFalse(stale.property('visible'))
        panel.adoptOffset()
        QTest.qWait(40)
        self.assertEqual(panel.view['offset_ms'], 500)
        self.assertTrue(stale.property('visible'))
        self.assertIn('previous.mp4', status.property('text'))
        self.assertFalse(self.one(page, 'deliveryAdoptOffset').property('visible'))

    def test_history_distinguishes_current_from_selected_and_keeps_paths_under_filter(self):
        jobs = [Path.cwd() / 'fixtures' / parent / 'song' for parent in ('folder-a', 'folder-b')]
        rows = [dict(jobId=str(job), title='Same', searchText=parent, statusText='Ready')
                for job, parent in zip(jobs, ('folder-a', 'folder-b'))]
        page = self.page('results')
        for _ in range(100):
            if not self.bridge._route_refresh_timer.isActive() and not self.bridge._read.kind:
                break
            QTest.qWait(50)
        self.assertFalse(self.bridge._read.kind)
        self.bridge.state.set_task_rows(rows)
        self.bridge.state.focus_task(str(jobs[0]))
        self.bridge.songs._job = jobs[1]
        self.bridge.songs._project = {'title': 'Same'}
        self.bridge.songs.changed.emit()
        self.bridge.history.changed.emit()
        QTest.qWait(80)
        locations = [node.property('text') for node in visual_items(page, 'historySameTitleLocation')
                     if node.property('visible')]
        self.assertEqual(set(locations), {str(job.parent) for job in jobs})
        current = [node for node in visual_items(page, 'historyCurrentProjectBadge') if node.property('visible')]
        self.assertEqual(len(current), 1)
        card = current[0].parentItem()
        while card is not None and card.objectName() != 'historyProjectCard':
            card = card.parentItem()
        self.assertIsNotNone(card)
        self.assertFalse(card.property('highlighted'))
        self.bridge.state.task_query = 'folder-a'
        self.bridge.history.changed.emit()
        QTest.qWait(40)
        self.assertEqual([row['sameTitleLocation'] for row in self.bridge.history.rows], [str(jobs[0].parent)])

    def test_same_parent_compares_project_folder_names(self):
        a, b = Path.cwd() / 'fixtures' / 'a', Path.cwd() / 'fixtures' / 'b'
        rows = [{'jobId': str(a), 'title': 'Song'}, {'jobId': str(b), 'title': ' song '}]
        self.assertEqual(_same_title_locations(rows), {str(a): str(a), str(b): str(b)})


if __name__ == '__main__':
    unittest.main()
