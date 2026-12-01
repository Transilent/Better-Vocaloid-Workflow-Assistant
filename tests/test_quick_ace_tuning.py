"""Exercise ACEP, UFData, VPR and VSQX score/pitch editing and saving in Qt Quick."""
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep

import numpy as np
import soundfile as sf
from PySide6.QtCore import QObject, QPointF, Qt, QUrl, QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from vwa.app.common import ROOT, atomic_json, file_hash, native_path
from vwa.app.operation_diagnostics import close_journal
from vwa.ui.quick_app import create_workspace
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ace_tuning import ace_score, editable_ace_score, editable_uf_score, wrap_ace
from test_vpr_tuning import editable_score as editable_vpr_score
from test_vpr_tuning import write_source as write_vpr
from test_vsqx_tuning import write_fixture as write_vsqx
from vwa.tuning import tuning_workflow as workflow
from vwa.tuning.tuning_timeline import ProjectNotes


assert os.environ.get('VWA_TESTING') == '1'
wide = os.environ.get('VWA_TEST_LARGE_VIEWPORT') == '1'
viewport = (1920,1080) if wide else (1440,900)
app = QGuiApplication([])
warnings = []
qInstallMessageHandler(lambda kind, _context, message: warnings.append(message)
    if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg) else None)
engine, window, owner, modes = create_workspace(app, viewport=viewport, scale=125 if wide else 100)
owner.navigate('tuning')
tune = owner.tuning


def wait(subject, predicate, seconds=30):
    deadline = monotonic()+seconds
    while monotonic()<deadline:
        app.processEvents()
        if predicate():
            return
        sleep(.02)
    raise AssertionError((subject,tune.view,warnings))


def lookup(name):
    obj = window.findChild(QObject,name)
    if obj:
        return obj
    pending=[window.contentItem()]
    while pending:
        item=pending.pop()
        if item.objectName()==name:
            return item
        pending.extend(item.childItems())
    raise AssertionError(name)


def open_file(dialog,path):
    # Exercise the QML onAccepted handler without accepting a native dialog
    # on the user's desktop. The file itself belongs to this test.
    assert dialog.setProperty('selectedFile',QUrl.fromLocalFile(str(path)))
    dialog.accepted.emit()
    wait('reads chosen project',lambda: not tune.view['busy'] and tune.view['source']==str(path))


button = Qt.MouseButton.LeftButton


def tap(name):
    tool = lookup(name)
    assert tool.isVisible() and tool.isEnabled(), tune.view
    QTest.mouseClick(window, button, pos=tool.mapToScene(QPointF(tool.width()/2, tool.height()/2)).toPoint())
    app.processEvents()


def note_point(roll, target, fraction, up=0):
    top = roll.property('pitchOffset')
    height = roll.property('pitchRowHeight')
    y = roll.property('plotTop') + (127-target['pitch']-top+.5)*height
    t = target['start'] + (target['end']-target['start'])*fraction
    x = roll.property('plotLeft') + roll.property('plotWidth') * (
        (t-roll.property('visibleStart')) / roll.property('visibleSpan'))
    point = roll.mapToScene(QPointF(x, y-height*up)).toPoint()
    assert 0 <= point.x() < window.width() and 0 <= point.y() < window.height(), (point, target)
    return point


def draw_on_vocal_note(lyric):
    window.findChild(QObject, 'tuningPage').tool('draw')
    wait('pencil selected', lambda: tune.view['pitchTool'] == 'draw')
    roll = lookup('tuningTimelineCanvas')
    target = next(row for row in tune.project.matches(lyric) if row['trackId'] == tune.view['activeTrack'])
    assert not target['drawReason']
    start, end = note_point(roll, target, .17), note_point(roll, target, .47, .55)
    QTest.mousePress(window, button, pos=start)
    QTest.mouseMove(window, end, 24)
    assert tune.view['pitchStrokeCount'] == 0
    QTest.mouseRelease(window, button, pos=end)
    wait('stroke saved', lambda: tune.view['pitchStrokeCount'] == 1)
    assert tune.pitchCurves[0]['noteId'] == target['id']


def render_candidate(dialog, source, lyric, target, *, notes_edited=False):
    before = file_hash(source)
    tune.setQuery(lyric)
    wait('lyric is found', lambda: tune.view['lyricMatchCount']>0)
    tune.stepLyricMatch(1)
    wait('lyric time range selected', lambda: tune.view['end']>tune.view['start'])
    tune.setStylePitch(True)
    assert tune.view['stylePitch'] is True
    tune.addRegion()
    draw_on_vocal_note(lyric)
    assert tune.pitchCurves[0]['points']
    window.findChild(QObject, 'tuningPage').exportProject()
    assert source.suffix in dialog.property('nameFilters')[0]
    assert dialog.setProperty('selectedFile', QUrl.fromLocalFile(str(target)))
    dialog.accepted.emit()
    dialog.close()
    wait('saved using same extension', lambda: target.is_file() and not tune.worker.kind)
    assert file_hash(source) == before and file_hash(target) != before
    result = workflow.read_source(target)
    rendered = ProjectNotes.load(target)
    assert result.format == workflow.read_source(source).format
    assert len(rendered.notes) == len(tune.project.notes)
    if notes_edited:
        assert any(row['lyric'] == lyric for row in rendered.notes.values())


def edit_note(previous_lyric, new_lyric):
    tune.setQuery(previous_lyric)
    tune.stepLyricMatch(1)
    row = next(note for note in tune.project.matches(previous_lyric) if note['trackId'] == tune.view['activeTrack'])
    assert not any(row[key] for key in ('lyricReason', 'pitchReason', 'timingReason')), row
    identity = row['id']
    tune.selectNote(identity)
    assert tune.editNoteLyric(identity, new_lyric)
    assert tune.project.notes[identity]['lyric'] == new_lyric
    assert tune.editNoteGeometry(identity, 'move', row['start'] + .04, row['pitch'] + 1, True), tune.view['message']
    moved = tune.project.notes[identity]
    assert moved['start'] > row['start'] + .02 and moved['pitch'] == row['pitch'] + 1
    assert tune.editNoteGeometry(identity, 'resize', moved['end'] + .045, moved['pitch'], True), tune.view['message']
    resized = tune.project.notes[identity]
    assert resized['end'] > moved['end'] + .02
    tune.undoRegions()
    assert tune.project.notes[identity] == moved
    tune.redoRegions()
    assert tune.project.notes[identity] == resized
    return resized


with tempfile.TemporaryDirectory(prefix='quick-ink-', dir=native_path(ROOT / 'work')) as folder:
    root = ROOT / 'work' / Path(folder).name
    try:
        native=root/'原始工程.acep'
        native.write_bytes(wrap_ace(editable_ace_score()))
        exchange=root/'官方交换谱.ufdata'
        atomic_json(exchange, editable_uf_score())
        binary=root/'新版只读.acep'
        binary.write_bytes(wrap_ace(ace_score(),binary=True))
        vpr=write_vpr(root/'原始唱段.vpr', editable_vpr_score())
        source=lookup('tuningProjectDialog')
        output=lookup('tuningProjectExportDialog')
        wait('tuning visible',lambda:lookup('tuningOpenProject').property('visible'))
        filters=source.property('nameFilters')
        assert all(f'*{suffix}' in filters[0] for suffix in ('.acep', '.ufdata', '.vsqx'))
        open_file(source,native)
        assert 'JSON / 9' in tune.view['projectFormat']
        target = root / '原始工程-VWA.acep'
        assert Path(tune.suggestedProjectExport().toLocalFile()).suffix == '.acep'
        render_candidate(output, native, '窗', target)
        open_file(source, exchange)
        assert tune.view['projectSuffix'] == 'ufdata'
        render_candidate(output, exchange, '春', root / 'ACE 导入片段.ufdata')
        open_file(source, vpr)
        rate = 16000
        timeline = np.arange(7 * rate) / rate
        reference = root / '参考人声.wav'
        sf.write(reference, (.13 + .1 * np.sin(2 * np.pi * timeline)) * np.sin(2 * np.pi * 220 * timeline), rate)
        tune.setStudioReference(QUrl.fromLocalFile(str(reference)))
        wait('reference is bound', lambda: Path(tune.studioReference) == reference and not tune.worker.kind)
        tune.setStudioMode(True)
        assert tune._studio_options()['expression_mode'] == 'reference'
        assert Path(tune._studio_options()['reference_sources'][0]['path']) == reference
        tune.setStudioMode(False)
        tune.applyStudioStyle('gentle')
        render_candidate(output, vpr, 'ま', root / '合成手绘.vpr')
        ace_notes = root/'编辑歌词.acep'
        ace_notes.write_bytes(wrap_ace(editable_ace_score()))
        uf_notes = root/'编辑音符.ufdata'
        atomic_json(uf_notes, editable_uf_score())
        vpr_notes = write_vpr(root/'更新歌词.vpr', editable_vpr_score())
        vsqx3 = write_vsqx(root/'待改歌词-3.vsqx', 3)
        vsqx4 = write_vsqx(root/'待改歌词-4.vsqx', 4)
        for project, before, lyric in ((ace_notes, '窗', '星'), (uf_notes, '春', '青'),
                                       (vpr_notes, 'ま', 'め'), (vsqx3, 'ま', 'め'), (vsqx4, 'ま', 'め')):
            print(f'Check {project.suffix}: lyric edit, move, resize, undo and native export', flush=True)
            open_file(source,project)
            resized = edit_note(before, lyric)
            render_candidate(output,project,lyric,project.with_stem(project.stem+'-VWA'), notes_edited=True)
            open_file(source, project)
            assert tune.view['noteEditCount'] == 1 and tune.view['pitchStrokeCount'] == 1
            assert tune.project.notes[resized['id']] == resized
        open_file(source, binary)
        assert '2 / 9' in tune.view['projectFormat'] and '仅可浏览' in tune.view['formatNotice']
        assert not tune.view['canFreeze'] and all(not row['editable'] for row in tune.tracks)
        assert tune.view['pitchEditReason']
        before = file_hash(binary)
        readonly_copy = root / 'readonly-copy.acep'
        tune.exportStudioProject(QUrl.fromLocalFile(str(readonly_copy)))
        wait('read-only export settled', lambda: not tune.worker.kind)
        assert file_hash(readonly_copy) == before == file_hash(binary)
        assert not warnings, warnings
        print(f'PASS {viewport[0]}: VSQX, VPR, ACEP and UFData score + style + pointer strokes, draft, safe export and ACEP2 read-only')
    finally:
        modes.close()
        owner.close()
        window.close()
        app.processEvents()
        close_journal()
        qInstallMessageHandler(None)
