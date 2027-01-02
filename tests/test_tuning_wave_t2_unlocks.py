"""Wave T2 L1 regression suite: verify all 9 over-defense unlocks (A5, A6, A9-A13, B1, B2) and Bucket C invariants."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

try:
    import PySide6  # noqa: F401
    _HAS_PYSIDE6 = True
except ImportError:
    _HAS_PYSIDE6 = False

from tests.factories import sha256_bytes, structural_note_fixture
from vwa.formats import acep_adapter, ustx_adapter, vpr_adapter, vprx_adapter
from vwa.formats.edit_bindings import ace_container
from vwa.tuning import tuning_engine, tuning_execution, tuning_project_identity as identity
from vwa.tuning.tuning_timeline import ProjectNotes

Q = 705600000


def _write_svp(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


def _basic_svp(*, version=135, notes=None, track_extra=None, library=None):
    notes = notes if notes is not None else [
        {'onset': 0, 'duration': Q, 'pitch': 60, 'lyrics': '你', 'attributes': {}},
        {'onset': Q, 'duration': Q, 'pitch': 62, 'lyrics': '好', 'attributes': {}},
        {'onset': 2 * Q, 'duration': Q, 'pitch': 64, 'lyrics': '吗', 'attributes': {}},
    ]
    track = {
        'name': 'Lead Vocal',
        'mainGroup': {'uuid': 'main', 'notes': notes, 'parameters': {}},
        'mainRef': {'groupID': 'main', 'blickOffset': 0, 'isInstrumental': False, 'voice': {}},
        'groups': [],
    }
    if track_extra:
        track.update(track_extra)
    return {
        'version': version,
        'time': {'tempo': [{'position': 0, 'bpm': 120}]},
        'library': library or [],
        'tracks': [track],
    }


class WaveT2CoreUnlocksTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    # --- A5: Candidate origin & OneDrive/junction parent directory ---
    def test_a5_parent_reparse_point_allowed_and_preset_plan_unblocked(self):
        folder = self.root / 'OneDriveFolder'
        folder.mkdir()
        candidate = folder / 'song.svp'
        raw = b'{"version":135}\x00'
        candidate.write_bytes(raw)
        sidecar = Path(str(candidate) + '.tuning.json')
        sidecar.write_text(json.dumps({
            'schema': 1,
            'kind': 'vwa.tuning-result',
            'source_sha256': 'a' * 64,
            'output_sha256': sha256_bytes(raw),
            'receipt_verified': True,
        }), encoding='utf-8')

        native_parent = os.path.normcase(identity._native(str(folder)))
        real_lstat = os.lstat

        def fake_lstat(p):
            if os.path.normcase(os.fspath(p)) == native_parent:
                st = real_lstat(p)
                return SimpleNamespace(st_mode=st.st_mode, st_file_attributes=0x400)
            return real_lstat(p)

        with patch.object(identity.os, 'lstat', side_effect=fake_lstat):
            origin = identity.inspect_candidate_origin({'path': str(candidate), 'sha256': sha256_bytes(raw)})
        self.assertIsNotNone(origin)
        self.assertTrue(origin['verified'])
        self.assertEqual(origin['kind'], 'tuning')

        # Bucket C: NUL byte path still rejected cleanly.
        self.assertIsNone(identity.inspect_candidate_origin({'path': str(candidate) + '\x00', 'sha256': sha256_bytes(raw)}))

        # Preset plan with candidate_origin no longer blocks on missing confirm_candidate_baseline.
        doc = tuning_execution.make_document({'performance_style': 'gentle'}, 'Test Preset')
        proj = {
            'path': str(candidate),
            'sha256': sha256_bytes(raw),
            'candidate_origin': origin,
            'tracks': [{'track_index': 0, 'instrumental': False}],
        }
        plan = tuning_execution.plan_application(doc, proj, {'vocal_tracks': [0]})
        self.assertEqual(plan['missing'], [])
        self.assertIsNotNone(plan['options'])

    # --- A6: QML non-blocking draft recovery banner ---
    def test_a6_qml_uses_non_blocking_recovery_banner_instead_of_dialog(self):
        qml = (ROOT / 'src/quick_ui/TuningPage.qml').read_text(encoding='utf-8')
        self.assertNotIn('tuningDraftReviewDialog', qml)
        self.assertIn('tuningDraftRecoveryBanner', qml)
        self.assertIn('已恢复上次自动保存', qml)
        self.assertIn('还原到磁盘原文件', qml)
        self.assertLessEqual(len(qml.splitlines()), 600)

    # --- A9: Default allow_curve_edits=True, slurs/breaths, pitchOffset, reorder, auto-trim, last note ---
    def test_a9_default_unlocks_slurs_breaths_pitchoffset_reorder_autotrim_and_last_note(self):
        # 1. Slurs ('-', '+') and breath ('br') + note preceding slur are movable/resizable/deletable.
        svp = _basic_svp(notes=[
            {'onset': 0, 'duration': Q, 'pitch': 60, 'lyrics': '你', 'attributes': {}},
            {'onset': Q, 'duration': Q, 'pitch': 62, 'lyrics': '-', 'attributes': {}},
            {'onset': 2 * Q, 'duration': Q, 'pitch': 64, 'lyrics': 'br', 'attributes': {}},
        ])
        path = _write_svp(self.root / 'slurs.svp', svp)
        proj = ProjectNotes.load(path)
        self.assertTrue(proj.score_editor.allow_curve_edits)
        self.assertFalse(ProjectNotes.load(path, allow_curve_edits=False).score_editor.allow_curve_edits)
        n0, n1, n2 = list(proj.notes)
        for nid in (n0, n1, n2):
            self.assertEqual(proj.notes[nid]['timingReason'], '')
            self.assertEqual(proj.notes[nid]['pitchReason'], '')
        # Deleting slur and breath succeeds.
        after_del = proj.with_note_edits([{'note_id': n1, 'deleted': True}, {'note_id': n2, 'deleted': True}])
        self.assertEqual(list(after_del.notes), [n0])
        # Deleting the last singing note succeeds by default.
        emptied = proj.with_note_edits([
            {'note_id': n0, 'deleted': True},
            {'note_id': n1, 'deleted': True},
            {'note_id': n2, 'deleted': True},
        ])
        self.assertEqual(len(emptied.notes), 0)

        # 2. Moving a note past an adjacent note's onset re-sorts cleanly; overlaps auto-trim.
        svp2 = _basic_svp(notes=[
            {'onset': 0, 'duration': Q, 'pitch': 60, 'lyrics': 'a', 'attributes': {}},
            {'onset': Q, 'duration': Q, 'pitch': 62, 'lyrics': 'b', 'attributes': {}},
        ])
        p2 = ProjectNotes.load(_write_svp(self.root / 'reorder.svp', svp2))
        a_id, b_id = list(p2.notes)
        # Move note A past note B to onset=3*Q.
        moved_edits = [{'note_id': a_id, 'onset': 3 * Q}]
        out_data, _ = p2.score_editor.materialize(p2.snapshot.data, moved_edits)
        self.assertEqual([n['lyrics'] for n in out_data['tracks'][0]['mainGroup']['notes']], ['b', 'a'])
        self.assertEqual([n['onset'] for n in out_data['tracks'][0]['mainGroup']['notes']], [Q, 3 * Q])
        # Auto-trim overlapping move (move note A to onset=Q//2 overlapping B at Q).
        trim_proj = p2.with_note_edits([{'note_id': a_id, 'onset': Q // 2}])
        self.assertLessEqual(trim_proj.notes[a_id]['end'], trim_proj.notes[b_id]['start'] + 1e-6)

        # 3. SVP placement with pitchOffset != 0 translates display <-> native pitch cleanly.
        grp = {'uuid': 'g1', 'notes': [
            {'onset': 0, 'duration': Q, 'pitch': 60, 'lyrics': '唱', 'attributes': {}},
        ], 'parameters': {}}
        transposed_svp = {
            'version': 196,
            'time': {'tempo': [{'position': 0, 'bpm': 120}]},
            'library': [grp],
            'tracks': [{
                'name': 'Lead',
                'mainGroup': {'uuid': 'empty', 'notes': [], 'parameters': {}},
                'mainRef': {'groupID': 'empty', 'isInstrumental': False},
                'groups': [{'groupID': 'g1', 'blickOffset': 0, 'pitchOffset': 3,
                            'blickAbsoluteBegin': 0, 'blickAbsoluteEnd': -1, 'mute': False}],
            }],
        }
        tp = ProjectNotes.load(_write_svp(self.root / 'transposed.svp', transposed_svp))
        tid = next(iter(tp.notes))
        self.assertEqual(tp.notes[tid]['pitch'], 63)  # 60 + 3
        self.assertEqual(tp.notes[tid]['pitchReason'], '')
        out_tp, _ = tp.score_editor.materialize(tp.snapshot.data, [{'note_id': tid, 'pitch': 67}])
        # Native pitch written back must be 67 - 3 = 64.
        self.assertEqual(out_tp['library'][0]['notes'][0]['pitch'], 64)

        # 4. VPR note with phonemePositions does not set structural_reason = TIMING when allow_curve_edits=True.
        vpr_path = structural_note_fixture(self.root / 'phones.vpr', 'vpr')
        vpr_data = vpr_adapter.read(vpr_path)
        vpr_data['tracks'][0]['parts'][0]['notes'][0]['phonemePositions'] = [{'pos': 0}, {'pos': 120}]
        from zipfile import ZipFile
        with ZipFile(vpr_path, 'w') as zf:
            zf.writestr(vpr_adapter.SEQUENCE, json.dumps(vpr_data))
        vpr_proj = ProjectNotes.load(vpr_path)
        first_vpr = next(iter(vpr_proj.notes))
        self.assertEqual(vpr_proj.score_editor.targets[first_vpr].structural_reason, '')

    # --- A10: No whole-track / whole-clip read-only cascades in format adapters ---
    def test_a10_ustx_version_graph_and_overlap_do_not_lock_track(self):
        doc = {
            'ustx_version': '0.11',
            'resolution': 480,
            'tempos': [{'position': 0, 'bpm': 120}],
            'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
            'expression_graphs': [{'name': 'custom'}],
            'tracks': [{'track_name': 'Vocal', 'expression_graph': {'x': 1}}],
            'voice_parts': [{
                'track_no': 0, 'position': 0, 'duration': 2400,
                'notes': [
                    {'position': 0, 'duration': 600, 'tone': 60, 'lyric': 'a'},
                    {'position': 480, 'duration': 480, 'tone': 62, 'lyric': 'i'},
                    {'position': 1440, 'duration': 480, 'tone': 64, 'lyric': 'u'},
                ],
                'curves': [],
            }],
            'wave_parts': [],
        }
        layout = ustx_adapter.Layout(doc)
        self.assertTrue(layout.tracks[0].writable, layout.tracks[0].issues)
        # Legacy 0.5 remains read-only.
        legacy = deepcopy(doc)
        legacy['ustx_version'] = '0.5'
        self.assertFalse(ustx_adapter.Layout(legacy).tracks[0].writable)

    def test_a10_svp_rap_note_protects_only_rap_note(self):
        svp = _basic_svp(version=196, notes=[
            {'onset': 0, 'duration': Q, 'pitch': 60, 'lyrics': '唱', 'attributes': {}},
            {'onset': Q, 'duration': Q, 'pitch': 62, 'lyrics': 'yo', 'musicalType': 'rap', 'attributes': {}},
            {'onset': 2 * Q, 'duration': Q, 'pitch': 64, 'lyrics': '歌', 'attributes': {}},
        ])
        proj = ProjectNotes.load(_write_svp(self.root / 'rap.svp', svp))
        track_id = next(iter(proj.tracks))
        self.assertTrue(proj.tracks[track_id]['editable'])
        n0, n1, n2 = proj.visible([track_id], 0, 10)
        self.assertFalse(n0.get('readOnlyReason'))
        self.assertIn('说唱', n1.get('readOnlyReason', ''))
        self.assertFalse(n2.get('readOnlyReason'))
        # Editing normal singing note succeeds cleanly.
        edited = proj.with_note_edits([{'note_id': n0['id'], 'pitch': 65}])
        self.assertEqual(edited.notes[n0['id']]['pitch'], 65)

    def test_a10_vpr_vprx_future_major_and_part_boundary(self):
        vpr_path = structural_note_fixture(self.root / 'future.vpr', 'vpr')
        data = vpr_adapter.read(vpr_path)
        data['version'] = {'major': 7, 'minor': 1, 'revision': 0}
        # Make part.duration shorter than last note end.
        data['tracks'][0]['parts'][0]['duration'] = 1000
        layout = vpr_adapter.Layout(data)
        self.assertTrue(layout.tracks[0].writable, layout.tracks[0].issues)
        self.assertEqual(layout.tracks[0].note_count, 3)

        vprx_data = deepcopy(data)
        vprx_data['version'] = {'major': 8, 'minor': 0, 'revision': 0}
        vprx_layout = vprx_adapter.Layout(vprx_data)
        self.assertTrue(vprx_layout.tracks[0].writable, vprx_layout.tracks[0].issues)

    def test_a10_acep_revision_overlap_anchor_and_cbor_safety(self):
        acep = {
            'container': 'acep-plain',
            'project': {
                'version': 9,
                'versionRevision': 2,
                'tempos': [{'position': 0, 'bpm': 120}],
                'tracks': [{
                    'type': 'sing',
                    'name': 'ACE Lead',
                    'patterns': [{
                        'pos': 0, 'clipPos': 0, 'clipDur': 4800, 'dur': 4800,
                        'notes': [
                            {'pos': 0, 'dur': 600, 'pitch': 60, 'lyric': 'a'},
                            {'pos': 480, 'dur': 480, 'pitch': 62, 'lyric': 'b'},
                            {'pos': 1440, 'dur': 480, 'pitch': 64, 'lyric': 'c'},
                        ],
                        'parameters': {
                            'pitchDelta': [
                                {'type': 'anchor', 'points': [0, 60.0, 240, 60.5]},
                                {'type': 'data', 'offset': 1440, 'values': [0.1, 0.2]},
                            ],
                        },
                    }],
                }],
            },
        }
        layout = acep_adapter._Layout(acep, True)
        self.assertTrue(layout.tracks[0].writable, layout.tracks[0].issues)
        self.assertEqual(ace_container(acep, 'acep')[1], True)

        # Bucket C: ACEP2 CBOR remains strictly read-only.
        acep2 = {'container': 'acep2', 'project': acep['project']}
        self.assertFalse(acep_adapter._Layout(acep2, True).tracks[0].writable)
        self.assertEqual(ace_container(acep2, 'acep')[1], False)

    # --- A11: SynthV voice/note offsets do not crash Reference mode ---
    def test_a11_reference_offsets_do_not_crash(self):
        svp = _basic_svp(notes=[
            {'onset': 0, 'duration': Q, 'pitch': 60, 'lyrics': '你', 'attributes': {'paramLoudness': 0.5}},
        ])
        svp['tracks'][0]['mainRef']['voice'] = {'paramLoudness': 0.3, 'paramTension': 0.2}
        wav = self.root / 'ref.wav'
        wav.write_bytes(b'RIFF\x24\x00\x00\x00WAVEfmt ')
        opts = {
            'expression_mode': 'reference',
            'track_indices': [0],
            'reference_dynamics': True,
            'reference_tension': True,
            'reference_sources': [{'track_index': 0, 'voice': 'lead', 'path': str(wav)}],
            'expression_density': 'original',
        }
        def fake_apply(view, sources, strength, cancel, **kwargs):
            out = deepcopy(view)
            out['tracks'][0]['mainGroup']['parameters']['loudness'] = {'mode': 'linear', 'points': [0, -1.0, Q, 0.0]}
            return out, {'status': 'applied', 'mode': 'reference', 'tracks': [{}]}
        with patch('vwa.tuning.vocal_expression.apply_project', side_effect=fake_apply):
            out, report = tuning_engine.process_project(svp, opts)
        self.assertEqual(report['status'], 'applied')
        self.assertEqual(out['tracks'][0]['mainRef']['voice']['paramLoudness'], 0.3)

    # --- A12: Style regions follow note edits & fluid lyric batch selection ---
    def test_a12_rebase_regions_and_fluid_lyric_selection(self):
        svp = _basic_svp()
        proj = ProjectNotes.load(_write_svp(self.root / 'a12.svp', svp))
        track_id = next(iter(proj.tracks))
        n0, n1, n2 = list(proj.notes)

        # Partial time span slicing through middle of notes includes all overlapping notes.
        notes, _ = proj._batch_scope_notes(track_id, 0.25, 0.75)
        self.assertEqual([n['id'] for n in notes], [n0, n1])

        # Moving a note out of a style region expands/recomputes region cleanly instead of crashing.
        region = proj.region(track_id, 0.0, 0.5, {'preset': 'gentle', 'strength': 0.6, 'pitch': False})
        moved = proj.with_note_edits([{'note_id': n0, 'onset': 4 * Q}])
        rebased = moved.rebase_regions(proj, [region])
        self.assertEqual(len(rebased), 1)
        self.assertAlmostEqual(rebased[0]['recipe']['start'], 2.0, places=3)

        # Deleting all notes in a region drops that region cleanly instead of crashing.
        deleted = proj.with_note_edits([{'note_id': n0, 'deleted': True}])
        self.assertEqual(deleted.rebase_regions(proj, [region]), [])

    # --- A13: Multi-track view allows active-track editing (QML check) ---
    def test_a13_qml_timeline_allows_score_editing_in_multi_mode(self):
        qml = (ROOT / 'src/quick_ui/TuningTimeline.qml').read_text(encoding='utf-8')
        self.assertIn('readonly property bool scoreEditable: hasSource && !view.busy && view.scoreEditReason === ""', qml)
        self.assertIn('readonly property string pitchTool: !view.busy ? String(view.pitchTool || "") : ""', qml)

    # --- B2: VOCALOID heteronyms default to primary reading ---
    def test_b2_vocaloid_heteronym_defaults_to_primary_reading(self):
        from vwa.app.vwa_paths import export_runtime_dir
        if export_runtime_dir(ROOT, required='pypinyin/__init__.py') is None:
            self.skipTest('export runtime (pypinyin) not present')
        readings = vpr_adapter.chinese_score_readings('行')
        self.assertGreater(len(readings), 1)
        phoneme = vpr_adapter.score_phoneme(4, '行')
        self.assertIsNotNone(phoneme)
        self.assertTrue(bool(phoneme.strip()))


@unittest.skipUnless(_HAS_PYSIDE6, 'Requires PySide6')
class WaveT2QtControllerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtGui import QGuiApplication
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        self.app = QGuiApplication.instance() or QCoreApplication.instance() or QGuiApplication([])
        from vwa.ui.quick_tuning import QuickTuning
        from vwa.ui.quick_work import WorkerLane
        self.lane = WorkerLane(None, 'test-t2')
        self.panel = QuickTuning(None, self.lane, root=self.root / 'data')
        self.addCleanup(self.panel.close)

    def _wait_idle(self):
        from PySide6.QtCore import QCoreApplication
        import time
        deadline = time.monotonic() + 8.0
        while self.lane.kind and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.01)
        QCoreApplication.processEvents()

    def test_a5_a6_a13_b1_b2_qt_controller_unlocks(self):
        # 1. A5: Opening a project with .tuning.json candidate sidecar does NOT block editing or canFreeze.
        svp_path = _write_svp(self.root / 'cand.svp', _basic_svp())
        raw = svp_path.read_bytes()
        Path(str(svp_path) + '.tuning.json').write_text(json.dumps({
            'schema': 1, 'kind': 'vwa.tuning-result',
            'source_sha256': 'b' * 64, 'output_sha256': sha256_bytes(raw), 'receipt_verified': True,
        }), encoding='utf-8')
        self.panel._load(str(svp_path))
        self._wait_idle()
        self.assertIsNotNone(self.panel._origin)
        self.assertEqual(self.panel._editor_block(), '')
        self.assertTrue(self.panel.view['canFreeze'])
        self.panel._execution()  # Must not raise.

        # 2. A13: Switching to multi-track mode keeps active track editable.
        self.panel._studio_active = False
        self.panel.setMode('multi')
        self.assertEqual(self.panel._mode, 'multi')
        self.assertEqual(self.panel._editor_block(), '')
        first_id = next(iter(self.panel.project.notes))
        self.assertTrue(self.panel.editNoteLyric(first_id, '春'))
        self.assertEqual(self.panel.project.notes[first_id]['lyric'], '春')

        # 3. A6: Preset binding does not block editing or undo; auto-detaches _preset.
        doc = tuning_execution.make_document({'performance_style': 'gentle'}, 'P')
        self.panel._preset = self.panel._bound(doc, None)
        self.assertEqual(self.panel._editor_block(), '')
        self.panel.undoRegions()
        self.assertIsNone(self.panel._preset)

        # 4. A6: Crash-recovery draft auto-restores silently without blocking editing, and can revert to disk.
        self.assertTrue(self.panel.editNoteLyric(first_id, '夏'))
        self.assertTrue(self.panel._flush_draft())
        # Simulate crash: marker stays on disk, fresh reload with cleared _owned_recovery_marker.
        self.panel._owned_recovery_marker = None
        self.panel._load(str(svp_path))
        self._wait_idle()
        self.assertFalse(self.panel._editing_blocked)
        self.assertEqual(self.panel.project.notes[first_id]['lyric'], '夏')
        self.assertTrue(bool(self.panel.editStatus['draftReview']))
        self.panel.resolveDraftRecovery(False)  # Revert to disk file.
        self.assertEqual(self.panel.project.notes[first_id]['lyric'], '你')
        self.assertEqual(self.panel.editStatus['draftReview'], {})

        # 5. B1: Editing a shared SVP library group auto-detaches in one undoable step.
        shared_grp = {'uuid': 'shared1', 'notes': [
            {'onset': 0, 'duration': Q, 'pitch': 60, 'lyrics': 'a', 'attributes': {}},
        ], 'parameters': {}}
        shared_svp = {
            'version': 196,
            'time': {'tempo': [{'position': 0, 'bpm': 120}]},
            'library': [shared_grp],
            'tracks': [{
                'name': 'Lead',
                'mainGroup': {'uuid': 'e', 'notes': [], 'parameters': {}},
                'mainRef': {'groupID': 'e', 'isInstrumental': False},
                'groups': [
                    {'groupID': 'shared1', 'blickOffset': 0, 'pitchOffset': 0, 'blickAbsoluteBegin': 0, 'blickAbsoluteEnd': -1, 'mute': False},
                    {'groupID': 'shared1', 'blickOffset': 2 * Q, 'pitchOffset': 0, 'blickAbsoluteBegin': 0, 'blickAbsoluteEnd': -1, 'mute': False},
                ],
            }],
        }
        shared_path = _write_svp(self.root / 'shared.svp', shared_svp)
        self.panel._load(str(shared_path))
        self._wait_idle()
        sid = next(iter(self.panel.project.score_editor.shared_ids))
        self.assertTrue(self.panel.editNoteLyric(sid, '歌'), self.panel.message)
        self.assertIn('自动独立', self.panel.studioNotice)
        out_shared, _ = self.panel.project.score_editor.materialize(
            self.panel.project.snapshot.data, list(self.panel.project.note_edits))
        self.assertEqual(len(out_shared['library']), 2)
        self.assertEqual(out_shared['library'][0]['notes'][0]['lyrics'], 'a')
        self.assertEqual(out_shared['library'][1]['notes'][0]['lyrics'], '歌')
        self.panel.undoRegions()
        self.assertFalse(self.panel.project.note_edits)

        # 6. B2: Partial lyric batch apply succeeds when some notes are explicitly locked.
        locked_svp = _basic_svp(notes=[
            {'onset': 0, 'duration': Q, 'pitch': 60, 'lyrics': '一', 'locked': True, 'attributes': {}},
            {'onset': Q, 'duration': Q, 'pitch': 62, 'lyrics': '二', 'attributes': {}},
            {'onset': 2 * Q, 'duration': Q, 'pitch': 64, 'lyrics': '三', 'attributes': {}},
        ])
        locked_path = _write_svp(self.root / 'locked.svp', locked_svp)
        self.panel._load(str(locked_path))
        self._wait_idle()
        batch = self.panel.previewLyricBatch('甲乙丙', 'zh')
        self.assertGreater(batch['blocked'], 0)
        self.assertEqual(batch['changes'], 2)
        self.assertTrue(batch['canApply'])
        self.assertTrue(self.panel.applyLyricBatch())
        n_ids = list(self.panel.project.notes)
        self.assertEqual(self.panel.project.notes[n_ids[0]]['lyric'], '一')  # Locked note preserved
        self.assertEqual(self.panel.project.notes[n_ids[1]]['lyric'], '乙')
        self.assertEqual(self.panel.project.notes[n_ids[2]]['lyric'], '丙')


if __name__ == '__main__':
    unittest.main()
