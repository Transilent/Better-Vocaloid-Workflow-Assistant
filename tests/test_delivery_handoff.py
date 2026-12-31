"""End-to-end portable handoff and offscreen Quick smoke coverage."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from vwa.delivery import handoff, pv_still
from vwa.delivery.choreography import BeatPoint, SectionSpan
from vwa.delivery.choreography_sources import build_song_choreography


def song(root):
    mix = root / 'Song.wav'
    with wave.open(str(mix), 'wb') as audio:
        audio.setparams((1, 2, 8000, 0, 'NONE', ''))
        audio.writeframes(bytes(8000 * 2 * 8))
    lyrics = root / 'Song.lrc'
    lyrics.write_text('[00:00.00]<00:00.00>one<00:01.00>two<00:02.00>', encoding='utf-8')
    ir = build_song_choreography(root, mix_audio_path=mix, lyrics_source=lyrics)
    ir.sections = [SectionSpan(0, 16000, 'Verse')]
    ir.beats = [BeatPoint(4000)]
    return mix, ir


class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mix, self.ir = song(self.root)

    def test_relocation(self):
        animation = self.root / 'delivery/jizura-ae.json'
        animation.parent.mkdir()
        animation.write_text('{"text":"Wave"}')
        (self.root / 'JIZURA_AE.jsx').write_text('// external script')
        with patch('vwa.delivery.jizura_studio.jizura_install_dir', return_value=self.root):
            pack = handoff.build_handoff_pack(self.root, mix_audio_path=self.mix, ir=self.ir, alpha_fps=60,
                                              start_frame=2000, end_frame=12000)
        pack = pack.rename(self.root / '移动 后')
        manifest = json.loads((pack / 'manifest.json').read_bytes())
        self.assertEqual(manifest['timebase']['fps_num'], 60)
        self.assertEqual((pack / 'after-effects/JizuraAnimation.json').read_bytes(), animation.read_bytes())
        self.assertTrue((pack / 'after-effects/JIZURA_AE.jsx').is_file())
        self.assertTrue((pack / 'timeline/Song.otio').is_file())
        self.assertEqual({item['path'] for item in manifest['files']},
                         {p.relative_to(pack).as_posix() for p in pack.rglob('*') if p.is_file()} - {'manifest.json'})
        for item in manifest['files']:
            path = pack / item['path']
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), item['sha256'])
            self.assertTrue(path.resolve().is_relative_to(pack))
            if path.suffix in ('.json', '.otio', '.jsx'):
                self.assertNotIn(self.root.name, path.read_text('utf8'))

    def test_preview_graph(self):
        image = self.root / 'cover.png'
        image.touch()
        opts = dict(start_frame=100, end_frame=64000, sample_rate=8000, timestamp_seconds=2,
                    audio_visual='spectrum', subtle_zoom=True, ass_text='events', ffmpeg_path='unused')
        with patch.object(pv_still, 'detect_h264_encoder', return_value=('test', [])), \
                patch.object(pv_still, '_run_ffmpeg_progress', side_effect=InterruptedError) as run:
            for fn, ext in [(pv_still.render_still_preview_frame, 'png'), (pv_still.render_still_preview_clip, 'mp4')]:
                with self.assertRaises(InterruptedError):
                    fn(image, self.mix, self.root / ('out.' + ext), **opts)
                cmd = run.call_args.args[0]
                graph = cmd[cmd.index('-filter_complex') + 1]
                for part in ('atrim=start_sample=100', 'showfreqs', 'zoompan', "ass='"):
                    self.assertIn(part, graph)
                if ext == 'png':
                    self.assertIn('setpts=PTS+60', graph)
                    self.assertIn('anullsink', graph)
                else:
                    self.assertEqual(cmd[cmd.index('-t') + 1], '5.000000')

    def test_offscreen(self):
        os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        try:
            from PySide6.QtCore import QCoreApplication, QEvent, qInstallMessageHandler
            from PySide6.QtGui import QGuiApplication, QImage
            from PySide6.QtTest import QTest
        except ImportError:
            self.skipTest('Qt unavailable')
        from tests.qt_harness import visual_items
        from vwa.ui.quick_app import create_workspace
        type(self).app = app = QGuiApplication.instance() or QGuiApplication([])
        with patch.dict(os.environ, VWA_DATA_DIR=str(self.root), VWA_JOBS_DIR=str(self.root / 'jobs')):
            warnings = []
            previous = qInstallMessageHandler(lambda _, ctx, msg: warnings.append(msg) if '.qml' in msg else None)
            engine, window, bridge, modes = create_workspace(app, root=Path.cwd(), show=True, viewport=(1200, 800))
            try:
                QTest.qWait(200)
                bridge.navigate('video_mixdown', skip_song_apply=True)
                QTest.qWait(350)
                panel = bridge.delivery
                panel.edit('pv_mode', 'still')
                QTest.qWait(100)
                self.assertTrue(next(iter(visual_items(window.contentItem(), 'deliveryPreviewCard'))).isVisible())
                panel._change(mix_audio_path=str(self.mix))
                panel.edit('delivery_task', 'handoff')
                panel.edit('handoff_alpha_preset', 'png_sequence')
                panel.edit('handoff_alpha_fps', 60)
                QTest.qWait(150)
                self.assertTrue(next(iter(visual_items(window.contentItem(), 'deliveryHandoffPanel'))).isVisible())
                self.assertEqual(panel.view['handoff_alpha_fps'], 60)
                for _ in range(50):
                    if panel.view['handoff_alpha_estimate_mb']:
                        break
                    QTest.qWait(20)
                size = panel.view['handoff_alpha_estimate_mb']
                self.assertGreater(size, 0)
                panel.applyClipRange(0, 32000, 'custom')
                self.assertLess(panel.view['handoff_alpha_estimate_mb'], size)
                artwork = self.root / 'cover.png'
                self.assertTrue(QImage(32, 32, QImage.Format_RGB32).save(str(artwork)))
                with patch.object(pv_still, 'render_still_preview_frame', return_value=artwork) as frame, \
                        patch.object(pv_still, 'render_still_preview_clip', return_value=self.mix) as clip, \
                        patch.object(panel, '_open') as opened:
                    panel._change(pv_still_image=str(artwork), pv_still_subtitles=False)
                    panel.edit('delivery_task', 'render')
                    for slot in (panel.previewStillFrame, panel.previewStillClip):
                        slot()
                        for _ in range(100):
                            if not panel.view['busy']:
                                break
                            QTest.qWait(20)
                    self.assertEqual(panel.view['pv_preview_image'], str(artwork))
                    self.assertEqual(panel.view['pv_preview_clip'], str(self.mix))
                    self.assertEqual(frame.call_args.kwargs['end_frame'], 32000)
                    self.assertEqual(clip.call_args.kwargs['end_frame'], 32000)
                    opened.assert_called_once_with(str(self.mix))
                self.assertFalse(warnings, warnings)
            finally:
                qInstallMessageHandler(previous)
                window.hide()
                modes.close()
                bridge.close()
                engine.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                QTest.qWait(60)


if __name__ == '__main__':
    unittest.main()
