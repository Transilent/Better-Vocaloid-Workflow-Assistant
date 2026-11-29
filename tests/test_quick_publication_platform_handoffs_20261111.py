from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'src'))

try:
    from PySide6.QtCore import QObject, QUrl, Signal
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtQuickControls2 import QQuickStyle
except ModuleNotFoundError as error:
    if error.name not in {'PySide6', 'shiboken6'}:
        raise
    if __name__ != '__main__':
        raise unittest.SkipTest('No Qt 6 test runtime configured') from error
    class MissingQt6(unittest.TestCase):
        @unittest.skip('No Qt 6 test runtime configured')
        def test_quick_publication_platform_handoffs(self):
            pass
    unittest.main(exit=True)

from vwa.delivery import publication


QQuickStyle.setStyle('Basic')
APP_INSTANCE = QGuiApplication.instance() or QGuiApplication([])


class QuickDeliveryTests(unittest.TestCase):
    def test_verified_delivery_handoff_updates_current_inputs_and_respects_busy_state(self):
        from vwa.ui.quick_delivery import QuickDelivery

        class Songs(QObject):
            changed = Signal()
            current = {}
            files = []

        class Worker(QObject):
            changed = Signal()
            activityChanged = Signal()
            activity = {}
            kind = ''

        bridge = QObject()
        bridge.route = 'video_mixdown'
        bridge.songs = Songs()
        worker = Worker()
        delivery = QuickDelivery(bridge, worker)
        self.assertTrue(delivery.accept_handoff('video_mixdown', '',
                                               [{'path': 'mix.wav'}, {'path': 'source.mp4'}]))
        self.assertEqual(delivery.view['mix_audio_path'], 'mix.wav')
        self.assertEqual(delivery.view['video_path'], 'source.mp4')
        worker.kind = 'delivery-render'
        self.assertFalse(delivery.accept_handoff('publishing', '', [{'path': 'blocked.mp4'}]))
        worker.kind = ''
        self.assertTrue(delivery.accept_handoff('publishing', '', [{'path': 'finished.mp4'}]))
        self.assertEqual(delivery.view['last_mp4_path'], 'finished.mp4')

        worker.activity = {'kind': 'delivery-export', 'detail': '正在封装成品 MP4', 'done': .64, 'total': 1}
        self.assertEqual(delivery.view['progress']['done'], .64)
        worker.activity = {'kind': 'delivery-align', 'detail': '比较音画偏移', 'done': 3, 'total': 4}
        self.assertEqual(delivery.view['progress']['total'], 4)
        worker.activity = {'kind': 'delivery-probe'}
        self.assertEqual(delivery.view['progress'], {})
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / 'mix.wav'
            audio.touch()
            url = QUrl.fromLocalFile(str(audio))
            self.assertTrue(delivery.canDropMedia('mix_audio_path', [url]))
            self.assertFalse(delivery.canDropMedia('cover_path', [url]))
            self.assertFalse(delivery.canDropMedia('mix_audio_path', [url, url]))
            self.assertFalse(delivery.canDropMedia('mix_audio_path', [QUrl('https://example.invalid/mix.wav')]))

    def test_package_contains_the_finished_files_and_platform_copy(self):
        from vwa.delivery.publication import build_pack, publication_text
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            video, cover = job / 'finished.mp4', job / 'cover.png'
            video.write_bytes(b'video')
            cover.write_bytes(b'cover')
            draft = {'platform': 'xiaohongshu', 'title': '月光',
                     'description': '原唱：月光', 'tags': ['翻唱', '歌姬'],
                     'ai_declaration': True, 'last_mp4_path': str(video), 'cover_path': str(cover)}
            bundle = build_pack(job, draft, Event())
            self.assertEqual(bundle.name, '交付发布包')
            self.assertEqual((bundle / video.name).read_bytes(), video.read_bytes())
            self.assertEqual((bundle / cover.name).read_bytes(), cover.read_bytes())
            text = (bundle / '发布文案.txt').read_text(encoding='utf-8-sig').strip()
            self.assertEqual(text, publication_text(draft))
            self.assertIn('#翻唱 #歌姬', text)
            self.assertIn('AI 合成歌声', text)
            stop = Event()
            stop.set()
            with self.assertRaises(InterruptedError):
                build_pack(job, draft, stop)
            self.assertEqual(list(job.glob('交付发布包*')), [bundle])

    def test_bilibili_reference_and_both_named_covers(self):
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            bv = 'BV1VWA41EXM5'
            info = dict(bvid=bv, title='原曲标题', desc='原曲介绍', owner={'name': '原UP'},
                        pic='https://i0.hdslb.com/source.jpg')
            (job / 'source-info.json').write_text(json.dumps(info), encoding='utf-8')
            with patch('vwa.preparation.bilibili_session.fetch_view') as fetch:
                reference = publication.get_bilibili_reference(bv, job)
                fetch.assert_not_called()
            for part in ('原曲标题', '原UP', '原曲介绍', bv):
                self.assertIn(part, publication.reference_text(reference))
            with patch('vwa.preparation.bilibili_session.fetch_view', return_value=info) as fetch:
                self.assertEqual(publication.get_bilibili_reference(bv), reference)
                fetch.assert_called_once_with(bv, {'use_login': False})
            video = job / 'finished.mp4'
            video.write_bytes(b'video')
            original = job / 'original.png'
            original.write_bytes(b'original')
            draft = dict(platform='bilibili', title='翻唱', description='简介', ai_declaration=False,
                         tags=[], last_mp4_path=str(video), cover_path=str(original))
            with patch.object(publication, 'prepare_bilibili_covers') as covers:
                bundle = publication.build_pack(job, draft, Event())
            self.assertTrue(covers.call_args.kwargs['named_variants'])
            self.assertEqual(covers.call_args.kwargs['image'].name, 'cover.png')
            self.assertEqual((bundle / 'cover.png').read_bytes(), b'original')

    def test_delivery_qml_replaces_the_old_publish_and_subtitle_pages(self):
        qml = APP / 'src/quick_ui'
        engine = QQmlEngine()
        component = QQmlComponent(engine, QUrl.fromLocalFile(str(qml / 'DeliveryPage.qml')))
        self.assertEqual(component.status(), QQmlComponent.Ready, component.errorString())
        for name in ('PublicationPage.qml', 'VideoPage.qml', 'SubtitleDialog.qml'):
            self.assertFalse((qml / name).exists())


if __name__ == '__main__':
    unittest.main()
