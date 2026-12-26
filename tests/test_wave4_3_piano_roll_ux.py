"""Wave 4.3 UX polish regression tests: shared piano-roll reference tone, Tuning & Chorus editing parity."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'
for p in (str(SRC), str(APP)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _sample_svp_dict():
    quarter = 705_600_000
    notes = [
        {'onset': quarter * 0, 'duration': quarter, 'lyrics': '你', 'pitch': 60, 'phonemes': '', 'attributes': {}},
        {'onset': quarter * 1, 'duration': quarter, 'lyrics': '好', 'pitch': 62, 'phonemes': '', 'attributes': {}},
        {'onset': quarter * 2, 'duration': quarter, 'lyrics': '世', 'pitch': 64, 'phonemes': '', 'attributes': {}},
        {'onset': quarter * 3, 'duration': quarter, 'lyrics': '界', 'pitch': 67, 'phonemes': '', 'attributes': {}},
    ]
    return {
        'version': 152,
        'time': {
            'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
            'tempo': [{'position': 0, 'bpm': 120.0}],
        },
        'library': [],
        'tracks': [{
            'name': 'Lead',
            'dispColor': 'ff58b4ff',
            'dispOrder': 0,
            'renderEnabled': True,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {
                'name': 'main',
                'uuid': '00000000-0000-0000-0000-000000000001',
                'parameters': {
                    'pitchDelta': {'mode': 'cubic', 'points': []},
                    'vibratoEnv': {'mode': 'cubic', 'points': []},
                    'loudness': {'mode': 'cubic', 'points': []},
                    'tension': {'mode': 'cubic', 'points': []},
                    'breathiness': {'mode': 'cubic', 'points': []},
                    'voicing': {'mode': 'cubic', 'points': []},
                    'gender': {'mode': 'cubic', 'points': []},
                },
                'notes': notes,
            },
            'mainRef': {
                'groupID': '00000000-0000-0000-0000-000000000001',
                'blickAbsoluteBegin': 0,
                'blickAbsoluteEnd': -1,
                'blickOffset': 0,
                'pitchOffset': 0,
                'isInstrumental': False,
                'database': {'name': '', 'language': 'mandarin', 'phoneset': 'xsampa'},
                'audio': {'filename': '', 'duration': 0},
            },
            'groups': [],
        }],
    }


class DeferredFileDialogTests(unittest.TestCase):
    def test_open_multiple_save_and_cancellation_preserve_acceptance_snapshots(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlComponent, QQmlEngine

        app = QGuiApplication.instance() or QGuiApplication([])
        engine = QQmlEngine()
        component = QQmlComponent(engine)
        component.setData(b'''
import QtQuick
import QtQuick.Dialogs
import "core"
VwaFileDialog {
    property string marker: "before"
    property var delivered: []
    captureContext: () => marker
    onChosen: file => { delivered = [{file: String(file), context: chosenContext}] }
    onChosenFiles: files => { delivered = [{files: files.map(String), context: chosenContext}] }
}
''', QUrl.fromLocalFile(str(SRC / 'quick_ui/DeferredFileDialogTest.qml')))
        with tempfile.TemporaryDirectory(prefix='vwa-file-dialog-', ignore_cleanup_errors=True) as temp:
            first, second = Path(temp) / 'first.wav', Path(temp) / 'second.wav'
            first.touch()
            second.touch()
            urls = [QUrl.fromLocalFile(str(first)), QUrl.fromLocalFile(str(second))]
            for mode in (0, 1, 2):  # FileDialog.OpenFile, OpenFiles, SaveFile
                with self.subTest(mode=mode):
                    dialog = component.create()
                    self.assertIsNotNone(dialog, component.errorString())
                    try:
                        self.assertTrue(dialog.setProperty('fileMode', mode))
                        self.assertTrue(dialog.setProperty('selectedFile', urls[0]))
                        dialog.accepted.emit()
                        self.assertEqual(dialog.property('delivered').toVariant(), [])
                        dialog.setProperty('marker', 'after')
                        dialog.setProperty('selectedFile', urls[1])
                        app.processEvents()
                        delivered = dialog.property('delivered').toVariant()
                        self.assertEqual(delivered[0]['context'], 'before')
                        self.assertEqual(delivered[0].get('files', [delivered[0].get('file')]),
                                         [urls[0].toString()])
                        self.assertEqual('files' in delivered[0], mode == 1)
                        dialog.rejected.emit()
                        app.processEvents()
                        self.assertEqual(dialog.property('delivered').toVariant(), delivered)
                    finally:
                        dialog.deleteLater()
                        app.processEvents()


class PianoTonePreviewTests(unittest.TestCase):
    def test_equal_temperament_wav_synthesis_and_caching(self):
        from vwa.ui.quick_piano_tone import PianoTonePreview, midi_frequency_hz, synthesize_piano_wav

        self.assertAlmostEqual(midi_frequency_hz(69), 440.0, places=4)
        self.assertAlmostEqual(midi_frequency_hz(81), 880.0, places=4)
        self.assertAlmostEqual(midi_frequency_hz(60), 261.6256, places=3)

        synthesize_piano_wav.cache_clear()
        wav = synthesize_piano_wav(69, soft=False)
        soft_wav = synthesize_piano_wav(69, soft=True)
        self.assertEqual(wav[:4], b'RIFF')
        self.assertEqual(wav[8:12], b'WAVE')
        self.assertGreater(len(wav), len(soft_wav))
        pcm = np.frombuffer(wav[44:], dtype='<i2')
        self.assertGreater(int(np.max(np.abs(pcm))), 2000)
        # Click-free endpoints
        self.assertLess(abs(int(pcm[0])), 20)
        self.assertLess(abs(int(pcm[-1])), 20)
        _ = synthesize_piano_wav(69, soft=False)
        self.assertGreaterEqual(synthesize_piano_wav.cache_info().hits, 1)

        player = PianoTonePreview(hardware_playback=False)
        self.assertTrue(player.play(69))
        self.assertEqual(player.last_midi, 69)
        self.assertFalse(player.last_soft)
        self.assertTrue(player.play(60, soft=True))
        self.assertEqual(player.last_midi, 60)
        self.assertTrue(player.last_soft)
        player.muted = True
        self.assertFalse(player.play(64))
        self.assertEqual(player.last_midi, 60)


class TuningPianoRollEditingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtGui import QGuiApplication

        cls.app = QGuiApplication.instance() or QGuiApplication(['test_wave4_3'])

    def _make_tuning(self, root: Path):
        from PySide6.QtCore import QObject
        from vwa.ui.quick_piano_tone import PianoTonePreview
        from vwa.ui.quick_tuning import QuickTuning
        from vwa.ui.quick_work import WorkerLane
        from vwa.tuning.tuning_timeline import ProjectNotes

        svp_path = root / 'song.svp'
        svp_path.write_text(json.dumps(_sample_svp_dict(), ensure_ascii=False), encoding='utf-8')
        parent = QObject()
        parent.piano_tone = PianoTonePreview(hardware_playback=False)
        lane = WorkerLane(parent, 'test-tuning-ux')
        tuning = QuickTuning(parent, lane, root=root)
        project = ProjectNotes.load(svp_path)
        tuning.project = project
        tuning._mode = 'single'
        tuning._active = next(iter(project.tracks))
        tuning._selected = [tuning._active]
        tuning._left, tuning._span = project.minimum, max(4.0, project.maximum - project.minimum)
        tuning._update_notes(schedule_curves=False, notify_pitch=False)
        return parent, lane, tuning

    def test_marquee_delete_split_merge_insert_left_resize_and_brush(self):
        with tempfile.TemporaryDirectory(prefix='vwa-wave43-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            parent, lane, tuning = self._make_tuning(root)
            try:
                ordered = sorted(tuning.project.notes.values(), key=lambda r: r['start'])
                self.assertEqual(len(ordered), 4)
                ids = [n['id'] for n in ordered]

                # 1. Marquee select 2 notes -> deleteSelectedNotes -> undo restores
                tuning.selectNotes(ids[1:3])
                summary = tuning.selectedNoteSummary()
                self.assertEqual(summary['count'], 2)
                self.assertTrue(summary['canMerge'])
                self.assertTrue(summary['canDelete'])
                self.assertTrue(tuning.deleteSelectedNotes())
                self.assertEqual(len(tuning.project.notes), 2)
                self.assertEqual(tuning._selected_notes, ())
                tuning.undoRegions()
                self.assertEqual(len(tuning.project.notes), 4)

                # 2. Split note at midpoint -> 5 notes -> undo restores 4
                self.assertTrue(tuning.splitNoteAt(ids[0], -1.0))
                self.assertEqual(len(tuning.project.notes), 5)
                tuning.undoRegions()
                self.assertEqual(len(tuning.project.notes), 4)

                # 3. Merge two adjacent selected notes -> 3 notes -> undo restores 4
                tuning.selectNotes(ids[0:2])
                self.assertTrue(tuning.mergeSelectedNotes())
                self.assertEqual(len(tuning.project.notes), 3)
                tuning.undoRegions()
                self.assertEqual(len(tuning.project.notes), 4)

                # 4. Left-edge resize keeps note end fixed and shifts start later
                first_note = tuning.project.notes[ids[0]]
                orig_end = first_note['end']
                tuning.selectNotes([ids[0]])
                self.assertTrue(tuning.editNoteGeometry(ids[0], 'resize_left', first_note['start'] + 0.125, first_note['pitch'], True))
                resized = tuning.project.notes[ids[0]]
                self.assertAlmostEqual(resized['end'], orig_end, places=3)
                self.assertGreater(resized['start'], first_note['start'] + 0.1)
                tuning.undoRegions()

                # 5. Insert note on empty space after last note + soft piano audition
                last_end = ordered[-1]['end']
                self.assertTrue(tuning.insertNoteAt(last_end + 0.5, last_end + 1.0, 69))
                self.assertEqual(len(tuning.project.notes), 5)
                self.assertEqual(parent.piano_tone.last_midi, 69)
                self.assertTrue(parent.piano_tone.last_soft)
                # Newly inserted note can also be deleted cleanly via deleteSelectedNotes
                self.assertTrue(tuning.deleteSelectedNotes())
                self.assertEqual(len(tuning.project.notes), 4)

                # 6. Select all + transpose +12 + cross-note absolute pitch brush + restore curve
                self.assertTrue(tuning.selectAllNotes())
                self.assertEqual(len(tuning._selected_notes), 4)
                self.assertTrue(tuning.transposeSelectedNotes(12))
                self.assertEqual(tuning.project.notes[ids[0]]['pitch'], 72)
                tuning.undoRegions()

                # Cross-note continuous brush across notes 0 and 1
                n0, n1 = tuning.project.notes[ids[0]], tuning.project.notes[ids[1]]
                samples = [
                    [n0['start'] + 0.05, n0['pitch'] + 0.5],
                    [n0['end'] - 0.05, n0['pitch'] + 0.8],
                    [n1['start'] + 0.05, n1['pitch'] - 0.5],
                    [n1['end'] - 0.05, n1['pitch'] - 0.2],
                ]
                self.assertTrue(tuning.brushPitchAbsolute(tuning._active, 'draw', samples))
                self.assertGreaterEqual(len(tuning.project.pitch_strokes), 2)
                tuning.selectNotes(ids[:2])
                self.assertTrue(tuning.restoreSelectedNotesCurve())
                self.assertEqual(len(tuning.project.pitch_strokes), 0)

                # 7. Piano key click triggers normal (non-soft) reference tone
                tuning.playPianoNote(64, False)
                self.assertEqual(parent.piano_tone.last_midi, 64)
                self.assertFalse(parent.piano_tone.last_soft)
            finally:
                tuning.close()
                lane.close()

    def test_qml_shared_piano_roll_contracts(self):
        core = (SRC / 'quick_ui/core/CoreTimelineCanvas.qml').read_text(encoding='utf-8')
        self.assertIn('signal pitchZoomRequested(real delta, real anchorY)', core)

        tuning_page = (SRC / 'quick_ui/TuningPage.qml').read_text(encoding='utf-8')
        self.assertIn('readonly property bool shortcutReady:', tuning_page)
        self.assertIn('page.controller.deleteSelectedNotes()', tuning_page)
        self.assertIn('tuningMultiNoteInspector', tuning_page)
        self.assertIn('page.controller.toggleReferenceTransport(-1)', tuning_page)

        tuning_tl = (SRC / 'quick_ui/TuningTimeline.qml').read_text(encoding='utf-8')
        for token in ('tuningPianoGutter', 'tuningRulerMouse', 'tuningNoteContextMenu',
                      'tuningDragHud', 'tuningReferencePlayhead', 'resize_left',
                      'brushPitchAbsolute', 'playPianoNote'):
            self.assertIn(token, tuning_tl)
        for obsolete in ('function intervalIndex(', 'function indexNotes(', 'function visibleSlice(',
                         'function collectEdges(', 'function snapTime(', 'function scoreScene(', 'score.scene ='):
            self.assertNotIn(obsolete, tuning_tl)
        self.assertIn('controller.timeline.projectScene(score, viewportState, sceneInteraction)', tuning_tl)
        self.assertNotIn('notes: page.controller.notes', tuning_page)

        chorus_tl = (SRC / 'quick_ui/ChorusPitchLane.qml').read_text(encoding='utf-8')
        for token in ('chorusPianoGutter', 'chorusRulerMouse', 'playPianoNote',
                      'onPitchZoomRequested', 'selectAllVocalNotes', 'nudgeSelectedPitch'):
            self.assertIn(token, chorus_tl)

        chorus_page = (SRC / 'quick_ui/ChorusPage.qml').read_text(encoding='utf-8')
        self.assertIn('pitch.selectAllVocalNotes()', chorus_page)
        self.assertIn('pitch.nudgeSelectedPitch(100)', chorus_page)
        self.assertIn('pitch.nudgeSelectedPitch(10)', chorus_page)

    def test_python_scene_submission_keeps_legacy_setter_and_preview_picking(self):
        from vwa.ui.quick_tuning_canvas import TuningScorePaintItem

        with tempfile.TemporaryDirectory(prefix='vwa-scene-', ignore_cleanup_errors=True) as temp:
            parent, lane, tuning = self._make_tuning(Path(temp))
            try:
                from test_timeline_scene import viewport

                view = {**viewport(), 'activeTrack': tuning._active}
                item = TuningScorePaintItem()
                adapter = tuning.timeline
                adapter.projectScene(item, view, {'noteTool': True})
                snapshot = item._scene
                self.assertTrue(snapshot['notes'])
                item.set_python_scene(snapshot)
                self.assertIs(item._scene, snapshot)
                item.scene = snapshot
                self.assertIs(item._scene, snapshot)
                note = next(iter(tuning.project.notes.values()))
                preview = tuning.previewNoteGeometry(note['id'], 'move', note['start'] + .1, note['pitch'] + 1, True)
                self.assertEqual(preview['notes'][0]['id'], note['id'])
                adapter.projectScene(item, view, {'previewNotes': preview['notes']})
                box = next(b for b in adapter._engine().layout_notes(view, preview['notes']) if b['note']['id'] == note['id'])
                hit = adapter.hitTest(box['x'] + box['width'] / 2, box['y'] + 2, view, preview['notes'])
                self.assertEqual(hit['noteId'], note['id'])
                self.assertEqual(hit['note']['pitch'], note['pitch'] + 1)
                self.assertIn([box[k] for k in ('x', 'y', 'width', 'height')], [n[:4] for n in item._scene['notes']])
                tuning.selectNote(note['id'])
                self.assertTrue(tuning.editNoteGeometry(note['id'], 'move', note['start'], note['pitch'] + 2, False))
                adapter.projectScene(item, view, {})
                self.assertIs(adapter._engine().project, tuning.project)
                item.scene = {}
                self.assertEqual(item._scene, {})
            finally:
                tuning.close()
                lane.close()

    def test_real_qml_pointer_selection_drag_resize_marquee_lyric_and_zoom(self):
        from PySide6.QtCore import QObject, QPoint, Qt, QUrl, QEvent, QCoreApplication, qInstallMessageHandler
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        from PySide6.QtQuickControls2 import QQuickStyle
        from PySide6.QtTest import QTest
        from vwa.ui.quick_tuning_canvas import register_tuning_painters
        from vwa.ui.quick_app import apply_ui_font
        from test_delivery_history_presentation import visual_items

        register_tuning_painters()
        QQuickStyle.setStyle('Basic')
        apply_ui_font(self.app)
        warnings = []
        previous_handler = qInstallMessageHandler(lambda kind, context, message: warnings.append(message))
        try:
            with tempfile.TemporaryDirectory(prefix='vwa-roll-pointer-', ignore_cleanup_errors=True) as temp:
                parent, lane, tuning = self._make_tuning(Path(temp))
                tuning.setSnapEnabled(False)
                engine = QQmlEngine()
                engine.addImportPath(str(SRC / 'quick_ui'))
                engine.rootContext().setContextProperty('testTuning', tuning)
                component = QQmlComponent(engine)
                component.setData(b'''
import QtQuick
import VwaTheme
import "core"
Window {
    width: 1000; height: 500; visible: true
    TuningTimeline {
        anchors.fill: parent
        theme: VwaTheme; controller: testTuning; view: testTuning.view
        tracks: testTuning.tracks; notes: []; regions: testTuning.regions
    }
}
''', QUrl.fromLocalFile(str(SRC / 'quick_ui/PointerSceneTest.qml')))
                window = component.create()
                try:
                    self.assertIsNotNone(window, component.errorString())
                    QTest.qWait(100)
                    roll = next(visual_items(window.contentItem(), 'tuningTimelineCanvas'))
                    roll.setProperty('topRow', 55.)
                    painter = next(visual_items(window.contentItem(), 'tuningScorePaint'))

                    def boxes():
                        QTest.qWait(35)
                        view = roll.property('viewportState').toVariant()
                        return tuning.timeline._engine().layout_notes(view)

                    def point(box, edge='body'):
                        x = box['x'] + (2 if edge == 'left' else box['width'] - 2 if edge == 'right' else box['width'] / 2)
                        return QPoint(round(x), round(box['y'] + box['height'] / 2))

                    def drag(first, last, modifiers=Qt.NoModifier):
                        QTest.mouseMove(window, first, delay=20)
                        QTest.mousePress(window, Qt.LeftButton, modifiers, first)
                        QTest.mouseMove(window, (first + last) / 2, delay=20)
                        QTest.mouseMove(window, last, delay=35)
                        QTest.mouseRelease(window, Qt.LeftButton, modifiers, last)
                        QTest.qWait(40)

                    initial = boxes()
                    self.assertEqual(len(initial), 4)
                    self.assertEqual(len(painter._scene['notes']), 4)
                    first = initial[-1]
                    identity = first['note']['id']
                    QTest.mouseClick(window, Qt.LeftButton, pos=point(first))
                    self.assertEqual(tuning._selected_notes, (identity,))
                    second = next(b for b in initial if b['note']['id'] != identity)
                    QTest.mouseClick(window, Qt.LeftButton, Qt.ControlModifier, point(second))
                    self.assertEqual(set(tuning._selected_notes), {identity, second['note']['id']})
                    QTest.mouseClick(window, Qt.LeftButton, pos=point(first))
                    QTest.mouseClick(window, Qt.LeftButton, Qt.ShiftModifier, point(second))
                    self.assertEqual(len(tuning._selected_notes), 4)
                    QTest.mouseClick(window, Qt.LeftButton, pos=point(first))
                    original = dict(tuning.project.notes[identity])
                    start = point(first)
                    drag(start, start + QPoint(24, -20))
                    self.assertGreater(tuning.project.notes[identity]['start'], original['start'], (tuning.message, warnings))
                    self.assertEqual(tuning.project.notes[identity]['pitch'], original['pitch'] + 1)
                    tuning.undoRegions()
                    first = next(b for b in boxes() if b['note']['id'] == identity)
                    drag(point(first, 'right'), point(first, 'right') + QPoint(-20, 0))
                    self.assertLess(tuning.project.notes[identity]['end'], original['end'])
                    tuning.undoRegions()
                    first = next(b for b in boxes() if b['note']['id'] == identity)
                    drag(point(first, 'left'), point(first, 'left') + QPoint(18, 0))
                    self.assertGreater(tuning.project.notes[identity]['start'], original['start'])
                    self.assertAlmostEqual(tuning.project.notes[identity]['end'], original['end'])
                    tuning.undoRegions()
                    boxes()
                    drag(QPoint(61, 490), QPoint(986, 50))
                    self.assertEqual(len(tuning._selected_notes), 4)
                    first = min(boxes(), key=lambda b: b['note']['start'])
                    identity = first['note']['id']
                    QTest.mouseDClick(window, Qt.LeftButton, pos=point(first))
                    QTest.qWait(40)
                    editor = next(visual_items(window.contentItem(), 'tuningInlineLyric'))
                    self.assertTrue(editor.property('visible'))
                    editor.setProperty('text', 'edited')
                    QTest.keyClick(window, Qt.Key_Return)
                    QTest.qWait(40)
                    self.assertEqual(tuning.project.notes[identity]['lyric'], 'edited')
                    self.assertTrue(editor.property('visible'))
                    self.assertNotEqual(editor.property('text'), 'edited')
                    QTest.keyClick(window, Qt.Key_Escape)
                    QTest.qWait(40)
                    QTest.mouseClick(window, Qt.RightButton, pos=point(first))
                    QTest.qWait(40)
                    self.assertTrue(roll.findChild(QObject, 'tuningNoteContextMenu').property('visible'))
                    QTest.keyClick(window, Qt.Key_Escape)
                    old_span = tuning.viewportSpan
                    roll.zoomAt(.8, 1.)
                    QTest.qWait(40)
                    self.assertLess(tuning.viewportSpan, old_span)
                    old_left = tuning.viewportStart
                    roll.panBy(.2)
                    QTest.qWait(40)
                    self.assertGreater(tuning.viewportStart, old_left)
                    self.assertFalse([m for m in warnings if 'TuningTimeline.qml' in m or 'Traceback' in m], warnings)
                finally:
                    if window:
                        window.close()
                        window.deleteLater()
                    engine.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                    tuning.close()
                    lane.close()
        finally:
            qInstallMessageHandler(previous_handler)

    def test_curved_svp_allows_drag_resize_and_export_with_manual_pitch_strokes(self):
        """Projects with native parameter/pitch curves must remain draggable & resizable in Tuning UI."""
        from PySide6.QtCore import QObject
        from vwa.tuning.tuning_timeline import ProjectNotes
        from vwa.tuning.tuning_workflow import apply_snapshot, read_source
        from vwa.ui.quick_piano_tone import PianoTonePreview
        from vwa.ui.quick_tuning import QuickTuning
        from vwa.ui.quick_work import WorkerLane

        quarter = 705_600_000
        with tempfile.TemporaryDirectory(prefix='vwa-w43-curved-', ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            data = _sample_svp_dict()
            # Populate native pitchDelta and loudness parameters like a real tuned/prepared SVP.
            data['tracks'][0]['mainGroup']['parameters'] = {
                'pitchDelta': {'mode': 'linear', 'points': [0, 0, quarter, 45, 2 * quarter, -30, 4 * quarter, 0]},
                'loudness': {'mode': 'linear', 'points': [0, 0, 2 * quarter, 2.5, 4 * quarter, 0]},
                'tension': {'mode': 'linear', 'points': []},
                'breathiness': {'mode': 'linear', 'points': []},
                'voicing': {'mode': 'linear', 'points': []},
                'gender': {'mode': 'linear', 'points': []},
            }
            src = root / 'curved.svp'
            src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

            # Default strict load still reports curve protection for headless safety checks.
            strict = ProjectNotes.load(src)
            strict_first = sorted(strict.notes.values(), key=lambda r: r['start'])[0]
            self.assertTrue(strict_first['timingReason'])
            self.assertTrue(strict_first['pitchReason'])

            # Interactive Tuning UI loads with allow_curve_edits=True so notes drag & resize freely.
            parent = QObject()
            parent.piano_tone = PianoTonePreview(hardware_playback=False)
            lane = WorkerLane(parent, 'tuning-curved-test')
            tuning = QuickTuning(parent, lane, root=root)
            try:
                project = ProjectNotes.load(src, allow_curve_edits=True)
                tuning.project = project
                tuning._mode = 'single'
                tuning._active = next(iter(project.tracks))
                tuning._selected = [tuning._active]
                tuning._left, tuning._span = project.minimum, max(4.0, project.maximum - project.minimum)
                tuning._update_notes(schedule_curves=False, notify_pitch=False)

                ordered = sorted(tuning.project.notes.values(), key=lambda r: r['start'])
                target_note = ordered[-1]
                self.assertEqual(target_note['timingReason'], '')
                self.assertEqual(target_note['pitchReason'], '')

                # Draw a manual pitch stroke on the target note, then drag + resize both edges!
                tuning.selectNotes([target_note['id']])
                samples = [
                    [target_note['start'] + 0.05, target_note['pitch'] + 0.6],
                    [target_note['end'] - 0.05, target_note['pitch'] + 0.3],
                ]
                self.assertTrue(tuning.brushPitchAbsolute(tuning._active, 'draw', samples))
                self.assertEqual(len(tuning.project.pitch_strokes), 1)

                # Drag horizontally and vertically (+2 semitones, +0.1s)
                self.assertTrue(tuning.editNoteGeometry(target_note['id'], 'move', target_note['start'] + 0.1, target_note['pitch'] + 2, True))
                moved = tuning.project.notes[target_note['id']]
                self.assertEqual(moved['pitch'], target_note['pitch'] + 2)
                self.assertGreater(moved['start'], target_note['start'] + 0.05)

                # Resize right edge (extend duration) and left edge (trim start)
                self.assertTrue(tuning.editNoteGeometry(target_note['id'], 'resize', moved['end'] + 0.15, moved['pitch'], True))
                wider = tuning.project.notes[target_note['id']]
                self.assertGreater(wider['end'], moved['end'] + 0.1)
                self.assertTrue(tuning.editNoteGeometry(target_note['id'], 'resize_left', wider['start'] + 0.1, wider['pitch'], True))
                trimmed = tuning.project.notes[target_note['id']]
                self.assertGreater(trimmed['start'], wider['start'] + 0.05)

                # Export / apply_snapshot with draft options succeeds cleanly
                opts = tuning._draft_options()
                self.assertTrue(opts.get('allow_curve_edits'))
                snap = read_source(src)
                output, _report = apply_snapshot(
                    snap,
                    {**opts, 'expression_mode': 'preserve', 'track_indices': [0]},
                    cancel=lambda: None,
                    progress=lambda _msg: None,
                )
                out_note = output['tracks'][0]['mainGroup']['notes'][-1]
                self.assertEqual(out_note['pitch'], target_note['pitch'] + 2)
            finally:
                tuning.close()
                lane.close()

    def test_all_app_menus_use_themed_ui_menu_items(self):
        """App menus use themed wrappers; the native style reads the shared singleton."""
        import re

        pat_item = re.compile(r'\bMenuItem\b(?=\s*\{)')
        pat_sep = re.compile(r'\bMenuSeparator\b(?=\s*\{)')
        offenders = []
        for qml in sorted((SRC / 'quick_ui').rglob('*.qml')):
            if qml.name in ('UiMenuItem.qml', 'UiMenuSeparator.qml'):
                continue
            text = qml.read_text(encoding='utf-8')
            if qml.parent.name == 'VwaControls':
                self.assertIn('import VwaTheme', text, qml.name)
                continue
            if pat_item.search(text) or pat_sep.search(text):
                offenders.append(str(qml.relative_to(SRC / 'quick_ui')))
        self.assertEqual(offenders, [], f'Unthemed MenuItem/MenuSeparator found in: {offenders}')

        menu_item = (SRC / 'quick_ui/UiMenuItem.qml').read_text(encoding='utf-8')
        self.assertIn('height: visible ? implicitHeight : 0', menu_item)
        self.assertIn('item.t.text', menu_item)
        menu_sep = (SRC / 'quick_ui/UiMenuSeparator.qml').read_text(encoding='utf-8')
        self.assertIn('height: visible ? implicitHeight : 0', menu_sep)
        ui_menu = (SRC / 'quick_ui/UiMenu.qml').read_text(encoding='utf-8')
        self.assertIn('palette.windowText', ui_menu)
        self.assertIn('delegate: UiMenuItem', ui_menu)

        # Every ScrollBar across src/quick_ui/ must use themed UiScrollBar
        pat_sb = re.compile(r'(?<![A-Za-z0-9_])ScrollBar\s*\{')
        raw_sb = [
            str(qml.relative_to(SRC / 'quick_ui'))
            for qml in sorted((SRC / 'quick_ui').rglob('*.qml'))
            if qml.name != 'UiScrollBar.qml' and qml.parent.name != 'VwaControls'
            and pat_sb.search(qml.read_text(encoding='utf-8'))
        ]
        self.assertEqual(raw_sb, [], f'Unthemed ScrollBar found in: {raw_sb}')

        # TuningTimeline & TuningParameterLane should have zero remaining JS Canvas painters
        pat_canvas = re.compile(r'(?<![A-Za-z0-9_])Canvas\s*\{')
        for rel in ('quick_ui/TuningTimeline.qml', 'quick_ui/TuningParameterLane.qml'):
            self.assertIsNone(pat_canvas.search((SRC / rel).read_text(encoding='utf-8')),
                              f'JS Canvas still present in {rel}')

    def test_vwa_controls_do_not_inflate_ui_buttons_or_clip_leading_labels(self):
        """VwaControls native style must follow Basic implicitBackgroundWidth sizing so UiButton stays compact."""
        from PySide6.QtCore import QUrl
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtQuickControls2 import QQuickStyle
        from vwa.ui.quick_icon_provider import VwaIconProvider

        QQuickStyle.setStyle('VwaControls')
        engine = QQmlApplicationEngine()
        engine.addImportPath(str(SRC / 'quick_ui'))
        engine.addImageProvider('vwa-icon', VwaIconProvider(APP))
        qml = (
            "import QtQuick\nimport QtQuick.Controls\nimport VwaTheme\n"
            "Item {\n  width: 800; height: 200\n  Row {\n    spacing: 2\n"
            "    UiButton { leftPadding: 6; rightPadding: 6; glyph: 'undo'; text: '撤销' }\n"
            "    UiButton { leftPadding: 7; rightPadding: 7; text: '指针'; selected: true }\n"
            "    UiButton { leftPadding: 7; rightPadding: 7; leadingGlyph: 'layers'; text: '单轨编辑' }\n"
            "    UiButton { leftPadding: 7; rightPadding: 7; leadingGlyph: 'pitch'; text: '参数轨'; selected: true }\n"
            "  }\n}\n"
        )
        engine.loadData(qml.encode('utf-8'), QUrl.fromLocalFile(str(SRC / 'quick_ui' / '_vwa_controls_size_probe.qml')))
        root = engine.rootObjects()[0]
        buttons = root.childItems()[0].childItems()
        undo_btn, ptr_btn, track_btn, param_btn = buttons
        self.assertLessEqual(undo_btn.width(), 38.0, f'Icon button inflated to {undo_btn.width()}px')
        self.assertLessEqual(ptr_btn.width(), 52.0, f'Short label button inflated to {ptr_btn.width()}px')
        for btn in (track_btn, param_btn):
            ci = btn.property('contentItem')
            lbl = btn.findChild(object, 'uiButtonLabel')
            self.assertLessEqual(
                lbl.x() + lbl.width(), ci.width() + 1.0,
                f'{btn.property("text")} label overflowed contentItem: x={lbl.x()} w={lbl.width()} ci.w={ci.width()}',
            )

    def test_expression_painting_supports_ustx_auto_curves_and_vpr_controllers(self):
        """USTX auto-creates missing tenc/brec descriptors and VPR/VPRX reads & paints dynamics/breathiness."""
        from vwa.tuning import tuning_workflow as workflow

        ustx = {
            'ustx_version': '0.6',
            'tempo': 120.0,
            'tempos': [{'position': 0, 'bpm': 120.0}],
            'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
            'expressions': {},
            'tracks': [{'singer': 'Demo'}],
            'voice_parts': [{
                'track_no': 0, 'position': 0,
                'notes': [{'position': 0, 'duration': 960, 'tone': 60, 'lyric': 'a'}],
                'curves': [],
            }],
        }
        painted_ustx = workflow.paint_studio_expression(ustx, 'ustx', [
            {'track': 0, 'channel': 'tension', 'tool': 'draw', 'points': [[0.1, 0.4], [0.5, 0.6]]},
            {'track': 0, 'channel': 'breathiness', 'tool': 'draw', 'points': [[0.1, 0.2], [0.5, 0.3]]},
        ])
        self.assertIn('tenc', painted_ustx['expressions'])
        self.assertIn('brec', painted_ustx['expressions'])
        curves_out = workflow.studio_expression(painted_ustx, 'ustx', 0)
        self.assertTrue(curves_out['tension'] and curves_out['breathiness'])

        vpr = {
            'version': {'major': 5, 'minor': 0, 'revision': 0},
            'masterTrack': {
                'tempo': {'events': [{'pos': 0, 'value': 12000}]},
                'timeSig': {'events': [{'bar': 0, 'numer': 4, 'denom': 4}]},
            },
            'tracks': [{
                'type': 0, 'name': 'Lead',
                'parts': [{
                    'pos': 480, 'duration': 1920,
                    'notes': [{'pos': 0, 'duration': 960, 'number': 60, 'lyric': 'a'}],
                    'controllers': [{'name': 'dynamics', 'events': [{'pos': 0, 'value': 64}, {'pos': 960, 'value': 64}]}],
                }],
            }],
        }
        painted_vpr = workflow.paint_studio_expression(vpr, 'vpr', [
            {'track': 0, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.6, 0.5], [1.0, 0.5]]},
            {'track': 0, 'channel': 'breathiness', 'tool': 'draw', 'points': [[0.6, 0.4], [1.0, 0.4]]},
        ])
        vpr_curves = workflow.studio_expression(painted_vpr, 'vpr', 0)
        self.assertTrue(vpr_curves['loudness'] and vpr_curves['breathiness'])
        # Non-zero VPR part offset (480 ticks = 0.5s at 120 BPM) must round-trip in seconds
        self.assertTrue(any(0.55 <= pt[0] <= 1.05 and pt[1] > 0.3 for seg in vpr_curves['breathiness'] for pt in seg))

    def test_interactive_note_edits_unlock_prepared_phonemes_dur_retakes_and_overrides(self):
        """Interactive mode (allow_curve_edits=True) unlocks move/resize/lyric/delete on SVP/USTX notes with phonemes/dur/retakes."""
        from vwa.tuning.tuning_timeline import ProjectNotes
        from vwa.tuning.tuning_workflow import read_project

        svp = _sample_svp_dict()
        notes = svp['tracks'][0]['mainGroup']['notes']
        notes[0]['phonemes'] = 'n i'
        notes[0]['attributes'] = {'dur': [0.9, 1.1]}
        notes[1]['phonemes'] = 'h a o'
        notes[1]['retakes'] = {'pitch': [{'id': 1, 'seed': 42}]}
        notes[1]['pitchControls'] = [{'type': 'point', 'pos': 0, 'pitch': 62}]
        svp['tracks'][0]['mainGroup']['parameters']['pitchDelta'] = {'mode': 'cubic', 'points': [0, 12.0, 705_600_000, -8.0]}

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            svp_path = Path(tmp) / 'prepared.svp'
            svp_path.write_text(json.dumps(svp, ensure_ascii=False), encoding='utf-8')

            strict = ProjectNotes.load(svp_path, allow_curve_edits=False)
            strict_notes = sorted(strict.notes.values(), key=lambda r: r['start'])
            self.assertTrue(strict_notes[0]['timingReason'])
            self.assertTrue(strict_notes[0]['lyricReason'])
            self.assertTrue(strict_notes[1]['pitchReason'])

            interactive = ProjectNotes.load(svp_path, allow_curve_edits=True)
            inter_notes = sorted(interactive.notes.values(), key=lambda r: r['start'])
            for row in (inter_notes[0], inter_notes[1]):
                self.assertEqual(row['timingReason'], '')
                self.assertEqual(row['pitchReason'], '')
                self.assertEqual(row['lyricReason'], '')

            # Default preserve policy keeps manual phonemes across timing and lyric changes.
            raw = read_project(svp_path, 'svp')
            edited_geom, _ = interactive.score_editor.materialize(raw, [
                {'note_id': inter_notes[0]['id'], 'duration': 600_000_000, 'pitch': 61},
                {'note_id': inter_notes[1]['id'], 'lyric': '呀'},
                {'note_id': inter_notes[3]['id'], 'deleted': True},
            ])
            out_notes = edited_geom['tracks'][0]['mainGroup']['notes']
            self.assertEqual(len(out_notes), 3)
            self.assertEqual(out_notes[0]['duration'], 600_000_000)
            self.assertEqual(out_notes[0]['phonemes'], 'n i')
            self.assertEqual(out_notes[0]['attributes']['dur'], [0.9, 1.1])
            self.assertEqual(out_notes[1]['lyrics'], '呀')
            self.assertEqual(out_notes[1]['phonemes'], 'h a o')


if __name__ == '__main__':
    unittest.main()
