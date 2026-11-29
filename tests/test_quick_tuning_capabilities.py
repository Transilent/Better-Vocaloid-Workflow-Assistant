"""Exercise Quick draft recovery and component verification."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

from PySide6.QtCore import QMetaObject, QObject, QtMsgType, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication

from vwa.app.common import ROOT, atomic_json, file_hash
from vwa.ui.quick_app import create_workspace
from vwa.ui.quick_tuning import QuickTuning
from vwa.ui.quick_work import WorkerLane
from vwa.state.project_state import PROJECT_FILE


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
        # Leave an unclean shutdown marker from a separate editor, then mount the actual recovery popup.
        other.chooseProject(url(source))
        wait('writer loaded song', lambda: other.project and not lane.kind)
        other.setStyle('gentle')
        other.setStyleStrength(.76)
        wait('latest edit autosaves', lambda: not other._dirty)
        snapshot = other._drafts.read(other.project, source=source)
        expect('autosave writes the project manifest', Path(snapshot['path']).name == PROJECT_FILE)
        expect('original score bytes unchanged', file_hash(source) == source_hash)

        bridge.navigate('tuning')
        tune.chooseProject(url(source))
        wait('recovery review offered', lambda: not bridge.workBusy and tune.view['draftReview'])
        dialog = find('tuningDraftReviewDialog')
        wait('recovery review popup opens on its own', lambda: dialog.property('visible'))
        assert find('tuningReviewOriginal').property('enabled')
        click('tuningRestoreDraft')
        wait('review restores saved style in editor', lambda: not bridge.workBusy and tune.view['styleStrength'] == .76)
        expect('resolved review cleared', not tune.view['draftReview'] and not dialog.property('visible'))
        expect('recovery preserves original source bytes', file_hash(source) == source_hash)

        from vwa.app import component_operations
        builtin = component_operations._row('builtin', 'ready', detail='fixture', can_use=True, model='dual')
        world = component_operations._row('expression', 'ready', detail='fixture', can_verify=True, installed=192)
        with patch.object(component_operations, 'catalog', return_value=[builtin, world]):
            bridge.navigate('components')
            wait('component catalog loads into Master-Detail',
                 lambda: not bridge.loading and bridge.componentModel.rowCount() == 2)
            bridge.selectComponent('expression')
            tick()
            expect('selected detail reflects installed bytes',
                   bridge.selectedId == 'expression' and bridge.selected['installed_bytes'] == 192
                   and find('componentDetail').isVisible())
            with patch.object(component_operations, 'verify', return_value={'state': 'verified', 'verified': True}) as verify:
                bridge.verifySelected()
                wait('verification receipt reaches selected detail',
                     lambda: not bridge.workBusy and bridge.selected.get('last_check', {}).get('verified'))
                assert verify.call_args.args[0] == 'expression'
        expect('no Quick runtime warnings', not warnings)
        print('Quick draft and component capabilities passed', viewport, flush=True)
finally:
    lane.close()
    other.close()
    modes.close()
    bridge.close()
    window.close()
    app.processEvents()
    qInstallMessageHandler(None)
