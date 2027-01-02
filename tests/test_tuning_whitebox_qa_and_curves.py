"""Tests for Tuning Whitebox QA (D11), Host Finalizer (U1), Curve Decimation (D8), and Piano Roll Power Editing (U5)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

_HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None
ROOT = Path(__file__).resolve().parents[1]
BLICK = 705_600_000


def _write_svp(path: Path, notes: list[dict], *, pitch_points: list | None = None,
               voicebank: str = '', extra_empty_track: bool = False) -> Path:
    params = {}
    if pitch_points is not None:
        params['pitchDelta'] = {'mode': 'linear', 'points': list(pitch_points)}
    tracks = [{
        'name': 'Lead', 'dispColor': 'ff7db235', 'dispOrder': 0, 'renderEnabled': True,
        'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
        'mainGroup': {'name': 'main', 'uuid': 'main-0', 'parameters': params, 'notes': notes},
        'mainRef': {
            'groupID': 'main-0', 'blickOffset': 0, 'pitchOffset': 0, 'isInstrumental': False,
            'database': {'name': voicebank, 'language': 'mandarin', 'phoneset': 'xsampa', 'backendType': 'SVR2AI'},
        },
        'groups': [],
    }]
    if extra_empty_track:
        tracks.append({
            'name': 'EmptyTrack', 'dispColor': 'ff3588b2', 'dispOrder': 1, 'renderEnabled': True,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {'name': 'main', 'uuid': 'main-1', 'parameters': {}, 'notes': []},
            'mainRef': {
                'groupID': 'main-1', 'blickOffset': 0, 'pitchOffset': 0, 'isInstrumental': False,
                'database': {'name': '', 'language': '', 'phoneset': '', 'backendType': ''},
            },
            'groups': [],
        })
    doc = {
        'version': 135,
        'time': {'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
                 'tempo': [{'position': 0, 'bpm': 120.0}]},
        'library': [],
        'tracks': tracks,
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    return path


class TuningStructuralBudgetGuards(unittest.TestCase):
    def test_file_budgets_and_shortcuts(self):
        quick_tuning = (ROOT / 'src/vwa/ui/quick_tuning.py').read_text(encoding='utf-8')
        tuning_page = (ROOT / 'src/quick_ui/TuningPage.qml').read_text(encoding='utf-8')
        self.assertLessEqual(len(quick_tuning.splitlines()), 2250)
        self.assertLessEqual(len(tuning_page.splitlines()), 600)
        self.assertIn('sequence: "Ctrl+D"', tuning_page)


@unittest.skipUnless(_HAS_PYSIDE6, 'Qt 6 unavailable')
class TuningWhiteboxQaAndCurvesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        os.environ.setdefault('QT_QUICK_BACKEND', 'software')
        from PySide6.QtCore import qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from vwa.ui.quick_app import create_workspace

        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.tmp_root = Path(cls._tmp.name)
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.warnings: list[str] = []
        cls._old_handler = qInstallMessageHandler(
            lambda _kind, _ctx, msg: cls.warnings.append(msg) if '.qml' in msg else None
        )
        cls.engine, cls.window, cls.bridge, _ = create_workspace(
            cls.app, root=ROOT, show=True, viewport=(1280, 800), scale=100
        )
        cls.bridge.navigate('tuning', skip_song_apply=True)

    @classmethod
    def tearDownClass(cls):
        from PySide6.QtCore import qInstallMessageHandler
        from PySide6.QtTest import QTest
        try:
            cls.bridge.close()
            cls.window.hide()
            cls.engine.deleteLater()
            QTest.qWait(80)
        finally:
            qInstallMessageHandler(cls._old_handler)
            cls._tmp.cleanup()

    def setUp(self):
        self.warnings.clear()

    def _load_svp(self, svp: Path):
        from PySide6.QtCore import QObject
        from tests.qt_harness import wait_until
        tuning = self.bridge.tuning
        tuning.setReviewPanelOpen(False)
        tuning_page = self.window.findChild(QObject, 'tuningPage')
        if tuning_page is not None:
            tuning_page.setProperty('workspaceTab', 0)
        tuning.load_song_project(str(svp), '')
        wait_until(
            lambda: tuning.project is not None and not tuning.worker.kind
            and Path(tuning._display_source).resolve() == svp.resolve()
            and (p := self.window.findChild(QObject, 'tuningPage')) is not None and p.isVisible(),
            10, f'load {svp.name}', fatal=self.warnings,
        )
        return tuning, self.window.findChild(QObject, 'tuningPage')

    def test_d11_score_audit_and_fixes_standalone_svp(self):
        from PySide6.QtCore import QObject
        from tests.qt_harness import visual_items, wait_until

        # Unambiguous C major (C D E F G A B) + out-of-key F#(66) + micro-note (<40ms) + large leap (>9st) + mergeable hold-dash
        notes = [
            {'onset': 0, 'duration': round(0.5 * BLICK), 'pitch': 60, 'lyrics': 'a', 'phonemes': ''},
            {'onset': round(0.5 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 60, 'lyrics': '-', 'phonemes': ''},
            {'onset': round(1.0 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 62, 'lyrics': 'd', 'phonemes': ''},
            {'onset': round(1.5 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 64, 'lyrics': 'e', 'phonemes': ''},
            {'onset': round(2.0 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 65, 'lyrics': 'f', 'phonemes': ''},
            {'onset': round(2.5 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 67, 'lyrics': 'g', 'phonemes': ''},
            {'onset': round(3.0 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 69, 'lyrics': 'la', 'phonemes': ''},
            {'onset': round(3.5 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 71, 'lyrics': 'ti', 'phonemes': ''},
            {'onset': round(4.0 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 66, 'lyrics': 'o', 'phonemes': ''},  # out of key F#4
            {'onset': round(4.5 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 79, 'lyrics': 'u', 'phonemes': ''},  # leap +13
            {'onset': round(5.05 * BLICK), 'duration': round(0.05 * BLICK), 'pitch': 60, 'lyrics': 'R', 'phonemes': ''},  # micro <40ms
            {'onset': round(5.2 * BLICK), 'duration': round(0.8 * BLICK), 'pitch': 60, 'lyrics': 'do', 'phonemes': ''},
        ]
        # Dense native pitchDelta (>16 pts/note across 12 notes -> 240 points)
        dense_pts = []
        for idx in range(240):
            dense_pts.extend([idx * round(0.02 * BLICK), 10.0 if idx % 20 == 0 else 0.0])

        svp = _write_svp(self.tmp_root / 'standalone_audit.svp', notes, pitch_points=dense_pts)
        tuning, _ = self._load_svp(svp)

        # Open review panel and verify score audit UI exists
        tuning.setReviewPanelOpen(True)
        panel = self.window.findChild(QObject, 'tuningReviewPanel')
        wait_until(
            lambda: panel is not None and next(visual_items(panel, 'tuningRunScoreAudit'), None) is not None,
            8, 'tuningRunScoreAudit visible', fatal=self.warnings,
        )

        audit = tuning.scanScoreAudit()
        self.assertTrue(audit['scanned'])
        cats = {row['category'] for row in audit['findings']}
        self.assertIn('out_of_key', cats)
        self.assertIn('micro_note', cats)
        self.assertIn('large_leap', cats)
        self.assertIn('hold_dash', cats)
        self.assertIn('dense_curve', cats)
        self.assertGreaterEqual(audit['cleanableMicroCount'], 1)

        # Every note-level finding has id/start/pitch/reason/category
        ook = next(row for row in audit['findings'] if row['category'] == 'out_of_key')
        self.assertTrue(ook['id'])
        self.assertIsInstance(ook['start'], float)
        self.assertEqual(ook['pitch'], 66)
        self.assertTrue(ook['reason'])
        self.assertTrue(ook['canFix'])

        # Fix out_of_key and verify undoable
        self.assertTrue(tuning.applyScoreAuditFix(ook['findingId']))
        self.assertNotEqual(tuning.project.notes[ook['noteId']]['pitch'], 66)
        tuning.undo()
        self.assertEqual(tuning.project.notes[ook['noteId']]['pitch'], 66)

        # Batch clean micro-notes (<40ms placeholder) and verify undoable
        before_count = len(tuning.project.notes)
        self.assertTrue(tuning.applyScoreAuditFix('clean_micro_notes'))
        self.assertEqual(len(tuning.project.notes), before_count - 1)
        tuning.undo()
        self.assertEqual(len(tuning.project.notes), before_count)

        # Merge hold-dash chain
        hold = next(row for row in audit['findings'] if row['category'] == 'hold_dash' and row['canFix'])
        self.assertTrue(tuning.applyScoreAuditFix(hold['findingId']))
        self.assertEqual(len(tuning.project.notes), before_count - 1)
        self.assertEqual(self.warnings, [])

    def test_u1_host_readiness_and_portable_pack_export(self):
        from PySide6.QtCore import QUrl
        from tests.qt_harness import visual_items, wait_until

        notes = [
            {'onset': 0, 'duration': round(1.0 * BLICK), 'pitch': 60, 'lyrics': 'a', 'phonemes': ''},
            {'onset': round(1.0 * BLICK), 'duration': round(1.0 * BLICK), 'pitch': 64, 'lyrics': 'e', 'phonemes': ''},
        ]
        svp = _write_svp(self.tmp_root / 'host_ready_test.svp', notes, voicebank='', extra_empty_track=True)
        out_dir = self.tmp_root / 'portable_pack'
        tuning, tuning_page = self._load_svp(svp)

        # Switch to arrangement tab and verify tuningHostFinalizeBtn exists
        tuning_page.setProperty('workspaceTab', 1)
        wait_until(
            lambda: next(visual_items(tuning_page, 'tuningHostFinalizeBtn'), None) is not None,
            8, 'tuningHostFinalizeBtn visible', fatal=self.warnings,
        )

        readiness = tuning.inspectHostReadiness()
        self.assertTrue(readiness['checked'])
        # Wave T3 (B7): unbound default voicebanks are downgraded from blockers to advisory warnings.
        self.assertTrue(readiness['host_ready'])
        self.assertGreaterEqual(len(readiness['missing_bindings']), 1)
        self.assertTrue(any(w.get('code') == 'MISSING_VOICEBANK_BINDING' for w in readiness['warnings']))
        self.assertTrue(any(w.get('code') == 'EMPTY_VOCAL_TRACK' for w in readiness['warnings']))

        ok = tuning.exportHostPortablePack(QUrl.fromLocalFile(str(out_dir)), 'Asterian', True)
        self.assertTrue(ok)
        self.assertTrue(tuning.hostReadiness['host_ready'])
        exported_svp = Path(tuning.hostReadiness['lastExportPath'])
        manifest = Path(tuning.hostReadiness['manifestPath'])
        self.assertTrue(exported_svp.is_file())
        self.assertTrue(manifest.is_file())
        doc = json.loads(exported_svp.read_text(encoding='utf-8'))
        # Empty track stripped and voicebank bound
        self.assertEqual(len(doc['tracks']), 1)
        self.assertEqual(doc['tracks'][0]['mainRef']['database']['name'], 'Asterian')
        self.assertEqual(self.warnings, [])

    def test_d8_decimate_curve_and_u5_expression_painting(self):
        from tests.qt_harness import visual_items, wait_until

        notes = [
            {'onset': 0, 'duration': round(1.0 * BLICK), 'pitch': 60, 'lyrics': 'a', 'phonemes': ''},
            {'onset': round(1.0 * BLICK), 'duration': round(1.0 * BLICK), 'pitch': 62, 'lyrics': 'e', 'phonemes': ''},
        ]
        # Dense nearly-collinear pitchDelta (60 points -> easily decimated)
        dense_pts = []
        for idx in range(60):
            dense_pts.extend([idx * round(0.03 * BLICK), float((idx % 2) * 0.5)])

        svp = _write_svp(self.tmp_root / 'curves_test.svp', notes, pitch_points=dense_pts, voicebank='Asterian')
        tuning, tuning_page = self._load_svp(svp)

        # Switch to arrangement tab and verify decimate button
        tuning_page.setProperty('workspaceTab', 1)
        wait_until(
            lambda: next(visual_items(tuning_page, 'tuningDecimateCurveBtn'), None) is not None,
            8, 'tuningDecimateCurveBtn visible', fatal=self.warnings,
        )

        # 1) Decimate native SVP pitchDelta curve undoably
        from vwa.tuning.desktop_score import pitch_lane
        first_id = next(iter(tuning.project.notes))
        before_pts = len(pitch_lane(tuning.project, first_id)[3]) // 2
        self.assertEqual(before_pts, 60)
        self.assertTrue(tuning.decimateActivePitchCurve(8.0, 12))
        after_pts = len(pitch_lane(tuning.project, first_id)[3]) // 2
        self.assertLess(after_pts, before_pts)
        self.assertIn('已稀疏化音高曲线', tuning.studioNotice)
        tuning.undo()
        self.assertEqual(len(pitch_lane(tuning.project, first_id)[3]) // 2, before_pts)

        # 2) Decimate dense manual pitch_strokes undoably
        basis = tuning.project.pitch_layer._basis(first_id, tuning.project.note_patches.get(first_id, {}))
        lo_tick, hi_tick = basis[-2], basis[-1]
        span = max(30, hi_tick - lo_tick)
        dense_stroke = {
            'note_id': first_id,
            'points': [[lo_tick + round(span * i / 29), 20 if i % 2 else 21] for i in range(30)],
        }
        tuning.project = tuning.project.with_edits(tuning.project.note_edits, (dense_stroke,))
        self.assertTrue(tuning.decimateActivePitchCurve(8.0, 8))
        self.assertLess(len(tuning.project.pitch_strokes[0]['points']), 30)
        tuning.undo()
        self.assertEqual(len(tuning.project.pitch_strokes[0]['points']), 30)

        # 3) Expression curve freehand painting + erase (U5)
        self.assertTrue(tuning.paintExpression('loudness', 'draw', [[0.1, 0.35], [0.4, 0.75], [0.8, 0.25]]))
        self.assertEqual(len(tuning._expression_gestures), 1)
        self.assertTrue(tuning.paintExpression('loudness', 'erase', [[0.1, 0.0], [0.8, 0.0]]))
        self.assertEqual(len(tuning._expression_gestures), 2)
        tuning.undo()
        self.assertEqual(len(tuning._expression_gestures), 1)
        self.assertEqual(self.warnings, [])

    def test_u5_piano_roll_multi_transpose_duplicate_and_lock(self):
        notes = [
            {'onset': 0, 'duration': round(0.5 * BLICK), 'pitch': 60, 'lyrics': 'do', 'phonemes': ''},
            {'onset': round(0.5 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 62, 'lyrics': 're', 'phonemes': ''},
            {'onset': round(1.0 * BLICK), 'duration': round(0.5 * BLICK), 'pitch': 126, 'lyrics': 'hi', 'phonemes': ''},
        ]
        svp = _write_svp(self.tmp_root / 'power_edit.svp', notes, voicebank='Asterian')
        tuning, _ = self._load_svp(svp)

        n0, n1, n2 = list(tuning.project.notes.keys())

        # 1) Multi-note transpose in ONE undoable transaction + clamping to [0, 127]
        tuning.selectNotes([n0, n1, n2])
        self.assertTrue(tuning.transposeSelectedNotes(2))
        self.assertEqual(tuning.project.notes[n0]['pitch'], 62)
        self.assertEqual(tuning.project.notes[n1]['pitch'], 64)
        self.assertEqual(tuning.project.notes[n2]['pitch'], 127)  # clamped!
        tuning.undo()
        self.assertEqual(
            [tuning.project.notes[k]['pitch'] for k in (n0, n1, n2)],
            [60, 62, 126],
        )

        # 2) Lock n1, then multi-transpose [n0, n1] -> skips locked n1, moves n0 only
        tuning.selectNotes([n1])
        self.assertTrue(tuning.toggleLockSelectedNotes())
        self.assertTrue(tuning.selectedNoteSummary()['allLocked'])
        tuning.selectNotes([n0, n1])
        self.assertTrue(tuning.transposeSelectedNotes(1))
        self.assertEqual(tuning.project.notes[n0]['pitch'], 61)
        self.assertEqual(tuning.project.notes[n1]['pitch'], 62)  # locked -> skipped
        tuning.undo()  # undo transpose
        self.assertEqual(tuning.project.notes[n0]['pitch'], 60)
        # Unlock n1 via toggleLockSelectedNotes
        tuning.selectNotes([n1])
        self.assertTrue(tuning.toggleLockSelectedNotes())
        self.assertFalse(tuning.selectedNoteSummary()['anyLocked'])
        # Now n1 can be transposed again
        self.assertTrue(tuning.transposeSelectedNotes(1))
        self.assertEqual(tuning.project.notes[n1]['pitch'], 63)
        tuning.undo()

        # 3) Duplicate multi-note selection [n0, n1] (non-overlapping, preserves pitch/lyric, undoable)
        tuning.selectNotes([n0, n1])
        self.assertTrue(tuning.duplicateSelectedNotes())
        self.assertEqual(len(tuning.project.notes), 5)
        dup_ids = list(tuning._selected_notes)
        self.assertEqual(len(dup_ids), 2)
        all_notes = sorted(tuning.project.notes.values(), key=lambda r: r['start'])
        for left, right in zip(all_notes, all_notes[1:]):
            self.assertLessEqual(left['end'], right['start'] + 1e-6)
        dup_notes = sorted((tuning.project.notes[k] for k in dup_ids), key=lambda r: r['start'])
        self.assertEqual([d['pitch'] for d in dup_notes], [60, 62])
        self.assertEqual([d['lyric'] for d in dup_notes], ['do', 're'])
        # Undo removes both duplicated notes in one step
        tuning.undo()
        self.assertEqual(len(tuning.project.notes), 3)
        self.assertEqual(self.warnings, [])


if __name__ == '__main__':
    unittest.main()
