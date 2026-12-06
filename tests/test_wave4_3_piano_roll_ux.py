"""Wave 4.3 UX polish regression tests: shared piano-roll reference tone, Tuning & Chorus editing parity."""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct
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
        with tempfile.TemporaryDirectory(prefix='vwa-wave43-') as tmp:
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

        chorus_tl = (SRC / 'quick_ui/ChorusPitchLane.qml').read_text(encoding='utf-8')
        for token in ('chorusPianoGutter', 'chorusRulerMouse', 'playPianoNote',
                      'onPitchZoomRequested', 'selectAllVocalNotes', 'nudgeSelectedPitch'):
            self.assertIn(token, chorus_tl)

        chorus_page = (SRC / 'quick_ui/ChorusPage.qml').read_text(encoding='utf-8')
        self.assertIn('pitch.selectAllVocalNotes()', chorus_page)
        self.assertIn('pitch.nudgeSelectedPitch(100)', chorus_page)
        self.assertIn('pitch.nudgeSelectedPitch(10)', chorus_page)


if __name__ == '__main__':
    unittest.main()
