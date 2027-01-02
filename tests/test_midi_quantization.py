"""Unit and Quick offscreen regression tests for MIDI quantization (Preparation + Tuning)."""
from __future__ import annotations

from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
import wave

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from tests.factories import BLICK, structural_note_fixture
from vwa.app.common import inference_inputs, midi_signature
from vwa.preparation.pipeline import create_job
from vwa.preparation.preparation_commands import PreparationDraft, make_preset_document
from vwa.preparation.workflow import (
    MIDI_QUANTIZE_GRIDS,
    MIDI_QUANTIZE_MODES,
    MIDI_QUANTIZE_STEP_TICKS,
    resolve_midi_quantization,
    validate_options,
)
from vwa.tuning import tuning_workflow as workflow
from vwa.tuning.preset_documents import validate_document
from vwa.tuning.tuning_clock import SV_QUARTER
from vwa.tuning.tuning_timeline import ProjectNotes


def _write_wav(path: Path, seconds: float = 0.5, sr: int = 16000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.zeros(int(seconds * sr), dtype=np.int16)
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(data.tobytes())
    return path


class PreparationMidiQuantizationTests(unittest.TestCase):
    def test_resolve_midi_quantization_guardrails(self):
        # Critical: when grid is 'off', step MUST be 0, mode='simple', simplicity=0.0.
        self.assertEqual(resolve_midi_quantization({}), (0, 'simple', 'off', 0.0))
        self.assertEqual(
            resolve_midi_quantization({'midi_quantize_grid': 'off', 'midi_quantize_mode': 'smart'}),
            (0, 'simple', 'off', 0.0),
        )
        # Legacy 'bayes'/'dp' modes map safely to 'smart' (never silently falling back to 'simple').
        for legacy in ('bayes', 'dp'):
            self.assertEqual(
                resolve_midi_quantization({'midi_quantize_grid': '1/16', 'midi_quantize_mode': legacy}),
                (120, 'smart', '1/16', 2.5),
            )
        for grid, expected_ticks in MIDI_QUANTIZE_STEP_TICKS.items():
            if grid == 'off':
                continue
            self.assertEqual(
                resolve_midi_quantization({'midi_quantize_grid': grid, 'midi_quantize_mode': 'smart', 'midi_quantize_simplicity': 4.0}),
                (expected_ticks, 'smart', grid, 4.0),
            )
            self.assertEqual(
                resolve_midi_quantization({'midi_quantize_grid': grid, 'midi_quantize_mode': 'simple', 'midi_quantize_simplicity': 4.0}),
                (expected_ticks, 'simple', grid, 0.0),
            )
        # Unknown mode falls back safely to 'smart' with default simplicity 2.5.
        self.assertEqual(
            resolve_midi_quantization({'midi_quantize_grid': '1/16', 'midi_quantize_mode': 'invalid'}),
            (120, 'smart', '1/16', 2.5),
        )

    def test_workflow_validation_draft_and_preset_roundtrip(self):
        default_opts = validate_options({})
        self.assertEqual(default_opts['midi_quantize_grid'], 'off')
        self.assertEqual(default_opts['midi_quantize_mode'], 'smart')
        self.assertEqual(default_opts['midi_quantize_simplicity'], 2.5)

        for grid in MIDI_QUANTIZE_GRIDS:
            for mode in MIDI_QUANTIZE_MODES:
                opts = validate_options({'midi_quantize_grid': grid, 'midi_quantize_mode': mode, 'midi_quantize_simplicity': 1.5})
                self.assertEqual(opts['midi_quantize_grid'], grid)
                self.assertEqual(opts['midi_quantize_mode'], mode)
                self.assertEqual(opts['midi_quantize_simplicity'], 1.5)

        # Legacy persisted values upgrade cleanly to 'smart'.
        for legacy in ('bayes', 'dp'):
            self.assertEqual(validate_options({'midi_quantize_mode': legacy})['midi_quantize_mode'], 'smart')

        with self.assertRaises(ValueError):
            validate_options({'midi_quantize_grid': '1/12'})
        with self.assertRaises(ValueError):
            validate_options({'midi_quantize_mode': 'bogus'})
        with self.assertRaises(ValueError):
            validate_options({'midi_quantize_simplicity': 7.5})

        draft = PreparationDraft()
        self.assertEqual(draft.view['midi_quantize_grid'], 'off')
        self.assertEqual(draft.view['midi_quantize_mode'], 'smart')
        self.assertEqual(draft.view['midi_quantize_simplicity'], 2.5)
        draft_q = draft.edit('midi_quantize_grid', '1/16').edit('midi_quantize_mode', 'smart').edit('midi_quantize_simplicity', 4.0)
        self.assertEqual(draft_q.view['midi_quantize_grid'], '1/16')
        self.assertEqual(draft_q.view['midi_quantize_mode'], 'smart')
        self.assertEqual(draft_q.view['midi_quantize_simplicity'], 4.0)

        doc = make_preset_document(draft_q, '测试量化预设')
        validated = validate_document(doc)
        self.assertEqual(validated['payload']['options']['midi_quantize_grid'], '1/16')
        self.assertEqual(validated['payload']['options']['midi_quantize_mode'], 'smart')
        self.assertEqual(validated['payload']['options']['midi_quantize_simplicity'], 4.0)

    def test_create_job_and_signature_isolation(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            src_wav = _write_wav(root / 'demo.wav')
            jobs_root = root / 'jobs'
            jobs_root.mkdir()
            with patch('vwa.preparation.pipeline.validate_job_root', return_value=jobs_root):
                job_off = create_job(
                    local_music=str(src_wav),
                    parent=jobs_root,
                    voice_mode='single',
                    project_formats=['svp'],
                    remember=False,
                    midi_quantize_grid='off',
                    midi_quantize_mode='smart',
                )
                req_off = json.loads((job_off / 'request.json').read_text(encoding='utf-8'))
                self.assertNotIn('midi_quantize_grid', req_off)
                self.assertNotIn('midi_quantize_mode', req_off)
                self.assertNotIn('midi_quantize_simplicity', req_off)

                job_on = create_job(
                    local_music=str(src_wav),
                    parent=jobs_root,
                    voice_mode='single',
                    project_formats=['svp'],
                    remember=False,
                    midi_quantize_grid='1/16',
                    midi_quantize_mode='smart',
                    midi_quantize_simplicity=4.0,
                )
                req_on = json.loads((job_on / 'request.json').read_text(encoding='utf-8'))
                self.assertEqual(req_on['midi_quantize_grid'], '1/16')
                self.assertEqual(req_on['midi_quantize_mode'], 'smart')
                self.assertEqual(req_on['midi_quantize_simplicity'], 4.0)

                with self.assertRaises(ValueError):
                    create_job(
                        local_music=str(src_wav),
                        parent=jobs_root,
                        voice_mode='single',
                        project_formats=['svp'],
                        remember=False,
                        midi_quantize_grid='bad',
                    )

            # Verify midi_signature stays untouched when off and changes when quantization changes.
            _write_wav(job_off / 'audio' / 'vocals.wav')
            inp_off = inference_inputs(job_off, req_off, 'vocals')
            self.assertNotIn('midi_quantization', inp_off)
            sig_off = midi_signature(job_off, req_off, 'vocals')

            req_smart_std = {**req_off, 'midi_quantize_grid': '1/16', 'midi_quantize_mode': 'smart', 'midi_quantize_simplicity': 2.5}
            req_smart_clean = {**req_off, 'midi_quantize_grid': '1/16', 'midi_quantize_mode': 'smart', 'midi_quantize_simplicity': 4.0}
            req_simple_8 = {**req_off, 'midi_quantize_grid': '1/8', 'midi_quantize_mode': 'simple'}
            inp_smart = inference_inputs(job_off, req_smart_std, 'vocals')
            self.assertEqual(inp_smart['midi_quantization'], {'mode': 'smart', 'simplicity': 2.5})
            inp_simple = inference_inputs(job_off, req_simple_8, 'vocals')
            self.assertEqual(inp_simple['midi_quantization'], {'grid': '1/8', 'step': 240, 'mode': 'simple'})
            self.assertNotEqual(sig_off, midi_signature(job_off, req_smart_std, 'vocals'))
            self.assertNotEqual(
                midi_signature(job_off, req_smart_std, 'vocals'),
                midi_signature(job_off, req_smart_clean, 'vocals'),
            )
            self.assertNotEqual(
                midi_signature(job_off, req_smart_std, 'vocals'),
                midi_signature(job_off, req_simple_8, 'vocals'),
            )


class TuningScoreQuantizationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def _offgrid_source(self, fmt: str, notes=((37, 410, 60), (503, 420, 62), (990, 440, 64))):
        ext = 'vsqx' if fmt.startswith('vsqx') else fmt
        return structural_note_fixture(self.root / f'offgrid-{fmt}.{ext}', fmt, notes=notes)

    def test_quantize_selection_onset_and_strength_across_formats(self):
        for fmt in ('svp', 'ustx', 'acep', 'vpr', 'vsqx4'):
            with self.subTest(format=fmt):
                src = self._offgrid_source(fmt)
                project = ProjectNotes.load(src)
                ids = list(project.notes)
                # 1/16 grid = 120 ticks at 480 PPQ; 37->0, 503->480, 990->960
                changes, stats = project.score_editor.quantize_selection(
                    project.note_patches, ids, division=16, strength=1.0, target='onset',
                )
                self.assertEqual(stats['affected'], 3)
                edits = project.score_editor.update_many(project.note_edits, changes)
                updated = project.with_note_edits(edits)
                proj_rows = updated.score_editor.projected(list(updated.note_edits))['notes']
                onsets_480 = [row['project_onset_tick'] // BLICK for row in proj_rows]
                durs_480 = [row['duration_tick'] // BLICK for row in proj_rows]
                self.assertEqual(onsets_480, [0, 480, 960])
                # Onset mode preserves durations when no collision occurs.
                self.assertEqual(durs_480, [410, 420, 440])

                # Export roundtrip proves native materialization stays valid.
                out = self.root / f'out-{fmt}.{src.suffix.lstrip(".")}'
                workflow.export_current_project(src, project.sha256, {'note_edits': edits}, out, {})
                reloaded = ProjectNotes.load(out)
                self.assertEqual(
                    [row['project_onset_tick'] // BLICK for row in reloaded.score_editor.context['notes']],
                    [0, 480, 960],
                )

    def test_quantize_partial_strength_and_both_mode(self):
        src = self._offgrid_source('svp', notes=((40, 400, 60), (520, 400, 62), (1000, 400, 64)))
        project = ProjectNotes.load(src)
        ids = list(project.notes)

        # 50% strength on 1/16 (120 ticks): 40 -> 20, 520 -> 500, 1000 -> 980
        changes_half, _ = project.score_editor.quantize_selection(
            project.note_patches, ids, division=16, strength=0.5, target='onset',
        )
        edits_half = project.score_editor.update_many(project.note_edits, changes_half)
        half_proj = project.with_note_edits(edits_half)
        self.assertEqual(
            [row['project_onset_tick'] // BLICK for row in half_proj.score_editor.projected(list(half_proj.note_edits))['notes']],
            [20, 500, 980],
        )

        # 'both' mode snaps both onset and end onto 1/16 multiples (120 ticks).
        changes_both, _ = project.score_editor.quantize_selection(
            project.note_patches, ids, division=16, strength=1.0, target='both',
        )
        edits_both = project.score_editor.update_many(project.note_edits, changes_both)
        both_proj = project.with_note_edits(edits_both)
        grid_sv = (4 * SV_QUARTER) // 16
        for row in both_proj.score_editor.projected(list(both_proj.note_edits))['notes']:
            self.assertEqual(row['project_onset_tick'] % grid_sv, 0)
            self.assertEqual((row['project_onset_tick'] + row['duration_tick']) % grid_sv, 0)

    def test_quantize_prevents_overlap_on_dense_notes(self):
        # Touching/very tight notes that want to snap to overlapping ranges must never fail.
        dense_notes = ((30, 100, 60), (130, 90, 62), (220, 110, 64), (330, 150, 65))
        src = self._offgrid_source('svp', notes=dense_notes)
        project = ProjectNotes.load(src)
        ids = list(project.notes)
        changes, _ = project.score_editor.quantize_selection(
            project.note_patches, ids, division=8, strength=1.0, target='onset',
        )
        edits = project.score_editor.update_many(project.note_edits, changes)
        updated = project.with_note_edits(edits)
        rows = updated.score_editor.projected(list(updated.note_edits))['notes']
        for a, b in zip(rows, rows[1:]):
            self.assertLessEqual(a['project_onset_tick'] + a['duration_tick'], b['project_onset_tick'])
            self.assertGreater(a['duration_tick'], 0)

    def test_quantize_validation_errors(self):
        src = self._offgrid_source('svp')
        project = ProjectNotes.load(src)
        ids = list(project.notes)
        with self.assertRaises(ValueError):
            project.score_editor.quantize_selection(project.note_patches, ids, division=7)
        with self.assertRaises(ValueError):
            project.score_editor.quantize_selection(project.note_patches, ids, strength=1.5)
        with self.assertRaises(ValueError):
            project.score_editor.quantize_selection(project.note_patches, ids, target='invalid')


class TuningQuantizeQuickOffscreenTests(unittest.TestCase):
    def test_tuning_controller_and_qml_quantize_flow(self):
        os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        try:
            from PySide6.QtCore import QObject, QUrl, qInstallMessageHandler
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtTest import QTest
        except ImportError:
            self.skipTest('Qt 6 unavailable')
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication(['test_midi_quantization'])
        messages = []
        previous = qInstallMessageHandler(lambda kind, context, msg: messages.append(msg))
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                root = Path(tmp)
                src = structural_note_fixture(
                    root / 'song.svp',
                    'svp',
                    notes=((37, 410, 60), (503, 420, 62), (990, 440, 64)),
                )
                engine, window, controller, _ = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)
                try:
                    controller.navigate('tuning', skip_song_apply=True)
                    page = None
                    for _ in range(100):
                        QTest.qWait(50)
                        page = window.findChild(QObject, 'tuningPage')
                        if page is not None and page.property('visible'):
                            break
                    self.assertIsNotNone(page, messages)

                    tuning = controller.tuning
                    tuning.chooseProject(QUrl.fromLocalFile(str(src)))
                    for _ in range(120):
                        QTest.qWait(25)
                        if tuning.project is not None and not tuning.worker.kind:
                            break
                    self.assertIsNotNone(tuning.project, messages)

                    def current_starts():
                        proj = tuning.project
                        rows = proj.score_editor.projected(list(proj.note_edits))['notes']
                        return [row['project_onset_tick'] // BLICK for row in rows]

                    self.assertEqual(current_starts(), [37, 503, 990])

                    # Quantize whole track via TuningController slot, verify grid snap + undo.
                    self.assertTrue(tuning.quantizeNotes(16, 1.0, 'onset', True))
                    self.assertEqual(current_starts(), [0, 480, 960])
                    self.assertTrue(tuning.editStatus['canUndoRegions'])

                    tuning.undoRegions()
                    self.assertEqual(current_starts(), [37, 503, 990])

                    # Verify TuningCanvas quantize panel opens & applies cleanly via QML.
                    QTest.qWait(100)
                    toggle = page.findChild(QObject, 'tuningQuantizeToggle')
                    panel = page.findChild(QObject, 'tuningQuantizePanel')
                    apply_btn = page.findChild(QObject, 'tuningQuantizeApply')
                    self.assertIsNotNone(toggle, messages)
                    self.assertIsNotNone(panel, messages)
                    self.assertIsNotNone(apply_btn, messages)
                    self.assertFalse(panel.property('visible'))

                    toggle.clicked.emit()
                    QTest.qWait(60)
                    self.assertTrue(panel.property('visible'))

                    apply_btn.clicked.emit()
                    QTest.qWait(60)
                    self.assertEqual(current_starts(), [0, 480, 960])
                    qml_errors = [m for m in messages if 'ReferenceError' in m or 'TypeError' in m or 'Error:' in m]
                    self.assertEqual(qml_errors, [], f'Unexpected QML errors: {qml_errors}')
                finally:
                    controller.close()
                    window.close()
                    del engine
        finally:
            qInstallMessageHandler(previous)


if __name__ == '__main__':
    unittest.main()
