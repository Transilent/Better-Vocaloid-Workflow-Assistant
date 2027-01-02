"""Regression tests for tuning export root causes (Commit 2)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
for candidate in (os.environ.get('VWA_TEST_QT6_ROOT'), ROOT / 'runtime/qt6',
                  ROOT.parent / 'preview/vwa/runtime/qt6'):
    if candidate and Path(candidate).is_dir():
        sys.path.append(str(candidate))
os.environ.update(QT_QPA_PLATFORM='offscreen', BVWA_TESTING='1', VWA_TESTING='1')

from tests.factories import structural_note_fixture as fixture
from vwa.tuning import tuning_workflow as workflow
from vwa.tuning.tuning_pitch_layer import rebind_reference_pitch
from vwa.tuning.tuning_timeline import ProjectNotes


class TuningExportRootCauseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    @staticmethod
    def _wait_for(app, predicate, timeout=8.0):
        from time import monotonic, sleep
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            app.processEvents()
            if predicate():
                return
            sleep(0.02)
        raise AssertionError('Timed out waiting for async UI state')

    def test_overwrite_existing_exported_copy_succeeds_without_winerror183(self):
        src = fixture(self.root / 'song.svp', 'svp')
        project = ProjectNotes.load(src, allow_curve_edits=True)
        dest = self.root / 'song_已调音.svp'
        first_id = next(iter(project.notes))
        edits = project.score_editor.update(project.note_edits, first_id, {'pitch': 65})

        workflow.export_current_project(src, project.sha256, {'note_edits': edits, 'allow_curve_edits': True}, dest, {})
        self.assertTrue(dest.is_file())
        # Second export to the exact same destination copy overwrites atomically.
        edits2 = project.score_editor.update(project.note_edits, first_id, {'pitch': 67})
        workflow.export_current_project(src, project.sha256, {'note_edits': edits2, 'allow_curve_edits': True}, dest, {})
        reloaded = ProjectNotes.load(dest, allow_curve_edits=True)
        self.assertEqual(next(iter(reloaded.notes.values()))['pitch'], 67)

        # Overwriting the original source itself remains forbidden.
        with self.assertRaisesRegex(ValueError, '新工程文件名'):
            workflow.export_current_project(src, project.sha256, {'note_edits': edits2}, src, {})

    def test_ufdata_allows_cross_directory_export(self):
        src_dir = self.root / 'src_dir'
        out_dir = self.root / 'other_dir'
        src_dir.mkdir()
        out_dir.mkdir()
        src = src_dir / 'song.ufdata'
        data = {
            'formatVersion': 1,
            'project': {
                'name': 'song',
                'tracks': [{
                    'name': 'Lead',
                    'notes': [{'key': 60, 'tickOn': 0, 'tickOff': 480, 'lyric': 'a'}],
                    'pitch': {'ticks': [], 'values': [], 'isAbsolute': False},
                }],
                'tempos': [{'tickPosition': 0, 'bpm': 120.0}],
                'timeSignatures': [{'measurePosition': 0, 'numerator': 4, 'denominator': 4}],
                'measurePrefix': 0,
            },
        }
        src.write_text(json.dumps(data), encoding='utf-8')
        project = ProjectNotes.load(src, allow_curve_edits=True)
        first_id = next(iter(project.notes))
        edits = project.score_editor.update(project.note_edits, first_id, {'pitch': 64})
        dest = out_dir / 'song_已调音.ufdata'
        workflow.export_current_project(src, project.sha256, {'note_edits': edits, 'allow_curve_edits': True}, dest, {})
        self.assertTrue(dest.is_file())
        self.assertEqual(next(iter(ProjectNotes.load(dest).notes.values()))['pitch'], 64)

    def test_reference_pitch_auto_raises_existing_vocaloid_pbs(self):
        src = fixture(self.root / 'pbs.vsqx', 'vsqx4')
        snapshot = workflow.read_source(src)
        _, layout = workflow.score_layout(snapshot.data, 'vsqx')
        # Fixture already has explicit PBS=2 at tick 0; feed +3.5 semitones (+350 cents) above note pitch 72.
        midi = np.full(300, 75.5, dtype=np.float32)
        measure = SimpleNamespace(midi_pitch=midi, voiced_mask=np.ones(300, dtype=bool), time_step_seconds=0.01)
        output, changes = rebind_reference_pitch(
            snapshot.data, 'vsqx', layout, {0: measure}, stabilize=False, cancel=lambda: None
        )
        self.assertTrue(changes)
        sequence = workflow.score_layout(output, 'vsqx')[1].sequence
        controllers = sequence['tracks'][0]['parts'][0]['controllers']
        pbs = next(row for row in controllers if row['name'] == 'pitchBendSens')
        self.assertGreaterEqual(pbs['events'][0]['value'], 4)

    def test_acep_cross_dir_redirect_and_explicit_toast_feedback(self):
        try:
            from PySide6.QtCore import QObject, QUrl
            from PySide6.QtGui import QGuiApplication
            from vwa.ui.quick_tuning import QuickTuning
            from vwa.ui.quick_work import WorkerLane
        except ImportError as exc:
            self.skipTest(f'Qt6 runtime unavailable: {exc}')

        class _ToastParent(QObject):
            def __init__(self):
                super().__init__()
                self.toasts = []

            def pushToast(self, text, kind='info'):
                self.toasts.append((text, kind))

        app = QGuiApplication.instance() or QGuiApplication([])
        src_dir = self.root / 'acep_home'
        other_dir = self.root / 'elsewhere'
        src_dir.mkdir()
        other_dir.mkdir()
        src = fixture(src_dir / 'song.acep', 'acep')
        parent = _ToastParent()
        worker = WorkerLane(parent, 'tuning')
        tuning = QuickTuning(parent, worker, root=self.root / 'data')
        redirects = []
        tuning.acepRedirectRequested.connect(lambda target, name: redirects.append((target, name)))

        # Calling export before loading a project gives explicit feedback instead of silent return.
        tuning.exportStudioProject(QUrl.fromLocalFile(str(other_dir / 'nope.acep')))
        self.assertTrue(any(kind == 'warning' for _, kind in parent.toasts))
        parent.toasts.clear()

        tuning.load_song_project(src, '')
        self._wait_for(app, lambda: tuning.project is not None and not tuning.worker.kind)
        self.assertEqual(Path(tuning.suggestedProjectExportFolder().toLocalFile()).resolve(), src_dir.resolve())

        # Wave T3 (B3): Exporting ACEP into another directory succeeds cleanly with an advisory toast instead of blocking.
        cross_dest = other_dir / 'custom_copy.acep'
        tuning.exportStudioProject(QUrl.fromLocalFile(str(cross_dest)))
        self._wait_for(app, lambda: not tuning.worker.kind and cross_dest.is_file())
        self.assertEqual(len(redirects), 0)
        self.assertTrue(any(kind == 'info' for _, kind in parent.toasts), parent.toasts)
        parent.toasts.clear()

        # Exporting into the same directory still succeeds with a success toast.
        same_dest = src_dir / 'custom_copy.acep'
        tuning.exportStudioProjectPath(str(same_dest))
        self._wait_for(app, lambda: not tuning.worker.kind and same_dest.is_file())
        self.assertTrue(any(kind == 'success' for _, kind in parent.toasts), parent.toasts)


if __name__ == '__main__':
    unittest.main()
