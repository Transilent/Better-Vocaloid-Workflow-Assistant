"""Exercise Quick draft recovery and component verification."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import time

from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QtMsgType, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication

from vwa.app.common import ROOT, atomic_json
from vwa.ui.quick_app import create_workspace
from vwa.ui.quick_tuning import QuickTuning
from vwa.ui.quick_work import WorkerLane
from vwa.tuning.style_drafts import DraftError


assert os.environ.get('VWA_TESTING') == '1', 'Use an isolated test application'
app = QGuiApplication([])
warnings = []
qInstallMessageHandler(lambda kind, _ctx, message: warnings.append(message)
                       if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg) else None)
wide = os.environ.get('VWA_TEST_LARGE_VIEWPORT') == '1'
viewport = (1920, 1080) if wide else (1440, 900)
engine, window, bridge, modes = create_workspace(app, viewport=viewport, scale=125 if wide else 100)
tune = bridge.tuning
lane = WorkerLane(None, 'test-concurrent-tuning')
other = QuickTuning(None, lane)
proof = ROOT / 'work/test-results'
proof.mkdir(parents=True, exist_ok=True)


def tick(seconds=.1):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(.004)


def expect(label, condition):
    assert condition, (label, tune.view['message'], warnings)
    print('PASS', label, flush=True)


def wait(label, condition, *, timeout=15):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        tick(.04)
    expect(label, condition())


def find(name):
    stack = [window.contentItem()]
    while stack:
        item = stack.pop()
        if item.objectName() == name:
            return item
        stack.extend(item.childItems())
    obj = window.findChild(QObject, name)
    assert obj is not None, name
    return obj


def click(name):
    node = find(name)
    assert node.property('visible') and node.property('enabled'), name
    assert QMetaObject.invokeMethod(node, 'click'), name
    tick()


def url(path):
    return QUrl.fromLocalFile(str(path))


try:
    with tempfile.TemporaryDirectory(prefix='quick-capabilities-', dir=proof) as directory:
        root = Path(directory)
        source = root / 'draft-source.svp'
        quarter = 705600000
        lead = {'name': '主唱', 'mainRef': {'blickOffset': 0, 'mute': False, 'database': {'name': 'Fixture Voice'},
                                        'groupID': 'source-group'},
                'mainGroup': {'uuid': 'source-group', 'notes': [
                    {'onset': quarter // 2, 'duration': 5 * quarter, 'pitch': 57, 'lyrics': '春'}],
                    'parameters': {'pitchDelta': {'mode': 'linear', 'points': [0, 0, quarter, 4]}}}}
        backing = deepcopy(lead)
        backing['name'] = '和声'
        backing['mainRef']['groupID'] = 'backing-group'
        backing['mainGroup']['uuid'] = 'backing-group'
        backing['mainGroup']['notes'][0]['pitch'] = 60
        score = {'version': 153, 'test_id': root.name, 'time': {'tempo': [{'position': 0, 'bpm': 120}],
                                         'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}]},
                 'tracks': [{'name': '伴奏', 'mainRef': {'isInstrumental': True,
                             'audio': {'filename': 'instrumental.wav', 'duration': 5}}}, lead, backing]}
        atomic_json(source, score)
        source_hash = file_hash(source)
        bridge.navigate('tuning')
        tune.chooseProject(url(source))
        other.chooseProject(url(source))
        wait('two Quick editors load the same source revision', lambda: tune.project and other.project
             and not (bridge.workBusy or lane.kind))

        other.setStyle('gentle')
        other.setStyleStrength(.41)
        wait('first editor autosaves', lambda: not other._dirty)
        tune.setStyle('gentle')
        tune.setStyleStrength(.76)
        wait('second editor keeps its work as a conflict copy', lambda: tune.view['draftConflict'])
        backup = Path(tune.view['draftConflict'])
        expect('shared and local strengths differ without data loss',
               tune._drafts.read(source_hash)['data']['options']['style_strength'] == .41
               and tune._drafts.read_recovery(source_hash, backup)['options']['style_strength'] == .76)
        tune.setStyleStrength(.9)
        expect('conflict prevents unsaved edits from bypassing recovery', tune.view['styleStrength'] == .76)
        click('reviewDraftConflict')
        wait('Quick compares both real draft versions', lambda: tune.view['draftReview'].get('path'))
        other.setStyleStrength(.53)
        wait('other editor advances after the review', lambda: not other._dirty)
        click('restoreLocalTuningDraft')
        wait('stale confirmation refreshes the comparison without writing',
             lambda: not bridge.workBusy and '53%' in tune.view['draftReview'].get('shared', ''))
        expect('third revision remains current', tune._drafts.read(source_hash)['data']['options']['style_strength'] == .53)
        click('restoreLocalTuningDraft')
        wait('explicit reconfirmation restores the local edit', lambda: not bridge.workBusy and not tune.view['draftConflict'])
        expect('outgoing shared revision was archived',
               any(tune._drafts.read_recovery(source_hash, p)['options']['style_strength'] == .53
                   for p in backup.parent.glob(f'{source_hash}.conflict-*.json')))
        QMetaObject.invokeMethod(find('tuningDraftRecoveryDialog'), 'close')
        tick()

        current = tune._drafts.read(source_hash)
        newer = deepcopy(current['data'])
        newer['options']['style_strength'] = .43
        tune._drafts.write(source_hash, current['revision'], newer, writer='fixture')
        tune.setStyleStrength(.68)
        wait('later local edits can also conflict', lambda: bool(tune.view['draftConflict']))
        second_backup = Path(tune.view['draftConflict'])
        click('reviewDraftConflict')
        wait('second conflict opens comparison', lambda: tune.view['draftReview'].get('path'))
        click('loadSharedTuningDraft')
        wait('load latest preserves local backup', lambda: not bridge.workBusy and tune.view['styleStrength'] == .43)
        expect('local recovery remains available', second_backup.is_file())
        QMetaObject.invokeMethod(find('tuningDraftRecoveryDialog'), 'close')
        tick()
        other.chooseProject(url(source))
        wait('reopened editor reads latest', lambda: not lane.kind and other.view['styleStrength'] == .43)
        other.reviewDraftRecovery(url(second_backup))
        wait('closed conflict copy can be reviewed again', lambda: '68%' in other.view['draftReview'].get('local', ''))
        try:
            tune._drafts.read_recovery('f' * 64, second_backup)
            raise AssertionError('wrong source accepted')
        except DraftError:
            pass
        print('PASS recovery copy is bound to source identity', flush=True)

        bridge.setPreparationField('voice_mode', 'dual')
        bridge.setPreparationField('separator_model', 'roformer')
        bridge.navigate('components')
        wait('component catalog loads actual local facts', lambda: not bridge.loading and bridge.componentModel.rowCount())
        expect('current preparation choices reach component page',
               'BS-RoFormer' in bridge.componentTaskPlan['summary']
               and 'BS-RoFormer' in find('componentTaskPlan').property('text'))
        bridge.selectComponent('expression')
        tick()
        expect('component detail shows verified WORLD installation bytes',
               bridge.selected['status'] == 'ready' and bridge.selected['installed_bytes'] > 0
               and '0.3.5' in find('componentHealth').property('text'))
        click('verifyComponent')
        wait('full WORLD verification feeds its actual receipt to component page',
             lambda: not bridge.workBusy and bridge.selected.get('last_check', {}).get('verified'))
        expect('verification result is visible', find('componentLastVerification').property('visible'))
        assert window.grabWindow().save(str(proof / f'component-verification-{viewport[0]}.png'))
        expect('no Quick runtime warnings', not warnings)
        print('Quick draft and component capabilities passed', viewport, flush=True)
finally:
    lane.close()
    other.close()
    modes.close()
    bridge.close()
    engine.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qInstallMessageHandler(None)
