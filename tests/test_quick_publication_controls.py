"""Click the current delivery controls and verify a fractional frame and local pack."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QUrl
from PySide6.QtGui import QGuiApplication, QImage

from vwa.app.common import ROOT, atomic_json, file_hash, load_config
from vwa.ui.quick_app import create_workspace


assert os.environ.get('VWA_TESTING') == '1'
app = QGuiApplication([])
engine, window, owner, modes = create_workspace(app, viewport=(1440, 900), scale=100)
delivery = owner.delivery


def item(name):
    node = window.findChild(QObject, name)
    assert node is not None, name
    return node


def click(name):
    node = item(name)
    assert node.property('visible') and node.property('enabled'), (name, delivery.view)
    assert QMetaObject.invokeMethod(node, 'click'), name
    app.processEvents()


def wait(label, check, timeout=15):
    limit = monotonic() + timeout
    while monotonic() < limit:
        app.processEvents()
        if check():
            return
        sleep(.012)
    raise AssertionError((label, delivery.view))


try:
    with TemporaryDirectory(dir=ROOT / 'work', prefix='delivery-controls-') as directory:
        root = Path(directory)
        job = ROOT / 'jobs/delivery-fixture'
        job.mkdir(parents=True)
        atomic_json(job / 'request.json', {'source_title': '合成翻唱'})
        owner.songs._set_job(job, persist=False)
        owner.navigate('video_mixdown')
        app.processEvents()
        bv = 'BV1Fixture01'
        fixture = {'bvid': bv, 'title': '合成原曲', 'desc': 'STAFF: 测试',
                   'owner': {'name': '夹具'}, 'pic': 'https://example.invalid/cover.jpg'}
        delivery.edit('description', '创作者保留的署名')
        item('deliveryReference').setProperty('text', bv)
        with patch('vwa.preparation.bilibili_session.fetch_view', return_value=fixture) as fetch:
            click('deliveryReadReference')
            wait('BV lookup appends to the existing credits', lambda: not delivery.view['busy']
                 and '合成原曲' in item('deliveryStaff').property('text'))
            fetch.assert_called_once_with(bv, {'use_login': False})
        assert delivery.view['description'].startswith('创作者保留的署名')
        cover = root / 'original.png'
        image = QImage(48, 32, QImage.Format.Format_RGB32)
        image.fill(0xff0000ff)
        assert image.save(str(cover))
        with patch('vwa.delivery.cover_art.cached_cover', return_value=(cover, {})), \
                patch('vwa.delivery.cover_art.original_cover') as download:
            click('deliveryOriginalCover')
            wait('cached original selected', lambda: delivery.view['cover_path'] == str(cover))
            download.assert_not_called()

        video = root / 'source.mp4'
        subprocess.run([load_config()['ffmpeg'], '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'color=blue:s=144x108:r=25:d=2',
                        '-c:v', 'libx264', str(video)], check=True, timeout=20)
        before = file_hash(video)
        delivery.pick('video_path', QUrl.fromLocalFile(str(video)))
        wait('silent source is inspectable', lambda: delivery.view['video_info'].get('duration', 0) >= 1.9)
        from vwa.delivery import publication
        with patch.object(publication, 'extract_cover', wraps=publication.extract_cover) as extract:
            delivery.frame(.47, True)
            wait('frame saved', lambda: delivery.view['cover_path'].endswith('cover.png'))
            assert extract.call_args.args[2] == .47
        frame = QImage(delivery.view['cover_path'])
        assert frame.width() == 144 and frame.pixelColor(0, 0).blue() > 200
        delivery.accept_handoff('publishing', '', [{'path': str(video)}])
        delivery.edit('title', '正式翻唱')
        delivery.edit('platform', 'xiaohongshu')
        delivery.edit('tags', ['翻唱'])
        with patch.object(delivery, '_open') as opened:
            click('deliveryBuildPack')
            wait('local pack available', lambda: not delivery.view['busy'] and delivery.view['last_pack_dir'])
            pack = Path(delivery.view['last_pack_dir'])
            opened.assert_called_once_with(pack)
        assert file_hash(pack / video.name) == before == file_hash(video)
        assert '#翻唱' in (pack / '发布文案.txt').read_text(encoding='utf-8-sig')
        print('PASS Quick delivery reference, cached cover, fractional frame and local package', flush=True)
finally:
    modes.close()
    owner.close()
    engine.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
