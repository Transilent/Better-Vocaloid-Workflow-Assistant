"""Exercise score editing with real pointer, key and input-method events."""
import json
import os
from pathlib import Path
import tempfile
import subprocess
import sys
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QObject, QPointF, Qt, QtMsgType, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication, QInputMethodEvent
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from vwa.app.common import ROOT, file_hash, native_path
from vwa.ui.quick_app import create_workspace
from vwa.tuning.tuning_workflow import read_project
from vwa.tuning.tuning_timeline import ProjectNotes, split_batch_lyrics
from vwa.formats.ustx_tuning import encode


assert os.environ.get('VWA_TESTING') == '1'
app = QGuiApplication([])
app.setQuitOnLastWindowClosed(False)
warnings = []
qInstallMessageHandler(lambda kind, _, message: warnings.append(message)
                       if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg) else None)


def score(title):
    return {
        'name': title, 'ustx_version': '0.10', 'resolution': 480,
        'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
        'tempos': [{'position': 0, 'bpm': 120}, {'position': 1440, 'bpm': 90}],
        'tracks': [{'track_name': 'Lead'}, {'track_name': 'Harmony'}],
        'expressions': {key: {'abbr': key, 'type': 'Curve', 'min': -100, 'max': 100, 'default_value': 0}
                        for key in ('tenc', 'brec')},
        'voice_parts': [
            {'track_no': 0, 'position': 0, 'duration': 2880, 'notes': [
                {'position': 0, 'duration': 480, 'tone': 60, 'lyric': '你', 'tuning': 0,
                 'vibrato': {'length': 0, 'period': 175, 'depth': 25, 'in': 10, 'out': 10}},
                {'position': 960, 'duration': 360, 'tone': 62, 'lyric': '好'},
                {'position': 1920, 'duration': 480, 'tone': 64, 'lyric': '呀'}]},
            {'track_no': 1, 'position': 0, 'duration': 2880, 'notes': [
                {'position': 800, 'duration': 480, 'tone': 55, 'lyric': '和'}]},
        ],
        'wave_parts': [],
    }


def exercise_mora_pairing(root):
    assert split_batch_lyrics('きゃしゅじょっんコーヒー', 'ja-kana') == [
        'きゃ', 'しゅ', 'じょ', 'っ', 'ん', 'こ', 'お', 'ひ', 'い']
    assert split_batch_lyrics('きゃしゅじょっんコーヒー', 'ja-romaji') == [
        'kya', 'shu', 'jo', 'cl', 'n', 'ko', 'o', 'hi', 'i']
    assert split_batch_lyrics('中文、キャッチャー and well‑known 歌词') == [
        '中', '文', 'きゃ', 'っ', 'ちゃ', 'あ', 'and', 'well‑known', '歌', '词']
    assert split_batch_lyrics('今日、歌詞', 'zh', language='ja') == ['今', '日', '歌', '詞']

    from inference.LyricFA.tools import JaG2p
    model_calls = []
    readings = {'銀行': 'ぎんこう', '行った': 'いった', '今日': 'きょう'}
    def predict(word):
        model_calls.append(word)
        return {'edges': [{'surface': word, 'reading': readings[word]}]}
    with patch.object(JaG2p, '_get_onnx_runtime', return_value=SimpleNamespace(predict=predict)):
        assert split_batch_lyrics('銀行、行った', language='ja') == [
            'ぎ', 'ん', 'こ', 'う', 'い', 'っ', 'た']
        assert split_batch_lyrics('今日、sing', 'ja-romaji') == ['kyo', 'u', 'sing']
        assert model_calls == ['銀行', '行った', '今日']

    data = score('Mora markers')
    source = root / 'mora-markers.ustx'
    data['voice_parts'][0]['notes'] = [
        {'position': 480 * index, 'duration': 360, 'tone': 60, 'lyric': lyric}
        for index, lyric in enumerate(('よ', '+~', 'br', 'る'))]
    source.write_bytes(encode(data, b''))
    project = ProjectNotes.load(source)
    track = next(iter(project.tracks))
    rows, extra = project.lyric_batch(track, 0, 3, 'きゃー')
    assert not extra
    assert [row['after'] for row in rows] == ['きゃ', '+~', 'br', 'あ'], rows
    assert [row['preserved'] for row in rows] == [False, True, True, False]
    assert [row['changed'] for row in rows] == [True, False, False, True]
    print('PASS Japanese kanji, mora boundaries, mixed text and continuation/breath preservation')



def exercise(root, viewport, scale):
    directory = root / str(scale)
    directory.mkdir()
    source, saved = directory / 'source.ustx', directory / 'edited.ustx'
    original = score(f'Edit test {scale}')
    source.write_bytes(encode(original, b''))
    original_sha = file_hash(source)
    try:
        engine, window, owner, modes = create_workspace(app, viewport=viewport, scale=scale)
    except RuntimeError as error:
        raise AssertionError(warnings) from error
    tune = owner.tuning
    left = Qt.MouseButton.LeftButton

    def visual(name):
        node = window.findChild(QQuickItem, name)
        if node is not None:
            return node if node.isVisible() else None
        # ListView delegates are parented visually, unlike static controls.
        if name == 'tuningIssueRow':
            container = 'tuningIssuesList'
        elif name.startswith(('tuningLyricBatchSlot_', 'tuningLyricBatchLocate_')):
            container = 'tuningLyricBatchRows'
        else:
            return None
        list_view = window.findChild(QQuickItem, container)
        if list_view is None or not list_view.isVisible():
            return None
        queue = [list_view]
        while queue:
            node = queue.pop()
            if isinstance(node, QQuickItem) and node.isVisible():
                if node.objectName() == name:
                    return node
                queue.extend(node.childItems())
        return None

    def wait(label, until, timeout=20):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            app.processEvents()
            if until():
                return
            sleep(.01)
        raise AssertionError((scale, label, tune.view.get('message'), warnings))

    def pointer(item, x, y):
        point = item.mapToScene(QPointF(x, y)).toPoint()
        assert 0 <= point.x() < window.width() and 0 <= point.y() < window.height(), (scale, point)
        return point

    def tap(name):
        item = visual(name)
        assert item and item.isEnabled(), (name, tune.view.get('message'), warnings)
        QTest.mouseClick(window, left, pos=pointer(item, item.width() / 2, item.height() / 2))
        app.processEvents()

    def text(value):
        item = visual('tuningInlineLyric')
        assert item and item.hasActiveFocus(), (value, warnings)
        event = QInputMethodEvent()
        event.setCommitString(value)
        assert app.sendEvent(item, event)

    owner.navigate('tuning')
    tune.chooseProject(QUrl.fromLocalFile(str(source)))
    wait('load', lambda: tune.project is not None and visual('tuningNoteTool') and not tune.view['busy'])
    QTest.qWait(80)
    roll = visual('tuningTimelineCanvas')
    assert roll and (window.width(), window.height()) == viewport
    assert visual('tuningNoteTool').isEnabled() and visual('tuningNoteTool').property('selected')
    assert tune.view['noteTool'] and not tune.view['styleTool']
    track = tune.view['activeTrack']
    first, second, *_ = tune.project.visible([track], 0., 10.)
    identity = first['id']

    def note_point(note, fraction=.45):
        start_x = roll.property('plotLeft') + roll.property('plotWidth') * (
            (note['start'] + (note['end'] - note['start']) * fraction - roll.property('visibleStart'))
            / roll.property('visibleSpan'))
        y = roll.property('plotTop') + (127 - note['pitch'] - roll.property('pitchOffset') + .5) * roll.property('pitchRowHeight')
        return pointer(roll, start_x, y)

    QTest.mouseDClick(window, left, pos=note_point(first))
    wait('double-click opens inline lyric', lambda: visual('tuningInlineLyric') is not None)
    text('春')
    QTest.keyClick(window, Qt.Key.Key_Tab)
    wait('Tab applies and selects next note', lambda: tune.project.notes[identity]['lyric'] == '春'
         and visual('tuningInlineLyric') is not None and visual('tuningInlineLyric').property('text') == '好')
    QTest.keyClick(window, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
    wait('Shift+Tab selects the previous lyric',
         lambda: visual('tuningInlineLyric') and visual('tuningInlineLyric').property('text') == '春')
    QTest.keyClick(window, Qt.Key.Key_Tab)
    text('取消')
    QTest.keyClick(window, Qt.Key.Key_Escape)
    assert visual('tuningInlineLyric') is None and tune.project.notes[second['id']]['lyric'] == '好'

    tune.setQuery('春好')
    assert len(tune.matches) == 1
    tune.setQuery('')
    tune.selectSpan(.01, .4)
    tune.setStyle('gentle')
    tune.setStylePitch(False)
    tune.addRegion()
    region_id = tune.regions[0]['id']
    assert tune.view['noteTool'] and tune.view['noteEditCount'] == 1

    def drag(point, dx, dy, before_release=None):
        destination = point + QPointF(dx, dy).toPoint()
        QTest.mousePress(window, left, pos=point)
        QTest.mouseMove(window, destination, 30)
        if before_release:
            before_release()
        QTest.mouseRelease(window, left, pos=destination)
        app.processEvents()

    def assert_uncommitted():
        assert first['start'] == tune.project.notes[identity]['start']
        assert tune.project.notes[identity]['pitch'] == 60

    scale_x = roll.property('plotWidth') / roll.property('visibleSpan')
    drag(note_point(first), .12 * scale_x, -roll.property('pitchRowHeight'), assert_uncommitted)
    moved = tune.project.notes[identity]
    assert .10 < moved['start'] < .14 and moved['pitch'] == 61, (moved, tune.view['message'], warnings)
    assert tune.regions[0]['id'] == region_id and tune.regions[0]['start'] == moved['start']
    edge = note_point(moved, .99)
    drag(edge, .13 * scale_x, 0)
    resized = tune.project.notes[identity]
    assert resized['end'] > moved['end'] + .10 and resized['pitch'] == moved['pitch']
    assert len(tune.regions) == 1 and tune.regions[0]['end'] == resized['end']

    # Selecting a note reveals the current inspector and shares the edit history.
    assert visual('tuningNoteInspector') is not None
    lyric = visual('tuningInspectorLyric')
    assert lyric.property('text') == '春' and lyric.isEnabled()
    assert tune.editNoteDetail(identity, 'fine_tune', 1)
    assert tune.project.note_patches[identity]['fine_tune'] == 1
    control = Qt.KeyboardModifier.ControlModifier
    QTest.keyClick(window, Qt.Key.Key_Z, control)
    assert 'fine_tune' not in tune.project.note_patches[identity]

    corner = note_point(resized, 0) - QPointF(12, 1.8 * roll.property('pitchRowHeight')).toPoint()
    far = note_point(second, 1) + QPointF(8, 1.8 * roll.property('pitchRowHeight')).toPoint()
    drag(corner, far.x() - corner.x(), far.y() - corner.y())
    selected = {identity, second['id']}
    assert set(tune.view['selectedNoteIds']) == selected and len(tune.regions) == 1
    assert tune.view['selectedNote']['id'] in selected
    QTest.mouseClick(window, left, control, pos=note_point(second))
    assert tune.view['selectedNoteIds'] == [identity]
    QTest.mouseClick(window, left, Qt.KeyboardModifier.ShiftModifier, pos=note_point(second))
    assert set(tune.view['selectedNoteIds']) == selected
    drag(note_point(resized), .92 * scale_x, 0)
    assert tune.project.notes[identity] == resized and tune.project.notes[second['id']] == second
    assert '重叠' in tune.view['message']
    tune.setSnapEnabled(False)
    drag(note_point(resized), .07 * scale_x, -roll.property('pitchRowHeight'))
    for note in (resized, second):
        after = tune.project.notes[note['id']]
        assert .058 < after['start'] - note['start'] < .082 and after['pitch'] == note['pitch'] + 1, (note, after, tune.view['message'])
    assert set(tune.view['selectedNoteIds']) == selected and len(tune.regions) == 1
    QTest.keyClick(window, Qt.Key.Key_Z, control)
    assert tune.project.notes[identity] == resized and tune.project.notes[second['id']] == second
    QTest.keyClick(window, Qt.Key.Key_Up)
    assert tune.project.notes[identity]['pitch'] == 62 and tune.project.notes[second['id']]['pitch'] == 63
    QTest.keyClick(window, Qt.Key.Key_Z, control)
    assert tune.project.notes[identity] == resized and tune.project.notes[second['id']] == second
    drag(note_point(resized, .99), .06 * scale_x, 0)
    for note in (resized, second):
        after = tune.project.notes[note['id']]
        assert .048 < after['end'] - note['end'] < .072 and after['start'] == note['start']
    QTest.keyClick(window, Qt.Key.Key_Z, control)
    assert tune.project.notes[identity] == resized and tune.project.notes[second['id']] == second
    QTest.mouseClick(window, left, pos=corner)
    assert not tune.view['selectedNoteIds']

    # Per-selection style still uses the same transaction history as note edits.
    tune.selectSpan(second['start'], second['end'])
    tune.addRegion()
    assert len(tune.regions) == 2 and tune.project.notes[second['id']] == second
    second_region = next(row for row in tune.regions if row['id'] != region_id)
    tune.editRegion(second_region['id'])
    assert tune.view['selectedRegion'] == second_region['id']
    assert second_region['start'] == second['start'] and second_region['end'] == second['end']
    tune.undoRegions()
    assert [row['id'] for row in tune.regions] == [region_id]
    tap('tuningNoteTool')

    drag(note_point(resized), .58 * scale_x, 0)
    assert tune.project.notes[identity] == resized and '重叠' in tune.view['message']
    issue = tune.editingIssues()['rows'][0]
    assert issue['id'] == identity and '重叠' in issue['reason']
    tap('tuningCheckIssues')
    wait('invalid note shown in issue list', lambda: visual('tuningIssueRow') is not None)
    assert '重叠' in visual('tuningIssueRow').property('text')
    dialog = window.findChild(QObject, 'tuningIssuesDialog')
    visual('tuningIssueRow').clicked.emit()
    wait('issue jumps to the affected note', lambda: roll.property('focusedNoteId') == identity
         and not dialog.property('visible'))
    QTest.qWait(110)
    roll.forceActiveFocus()
    wait('score regains keyboard focus', roll.hasActiveFocus)
    QTest.keyClick(window, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert tune.project.notes[identity] == moved and tune.regions[0]['end'] == moved['end']
    QTest.keyClick(window, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert tune.project.notes[identity] == resized and tune.regions[0]['end'] == resized['end']
    assert visual('tuningTrackArrangement') is not None
    assert tune.project.notes[identity] == resized and tune.view['noteEditCount'] == 1
    QTest.keyClick(window, Qt.Key.Key_B)
    assert tune.view['pitchTool'] == 'draw' and not tune.view['noteTool']
    draw_a = note_point(resized, .24)
    draw_b = note_point(resized, .72) - QPointF(0, roll.property('pitchRowHeight') * .55).toPoint()
    QTest.mousePress(window, left, pos=draw_a)
    QTest.mouseMove(window, draw_b, 30)
    assert tune.view['pitchStrokeCount'] == 0 and visual('tuningHandPitchInk')
    QTest.keyClick(window, Qt.Key.Key_Escape)
    QTest.mouseRelease(window, left, pos=draw_b)
    assert tune.view['pitchStrokeCount'] == 0

    QTest.mousePress(window, left, pos=draw_a)
    QTest.mouseMove(window, draw_b, 30)
    QTest.mouseRelease(window, left, pos=draw_b)
    assert tune.view['pitchStrokeCount'] == 1
    strokes = tune.project.pitch_strokes
    assert tune.pitchCurves[0]['noteId'] == identity
    assert tune.pitchCurves[0]['points'][0][1] < tune.pitchCurves[0]['points'][-1][1]

    tune.setStyle('bold')
    tune.setStylePitch(True)
    tune.selectSpan(resized['start'], resized['end'])
    tune.updateRegion(region_id)
    assert tune.regions[0]['style'] == 'bold' and tune.project.pitch_strokes == strokes
    QTest.keyClick(window, Qt.Key.Key_E)
    assert tune.view['pitchTool'] == 'erase'
    QTest.mouseClick(window, left, pos=note_point(resized, .50))
    assert tune.view['pitchStrokeCount'] == 0 and not tune.pitchCurves and len(tune.regions) == 1
    QTest.keyClick(window, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert tune.project.pitch_strokes == strokes and tune.regions[0]['style'] == 'bold'

    before = tune.pitchCurves[0]['points'][0][0]
    tap('tuningNoteTool')
    drag(note_point(resized), .04 * scale_x, 0)
    resized = tune.project.notes[identity]
    assert tune.project.pitch_strokes == strokes
    assert tune.pitchCurves[0]['points'][0][0] > before + .02
    assert tune.regions[0]['start'] == resized['start'] and tune.regions[0]['end'] == resized['end']

    tune.exportStudioProject(QUrl.fromLocalFile(str(saved)))
    wait('same-format studio export', lambda: saved.is_file() and not tune.view['busy'])
    payload = read_project(saved)
    original_notes = original['voice_parts'][0]['notes']
    updated = payload['voice_parts'][0]['notes']
    assert len(updated) == len(original_notes) and updated[1:] == original_notes[1:]
    assert updated[0]['tone'] == 61 and updated[0]['lyric'] == '春'
    assert updated[0]['position'] > 0 and updated[0]['duration'] > original_notes[0]['duration']
    assert payload['voice_parts'][1] == original['voice_parts'][1]
    assert 'pitd' in {curve['abbr'] for curve in payload['voice_parts'][0]['curves']}
    assert file_hash(source) == original_sha

    tune.chooseProject(QUrl.fromLocalFile(str(source)))
    wait('reopen restores note, style and hand-drawn pitch', lambda: not tune.view['busy'] and
         tune.project.notes[identity] == resized and tune.view['pitchStrokeCount'] == 1)
    assert tune.regions[0]['end'] == resized['end']
    assert tune.project.pitch_strokes == strokes and tune.pitchCurves[0]['noteId'] == identity
    previous_export = file_hash(saved)
    assert tune.editNoteLyric(identity, '山')
    assert file_hash(saved) == previous_export

    tune.setViewport(0., 2.6)
    tap('tuningParameterToggle')
    wait('open parameter lane', lambda: visual('tuningParameterGraph') is not None)
    lane = visual('tuningParameterLane')
    graph = visual('tuningParameterGraph')
    origin = graph.mapToScene(QPointF(lane.property('leftInset'), 0)).x()
    roll_origin = roll.mapToScene(QPointF(roll.property('plotLeft'), 0)).x()
    assert abs(origin - roll_origin) < 1, (origin, roll_origin, scale)
    assert lane.property('rightInset') - lane.property('leftInset') == roll.property('plotWidth')

    page = visual('tuningPage')
    assert page.property('canDrawExpression')
    for index, channel in enumerate(('loudness', 'tension', 'breathiness'), 1):
        page.setProperty('laneChannel', index)
        page.tool('draw')
        wait(channel + ' lane selected', lambda: visual('tuningExpressionLane') is not None)
        QTest.qWait(40)
        lane = visual('tuningExpressionLane')
        assert lane.property('channel') == channel
        note = tune.project.notes[identity]
        start, end = note['start'], note['end']
        def x_at(fraction):
            time = start + (end - start) * fraction
            return roll.property('plotLeft') + (time - tune.view['viewportStart']) / tune.view['viewportSpan'] * roll.property('plotWidth')
        a = pointer(lane, x_at(.16), lane.height() * .43)
        b = pointer(lane, x_at(.78), lane.height() * .24)
        QTest.mousePress(window, left, pos=a)
        QTest.mouseMove(window, b, 30)
        QTest.mouseRelease(window, left, pos=b)
        wait(channel + ' stroke visible on its own canvas', lambda: bool(tune.studioExpression.get(channel)))
    page.setProperty('laneChannel', 0)
    hand_drawn = directory / 'four-curves.ustx'
    tune.exportStudioProject(QUrl.fromLocalFile(str(hand_drawn)))
    wait('four edited channels exported', lambda: hand_drawn.is_file() and not tune.view['busy'])
    hand_curves = {row['abbr'] for row in read_project(hand_drawn)['voice_parts'][0]['curves']}
    assert {'pitd', 'dyn', 'tenc', 'brec'} <= hand_curves, hand_curves
    assert file_hash(source) == original_sha
    roll.forceActiveFocus()
    print('PASS', viewport, scale, 'four hand-drawn channels and on-canvas issue focus')

    tune.setSnapEnabled(True)
    tune.setBeatDivision(4)
    beats = [mark[0] for mark in tune.beatMarks if mark[1]]
    assert len(beats) >= 5 and beats[:4] == [0., .5, 1., 1.5] and abs(beats[4] - 13 / 6) < 1e-6, beats
    tune.setBeatDivision(8)
    assert abs(tune.snapBeat(1.81) - 11 / 6) < 1e-6
    assert not tune.drawPitchLine(second['id'], 1.05, 30, 1.60, 50)
    assert tune.project.pitch_strokes == strokes
    assert tune.drawPitchLine(second['id'], 1.05, 30, 1.32, 80), tune.view['message']
    line = next(row for row in tune.pitchCurves if row['noteId'] == second['id'])
    assert len(line['offsets']) == 2 and second['start'] <= line['offsets'][0][0] < line['offsets'][1][0] <= second['end']
    assert tune.editPitchNode(second['id'], line['spanStart'], 1, 1.21, -50), tune.view['message']
    node = next(row for row in tune.pitchCurves if row['noteId'] == second['id'])
    assert abs(node['offsets'][1][0] - 1.21) < .008 and node['offsets'][1][1] == -50
    tune.undoRegions()
    tune.undoRegions()
    assert tune.project.pitch_strokes == strokes
    tune.setBeatDivision(0)
    tune.setSnapEnabled(False)
    tune.clearSelection()
    tune.selectSpan(.02, 1.44)

    QTest.keyClick(window, Qt.Key.Key_L, control)
    wait('paste dialog', lambda: visual('tuningLyricBatchText') is not None)
    paste = visual('tuningLyricBatchText')
    paste.setProperty('text', 'きゃーん')
    tap('tuningLyricBatchPreview')
    wait('extra mora review finished', lambda: not tune.lyricBatch.get('pending'))
    assert tune.lyricBatch['extra'] == ['ん'] and not visual('tuningLyricBatchApply').isEnabled()
    paste.setProperty('text', 'きゃ')
    tap('tuningLyricBatchPreview')
    wait('missing mora review finished', lambda: not tune.lyricBatch.get('pending'))
    assert tune.lyricBatch['blocked'] == 1 and not visual('tuningLyricBatchApply').isEnabled()
    wait('editable lyric slots', lambda: visual('tuningLyricBatchSlot_1') is not None)
    tap('tuningLyricBatchSlot_1')
    event = QInputMethodEvent()
    event.setCommitString('春')
    assert app.sendEvent(visual('tuningLyricBatchSlot_1'), event)
    wait('lyrics entered in second slot', lambda: visual('tuningLyricBatchApply').isEnabled())
    assert [row['after'] for row in tune.lyricBatch['rows']] == ['きゃ', '春']
    before_peek = tune.view['start'], tune.view['end']
    tap('tuningLyricBatchLocate_1')
    wait('peek at the matching note in the roll', lambda: visual('tuningLyricBatchText') is None
         and roll.property('focusedNoteId') == second['id'])
    assert (tune.view['start'], tune.view['end']) == before_peek and tune.lyricBatch['canApply']
    QTest.keyClick(window, Qt.Key.Key_L, control)
    wait('existing review reopened', lambda: visual('tuningLyricBatchApply') and visual('tuningLyricBatchApply').isEnabled())
    paste = visual('tuningLyricBatchText')
    assert paste.property('text') == 'きゃ' and [row['after'] for row in tune.lyricBatch['rows']] == ['きゃ', '春']
    harmony = next(key for key in tune.project.tracks if key != track)
    tune.focusTrack(harmony)
    assert not tune.lyricBatch['canApply'] and not tune.applyLyricBatch()
    tune.focusTrack(track)
    assert not visual('tuningLyricBatchApply').isEnabled()
    paste.setProperty('text', 'きゃー')
    selector = visual('tuningLyricBatchMode')
    assert selector is not None and selector.property('count') == 4
    selector.setProperty('currentIndex', 3)
    assert selector.property('currentValue') == 'ja-romaji'
    tap('tuningLyricBatchPreview')
    wait('romaji review enables apply', lambda: visual('tuningLyricBatchApply').isEnabled())
    assert [row['after'] for row in tune.lyricBatch['rows']] == ['kya', 'a']
    tap('tuningLyricBatchApply')
    wait('applied both lyrics', lambda: tune.project.notes[identity]['lyric'] == 'kya'
         and tune.project.notes[second['id']]['lyric'] == 'a' and visual('tuningLyricBatchText') is None)
    assert tune.project.visible([harmony], 0., 10.)[0]['lyric'] == '和'
    batch_copy = directory / 'phrase.ustx'
    tune.exportStudioProject(QUrl.fromLocalFile(str(batch_copy)))
    wait('export reviewed phrase', lambda: batch_copy.is_file() and not tune.view['busy'])
    output = read_project(batch_copy)
    assert [note['lyric'] for note in output['voice_parts'][0]['notes']] == ['kya', 'a', '呀']
    assert output['voice_parts'][1] == original['voice_parts'][1]
    roll.forceActiveFocus()
    QTest.keyClick(window, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert [tune.project.notes[i]['lyric'] for i in (identity, second['id'])] == ['山', '好']
    tap('tuningParameterToggle')
    assert visual('tuningParameterGraph') is None and file_hash(source) == original_sha
    tap('tuningNoteTool')
    tune.setViewport(0., tune.view['duration'])
    tail = tune.project.visible([track], 1.9, 3.)[-1]
    QTest.mouseClick(window, left, pos=note_point(tune.project.notes[identity]))
    QTest.mouseClick(window, left, control, pos=note_point(tail))
    scope = tune.view['start'], tune.view['end']
    review = tune.previewLyricBatch('雨雪')
    assert [row['id'] for row in review['rows']] == [identity, tail['id']] and review['canApply']
    QTest.mouseClick(window, left, control, pos=note_point(tune.project.notes[second['id']]))
    assert scope == (tune.view['start'], tune.view['end']) and not tune.lyricBatch['canApply']
    tune.dismissLyricBatch()
    print('PASS', viewport, scale, 'line boundary protection, node editing, exact lyric scope and resumable review')

    sparse_source = directory / 'long-song.ustx'
    sparse = score('Sparse phrases')
    sparse['voice_parts'][0].update(duration=70000, notes=[
        {'position': 0, 'duration': 480, 'tone': 45, 'lyric': '光'},
        {'position': 24000, 'duration': 480, 'tone': 88, 'lyric': '唱'},
        {'position': 60000, 'duration': 480, 'tone': 38, 'lyric': '光'},
    ])
    sparse_source.write_bytes(encode(sparse, b''))
    tune.chooseProject(QUrl.fromLocalFile(str(sparse_source)))
    wait('long score shown', lambda: tune.view['title'] == sparse_source.stem and not tune.view['busy'])
    tune.setViewport(0., 8.)
    low, high, last = tune.project.visible([tune.view['activeTrack']], 0., 100.)
    strip = visual('tuningViewportStrip')
    assert strip and not visual('timelineViewportPlayhead')
    strip.viewportRequested.emit(10., 12.)
    wait('shared viewport updates the canvas range',
         lambda: tune.view['viewportStart'] == 10. and tune.view['viewportSpan'] == 12.)
    assert strip.property('viewportStart') == roll.property('visibleStart') == 10.
    strip.viewportRequested.emit(0., 8.)
    wait('first note rendered', lambda: any(box['note']['id'] == low['id']
         for box in roll.property('noteRects').toVariant()))
    QTest.mouseClick(window, left, pos=note_point(low))
    QTest.keyClick(window, Qt.Key.Key_Right)
    assert tune.view['selectedNote']['id'] == high['id']
    QTest.keyClick(window, Qt.Key.Key_F2)
    wait('edit adjacent note outside the former viewport',
         lambda: visual('tuningInlineLyric') and visual('tuningInlineLyric').property('text') == '唱')
    QTest.keyClick(window, Qt.Key.Key_Escape)
    QTest.keyClick(window, Qt.Key.Key_F, control)
    search = visual('tuningLyricSearch')
    assert search and search.hasActiveFocus()
    event = QInputMethodEvent()
    event.setCommitString('光')
    assert app.sendEvent(search, event)
    QTest.keyClick(window, Qt.Key.Key_Return)
    assert tune.view['lyricMatchIndex'] >= 0
    tune.stepLyricMatch(-1)
    wait('search jumps across time and pitch', lambda: roll.property('focusedNoteId') == low['id'])
    QTest.keyClick(window, Qt.Key.Key_Return)
    QTest.keyClick(window, Qt.Key.Key_Escape)
    wait('second lyric match brought into view', lambda: roll.property('focusedNoteId') == last['id'])
    before_view = tune.view['viewportStart']
    before_range = tune.view['start'], tune.view['end']
    tap('tuningParameterToggle')
    wait('parameter lane restored', lambda: visual('tuningParameterGraph') is not None)
    graph = visual('tuningParameterGraph')
    point = pointer(graph, graph.width() * .5, graph.height() * .5)
    destination = point + QPointF(130, 0).toPoint()
    middle = Qt.MouseButton.MiddleButton
    QTest.mousePress(window, middle, pos=point)
    QTest.mouseMove(window, destination, 30)
    QTest.mouseRelease(window, middle, pos=destination)
    assert tune.view['viewportStart'] < before_view - .5 and before_range == (tune.view['start'], tune.view['end'])
    assert tune.view['noteEditCount'] == tune.view['pitchStrokeCount'] == 0
    tap('tuningParameterToggle')
    print('PASS', viewport, scale, 'cross-viewport arrows, lyric search reveal, shared middle-button pan')

    owner.close()
    window.close()
    app.processEvents()


if len(sys.argv) == 2:
    scale = int(sys.argv[1])
    viewport = (1440, 900) if scale == 100 else (1920, 1080)
    with tempfile.TemporaryDirectory(prefix='quick-tuning-score-', dir=native_path(ROOT / 'work')) as temp:
        root = ROOT / 'work' / Path(temp).name
        if scale == 100:
            exercise_mora_pairing(root)
        exercise(root, viewport, scale)
    assert not warnings, json.dumps(warnings, ensure_ascii=False)
else:
    test = Path(__file__).resolve()
    for scale in (100, 125):
        subprocess.run([sys.executable, '-B', str(test.with_name('qt6_bootstrap.py')), str(test), str(scale)],
                       check=True, timeout=55)
