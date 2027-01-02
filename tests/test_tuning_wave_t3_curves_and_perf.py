"""Wave T3 L1 regressions: curve fluidity, format parity, and large-project performance."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT), str(ROOT / 'tests')]
for candidate in (os.environ.get('VWA_TEST_QT6_ROOT'), ROOT / 'runtime/qt6',
                  ROOT.parent / 'preview/vwa/runtime/qt6'):
    if candidate and Path(candidate).is_dir():
        sys.path.append(str(candidate))
os.environ.update(QT_QPA_PLATFORM='offscreen', BVWA_TESTING='1', VWA_TESTING='1')

try:
    import PySide6  # noqa: F401
    _HAS_PYSIDE6 = True
except ImportError:
    _HAS_PYSIDE6 = False

from tests.factories import structural_note_fixture as fixture
from vwa.app.common import atomic_json, file_hash
from vwa.formats import project_io, vpr_adapter
from vwa.formats.edit_bindings import extract_editable_score
from vwa.formats.edit_ir import SplineAnchor
from vwa.tuning import tuning_workflow as workflow
from vwa.tuning.curve_edit_engine import CurveEditEngine
from vwa.tuning.curve_evaluator import evaluate_anchors
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.score_edit_engine import ScoreEditEngine
from vwa.tuning.tuning_clock import SV_QUARTER
from vwa.tuning.tuning_pitch_layer import _reference_native_pitch, _reference_segments
from vwa.tuning.tuning_sources import apply_native_source
from vwa.tuning.tuning_timeline import ProjectNotes, preview_project


def _plain_acep(path: Path, *, audio_rel: str | None = None) -> Path:
    tracks = [{
        'type': 'sing',
        'name': 'Lead',
        'singer': {'name': 'AceSinger'},
        'patterns': [{
            'name': 'Clip 1',
            'pos': 0,
            'dur': 1920,
            'clipPos': 0,
            'clipDur': 1920,
            'enabled': True,
            'notes': [
                {'pos': 0, 'dur': 480, 'pitch': 60, 'lyric': 'a'},
                {'pos': 480, 'dur': 480, 'pitch': 62, 'lyric': 'i'},
            ],
            'parameters': {},
        }],
    }]
    if audio_rel is not None:
        tracks.append({
            'type': 'audio',
            'name': 'Inst',
            'patterns': [{'name': 'BGM', 'pos': 0, 'dur': 1920, 'path': audio_rel}],
        })
    doc = {
        'version': 9,
        'tempos': [{'position': 0, 'bpm': 120.0}],
        'timeSignatures': [{'barPos': 0, 'numerator': 4, 'denominator': 4}],
        'tracks': tracks,
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    return path


class WaveT3CoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_a4_save_as_and_preview_survive_external_disk_change_while_inplace_still_guards(self):
        src = fixture(self.root / 'song.svp', 'svp')
        project = ProjectNotes.load(src, allow_curve_edits=True)
        first_id = next(iter(project.notes))
        edits = project.score_editor.update(project.note_edits, first_id, {'pitch': 65})

        # Simulate external edit on disk after loading in memory.
        ext = json.loads(src.read_text(encoding='utf-8'))
        ext['tracks'][0]['name'] = 'Externally Renamed'
        src.write_text(json.dumps(ext, ensure_ascii=False), encoding='utf-8')
        self.assertNotEqual(file_hash(src), project.sha256)

        # preview_project operates directly on loaded in-memory snapshot without disk SHA abort.
        options = {
            'expression_mode': 'preserve',
            'style_regions': [],
            'note_edits': edits,
            'allow_curve_edits': True,
        }
        label, _ = preview_project(project, options, stop=type('S', (), {'is_set': staticmethod(lambda: False)})(),
                                   send=lambda _t: None)
        self.assertIn('预览', label)

        # Save-As copy with snapshot_override succeeds cleanly despite external disk edit.
        dest = self.root / 'copy.svp'
        saved = workflow.export_current_project(
            src, project.sha256, {'note_edits': edits, 'allow_curve_edits': True}, dest, {},
            snapshot_override=project.snapshot,
        )
        self.assertEqual(Path(saved).resolve(), dest.resolve())
        reloaded = ProjectNotes.load(dest, allow_curve_edits=True)
        self.assertEqual(next(iter(reloaded.notes.values()))['pitch'], 65)

        # Bucket C / Wave T1 guard: in-place overwrite STILL refuses stale expected_sha.
        with self.assertRaisesRegex(ValueError, '原工程已更改'):
            workflow.export_current_project(
                src, project.sha256, {'note_edits': edits, 'allow_curve_edits': True}, src, {},
                allow_inplace=True,
            )

    def test_a8_vpr_single_hash_read_and_single_pass_write_and_acep_register(self):
        vpr_path = fixture(self.root / 'song.vpr', 'vpr')
        # Add an embedded audio member to verify single-pass preservation via ZIP CRC32/size.
        with ZipFile(vpr_path, 'a') as zf:
            zf.writestr('Project/Audio/bgm.wav', b'RIFF' + b'\x00' * 4096)

        # Single file_hash call on read_source (no double whole-archive SHA pass).
        project_io.clear_source_cache()
        calls = []
        orig_hash = project_io.file_hash

        def counting_hash(path, *args, **kwargs):
            calls.append(Path(path).resolve())
            return orig_hash(path, *args, **kwargs)

        with patch.object(project_io, 'file_hash', side_effect=counting_hash):
            snap = project_io.read_source(vpr_path)
        self.assertEqual(len(calls), 1, f'Expected single file_hash pass on VPR read, got {len(calls)}')

        # Single-pass write_candidate verifies non-sequence members via metadata/CRC32 without SHA hashing them.
        modified = copy.deepcopy(snap.data)
        modified['tracks'][0]['parts'][0]['notes'][0]['number'] = 67
        out_vpr = self.root / 'out.vpr'
        with out_vpr.open('wb+') as stream:
            report = vpr_adapter.write_candidate(vpr_path, stream, modified, snap.data, cancel=lambda: None)
        self.assertTrue(report['non_sequence_members_unchanged'])
        self.assertEqual(report['embedded_audio_members'], 1)
        with ZipFile(out_vpr) as zf:
            self.assertEqual(zf.read('Project/Audio/bgm.wav'), b'RIFF' + b'\x00' * 4096)

        # A8: register_result allows registering verified ACEP results cleanly.
        acep_dir = self.root / 'acep_dir'
        acep_dir.mkdir(parents=True, exist_ok=True)
        acep_src = _plain_acep(acep_dir / 'song.acep')
        session = workflow.create_session(acep_src, self.root / 'acep_session')
        result = workflow.run_session(session, {'track_indices': [0], 'performance_style': 'gentle', 'style_pitch': True})
        job = self.root / 'job'
        job.mkdir()
        atomic_json(job / 'request.json', {'source_kind': 'local'})
        registered = workflow.register_result(session, job=job)
        self.assertEqual(Path(registered).resolve(), Path(result['output']).resolve())

    def test_a14_gesture_compaction_kills_256_cliff_and_preserves_latest_overlap(self):
        # 320 overlapping strokes must compact cleanly instead of raising the 256-stroke cliff.
        gestures = [
            {'track': 0, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.1, 0.1], [0.5, 0.1]]}
            for _ in range(319)
        ]
        gestures.append({'track': 0, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.2, 0.8], [0.4, 0.8]]})
        compacted = workflow.normalize_expression_gestures(gestures)
        self.assertLessEqual(len(compacted), 10)
        # Idempotent re-normalization.
        self.assertEqual(workflow.normalize_expression_gestures(compacted), compacted)

        # Latest stroke value wins on [0.2, 0.4] while earlier stroke survives outside it.
        src = fixture(self.root / 'compact.svp', 'svp')
        snap = project_io.read_source(src)
        painted = workflow.paint_studio_expression(snap.data, 'svp', compacted)
        curve = painted['tracks'][0]['mainGroup']['parameters']['loudness']
        anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(zip(curve['points'][::2], curve['points'][1::2]))]
        _, layout = workflow.score_layout(painted, 'svp')
        t_mid = layout.clock.to_position(0.3)
        t_left = layout.clock.to_position(0.12)
        self.assertAlmostEqual(float(evaluate_anchors(anchors, [t_mid], mode=curve['mode'])[0]), 0.8 * 12.0, delta=0.5)
        self.assertAlmostEqual(float(evaluate_anchors(anchors, [t_left], mode=curve['mode'])[0]), 0.1 * 12.0, delta=0.5)

    def test_a14_unlocks_vsqx_acep_and_trimmed_svp_painting_while_blocking_acep2(self):
        # 1) VSQX expression painting & readback
        vsqx_src = fixture(self.root / 'paint.vsqx', 'vsqx4')
        vsqx_snap = project_io.read_source(vsqx_src)
        vsqx_gestures = [{'track': 0, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.1, 0.6], [0.4, 0.8]]}]
        painted_vsqx = workflow.paint_studio_expression(vsqx_snap.data, 'vsqx', vsqx_gestures)
        self.assertNotEqual(painted_vsqx['xml'], vsqx_snap.data['xml'])
        expr_vsqx = workflow.studio_expression(painted_vsqx, 'vsqx', 0)
        self.assertTrue(expr_vsqx['loudness'])

        # 2) ACEP expression painting & readback
        acep_src = _plain_acep(self.root / 'paint.acep')
        acep_snap = project_io.read_source(acep_src)
        acep_gestures = [
            {'track': 0, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.05, 0.5], [0.4, 0.9]]},
            {'track': 0, 'channel': 'tension', 'tool': 'draw', 'points': [[0.05, 0.4], [0.4, 0.6]]},
            {'track': 0, 'channel': 'breathiness', 'tool': 'draw', 'points': [[0.05, -0.3], [0.4, 0.2]]},
        ]
        painted_acep = workflow.paint_studio_expression(acep_snap.data, 'acep', acep_gestures)
        params = painted_acep['project']['tracks'][0]['patterns'][0]['parameters']
        self.assertTrue({'energy', 'tension', 'breathiness'} <= set(params))
        expr_acep = workflow.studio_expression(painted_acep, 'acep', 0)
        self.assertTrue(expr_acep['loudness'] and expr_acep['tension'] and expr_acep['breathiness'])

        # Bucket C: ACEP2 CBOR remains strictly read-only.
        with self.assertRaisesRegex(ValueError, 'UFData'):
            workflow.paint_studio_expression({'container': 'acep2', 'project': acep_snap.data['project']}, 'acep', acep_gestures)

        # 3) Trimmed SVP group painting (blickAbsoluteBegin != 0 / blickAbsoluteEnd != -1)
        svp_src = fixture(self.root / 'trimmed.svp', 'svp')
        svp_doc = json.loads(svp_src.read_text(encoding='utf-8'))
        svp_doc['version'] = 200
        svp_doc['tracks'][0]['mainRef']['blickAbsoluteBegin'] = SV_QUARTER // 4
        svp_doc['tracks'][0]['mainRef']['blickAbsoluteEnd'] = SV_QUARTER * 2
        receipts = []
        painted_svp = workflow.paint_studio_expression(
            svp_doc, 'svp',
            [{'track': 0, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.2, 0.3], [0.6, 0.7]]}],
            receipts=receipts,
        )
        self.assertTrue(receipts and receipts[0]['status'] == 'applied', receipts)
        self.assertTrue(painted_svp['tracks'][0]['mainGroup']['parameters']['loudness']['points'])

    def test_a14_pitch_layer_relaxed_short_notes_and_existing_pitch_replacement(self):
        # Short note (duration=3 ticks in USTX) is now drawable without SHORT dead-zone rejection.
        ustx_src = fixture(self.root / 'short.ustx', 'ustx')
        snap = project_io.read_source(ustx_src)
        snap.data['voice_parts'][0]['notes'][0]['duration'] = 3
        ustx_src.write_bytes(workflow.style_adapter('ustx').encode(snap.data, b''))
        project = ProjectNotes.load(ustx_src, allow_curve_edits=True)
        short_id = next(iter(project.notes))
        target, onset, absolute, duration, inner_a, inner_b = project.pitch_layer._basis(short_id, {})
        self.assertEqual(duration, 3)
        self.assertLess(inner_a, inner_b)

        # _reference_native_pitch replaces existing non-empty pitch curves instead of refusing.
        svp_raw = {'parameters': {'pitchDelta': {'mode': 'linear', 'points': [0, 10.0, 100, 20.0]}}}
        param = _reference_native_pitch({}, 'svp', None, svp_raw, [[(10, 50), (20, 60)]])
        self.assertEqual(param, 'pitchDelta')
        self.assertIn(50, svp_raw['parameters']['pitchDelta']['points'])

    def test_b3_acep_cross_directory_save_and_media_relocation(self):
        src_dir = self.root / 'acep_home'
        out_dir = self.root / 'acep_elsewhere'
        src_dir.mkdir()
        out_dir.mkdir()
        src = _plain_acep(src_dir / 'song.acep', audio_rel='Samples/inst.wav')
        project = ProjectNotes.load(src, allow_curve_edits=True)
        dest = out_dir / 'song_copy.acep'

        saved = workflow.export_current_project(src, project.sha256, None, dest, {}, snapshot_override=project.snapshot)
        self.assertEqual(Path(saved).resolve(), dest.resolve())
        exported = project_io.read_project(dest, 'acep')
        relocated_path = exported['project']['tracks'][1]['patterns'][0]['path']
        self.assertEqual(Path(relocated_path).resolve(), (src_dir / 'Samples/inst.wav').resolve())

    def test_b4_fuzzy_retained_expression_matching(self):
        prior_path = fixture(self.root / 'prior.ustx', 'ustx')
        prior_snap = project_io.read_source(prior_path)
        prior_snap.data['voice_parts'][0]['curves'] = [{'abbr': 'dyn', 'xs': [0, 240, 480], 'ys': [0, 60, 0]}]
        prior_path.write_bytes(workflow.style_adapter('ustx').encode(prior_snap.data, b''))

        # Target project has note 0 shifted slightly (+15 ticks) and pitch tweaked (+1 semitone).
        target_path = fixture(self.root / 'target.ustx', 'ustx')
        target_snap = project_io.read_source(target_path)
        target_snap.data['voice_parts'][0]['notes'][0]['position'] += 15
        target_snap.data['voice_parts'][0]['notes'][0]['tone'] += 1
        target_path.write_bytes(workflow.style_adapter('ustx').encode(target_snap.data, b''))

        data = project_io.read_source(target_path).data
        _, layout = workflow.score_layout(data, 'ustx')
        options = {
            'expression_mode': 'retained',
            'retained_project': str(prior_path),
            'retained_sources': [{'track_index': 0, 'project': str(prior_path), 'source_track_index': 0}],
            'retained_match_policy': 'exact',
        }
        output, changes, skips, report = apply_native_source(
            data, 'ustx', layout, [0], options, cancel=lambda: None, progress=lambda _t: None
        )
        self.assertTrue(changes, 'Expected fuzzy fallback to transfer dyn curve')
        self.assertEqual(report['tracks'][0]['match_policy'], 'fuzzy')
        self.assertGreaterEqual(report['tracks'][0]['matched_notes'], 1)
        self.assertTrue(any(c.get('abbr') == 'dyn' and c.get('ys') == [0, 60, 0]
                            for c in output['voice_parts'][0].get('curves', [])))

    def test_b5_cubic_and_cosine_spline_patch_applies_without_silent_rejection(self):
        for mode in ('cubic', 'cosine'):
            lane = {
                'mode': mode,
                'points': [v for i in range(10) for v in (i * 100, float(np.sin(i * 0.6)))],
            }
            before_anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(zip(lane['points'][::2], lane['points'][1::2]))]
            receipt = CurveEditEngine.patch_region(lane, 320, 580, channel='loudness', samples=[(320, 2.0), (450, 3.0), (579, 1.5)])
            self.assertEqual(receipt.status, 'applied', (mode, receipt))
            after_anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(zip(lane['points'][::2], lane['points'][1::2]))]
            # Far outside the 2 pinned outside support knots remains unchanged within 1e-3.
            far_grid = np.r_[0:200:5, 700:900:5]
            drift = np.max(np.abs(
                evaluate_anchors(after_anchors, far_grid, mode=mode)
                - evaluate_anchors(before_anchors, far_grid, mode=mode)
            ))
            self.assertLessEqual(float(drift), 1e-3, mode)

    def test_b6_roundtrip_verification_tolerates_negative_zero_float_normalization(self):
        src = fixture(self.root / 'negzero.svp', 'svp')
        snap = project_io.read_source(src)
        output = copy.deepcopy(snap.data)
        output['tracks'][0]['mainGroup']['parameters'] = {
            'loudness': {'mode': 'linear', 'points': [0, -0.0, SV_QUARTER, 0.5]},
        }
        dest = self.root / 'negzero_out.svp'
        # Simulate serializer normalizing -0.0 -> 0.0 on disk.
        orig_read = workflow.read_project

        def normalized_read(path, fmt=None):
            doc = orig_read(path, fmt)
            doc['tracks'][0]['mainGroup']['parameters']['loudness']['points'][1] = 0.0
            return doc

        with patch.object(workflow, 'read_project', side_effect=normalized_read):
            saved = workflow.export_processed_project(snap, output, dest)
        self.assertTrue(Path(saved).is_file())

    def test_b9_tolerates_preexisting_overlaps_and_clamps_reference_segments(self):
        # 1) NoteEditEngine.verify tolerates pre-existing overlap on untouched notes #0/#1 while editing note #2,
        #    and STILL rejects newly created overlaps.
        svp_src = fixture(self.root / 'overlap.svp', 'svp')
        doc = json.loads(svp_src.read_text(encoding='utf-8'))
        doc['tracks'][0]['mainGroup']['notes'] = [
            {'onset': 0, 'duration': SV_QUARTER + 10, 'pitch': 60, 'lyrics': 'a'},
            {'onset': SV_QUARTER, 'duration': SV_QUARTER, 'pitch': 62, 'lyrics': 'i'},
            {'onset': SV_QUARTER * 4, 'duration': SV_QUARTER, 'pitch': 64, 'lyrics': 'u'},
        ]
        score = extract_editable_score(doc, 'svp')
        note_ids = list(score.notes)
        # Edit note #2 (untouched pre-existing overlap on #0/#1) -> must SUCCEED.
        ok_plan = EditPlan((EditOperation('update', {'note_id': note_ids[2], 'patch': {'pitch': 67}}),))
        receipt = ScoreEditEngine.apply(doc, 'svp', ok_plan)
        self.assertTrue(receipt.ok, receipt.preview.conflicts)
        self.assertEqual(receipt.output_data['tracks'][0]['mainGroup']['notes'][2]['pitch'], 67)

        # Move note #2 onto note #1 (NEW overlap) -> must STILL fail with HOST_OVERLAP.
        bad_plan = EditPlan((EditOperation('update', {'note_id': note_ids[2], 'patch': {'onset': SV_QUARTER + 100}}),))
        bad_receipt = ScoreEditEngine.apply(doc, 'svp', bad_plan)
        self.assertFalse(bad_receipt.ok)
        self.assertTrue(any(c.code == 'HOST_OVERLAP' for c in bad_receipt.preview.conflicts))

        # 2) _reference_segments clamps pre-existing adjacent overlaps locally instead of crashing.
        _, layout = workflow.score_layout(doc, 'svp')
        part = layout.tracks[0].style_placements[0]
        midi = np.full(400, 62.0, dtype=np.float32)
        measure = type('M', (), {'midi_pitch': midi, 'voiced_mask': np.ones(400, dtype=bool), 'time_step_seconds': 0.01})()
        segments = _reference_segments(part, 1, layout.clock, measure, 0, False, lambda: None)
        self.assertIsInstance(segments, list)


@unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 unavailable')
class WaveT3QuickUiTests(unittest.TestCase):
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

    def test_a4_paint_expression_and_undo_use_in_memory_snapshot_without_disk_reread(self):
        from PySide6.QtCore import QObject
        from PySide6.QtGui import QGuiApplication
        from vwa.ui.quick_tuning import QuickTuning
        from vwa.ui.quick_work import WorkerLane

        class _Host(QObject):
            def __init__(self):
                super().__init__()
                self.toasts = []

            def pushToast(self, text, kind='info'):
                self.toasts.append((text, kind))

        app = QGuiApplication.instance() or QGuiApplication([])
        src = fixture(self.root / 'brush.svp', 'svp')
        host = _Host()
        tuning = QuickTuning(host, WorkerLane(host, 'tuning'), root=self.root / 'data')
        tuning.load_song_project(src, '')
        self._wait_for(app, lambda: tuning.project is not None and not tuning.worker.kind)

        # Modify file on disk externally after load.
        ext = json.loads(src.read_text(encoding='utf-8'))
        ext['tracks'][0]['name'] = 'Changed On Disk'
        src.write_text(json.dumps(ext, ensure_ascii=False), encoding='utf-8')

        # paintExpression must NOT call workflow.read_source and must succeed against in-memory snapshot.
        with patch.object(workflow, 'read_source', side_effect=AssertionError('paintExpression must not re-read disk')):
            ok = tuning.paintExpression('loudness', 'draw', [[0.1, 0.2], [0.4, 0.6]])
        self.assertTrue(ok, tuning._studio_notice)
        self.assertEqual(len(tuning._expression_gestures), 1)

        # Undo must succeed cleanly on in-memory state even if project.sha256 differs from disk.
        tuning.undoRegions()
        self.assertEqual(len(tuning._expression_gestures), 0)

        # generateHarmony must not be blocked when _flush_draft returns False (logs warning and proceeds).
        with patch.object(tuning, '_flush_draft', return_value=False), \
                patch.object(tuning.phrases, 'previewHarmony', return_value={'note_count': 0}):
            self.assertFalse(tuning.phrases.generateHarmony({}))


if __name__ == '__main__':
    unittest.main()
