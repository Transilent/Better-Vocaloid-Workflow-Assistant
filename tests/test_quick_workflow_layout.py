"""Two production Quick viewports: preparation, mix, delivery and settings."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile
from time import monotonic, sleep
from unittest.mock import patch

import numpy as np
import soundfile as sf
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPointF, Qt, QtMsgType, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtTest import QTest

from vwa.app.common import ROOT, atomic_json, file_hash, load_config
from vwa.ui.quick_app import create_workspace
from vwa.ui import quick_bridge

assert os.environ.get('VWA_TESTING') == '1', 'Use an isolated copy'
# Exercise the real render/transport worker without playing sound on the user's device.
os.environ['VWA_REALTIME_SILENT_PROBE'] = '1'
width = int(os.environ.get('VWA_QA_LAYOUT_WIDTH', 1440))
viewport, scale = {1440: ((1440, 900), 100), 1920: ((1920, 1080), 125)}[width]
evidence = ROOT / 'work/test-results'
evidence.mkdir(parents=True, exist_ok=True)
warnings, geometry = [], {}


def qt_message(kind, _context, message):
    if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        warnings.append(message)


app = QGuiApplication([])
qInstallMessageHandler(qt_message)
engine, window, owner, modes = create_workspace(app, viewport=viewport, scale=scale)
mix, delivery = owner.mixdown, owner.delivery


def wait(label, condition, timeout=20):
    end = monotonic() + timeout
    while monotonic() < end:
        app.processEvents()
        if condition():
            return
        sleep(.018)
    raise AssertionError((label, owner.route, owner.notice, mix.view.get('message'), delivery.view, warnings))


def visual(name, required=True):
    nodes = [window.contentItem()]
    while nodes:
        item = nodes.pop()
        if not hasattr(item, 'childItems'):
            continue
        if item.isVisible() and item.objectName() == name:
            return item
        nodes.extend(reversed(item.childItems()))
    if required:
        raise AssertionError(name)


def point(name, fraction=.5):
    QTest.qWait(50)
    item = visual(name)
    assert item.isEnabled() and item.width() > 0 and item.height() > 0, name
    pos = item.mapToScene(QPointF(item.width() * fraction, item.height() / 2))
    assert 0 <= pos.x() < window.width() and 0 <= pos.y() < window.height(), (name, pos)
    ancestor = item.parentItem()
    while ancestor is not None:
        if ancestor.clip():
            local = ancestor.mapFromScene(pos)
            assert 0 <= local.x() <= ancestor.width() and 0 <= local.y() <= ancestor.height(), (
                'clipped control', name, ancestor.objectName(), local)
        ancestor = ancestor.parentItem()
    return pos.toPoint()


def tap(name, fraction=.5):
    QTest.mouseClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point(name, fraction))
    app.processEvents()


def url(path):
    return QUrl.fromLocalFile(str(path))


def inputs(folder):
    rate, seconds = 44100, 10
    times = np.arange(rate * seconds, dtype=np.float32) / rate
    envelope = .6 + .4 * np.sin(2 * np.pi * 4.3 * times)
    audio = {}
    for name, frequency, amplitude in [('主唱', 440, .55), ('和声一', 550, .19), ('和声二', 660, .15), ('伴奏', 220, .15)]:
        audio[name] = folder / (name + ' · 带中文的音轨.wav')
        signal = amplitude * envelope * (np.sin(2 * np.pi * frequency * times)
                                         + .22 * np.sin(2 * np.pi * 1600 * times))
        if name == '主唱':
            start, end = round(rate * .32), round(rate * .61)
            band = sum(np.sin(2 * np.pi * hz * times[start:end]) for hz in (5993, 7137, 8287))
            signal[start:end] += .16 * np.hanning(end - start) * band
        sf.write(audio[name], signal, rate)
    return audio


def preparation_flow(audio):
    assert owner.route == 'processing'
    assert not visual('startPreparation').isEnabled()
    assert visual('preparationForm').width() <= 820
    geometry['preparationFooterTop'] = round(visual('preparationActionBar').mapToScene(QPointF()).y())
    owner.chooseMusic(url(audio['主唱']))
    owner.setPreparationField('lyrics', '窗边微光\n照向远方')
    owner.setPreparationField('backing_lyrics', '向远方')
    owner.setPreparationField('alignment_engine', 'hfa')
    owner.setPreparationField('voice_mode', 'dual')
    owner.setPreparationField('recognize_lyrics', False)
    owner.setPreparationField('separator_model', 'dual')
    sources = owner.preparationSources
    sources.checkComponents()
    wait('current draft passes component preflight', lambda: sources.view['componentCheck']['state'] == 'passed')
    owner.setPreparationField('separator_model', 'roformer')
    assert sources.view['componentCheck']['state'] == 'unchecked'
    with patch('vwa.app.optional_components.status', return_value={'ready': False, 'state': 'missing'}):
        sources.checkComponents()
        wait('missing selected model is reported', lambda: sources.view['componentCheck']['state'] == 'issues')
        assert any('BS-RoFormer' in row for row in sources.view['issues'])
    owner.setPreparationField('separator_model', 'dual')
    assert sources.view['componentCheck']['state'] == 'unchecked'

    def controlled_preparation(draft, _existing, _cpu, stop, send, **_kw):
        assert draft.music_path == str(audio['主唱'])
        send({'completed': 1, 'total': 3, 'current': 'separation', 'message': '夹具 · 处理音频',
              'stage_progress': {'done': 7, 'total': 20, 'unit': 'items'}})
        assert stop.wait(9), 'Cancellation never reached the running worker'
        raise InterruptedError('夹具任务已取消')

    with patch.object(quick_bridge, '_run_preparation', side_effect=controlled_preparation):
        tap('startPreparation')
        wait('running main island', lambda: owner.preparationTask.get('completed') == 1
             and visual('operationSecondary', False) is not None)
        assert visual('preparationActionBar', False) is None
        island = visual('shellActivityIsland')
        assert abs(window.height() - island.mapToScene(QPointF(0, island.height())).y() - 14) < 1
        tap('operationSecondary')
        wait('cancelled', lambda: owner.preparationTask['state'] == 'cancelled' and not owner.preparationBusy)
    assert owner.state.draft_view['lyrics'] == '窗边微光\n照向远方'
    assert owner.state.draft_view['backing_lyrics'] == '向远方'


def mix_flow(folder, audio, job):
    owner.navigate('audio_mixdown')
    app.processEvents()
    assert [row['id'] for row in mix.tracks] == ['vocal-1', 'instrumental']
    mix.chooseSource('instrumental', url(audio['伴奏']))
    mix.chooseSource('vocal-1', url(audio['主唱']))
    for name in ('和声一', '和声二'):
        mix.addTrack()
        mix.chooseSource(next(row['id'] for row in mix.tracks if row['id'] != 'instrumental' and not row['path']), url(audio[name]))
    ids = [row['id'] for row in mix.tracks if row['id'] != 'instrumental']
    assert len(set(ids)) == 3
    deck = visual('mixdownTrackDeck')
    assert 315 <= deck.width() <= 345
    point('mixdownGain_' + ids[-1])
    track = ids[0]
    mix.setTrack(track, 'pan', -.24)
    mix.setTrack(track, 'offset', .125)
    assert mix.tracks[0]['pan'] == -.24 and mix.tracks[0]['offset'] == .125
    mix.setStudioBand(track, 2, 'freq_hz', 1820)
    mix.setStudioBand(track, 2, 'gain_db', 4.5)
    assert mix.tracks[0]['fx']['bands'][2]['freq_hz'] == 1820
    assert mix.tracks[0]['fx']['bands'][2]['gain_db'] == 4.5
    QTest.keyClick(window, Qt.Key.Key_2, Qt.KeyboardModifier.AltModifier)
    wait('dynamics cards laid out', lambda: visual('mixDynamicsSplit', False) is not None)
    left, right = visual('mixCompressionCard'), visual('mixDeesserCard')
    assert abs(left.width() - right.width()) < 2 and left.x() + left.width() <= right.x()
    tap('mixdownGlobalCompare')
    assert mix.exportGuardWarnings()['global_bypass_active']
    tap('mixdownGlobalCompare')
    assert not mix.exportGuardWarnings()['global_bypass_active']
    mix.setPreviewRange(.5, 3.)
    mix.setLoop(True)
    assert mix.view['loop']
    out = folder / 'mix.wav'
    mix.exportStudioMix(url(out), 24, False)
    wait('3-vocal mix exported', lambda: out.is_file() and mix.view.get('result') == str(out))
    assert sf.info(out).frames > 100
    assert 'LUFS' in visual('mixdownLoudness').property('text') and 'dBTP' in visual('mixdownLoudness').property('text')
    assert mix.view['result'] == str(out)
    before = file_hash(out)
    mix.setTrack(track, 'offset', -.24)
    assert mix.view['resultStale'] and file_hash(out) == before
    print(f'PASS {width}: three vocal tracks, signed offset, exact EQ, A/B warning and immutable WAV')
    return out


def publication_flow(job, mixed):
    from vwa.state.project_state import read_project, update_project
    source = job / 'source.mp4'
    subprocess.run([load_config()['ffmpeg'], '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                    '-i', 'color=red:s=160x96:r=10:d=1', '-c:v', 'libx264', str(source)],
                   check=True, timeout=20)
    atomic_json(job / 'request.json', {'source_title': '发布夹具'})
    update_project(job, {'source': {'media_path': str(source)}, 'mixdown': {'last_export_path': str(mixed)}})
    owner.songs._set_job(job, persist=False)
    owner.navigate('video_mixdown')
    wait('shared delivery panels', lambda: visual('deliveryVideoPanel', False))
    assert visual('deliveryPublicationPanel').width() > 400
    assert delivery.view['mix_audio_path'] == str(mixed)
    assert delivery.view['video_path'] == str(source)
    wait('original video inspection complete', lambda: not delivery.view['busy'])
    assert delivery.accept_handoff('publishing', '', [{'path': str(source)}])
    delivery.edit('platform', 'xiaohongshu')
    delivery.edit('description', '我的简介')
    delivery.edit('title', '过' * 21)
    assert not visual('deliveryBuildPack').isEnabled()
    delivery.edit('title', '本地发布文案')
    wait('publication controls enabled for valid title', lambda: visual('deliveryBuildPack').isEnabled())
    with patch.object(delivery, '_open') as opened:
        tap('deliveryBuildPack')
        wait('local platform pack', lambda: not delivery.view['busy'] and delivery.view['last_pack_dir'])
        pack = Path(delivery.view['last_pack_dir'])
        opened.assert_called_once_with(pack)
    cover = QImage(str(pack / 'cover.jpg'))
    assert not cover.isNull() and cover.pixelColor(0, 0).red() > 200
    before = file_hash(pack / '发布文案.txt')
    delivery.edit('title', '改版文案')
    delivery.flush()
    assert read_project(job)['delivery']['title'] == '改版文案'
    assert file_hash(pack / '发布文案.txt') == before
    assert file_hash(pack / source.name) == file_hash(source)


def settings_flow():
    for index, tab in enumerate(('general', 'hardware', 'storage', 'about')):
        owner.openSettingsTab(tab)
        app.processEvents()
        assert visual('settingsTabs').property('currentIndex') == index
        assert abs(visual('settingsContentFlickable').property('contentY')) < 3
    assert visual('settingsAbout').width() <= 760
    owner.openSettingsTab('general')
    app.processEvents()
    assert visual('settingsShortcutButton') and visual('settingsPresetLibraryButton')
    owner.support.setSetting('theme', 'light')
    wait('theme applies', lambda: not window.property('tokens').property('dark'))

(ROOT / 'jobs').mkdir(exist_ok=True)
with ExitStack() as stack:
    job = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / 'jobs', prefix='layout-delivery-')))
    folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / 'work', prefix='layout-p2-')))
    try:
        audio = inputs(folder)
        preparation_flow(audio)
        mixed = mix_flow(folder, audio, job)
        publication_flow(job, mixed)
        settings_flow()
        assert not warnings, warnings
        (evidence / f'workflow-layout-geometry-{width}.json').write_text(
            json.dumps(geometry, indent=2) + '\n', encoding='utf-8')
    finally:
        modes.close()
        owner.close()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qInstallMessageHandler(None)
