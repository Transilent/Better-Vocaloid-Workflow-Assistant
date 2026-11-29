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
from vwa.state import task_contract
from vwa.ui import quick_publication
from vwa.ui.quick_publication import QuickPublication


QQuickStyle.setStyle('Basic')
APP_INSTANCE = QGuiApplication.instance() or QGuiApplication([])


class FakeWorker(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self._kind = ''
        self._stop = Event()

    @property
    def kind(self):
        return self._kind

    def start(self, kind, work, finish, progress=None):
        self._kind = kind
        self._stop = Event()
        value, error = None, None
        try:
            value = work(self._stop, progress or (lambda value: None))
        except Exception as exc:
            error = exc
        finally:
            self._kind = ''
        self.changed.emit()
        finish(value, error)
        self.changed.emit()
        return True

    def cancel(self):
        self._stop.set()


class Owner(QObject):
    def __init__(self, draft):
        super().__init__()
        self.quick_publication_draft_path = draft
        self.storage = None
        self.copied = []
        self.verified_roles = []

    def verify_task_artifact(self, job, row, role, check=None, *, platform=None):
        if check is not None and check():
            raise InterruptedError('cancelled')
        self.verified_roles.append(role)
        return dict(row)

    def verify_publication_bundle(self, job, bundle, check=None):
        if check is not None and check():
            raise InterruptedError('cancelled')
        self.verified_roles.append('publication')
        return artifact_row(Path(bundle) / 'manifest.json', 'publication',
                            identifier='5' * 32, revision='6' * 64)

    def copy_text(self, value):
        self.copied.append(value)
        return True


def artifact_row(path: Path, role: str, *, identifier='1' * 32, revision='2' * 64):
    return {
        'id': identifier,
        'revision': revision,
        'sha256': publication.file_hash(path),
        'path': str(path.resolve()),
        'bytes': path.stat().st_size,
        'role': role,
        'state': 'verified',
        'available': True,
    }


class PublicationFixture(unittest.TestCase):
    def setUp(self):
        base = Path(os.environ.get('VWA_QUICK_PUBLICATION_TEST_ROOT', APP / 'work'))
        base.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=base)
        self.root = Path(self.temp.name)
        self.job = self.root / 'job'
        self.job.mkdir()
        (self.job / 'request.json').write_text(json.dumps({
            'source_kind': 'local', 'bv': None, 'url': None,
        }), encoding='utf-8')
        self.video = self.job / 'final.mp4'
        self.video.write_bytes(b'quick-publication-platform-fixture-video')
        known = patch('vwa.state.task_store.job_directories', return_value=[self.job])
        known.start()
        self.addCleanup(known.stop)
        artifact = task_contract.bind(self.job, 'video', self.video, validate=False, dependencies=[])
        self.video_row = next(row for row in task_contract.inspect(self.job) if row['id'] == artifact)
        self.owner = Owner(self.root / 'draft.json')
        self.worker = FakeWorker()
        self.controller = QuickPublication(self.owner, self.worker)

    def tearDown(self):
        self.controller.close()
        self.temp.cleanup()

    def fill(self, platform, title):
        self.assertTrue(self.controller.editPlatform(platform))
        self.assertTrue(self.controller.setField('title', title))
        self.assertTrue(self.controller.setField('description', '本家\nSTAFF\n已核对授权与署名'))
        self.assertTrue(self.controller.setField('tags', '#翻唱 #测试'))
        self.assertTrue(self.controller.setField('ai', False))
        self.assertTrue(self.controller.setField('rights', '原创并已核对署名授权'))

    def make_bundle(self, both):
        bundle = self.root / ('bundle-both' if both else 'bundle-bili')
        bundle.mkdir()
        (bundle / 'cover.jpg').write_bytes(b'cover-base')
        (bundle / 'cover-bilibili-4-3.jpg').write_bytes(b'cover-43')
        (bundle / 'cover-bilibili-16-9.jpg').write_bytes(b'cover-169')
        (bundle / '发布前核对.txt').write_text('human review', encoding='utf-8')
        content = {
            'bilibili': {
                'title': 'B站独立标题', 'description': '本家\nSTAFF\n已核对授权与署名',
                'tags': ['翻唱', '测试'], 'rights': '原创并已核对署名授权',
                'ai_generated': False,
            }
        }
        if both:
            content['xiaohongshu'] = {
                'title': '小红书独立标题', 'description': '小红书正文与署名',
                'tags': ['翻唱', '测试'], 'rights': '原创并已核对署名授权',
                'ai_generated': False,
            }
        manifest = {
            'version': 2,
            'state': 'prepared',
            'source_job': str(self.job.resolve()),
            'source_bv': None,
            'video': {
                'path': str(self.video.resolve()), 'sha256': self.video_row['sha256'],
                'bytes': self.video.stat().st_size, 'duration': 12.0,
                'width': 1920, 'height': 1080,
            },
            'cover': {'kind': 'frame', 'seconds': 1.0,
                      'sha256': publication.file_hash(bundle / 'cover.jpg')},
            'platform_covers': {'bilibili': {
                'policy': 'contain',
                '4:3': {'file': 'cover-bilibili-4-3.jpg', 'width': 1440, 'height': 1080,
                        'sha256': publication.file_hash(bundle / 'cover-bilibili-4-3.jpg')},
                '16:9': {'file': 'cover-bilibili-16-9.jpg', 'width': 1920, 'height': 1080,
                         'sha256': publication.file_hash(bundle / 'cover-bilibili-16-9.jpg')},
            }},
            'content': content,
            'final_publish': 'human_only',
        }
        (bundle / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
        (bundle / 'cleanup-inventory.json').write_text(json.dumps({'entries': [
            {'file': path.name, 'sha256': publication.file_hash(path)}
            for path in bundle.iterdir() if path.name != 'manifest.json'
        ]}), encoding='utf-8')
        return bundle, manifest

    def prepare(self, both=False):
        self.assertTrue(self.controller.accept_task(self.job, self.video_row))
        if both:
            self.assertTrue(self.controller.togglePlatform('xiaohongshu', True))
        self.fill('bilibili', 'B站独立标题')
        if both:
            self.fill('xiaohongshu', '小红书独立标题')
            self.assertTrue(self.controller.setField('description', '小红书正文与署名'))
        self.assertTrue(self.controller.nextStep())
        self.assertTrue(self.controller.nextStep())
        bundle, manifest = self.make_bundle(both)
        captured = {}

        def prepare_bundle(job, video, content, *args, **kwargs):
            captured['content'] = content
            return bundle

        with patch.object(quick_publication.publication, 'prepare', side_effect=prepare_bundle), \
                patch.object(quick_publication.publication, 'load_bundle', return_value=manifest):
            self.assertTrue(self.controller.prepareBundle())
            self.assertIn('content', captured)
        return bundle, manifest, captured['content']


class QuickPublicationPlatformTests(PublicationFixture):
    def test_one_frozen_bundle_has_independent_platform_handoffs(self):
        bundle, manifest, content = self.prepare(both=True)
        self.assertEqual(set(content), {'bilibili', 'xiaohongshu'})
        view = self.controller.view
        self.assertEqual(view['selectedPlatforms'], ['bilibili', 'xiaohongshu'])
        self.assertEqual(set(view['handoffs']), {'bilibili', 'xiaohongshu'})
        self.assertTrue(view['handoffs']['bilibili']['ready'])
        self.assertTrue(view['handoffs']['xiaohongshu']['ready'])
        self.assertEqual([item['ratio'] for item in view['coverVariants']], ['4:3', '16:9'])
        self.assertTrue(self.controller.setCoverRatio('4:3'))
        self.assertTrue(self.controller.copyFieldFor('bilibili', 'cover'))
        self.assertEqual(self.owner.copied[-1], str((bundle / 'cover-bilibili-4-3.jpg').resolve()))
        self.assertTrue(self.controller.copyFieldFor('xiaohongshu', 'all'))
        self.assertIn('小红书独立标题', self.owner.copied[-1])
        self.assertNotIn('B站独立标题', self.owner.copied[-1])

    def test_xiaohongshu_remains_copy_and_official_manual_handoff(self):
        _bundle, manifest, _content = self.prepare(both=True)
        opened = []
        with patch.object(quick_publication.publication, 'load_bundle', return_value=manifest), \
                patch.object(quick_publication.QDesktopServices, 'openUrl',
                             side_effect=lambda url: opened.append(url) or True):
            self.assertTrue(self.controller.openCreatorFor('xiaohongshu'))
            self.assertEqual(len(opened), 1)
            self.assertEqual(opened[0].toString(), publication.XIAOHONGSHU_CREATOR_URL)
            self.assertTrue(self.controller.copyFieldFor('xiaohongshu', 'title'))
            self.assertEqual(self.owner.copied[-1], '小红书独立标题')


class QuickDeliveryTests(unittest.TestCase):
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
