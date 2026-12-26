"""Delivery persistence and known-loss confirmation through the Quick workspace."""
from contextlib import ExitStack
import gc
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from tests.qt_harness import visual_items
from vwa.formats.project_convert_service import known_conversion_losses
from vwa.state.project_state import read_project, update_project
from vwa.ui.quick_app import create_workspace


class DeliveryAndConversionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.job = Path(temp.name).resolve() / 'song'
        self.job.mkdir()
        self.engine = self.window = self.bridge = self.modes = None

    def start_window(self):
        self.engine, self.window, self.bridge, self.modes = create_workspace(
            self.app, root=Path.cwd(), show=True, viewport=(1040, 680), scale=125)

    def close_window(self):
        if self.engine is None:
            return
        self.window.hide()
        self.modes.close()
        self.bridge.close()
        self.engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QTest.qWait(60)
        self.window = self.engine = self.bridge = self.modes = None
        gc.collect()

    def tearDown(self):
        self.close_window()

    def file(self, name):
        path = self.job / name
        path.write_bytes(b'fixture')
        return path

    def item(self, name):
        hits = list(visual_items(self.window.contentItem(), name))
        self.assertEqual(len(hits), 1, name)
        return hits[0]

    def wait_page(self, route, *, settle_ms=220):
        loader = self.window.findChild(QObject, 'shellLoader_' + route)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if loader.property('item') is not None and loader.property('visible'):
                break
            QTest.qWait(10)
        self.assertIsNotNone(loader.property('item'), route)
        if settle_ms:
            QTest.qWait(settle_ms)

    def load_delivery(self):
        if self.engine is None:
            self.start_window()
        self.bridge.songs._job = self.job
        self.bridge.songs._project = read_project(self.job)
        self.bridge.songs.changed.emit()
        panel = self.bridge.delivery
        panel._probed = panel.draft.get('video_path', '')
        self.bridge.navigate('video_mixdown', skip_song_apply=True)
        self.wait_page('video_mixdown')
        return panel

    def test_export_receipt_survives_reopen_and_detects_offset_and_input_replacement(self):
        video, audio = self.file('pv.mp4'), self.file('mix.wav')
        output = self.job / 'result.mp4'
        update_project(self.job, {'delivery': dict(video_path=str(video), mix_audio_path=str(audio), offset_ms=25)})
        panel = self.load_delivery()
        def fake_mux(_job, _video, _audio, target, **_kw):
            Path(target).write_bytes(b'mocked successful MP4')
        ffmpeg = os.environ.get('VWA_TEST_FFMPEG')
        with ExitStack() as contexts:
            if ffmpeg:
                def ff(*args):
                    subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', *args],
                                   capture_output=True, check=True, timeout=20)
                ff('-f', 'lavfi', '-i', 'color=c=blue:s=160x120:r=25:d=1',
                   '-c:v', 'mpeg4', str(video))
                ff('-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', str(audio))
                for module in ('vwa.delivery.video_mixdown', 'vwa.formats.project_io'):
                    contexts.enter_context(patch(module + '.load_config', return_value={'ffmpeg': ffmpeg}))
            else:
                contexts.enter_context(patch('vwa.delivery.video_mixdown.render', side_effect=fake_mux))
            panel.export(QUrl.fromLocalFile(str(output)))
            for _ in range(60):
                if not panel.worker.kind:
                    break
                QTest.qWait(50)
        self.assertTrue(output.is_file(), panel.message)
        saved = read_project(self.job)['delivery']['export_provenance']
        self.assertEqual((saved['output_path'], saved['video_path'], saved['mix_audio_path'], saved['offset_ms']),
                         ('result.mp4', 'pv.mp4', 'mix.wav', 25))
        self.assertEqual(panel.view['export_status'], 'current')

        panel.edit('offset_ms', 41)
        panel.flush()
        self.close_window()
        self.start_window()
        reopened = self.load_delivery()
        self.assertEqual(reopened.view['export_status'], 'stale')
        self.assertTrue(self.item('deliveryExportStale').property('visible'))
        reopened.edit('offset_ms', 25)
        self.assertEqual(reopened.view['export_status'], 'current')
        audio.write_bytes(b'ordinary replacement with a changed length')
        self.assertEqual(reopened.view['export_status'], 'stale')

    def test_same_path_output_replacement_is_stale(self):
        from vwa.ui.quick_delivery import _export_provenance, _export_status, _file_stamp
        output, audio, video = (self.file(name) for name in ('last.mp4', 'mix.wav', 'pv.mp4'))
        stamp = _export_provenance(str(output), str(video), str(audio), 0,
                                   (_file_stamp(video), _file_stamp(audio)))
        draft = dict(last_mp4_path=str(output), mix_audio_path=str(audio), video_path=str(video),
                     offset_ms=0, export_provenance=stamp)
        self.assertEqual(_export_status(draft), 'current')
        output.write_bytes(b'a different mp4 at the same path')
        self.assertEqual(_export_status(draft), 'stale')

    def test_legacy_export_is_unverified_not_stale(self):
        from vwa.ui.quick_delivery import _export_status, _pv_provenance
        output, cover = self.file('previous.mp4'), self.file('cover.jpg')
        update_project(self.job, {'delivery': dict(last_mp4_path=str(output), cover_path=str(cover), title='Legacy')})
        panel = self.load_delivery()
        self.assertEqual(panel.view['export_status'], 'unknown')
        self.assertFalse(panel.view['export_stale'])
        self.assertFalse(panel.view['pack_blocker'])
        self.assertTrue(self.item('deliveryExportUnverified').property('visible'))
        # Still-image and kinetic PV exports carry format-2 provenance and report current
        pv_stamp = _pv_provenance(str(output), 'still')
        self.assertEqual(_export_status({'last_mp4_path': str(output), 'export_provenance': pv_stamp}), 'current')
        output.write_bytes(b'replaced pv bytes')
        self.assertEqual(_export_status({'last_mp4_path': str(output), 'export_provenance': pv_stamp}), 'stale')

    def test_known_losses_follow_selection_and_split_mode(self):
        info = {'format': 'svp', 'instrumentalTrackCount': 0, 'tracks': [
            dict(kind='vocal', vocalIndex=0, noteCount=5, hasPitch=True),
            dict(kind='vocal', vocalIndex=1, noteCount=3, hasPitch=False),
        ]}
        self.assertFalse(known_conversion_losses(info, 'mid', {'selected_tracks': [1]}))
        self.assertTrue(known_conversion_losses(info, 'mid', {'selected_tracks': [0]}))
        self.assertEqual(len(known_conversion_losses(info, 'srt')), 2)
        self.assertEqual(len(known_conversion_losses(info, 'srt', {'split_tracks': True})), 1)

    def test_converter_review_blocks_until_confirmed_and_has_loss_free_fast_path(self):
        if self.engine is None:
            self.start_window()
        self.bridge.navigate('project_convert', skip_song_apply=True)
        panel = self.bridge.converter
        source = self.file('song.svp')
        panel._catalog['runtimeAvailable'] = True
        panel._inspection = dict(path=str(source), fileName=source.name, format='svp', formatLabel='SynthV',
                                 formatShort='SVP', formatVersion='', engineSource='', tempoSummary='',
                                 meterSummary='', durationSeconds=1, totalNotes=2, vocalTrackCount=1,
                                 instrumentalTrackCount=0, tracks=[
                                     dict(kind='vocal', vocalIndex=0, name='Lead', noteCount=2,
                                          hasPitch=True, hasLyrics=True)])
        panel._selected_tracks = [0]
        panel.setTargetFormat('mid')
        self.wait_page('project_convert')
        # Intercept the worker rather than replace the registered Qt slot.
        with patch.object(panel.worker, 'start', return_value=True) as start:
            self.item('convertStart').clicked.emit()
            QTest.qWait(50)
            self.assertIn('音高', self.item('convertKnownLoss').property('text'))
            start.assert_not_called()
            self.item('confirmConvertLossReview').clicked.emit()
            start.assert_called_once()
            start.reset_mock()
            panel.setTargetFormat('ustx')
            self.item('convertStart').clicked.emit()
            start.assert_called_once()


if __name__ == '__main__':
    unittest.main()
