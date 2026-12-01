"""Exercise both workspace layouts with pointer input and a real FFmpeg round trip."""
from contextlib import ExitStack
import json
from pathlib import Path
import os
import subprocess
import tempfile
from time import monotonic, sleep
from unittest.mock import patch

import numpy as np
import soundfile as sf
from PySide6.QtCore import QCoreApplication, QEvent, QPointF, Qt, QtMsgType, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from vwa.app import component_operations as components
from vwa.app.common import ROOT, atomic_json, file_hash, load_config
from vwa.ui.quick_app import create_workspace
from vwa.state.project_state import read_project, update_project


assert os.environ.get('VWA_TESTING') == '1', 'Use the isolated test runner'
width = int(os.environ.get('VWA_QA_LAYOUT_WIDTH', 1440))
viewport, scale = {1440: ((1440, 900), 100), 1920: ((1920, 1080), 125)}[width]
evidence = ROOT / 'work/test-results'
evidence.mkdir(parents=True, exist_ok=True)
warnings = []
geometry = {}


def qt_message(kind, _context, message):
    if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        warnings.append(message)


app = QGuiApplication([])
qInstallMessageHandler(qt_message)
engine, window, owner, modes = create_workspace(app, viewport=viewport, scale=scale)
video = owner.delivery


def wait(label, ready, timeout=22):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if ready():
            return
        sleep(.018)
    raise AssertionError((label, owner.route, owner.notice, video.view, warnings))


def visual(name, *, required=True):
    pending = [window.contentItem()]
    while pending:
        node = pending.pop()
        if not hasattr(node, 'childItems'):
            continue
        if node.objectName() == name and node.isVisible():
            return node
        pending.extend(reversed(node.childItems()))
    if required:
        raise AssertionError(name)


def assert_on_screen(node, x, y):
    point = node.mapToScene(QPointF(x, y))
    assert 0 <= point.x() <= window.width() and 0 <= point.y() <= window.height(), (node.objectName(), point)
    ancestor = node.parentItem()
    while ancestor is not None:
        if ancestor.clip():
            local = ancestor.mapFromScene(point)
            assert 0 <= local.x() <= ancestor.width() and 0 <= local.y() <= ancestor.height(), (
                'clipped control', node.objectName(), ancestor.objectName(), local)
        ancestor = ancestor.parentItem()
    return point


def tap(name):
    QTest.qWait(60)
    node = visual(name)
    assert node.isEnabled() and node.width() > 0 and node.height() > 0, name
    point = assert_on_screen(node, node.width() / 2, node.height() / 2)
    QTest.mouseClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point.toPoint())
    app.processEvents()


def capture(name):
    if os.environ.get('VWA_QA_LAYOUT_CAPTURE') == '1':
        QTest.mouseMove(window, QPointF(8, 8).toPoint())
        QTest.qWait(120)
        image = window.grabWindow()
        assert not image.isNull() and (image.width(), image.height()) == viewport
        assert image.save(str(evidence / f'{name}-{width}.png'))


def file_url(path):
    return QUrl.fromLocalFile(str(path))


def component_flow(mixdown):
    owner.chooseMusic(file_url(mixdown))
    owner.setPreparationField('lyrics', '夜色与远方')
    owner.setPreparationField('voice_mode', 'dual')
    owner.setPreparationField('separator_model', 'roformer')
    owner.setPreparationField('recognize_lyrics', False)
    before = owner.state.draft
    # Control the installed-model response without depending on GB of models.
    # The rest of the catalog, volume probe and UI still run through the worker.
    builtin = components._row('builtin', 'ready', detail='内置分离的工具、模型和关键运行文件已通过文件检查。',
                              can_use=True, model='dual', installed=384 * 1024**2, required=384 * 1024**2)
    core_row = components._core_row
    with patch.object(components, '_builtin_row', return_value=builtin), patch.object(
            components, '_core_row', side_effect=lambda key, check=None:
            builtin.copy() if key == 'builtin' else core_row(key, check)), patch.object(
            components.optional_components, 'status', return_value={'ready': False, 'state': 'missing'}):
        owner.navigate('components')
        wait('loaded catalog and actual plan', lambda: not owner.loading and owner.componentTaskPlan['ready'])
        plan = owner.componentTaskPlan
        assert plan['builtinReady'] and plan['missingIds'] == ['roformer'], plan
        assert 'expression' not in plan['components']
        tap('componentRow_roformer')
        wait('RoFormer details', lambda: owner.selectedId == 'roformer')
        volume = owner.selected['health']['volume']
        assert Path(volume['path']) == components.optional_components.COMPONENT
        assert type(volume['free_bytes']) is int and volume['free_bytes'] > 0, volume
        catalog, detail = visual('componentList'), visual('componentDetail')
        assert 315 <= catalog.width() <= 345 and detail.width() > catalog.width()
        assert_on_screen(catalog, 8, 8)
        assert_on_screen(detail, 8, 8)
        geometry['componentCatalogPx'] = round(catalog.width())
        assert len(owner.componentCards) == 13
        assert visual('componentGroup_separation').isVisible()
        assert visual('componentRow_builtin').mapToScene(QPointF()).y() < visual('componentRow_roformer').mapToScene(QPointF()).y()
        assert visual('componentRow_uvr_inst').mapToScene(QPointF()).y() < visual('componentRow_roformer').mapToScene(QPointF()).y()
        assert visual('componentRowBytes_roformer', required=False) is None
        category = visual('componentCategory')
        category.activated.emit(2)
        page = visual('componentsPage')
        assert page.property('category') == 'lyrics'
        owner.setQuery('lexicon.txz')
        assert [row['id'] for row in owner.componentCards] == ['kashi_g2p']
        wait('file name and category find the core detail',
             lambda: visual('componentRow_kashi_g2p', required=False) is not None)
        assert visual('componentVerify').isEnabled()
        assert visual('componentUninstall', required=False) is None
        assert not visual('componentOpenDirectory').isEnabled()
        assert visual('componentInstalledTotal').property('text').endswith('0 KB')
        tap('componentVerify')
        wait('missing core files are reported by the verification action',
             lambda: not owner.workBusy and not owner.loading
             and owner.selected.get('last_check', {}).get('state') == 'corrupt')
        assert owner.selected['last_check']['expected'] == 4
        assert owner.selected['last_check']['checked'] == 0
        assert len(owner.selected['last_check']['issues']) == 4
        category.activated.emit(4)
        wait('category and file search intersect', lambda: not detail.isVisible())
        owner.setQuery('')
        wait('clear search shows run-time components', lambda: detail.isVisible())
        assert visual('componentRow_ffmpeg').isVisible()
        category.activated.emit(0)
        wait('all groups visible again', lambda: visual('componentGroup_separation', required=False) is not None)
        owner.openSettingsTab('storage')
        wait('global mirror picker', lambda: visual('downloadSourceChoice', required=False) is not None)
        owner.support.setSetting('download_source', 'mirror')
        assert load_config(False)['download_source'] == 'mirror'
        owner.navigate('components')
        wait('component detail returns', lambda: not owner.loading and visual('componentDetail', required=False))
        assert owner.state.draft == before
        tap('componentBuiltinFallback')
        wait('explicit fallback returns to preparation', lambda: owner.route == 'processing')
        draft = owner.state.draft_view
        assert draft['separator_model'] == 'dual' and draft['roformer_device'] == 'auto'
        assert owner.state.draft.music_path == str(mixdown) and draft['lyrics'] == '夜色与远方'

        def cancellable_download(component_id, *, progress, check, **_options):
            assert component_id == 'roformer'
            progress(1, 3, '夹具下载中')
            deadline = monotonic() + 8
            while not check() and monotonic() < deadline:
                sleep(.02)
            assert check(), 'The UI did not request cancellation'
            raise InterruptedError('夹具下载已取消')

        owner.navigate('components')
        wait('catalog idle', lambda: not owner.loading)
        tap('componentRow_roformer')
        with patch.object(components, 'install', side_effect=cancellable_download):
            owner.installSelected()
            wait('installer progress appears', lambda: owner.operation.get('done') == 1)
            tap('operationSecondary')
            wait('cancel stops the owned component operation', lambda: not owner.workBusy and not owner.loading
                 and owner.operation.get('state') == 'cancelled')
    print(f'PASS {width}: component plan, storage volume, draft-preserving fallback and cancellation')


def generate_inputs(folder, job):
    reference = folder / '参考音频.wav'
    mixdown = job / '混音-当前.wav'
    rate, duration = 16000, 12
    times = np.arange(rate * duration) / rate
    knots = np.arange(0., duration + .1001, .1)
    levels = np.interp(times, knots, np.random.default_rng(20).uniform(.02, .35, len(knots)))
    signal = (np.sin(2 * np.pi * 317 * times) * levels).astype('float32')
    sf.write(reference, signal, rate)
    sf.write(mixdown, signal[rate:] * .75, rate)
    source = job / 'video/原视频-夜色.mp4'
    source.parent.mkdir()
    silent = folder / '无声原片.mp4'
    ffmpeg = load_config()['ffmpeg']
    for output, inputs in ((source, ['-i', str(reference), '-c:a', 'aac']), (silent, [])):
        subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                        '-i', 'testsrc2=s=480x270:r=12:d=12', *inputs,
                        '-c:v', 'libx264', '-preset', 'ultrafast', str(output)],
                       timeout=24, check=True, capture_output=True)
    return source, mixdown, silent


def video_flow(job, source, mixdown, silent):
    owner.navigate('video_mixdown')
    video.pick('video_path', file_url(silent))
    wait('silent original was probed', lambda: not video.view['busy'] and video.view['video_info'])
    assert not visual('deliveryExportMp4').isEnabled()
    video.frame(.25, False)
    wait('silent original frame decodes', lambda: not video.view['busy'] and video.view['cover_preview'])
    assert QUrl(video.view['cover_preview']).isLocalFile()

    atomic_json(job / 'request.json', {'source_kind': 'local', 'source_title': '夜色'})
    update_project(job, {'source': {'media_path': str(source)}, 'mixdown': {'last_export_path': str(mixdown)}})
    owner.songs._set_job(job, persist=False)
    wait('current song reuses both inputs', lambda: not video.view['busy'] and video.view['video_path'] == str(source))
    assert video.view['mix_audio_path'] == str(mixdown)
    assert visual('deliveryVideoPanel').width() > 400 and visual('deliveryPublicationPanel').width() > 400
    video.align()
    wait('actual correlation accepted', lambda: not video.view['busy'] and video.view['offset_ms'] != 0)
    assert abs(video.view['offset_ms'] - 1000) <= 20, video.view
    video.edit('offset_ms', 750)
    assert video.view['offset_ms'] == 750
    before = file_hash(source), file_hash(mixdown)
    tap('deliveryExportMp4')
    wait('actual MP4 written', lambda: not video.view['busy'] and video.view['last_mp4_path'], timeout=45)
    result = Path(video.view['last_mp4_path'])
    assert result.is_file() and result.stat().st_size > 1000
    assert (file_hash(source), file_hash(mixdown)) == before
    saved = read_project(job)['delivery']
    assert saved['offset_ms'] == 750 and Path(saved['last_mp4_path']).name == result.name
    assert '已导出' in video.view['message']
    print(f'PASS {width}: silent-frame decoding, current song inputs, measured offset and real MP4 export')


(ROOT / 'jobs').mkdir(exist_ok=True)
with ExitStack() as fixtures:
    job = Path(fixtures.enter_context(tempfile.TemporaryDirectory(dir=ROOT / 'jobs', prefix='layout-video-')))
    folder = Path(fixtures.enter_context(tempfile.TemporaryDirectory(dir=ROOT / 'work', prefix='layout-video-inputs-')))
    try:
        source, mixdown, silent = generate_inputs(folder, job)
        component_flow(mixdown)
        video_flow(job, source, mixdown, silent)
        assert not warnings, warnings
        (evidence / f'component-video-geometry-{width}.json').write_text(
            json.dumps(geometry, indent=2) + '\n', encoding='utf-8')
    except Exception:
        capture('failure-' + owner.route)
        raise
    finally:
        modes.close()
        owner.close()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qInstallMessageHandler(None)
