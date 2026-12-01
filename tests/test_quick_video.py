"""Quick delivery: project reuse, signed alignment, export and worker safety."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QObject, QUrl, Signal

from vwa.delivery import video_mixdown
from vwa.state.project_state import read_project, update_project
from vwa.ui.quick_delivery import QuickDelivery
from vwa.ui.quick_work import WorkerLane


APP = QCoreApplication.instance() or QCoreApplication([])


class Songs(QObject):
    changed = Signal()
    files = []

    def refreshFiles(self):
        self.changed.emit()


class QuickVideoTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source, self.mix = self.root / 'source.mp4', self.root / 'mix.wav'
        self.source.write_bytes(b'original picture')
        self.mix.write_bytes(b'original mix')
        self.job = self.root / 'song'
        self.job.mkdir()
        update_project(self.job, {'source': {'media_path': str(self.source)},
                                  'mixdown': {'last_export_path': str(self.mix)}})
        self.bridge = QObject()
        self.bridge.songs = Songs(self.bridge)
        self.bridge.songs.current = {'id': str(self.job)}
        self.bridge.route = 'processing'
        self.bridge.pushToast = lambda *_: None
        self.worker = WorkerLane(self.bridge, 'quick-delivery-video-test')
        self.delivery = QuickDelivery(self.bridge, self.worker)
        self.addCleanup(self.worker.close)
        self.addCleanup(self.delivery.flush)

    def wait(self, condition):
        end = monotonic() + 6
        while monotonic() < end:
            APP.processEvents()
            if condition():
                return
            sleep(.01)
        self.fail(self.delivery.view)

    def test_default_inputs_then_manual_override_are_project_scoped(self):
        self.assertEqual(self.delivery.view['video_path'], str(self.source))
        self.assertEqual(self.delivery.view['mix_audio_path'], str(self.mix))
        external = self.root / 'manual.wav'
        external.write_bytes(b'manual')
        self.delivery.pick('mix_audio_path', QUrl.fromLocalFile(str(external)))
        self.delivery.flush()
        self.assertEqual(self.delivery.view['mix_audio_path'], str(external))
        self.assertEqual(Path(read_project(self.job)['delivery']['mix_audio_path']).name, 'manual.wav')
        self.assertEqual(self.source.read_bytes(), b'original picture')
        self.assertEqual(self.mix.read_bytes(), b'original mix')

    def test_signed_offset_render_is_immutable_and_published_to_project(self):
        def render(_job, video, audio, output, *, offset, progress):
            self.assertEqual((video, audio, offset), (str(self.source), str(self.mix), -.235))
            progress({'phase': 'muxing', 'media_seconds': 1})
            Path(output).write_bytes(b'finished MP4')

        self.delivery.info = {'duration': 2}
        start = self.source.read_bytes(), self.mix.read_bytes()
        with patch.object(video_mixdown, 'analyze_alignment',
                          return_value={'accepted': True, 'offset_seconds': -.235}) as align:
            self.delivery.align()
            self.wait(lambda: not self.worker.kind)
            self.assertEqual(self.delivery.view['offset_ms'], -235)
            self.assertEqual(align.call_args.args[1:3], (str(self.source), str(self.mix)))
        output = self.root / 'finished.mp4'
        with patch.object(video_mixdown, 'render', side_effect=render):
            self.delivery.export(QUrl.fromLocalFile(str(output)))
            self.wait(lambda: not self.worker.kind)
        self.assertEqual(output.read_bytes(), b'finished MP4')
        self.assertEqual(self.delivery.view['last_mp4_path'], str(output))
        self.assertEqual(Path(read_project(self.job)['delivery']['last_mp4_path']).name, 'finished.mp4')
        self.assertEqual((self.source.read_bytes(), self.mix.read_bytes()), start)

    def test_cancelled_alignment_never_commits_and_preview_uses_local_output(self):
        entered = Event()
        def align(_job, _video, _audio, *, progress):
            entered.set()
            while True:
                progress({'phase': 'scanning'})
                sleep(.01)

        self.delivery.edit('offset_ms', 125)
        with patch.object(video_mixdown, 'analyze_alignment', side_effect=align):
            self.delivery.align()
            self.wait(entered.is_set)
            self.worker.cancel()
            self.wait(lambda: not self.worker.kind)
        self.assertEqual(self.delivery.view['offset_ms'], 125)

        def preview(video, audio, offset, output, stop):
            self.assertEqual((video, audio, offset), (str(self.source), str(self.mix), .125))
            self.assertFalse(stop())
            output.write_bytes(b'preview')
            return output

        with patch.object(video_mixdown, 'preview_alignment', side_effect=preview), \
                patch.object(self.delivery, '_open') as opened:
            self.delivery.preview()
            self.wait(lambda: not self.worker.kind)
            path = opened.call_args.args[0]
        self.assertTrue(path.is_relative_to(self.job / 'cache/delivery-preview'))
        self.assertEqual(path.read_bytes(), b'preview')
        self.assertEqual(self.delivery.view['last_mp4_path'], '')


if __name__ == '__main__':
    unittest.main(verbosity=2)
