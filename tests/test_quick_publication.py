"""Quick delivery drafts, platform validation and local package isolation."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QObject, Signal

from vwa.delivery import publication
from vwa.state.project_state import read_project, update_project
from vwa.ui.quick_delivery import QuickDelivery


APP = QCoreApplication.instance() or QCoreApplication([])


class Songs(QObject):
    changed = Signal()
    files = []

    def __init__(self, job):
        super().__init__()
        self.current = {'id': str(job)}


class Worker(QObject):
    changed = Signal()
    kind = ''

    def start(self, kind, work, done, **metadata):
        self.kind = kind
        try:
            value = work(Event(), lambda row: None)
        except Exception as error:
            self.kind = ''
            done(None, error)
        else:
            self.kind = ''
            done(value, None)


class QuickDeliveryDraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.job = self.root / 'song'
        self.job.mkdir()
        self.bridge = QObject()
        self.bridge.route = 'processing'
        self.bridge.pushToast = lambda *_: None
        self.bridge.songs = Songs(self.job)
        self.bridge.songs.refreshFiles = lambda: None
        self.worker = Worker()
        self.delivery = QuickDelivery(self.bridge, self.worker)
        self.addCleanup(self.delivery.flush)

    def test_local_draft_reopens_and_switches_projects_independently(self):
        self.delivery.edit('title', '原始文案')
        self.delivery.edit('description', '保留创作者署名')
        self.delivery.edit('tags', [' #翻唱 ', '翻唱', '', '虚拟歌手'])
        self.delivery.edit('ai_declaration', True)
        self.delivery.edit('platform', 'xiaohongshu')
        self.delivery.flush()
        saved = read_project(self.job)['delivery']
        self.assertEqual(saved['tags'], ['翻唱', '虚拟歌手'])
        other = self.root / 'other'
        other.mkdir()
        self.bridge.songs.current = {'id': str(other)}
        self.bridge.songs.changed.emit()
        self.assertEqual(self.delivery.view['title'], '')
        self.bridge.songs.current = {'id': str(self.job)}
        self.bridge.songs.changed.emit()
        for field in ('title', 'description', 'tags', 'ai_declaration', 'platform'):
            self.assertEqual(self.delivery.view[field], saved[field])
        self.assertEqual(self.delivery.view['title_limit'], 20)

    def test_reference_appends_once_and_hands_off_the_original_cover_identity(self):
        bv = 'BV1Fixture01'
        info = dict(bvid=bv, title='原曲', owner={'name': '原作者'}, desc='原简介', pic='https://example.invalid/cover.jpg')
        update_project(self.job, {'source': {'origin_ref': f'https://www.bilibili.com/video/{bv}/'}})
        self.bridge.songs.changed.emit()
        self.assertEqual(self.delivery.view['reference_bv'], bv)
        self.delivery.edit('title', '我的标题')
        self.delivery.edit('description', '我的简介')
        cover = self.root / 'original.jpg'
        with patch.object(publication, 'get_bilibili_reference', return_value=info) as lookup:
            self.delivery.readReference(bv)
            self.delivery.readReference(bv)
            with patch('vwa.delivery.cover_art.cached_cover', return_value=(cover, {})), \
                    patch('vwa.delivery.cover_art.original_cover') as download:
                self.delivery.fetchOriginalCover(bv)
                download.assert_not_called()
        self.assertEqual(lookup.call_args.args[2], info)
        self.assertEqual(self.delivery.view['title'], '我的标题')
        description = self.delivery.view['description']
        self.assertTrue(description.startswith('我的简介\n\n'))
        self.assertEqual(description.count('原简介'), 1)
        for text in ('原曲', '原作者', bv):
            self.assertIn(text, description)
        self.assertEqual(self.delivery.view['cover_path'], str(cover))

    def test_invalid_platform_title_or_missing_video_creates_no_package(self):
        self.delivery.edit('platform', 'xiaohongshu')
        self.delivery.edit('title', '长' * 21)
        self.delivery.pack()
        self.assertEqual(self.delivery.view['last_pack_dir'], '')
        self.assertFalse(list(self.job.glob('交付发布包*')))
        self.delivery.edit('title', '短标题')
        self.delivery.pack()
        self.assertEqual(self.delivery.view['last_pack_dir'], '')
        self.assertFalse(list(self.job.glob('交付发布包*')))

    def test_platform_pack_is_a_snapshot_and_does_not_mutate_finished_video(self):
        video = self.root / 'original.mp4'
        video.write_bytes(b'video')
        cover = self.root / 'original.jpg'
        cover.write_bytes(b'cover')
        self.delivery.accept_handoff('publishing', '', [{'path': str(video)}])
        self.delivery._change(cover_path=str(cover))
        self.delivery.edit('platform', 'xiaohongshu')
        self.delivery.edit('title', '独立副本')
        self.delivery.edit('tags', ['翻唱'])
        self.delivery.edit('ai_declaration', True)
        with patch.object(self.delivery, '_open') as opened:
            self.delivery.pack()
            folder = Path(self.delivery.view['last_pack_dir'])
            opened.assert_called_once_with(folder)
        before = (folder / '发布文案.txt').read_text(encoding='utf-8-sig')
        self.assertIn('#翻唱', before)
        self.assertIn('AI 合成歌声', before)
        self.assertEqual((folder / video.name).read_bytes(), b'video')
        self.delivery.edit('title', '更新标题')
        self.assertEqual((folder / '发布文案.txt').read_text(encoding='utf-8-sig'), before)
        self.assertEqual(video.read_bytes(), b'video')


if __name__ == '__main__':
    unittest.main(verbosity=2)
