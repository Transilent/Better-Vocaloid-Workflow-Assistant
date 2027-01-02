"""Wave 1 Track 3 regression tests: Tuning & Chorus quick wins + B5 Score BPM fix."""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parents[1]


def _write_test_wav(path: Path, *, duration_s: float = 1.5, rate: int = 16000) -> Path:
    frames = int(round(duration_s * rate))
    samples = struct.pack('<' + 'h' * frames, *([0] * frames))
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples)
    return path


def _varlen(value: int) -> bytes:
    buf = [value & 0x7F]
    value >>= 7
    while value:
        buf.append((value & 0x7F) | 0x80)
        value >>= 7
    return bytes(reversed(buf))


def _write_midi(path: Path, *, bpm: float | None = 145.0, ticks_per_beat: int = 480) -> Path:
    events = bytearray()
    if bpm is not None:
        tempo = max(1, round(60_000_000.0 / bpm))
        events += _varlen(0) + b'\xFF\x51\x03' + tempo.to_bytes(3, 'big')
    events += _varlen(0) + b'\x90\x3C\x64'
    events += _varlen(ticks_per_beat) + b'\x80\x3C\x00'
    events += _varlen(0) + b'\xFF\x2F\x00'
    header = b'MThd' + struct.pack('>IHHH', 6, 0, 1, ticks_per_beat)
    track = b'MTrk' + struct.pack('>I', len(events)) + bytes(events)
    path.write_bytes(header + track)
    return path


def _write_svp(path: Path, *, bpm: float = 120.0, notes: list[dict] | None = None) -> Path:
    blick = 705_600_000
    if notes is None:
        notes = [
            {'onset': 0, 'duration': round(0.5 * blick), 'pitch': 60, 'lyrics': 'la', 'phonemes': ''},
            {'onset': round(0.5 * blick), 'duration': round(0.5 * blick), 'pitch': 62, 'lyrics': 'la', 'phonemes': ''},
        ]
    doc = {
        'version': 135,
        'time': {
            'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
            'tempo': [{'position': 0, 'bpm': float(bpm)}],
        },
        'library': [],
        'tracks': [{
            'name': 'Lead', 'dispColor': 'ff7db235', 'dispOrder': 0, 'renderEnabled': True,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {'name': 'main', 'uuid': 'main-0', 'parameters': {}, 'notes': notes},
            'mainRef': {'groupID': 'main-0', 'blickOffset': 0, 'pitchOffset': 0, 'isInstrumental': False},
            'groups': [],
        }],
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    return path


def _write_two_tone_clashes_svp(path: Path) -> Path:
    blick = 705_600_000
    # Two separate Mandarin tone-3 high-peak clashes separated by a breath gap
    notes = [
        {'onset': 0, 'duration': round(0.5 * blick), 'pitch': 60, 'lyrics': 'chun1', 'phonemes': ''},
        {'onset': round(0.5 * blick), 'duration': round(0.5 * blick), 'pitch': 64, 'lyrics': 'shui3', 'phonemes': ''},
        {'onset': round(1.0 * blick), 'duration': round(0.5 * blick), 'pitch': 62, 'lyrics': 'liu2', 'phonemes': ''},
        {'onset': round(2.0 * blick), 'duration': round(0.5 * blick), 'pitch': 60, 'lyrics': 'shan1', 'phonemes': ''},
        {'onset': round(2.5 * blick), 'duration': round(0.5 * blick), 'pitch': 65, 'lyrics': 'hai3', 'phonemes': ''},
        {'onset': round(3.0 * blick), 'duration': round(0.5 * blick), 'pitch': 62, 'lyrics': 'chang2', 'phonemes': ''},
    ]
    return _write_svp(path, bpm=120.0, notes=notes)


class ChorusScoreBpmTests(unittest.TestCase):
    """B5: Chorus Score extracts and persists real BPM from MIDI / SVP."""

    def test_score_reads_midi_and_svp_bpm_and_clamps(self):
        from vwa.chorus.chorus_project import ChorusProject, Recording, Score

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            mid_145 = _write_midi(root / 'song145.mid', bpm=145.0)
            mid_default = _write_midi(root / 'default.mid', bpm=None)
            mid_fast = _write_midi(root / 'fast.mid', bpm=600.0)
            mid_slow = _write_midi(root / 'slow.mid', bpm=10.0)
            svp_138 = _write_svp(root / 'song138.svp', bpm=138.0)

            s145 = Score.read(mid_145)
            self.assertAlmostEqual(s145.bpm, 145.0, places=2)
            self.assertAlmostEqual(Score.read(mid_default).bpm, 120.0, places=2)
            self.assertAlmostEqual(Score.read(mid_fast).bpm, 400.0, places=2)
            self.assertAlmostEqual(Score.read(mid_slow).bpm, 20.0, places=2)
            self.assertAlmostEqual(Score.read(svp_138).bpm, 138.0, places=2)

            # Backward-compatible serialization & legacy document deserialization
            wav = _write_test_wav(root / 'lead.wav')
            rec = Recording.read(wav, 'vocal')
            proj = ChorusProject.fresh('BPM Test').add((rec,))
            from dataclasses import replace
            proj = replace(proj, score=s145)
            doc = proj.to_document(base_dir=root)
            self.assertAlmostEqual(doc['score']['bpm'], 145.0, places=2)

            reopened = ChorusProject.from_document(doc, base_dir=root)
            self.assertAlmostEqual(reopened.score.bpm, 145.0, places=2)

            # Legacy document lacking 'bpm' key recovers real BPM from score file
            legacy_doc = json.loads(json.dumps(doc))
            legacy_doc['score'].pop('bpm', None)
            reopened_legacy = ChorusProject.from_document(legacy_doc, base_dir=root)
            self.assertAlmostEqual(reopened_legacy.score.bpm, 145.0, places=2)


import importlib.util as _importlib_util

_HAS_PYSIDE6 = _importlib_util.find_spec('PySide6') is not None


@unittest.skipUnless(_HAS_PYSIDE6, 'Qt 6 unavailable')
class Wave1TuningAndChorusQtTests(unittest.TestCase):
    """Qt6 offscreen integration tests for B5, D6, D7, D9, D12, D13, D14."""

    @classmethod
    def _ensure_qt(cls):
        try:
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            os.environ.setdefault('QT_QUICK_BACKEND', 'software')
            from PySide6.QtGui import QGuiApplication
        except ImportError as exc:
            raise unittest.SkipTest('Qt 6 unavailable') from exc
        return QGuiApplication.instance() or QGuiApplication([])

    def test_tuning_d6_d7_d9_workflows_and_qml(self):
        app = self._ensure_qt()
        from PySide6.QtCore import QObject, qInstallMessageHandler
        from PySide6.QtTest import QTest
        from tests.qt_harness import visual_items, wait_until
        from vwa.formats import commonnote
        from vwa.state.project_state import update_project
        from vwa.ui.quick_app import create_workspace

        warnings = []
        old = qInstallMessageHandler(lambda kind, ctx, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, old)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'tone_job'
            job.mkdir()
            svp = _write_two_tone_clashes_svp(job / 'clashes.svp')
            update_project(job, {'title': 'Wave1Tuning', 'language': 'zh'})

            engine, window, bridge, _ = create_workspace(app, root=ROOT, show=True, viewport=(1280, 800), scale=100)
            try:
                bridge.navigate('tuning', skip_song_apply=True)
                tuning = bridge.tuning
                tuning.load_song_project(str(svp), str(job))
                wait_until(
                    lambda: tuning.project is not None and not tuning.worker.kind
                    and (p := window.findChild(QObject, 'tuningPage')) is not None and p.isVisible(),
                    10, 'tuning page load', fatal=warnings,
                )
                tuning_page = window.findChild(QObject, 'tuningPage')

                # --- D7: Batch Tone Rescue + Intensity Selector ---
                self.assertEqual(tuning.reviewProgress['toneRescueCount'], 2)
                self.assertEqual(tuning.toneRescueIntensity, 'standard')

                tuning.setReviewPanelOpen(True)
                wait_until(
                    lambda: (panel := window.findChild(QObject, 'tuningReviewPanel')) is not None
                    and next(visual_items(panel, 'tuningBatchToneRescue'), None) is not None,
                    8, 'tuningBatchToneRescue', fatal=warnings,
                )
                panel = window.findChild(QObject, 'tuningReviewPanel')
                self.assertIsNotNone(next(visual_items(panel, 'tuningToneRescueBar'), None))
                self.assertIsNotNone(next(visual_items(panel, 'tuningToneRescueIntensity'), None))
                self.assertIsNotNone(next(visual_items(panel, 'tuningBatchToneRescue'), None))

                # Invalid intensity rejected
                self.assertFalse(tuning.rescueAllToneClashes('ultra'))

                # Single-item intensity comparison: light vs strong
                tone_items = [row for row in tuning.reviewItems if row['group'] == 'tone_clash']
                self.assertEqual(len(tone_items), 2)
                self.assertTrue(tuning.applyReviewFix(tone_items[0]['id'], 'light'))
                light_depth = min(p[1] for p in tuning.project.pitch_strokes[0]['points'])
                tuning.undo()
                self.assertEqual(tuning.project.pitch_strokes, ())

                # Batch rescue with 'strong' intensity in ONE undoable step
                tuning.setToneRescueIntensity('strong')
                self.assertEqual(tuning.toneRescueIntensity, 'strong')
                self.assertTrue(tuning.rescueAllToneClashes('strong'))
                self.assertEqual(len(tuning.project.pitch_strokes), 2)
                strong_depth = min(p[1] for p in tuning.project.pitch_strokes[0]['points'])
                self.assertLess(strong_depth, light_depth)
                self.assertEqual(tuning.reviewProgress['toneRescueCount'], 0)

                # Single undo reverts all rescued strokes & review items
                tuning.undo()
                self.assertEqual(tuning.project.pitch_strokes, ())
                self.assertEqual(tuning.reviewProgress['toneRescueCount'], 2)

                # --- D6: CommonNote Copy & Paste ---
                tuning.setReviewPanelOpen(False)
                initial_count = len(tuning.project.notes)
                note_ids = sorted(tuning.project.notes.keys())
                tuning.selectNotes(note_ids[:2])
                self.assertTrue(tuning.copyNotesAsCommonNote())
                parsed = commonnote.parse_commonnote(app.clipboard().text())
                self.assertEqual(len(parsed['notes']), 2)

                # Paste at non-overlapping playhead (5.0s)
                self.assertTrue(tuning.pasteNotesFromCommonNoteAt(5.0))
                self.assertEqual(len(tuning.project.notes), initial_count + 2)
                pasted_starts = sorted(tuning.project.notes[nid]['start'] for nid in tuning._selected_notes)
                self.assertAlmostEqual(pasted_starts[0], 5.0, places=2)
                tuning.undo()
                self.assertEqual(len(tuning.project.notes), initial_count)

                # Paste overlapping playhead (0.0s) falls back cleanly to track end without overlap
                self.assertTrue(tuning.pasteNotesFromCommonNoteAt(0.0))
                self.assertEqual(len(tuning.project.notes), initial_count + 2)
                tuning.undo()
                self.assertEqual(len(tuning.project.notes), initial_count)

                # Backward-compatible 0-arg pasteNotesFromCommonNote
                self.assertTrue(tuning.pasteNotesFromCommonNote())
                self.assertEqual(len(tuning.project.notes), initial_count + 2)
                tuning.undo()

                # Verify context menu items in TuningTimeline.qml
                timeline = window.findChild(QObject, 'tuningTimelineCanvas')
                self.assertIsNotNone(timeline)
                self.assertIsNotNone(timeline.findChild(QObject, 'tuningContextCopyNotes'))
                self.assertIsNotNone(timeline.findChild(QObject, 'tuningContextPasteNotes'))

                # --- D9: Quantize Panel (1/64, duration, swing) ---
                tuning_page.openQuantize()
                wait_until(
                    lambda: (qp := window.findChild(QObject, 'tuningQuantizePanel')) is not None and qp.isVisible(),
                    5, 'tuningQuantizePanel', fatal=warnings,
                )
                qp = window.findChild(QObject, 'tuningQuantizePanel')
                self.assertIsNotNone(qp.findChild(QObject, 'tuningQuantizeSwing'))
                target_ctrl = qp.findChild(QObject, 'tuningQuantizeTarget')
                self.assertIsNotNone(target_ctrl)
                raw_labels = target_ctrl.property('labels')
                labels = raw_labels.toVariant() if hasattr(raw_labels, 'toVariant') else list(raw_labels)
                self.assertEqual(len(labels), 4)
                grid_row = qp.findChild(QObject, 'tuningQuantizeGridRow')
                self.assertIsNotNone(grid_row)
                grid_texts = [
                    child.property('text') for child in grid_row.childItems()
                    if child.property('text') is not None
                ]
                self.assertIn('1/64', grid_texts)

                # Load a dedicated off-grid SVP to test 1/64, duration, and swing cleanly
                blick = 705_600_000
                q_notes = [
                    # slightly off 1/64 onset & duration
                    {'onset': round(0.008 * blick), 'duration': round(0.242 * blick), 'pitch': 60, 'lyrics': 'a', 'phonemes': ''},
                    # off-beat 1/8 note (at 0.5 quarter = 0.25s) to observe swing shift
                    {'onset': round(0.50 * blick), 'duration': round(0.50 * blick), 'pitch': 62, 'lyrics': 'b', 'phonemes': ''},
                ]
                q_svp = _write_svp(root / 'quantize_test.svp', bpm=120.0, notes=q_notes)
                tuning.load_song_project(str(q_svp), '')
                wait_until(
                    lambda: tuning.project is not None and not tuning.worker.kind and len(tuning.project.notes) == 2,
                    10, 'quantize svp load', fatal=warnings,
                )
                ordered_ids = lambda: sorted(tuning.project.notes.keys(), key=lambda k: tuning.project.notes[k]['start'])

                # 1/64 onset quantize
                self.assertTrue(tuning.quantizeNotes(64, 1.0, 'onset', True, 0.0))
                first_id = ordered_ids()[0]
                self.assertAlmostEqual(tuning.project.notes[first_id]['start'], 0.0, places=3)
                tuning.undo()

                # duration-only quantize preserves onset and snaps duration
                orig_first_start = tuning.project.notes[ordered_ids()[0]]['start']
                self.assertTrue(tuning.quantizeNotes(16, 1.0, 'duration', True, 0.0))
                after_first = tuning.project.notes[ordered_ids()[0]]
                self.assertAlmostEqual(after_first['start'], orig_first_start, places=5)
                self.assertAlmostEqual(after_first['end'] - after_first['start'], 0.125, places=3)
                tuning.undo()

                # positive swing on 1/8 grid shifts the off-beat note later than straight grid
                self.assertTrue(tuning.quantizeNotes(8, 1.0, 'onset', True, 0.3))
                swung_second_start = tuning.project.notes[ordered_ids()[1]]['start']
                # At 120 BPM, 1/8 = 0.25s; +0.3 swing shifts odd 1/8 by +0.3 * 0.25 = +0.075s -> 0.325s
                self.assertGreater(swung_second_start, 0.29)
                tuning.undo()

                # 4-arg backward-compatible overload still works
                self.assertTrue(tuning.quantizeNotes(16, 1.0, 'onset', True))

                self.assertEqual(warnings, [])
            finally:
                bridge.close()
                window.hide()
                engine.deleteLater()
                QTest.qWait(100)

    def test_chorus_b5_d12_d13_d14_workflows_and_qml(self):
        app = self._ensure_qt()
        from PySide6.QtCore import QObject, QUrl, qInstallMessageHandler
        from PySide6.QtTest import QTest
        from tests.qt_harness import visual_items, wait_until
        from vwa.ui.quick_app import create_workspace

        warnings = []
        old = qInstallMessageHandler(lambda kind, ctx, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, old)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vocal_wav = _write_test_wav(root / 'lead.wav', duration_s=2.0)
            mid_145 = _write_midi(root / 'ref145.mid', bpm=145.0)
            export_dir = root / 'out'
            export_dir.mkdir()

            engine, window, bridge, _ = create_workspace(app, root=ROOT, show=True, viewport=(1280, 800), scale=100)
            try:
                bridge.navigate('chorus', skip_song_apply=True)
                chorus = bridge.chorus
                wait_until(
                    lambda: (p := window.findChild(QObject, 'chorusPage')) is not None and p.isVisible(),
                    10, 'chorus page', fatal=warnings,
                )
                chorus_page = window.findChild(QObject, 'chorusPage')

                # Import vocal & 145 BPM MIDI score
                chorus.importAudio('vocal', [QUrl.fromLocalFile(str(vocal_wav))])
                wait_until(lambda: not chorus.worker.kind and len(chorus.project.tracks) == 1, 10, 'import vocal', fatal=warnings)
                chorus.importScore(QUrl.fromLocalFile(str(mid_145)))
                wait_until(lambda: not chorus.worker.kind and chorus.project.score is not None, 10, 'import score', fatal=warnings)

                # --- B5: studio.tempo publishes real 145 BPM ---
                self.assertAlmostEqual(chorus.studio['tempo'], 145.0, places=2)

                # --- D12: offsetTrack & slideSelection ---
                track_id = chorus.project.tracks[0].id
                self.assertIsNotNone(chorus_page.findChild(QObject, 'chorusTrackOffsetField'))
                chorus.offsetTrack(track_id, 0.15)
                self.assertAlmostEqual(chorus.project.track(track_id).offset, 0.15, places=4)
                chorus.offsetTrack(track_id, 0.0)
                self.assertAlmostEqual(chorus.project.track(track_id).offset, 0.0, places=4)

                # Switch to timing layer & check slideSelectionRow + slideSelection
                chorus_page.setLayer(1)
                wait_until(
                    lambda: next(visual_items(chorus_page, 'chorusSlideSelectionRow'), None) is not None,
                    5, 'chorusSlideSelectionRow', fatal=warnings,
                )
                chorus.selectRange(0.2, 1.0)
                chorus.slideSelection(20.0)
                timing_edits = chorus.project.edits_for(track_id, 'timing')
                self.assertEqual(len(timing_edits), 1)
                self.assertAlmostEqual(timing_edits[0].value, 0.02, places=4)

                # --- D13: Export options & sendStudioMix ---
                self.assertIsNotNone(chorus_page.findChild(QObject, 'chorusExportWhole'))
                self.assertIsNotNone(chorus_page.findChild(QObject, 'chorusExportIncludeMix'))
                self.assertIsNotNone(chorus_page.findChild(QObject, 'chorusExportBalanceVocals'))

                with patch.object(chorus, 'exportStems') as mock_export:
                    chorus.exportStudioStems(QUrl.fromLocalFile(str(export_dir)), True, False, True, True)
                    mock_export.assert_called_once()
                    args, kwargs = mock_export.call_args
                    self.assertEqual(args[1], False)
                    self.assertEqual(kwargs['include_mix'], True)
                    self.assertEqual(kwargs['balance_vocals'], True)

                with patch.object(chorus, 'sendToMixdown') as mock_send:
                    chorus.sendStudioMix()
                    mock_send.assert_called_once()
                    self.assertEqual(mock_send.call_args[0][3], True)
                    mock_send.reset_mock()
                    chorus.sendStudioMix(False)
                    self.assertEqual(mock_send.call_args[0][3], False)

                # --- D14: Cantonese (yue) + Whole-Track Recognition + Shared Group Lyrics ---
                lang_combo = chorus_page.findChild(QObject, 'chorusEnsembleLanguage')
                self.assertIsNotNone(lang_combo)
                model = lang_combo.property('model')
                self.assertIn('yue', [row['value'] for row in model])
                chorus.setEnsembleLanguage('yue')
                self.assertEqual(chorus.project.ensemble_language, 'yue')

                self.assertIsNotNone(chorus_page.findChild(QObject, 'chorusRecognizeWholeBtn'))
                self.assertIsNotNone(chorus_page.findChild(QObject, 'chorusDialogRecognizeWholeBtn'))
                self.assertIsNotNone(chorus_page.findChild(QObject, 'chorusSharedLyricsCheck'))

                # Save shared group lyrics vs track-local lyrics
                chorus.setLyrics('shared', '海阔天空', 'yue', True)
                phrase = chorus.project.phrases[0]
                shared_line = phrase.lyric('')
                self.assertIsNotNone(shared_line)
                self.assertEqual(shared_line.text, '海阔天空')
                self.assertEqual(shared_line.language, 'yue')
                self.assertTrue(shared_line.confirmed)
                self.assertEqual(phrase.resolved_lyric(track_id).text, '海阔天空')

                chorus.setLyrics('track', '主唱版本', 'yue', True)
                phrase = chorus.project.phrases[0]
                self.assertEqual(phrase.lyric(track_id).text, '主唱版本')
                self.assertEqual(phrase.lyric('').text, '海阔天空')

                self.assertEqual(warnings, [])
            finally:
                bridge.close()
                window.hide()
                engine.deleteLater()
                QTest.qWait(100)


if __name__ == '__main__':
    unittest.main(verbosity=2)
