"""Wave T1 regression tests for bidirectional tuning sync (A1, A2, A3, A7, B8, B10)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT / 'src'), str(ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)
for candidate in (os.environ.get('VWA_TEST_QT6_ROOT'), ROOT / 'runtime/qt6',
                  ROOT.parent / 'preview/vwa/runtime/qt6'):
    if candidate and Path(candidate).is_dir() and str(candidate) not in sys.path:
        sys.path.append(str(candidate))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ['BVWA_TESTING'] = '1'
os.environ['VWA_TESTING'] = '1'

try:
    import PySide6  # noqa: F401
    _HAS_PYSIDE6 = True
except ImportError:
    _HAS_PYSIDE6 = False

from tests.factories import structural_note_fixture as fixture
from vwa.app.common import file_hash
from vwa.formats import project_io
from vwa.tuning import tuning_engine as engine
from vwa.tuning.tuning_execution import editor_options
from vwa.tuning import tuning_workflow as workflow
from vwa.tuning.tuning_timeline import ProjectNotes, TuningState


def _write_test_vocal_wav(path: Path, duration: float = 2.5, sr: int = 22050) -> None:
    """Write a short dynamic vocal-like WAV so vocal_expression.analyze produces non-flat curves."""
    import wave

    t = np.arange(int(duration * sr), dtype=np.float64) / sr
    env = 0.25 + 0.55 * (0.5 + 0.5 * np.sin(2.0 * np.pi * 1.4 * t))
    sig = env * (0.7 * np.sin(2.0 * np.pi * 261.63 * t) + 0.3 * np.sin(2.0 * np.pi * 523.25 * t))
    pcm = np.clip(sig * 32767.0, -32768, 32767).astype('<i2')
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class BidirectionalSyncCoreTests(unittest.TestCase):
    """Pure Python L0 tests covering A1, A3, A7, and B8 without requiring Qt."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        project_io.clear_source_cache()

    def test_a1_inplace_save_creates_rolling_backup_and_prunes_and_guards_conflict(self):
        src = fixture(self.root / 'song.ustx', 'ustx')
        original_bytes = src.read_bytes()
        project = ProjectNotes.load(src, allow_curve_edits=True)
        first_id = next(iter(project.notes))

        # Copy mode (allow_inplace=False default) still rejects overwriting source.
        edits = project.score_editor.update(project.note_edits, first_id, {'pitch': 65})
        with self.assertRaisesRegex(ValueError, '新工程文件名'):
            workflow.export_current_project(src, project.sha256, {'note_edits': edits, 'allow_curve_edits': True}, src, {})

        # In-place save with rolling backup cap (max_backups=3) across 5 sequential saves.
        for step in range(5):
            cur = ProjectNotes.load(src, allow_curve_edits=True)
            note_id = next(iter(cur.notes))
            step_edits = cur.score_editor.update(cur.note_edits, note_id, {'pitch': 62 + step})
            saved = workflow.export_current_project(
                src, cur.sha256, {'note_edits': step_edits, 'allow_curve_edits': True},
                src, {}, allow_inplace=True, max_backups=3,
            )
            self.assertEqual(Path(saved).resolve(), src.resolve())
            if step == 0:
                backups_first = sorted((src.parent / '.vwa-backups').glob('song-*.ustx'))
                self.assertEqual(len(backups_first), 1)
                self.assertEqual(backups_first[0].read_bytes(), original_bytes)

        backups = sorted((src.parent / '.vwa-backups').glob('song-*.ustx'))
        self.assertEqual(len(backups), 3)
        final_proj = ProjectNotes.load(src, allow_curve_edits=True)
        self.assertEqual(next(iter(final_proj.notes.values()))['pitch'], 66)

        # Conflict guard: stale expected_sha refuses to overwrite external disk edits.
        stale_sha = final_proj.sha256
        external_text = src.read_text(encoding='utf-8') + '\n# edited externally\n'
        src.write_text(external_text, encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '原工程已更改'):
            workflow.export_current_project(
                src, stale_sha, {'note_edits': [], 'allow_curve_edits': True},
                src, {}, allow_inplace=True,
            )
        self.assertEqual(src.read_text(encoding='utf-8'), external_text)

    def test_a3_reference_mode_succeeds_after_external_edit_and_missing_base_preserving_metadata(self):
        job = self.root / 'job'
        (job / 'exports/base').mkdir(parents=True)
        (job / 'audio').mkdir(parents=True)
        (job / 'request.json').write_text('{}', encoding='utf-8')
        vocal = job / 'audio/lead.wav'
        _write_test_vocal_wav(vocal)

        source = fixture(job / 'exports/voices.ustx', 'ustx')
        base = job / 'exports/base/voices.ustx'
        base.write_bytes(source.read_bytes())
        orig_sha = file_hash(source)
        base_sha = file_hash(base)

        (job / 'exports/report.json').write_text(json.dumps({
            'reference_handoff': {
                'expression_tier': 'full_reference',
                'dynamics_strength': 0.7,
                'base_outputs': {'ustx': 'exports/base/voices.ustx'},
                'tracks': [{
                    'track_index': 0, 'voice': 'lead',
                    'audio_path': 'audio/lead.wav',
                    'applied_controls': ['dynamics'],
                }],
            },
        }), encoding='utf-8')
        (job / 'exports/receipts.json').write_text(json.dumps({
            'exports/voices.ustx': {
                'sha256': orig_sha,
                'base_output': 'exports/base/voices.ustx',
                'native_reference_changes': [
                    {'track_index': 0, 'group_placement': 'part_0', 'parameter': 'dyn'},
                ],
            },
            'exports/base/voices.ustx': {'kind': 'clean_base', 'sha256': base_sha},
        }), encoding='utf-8')

        # Simulate OpenUtau changing singer & phonemizer and saving exports/voices.ustx.
        doc = project_io.read_source(source).data
        doc['tracks'][0]['singer'] = 'Kasane Teto'
        doc['tracks'][0]['phonemizer'] = 'OpenUtau.Core.DiffSinger.DiffSingerPhonemizer'
        doc['voice_parts'][0].setdefault('curves', []).append({
            'abbr': 'dyn', 'xs': [0, 480], 'ys': [20, 40],
        })
        from vwa.formats.ustx_adapter import encode as encode_ustx
        source.write_bytes(encode_ustx(doc, source.read_bytes()))
        project_io.clear_source_cache()

        handoff = workflow.prepared_reference_handoff(job, source, [0])
        self.assertTrue(handoff['external_modified'])
        self.assertFalse(handoff['base_verified'])

        options = engine.settings({
            'expression_mode': 'reference',
            'track_indices': [0],
            'reference_dynamics': True,
            'reference_tension': False,
            'reference_breathiness': False,
            'reference_voicing': False,
            'dynamics_strength': 0.8,
            'reference_sources': [{'track_index': 0, 'voice': 'lead', 'path': str(vocal)}],
        })
        out1 = job / 'exports/out_ext.ustx'
        workflow.export_current_project(
            source, file_hash(source), options, out1, {'loudness': 0.8}, job=job,
        )
        self.assertTrue(out1.is_file())
        out1_doc = project_io.read_source(out1).data
        self.assertEqual(out1_doc['tracks'][0]['singer'], 'Kasane Teto')
        self.assertEqual(out1_doc['tracks'][0]['phonemizer'], 'OpenUtau.Core.DiffSinger.DiffSingerPhonemizer')
        dyn_curves = [c for c in out1_doc['voice_parts'][0].get('curves', []) if c.get('abbr') == 'dyn']
        self.assertTrue(dyn_curves and dyn_curves[0]['xs'])

        # Also succeeds when exports/base is completely missing.
        base.unlink()
        out2 = job / 'exports/out_nobase.ustx'
        workflow.export_current_project(
            source, file_hash(source), options, out2, {'loudness': 0.8}, job=job,
        )
        out2_doc = project_io.read_source(out2).data
        self.assertEqual(out2_doc['tracks'][0]['singer'], 'Kasane Teto')
        self.assertEqual(out2_doc['tracks'][0]['phonemizer'], 'OpenUtau.Core.DiffSinger.DiffSingerPhonemizer')

    def test_a7_tuning_state_preserves_style_regions_and_amounts_across_sha_change(self):
        src = fixture(self.root / 'standalone.ustx', 'ustx')
        project = ProjectNotes.load(src, allow_curve_edits=True)
        track = project.editable[0]
        region = project.region(
            track, project.minimum, project.maximum,
            {'preset': 'gentle', 'strength': 0.75, 'pitch': True},
        )
        self.assertIsNotNone(region)
        first_id = next(iter(project.notes))
        edits = project.score_editor.update(project.note_edits, first_id, {'pitch': 65})

        state_root = self.root / 'app_data'
        store = TuningState(state_root)
        draft_doc = {
            'schema_version': 2,
            'input_sha256': project.sha256,
            'regions': [region],
            'options': editor_options({'note_edits': edits, 'allow_curve_edits': True, 'performance_style': 'gentle'}),
            'studio': {
                'amounts': {'loudness': 0.85, 'tension': 0.4, 'breathiness': 0.3, 'voicing': 0.9},
                'muted_regions': [region['id']],
            },
        }
        store.write(project, draft_doc, source=src)

        # Simulate external OpenUtau save changing singer + note lyric (new SHA-256).
        doc = project_io.read_source(src).data
        doc['tracks'][0]['singer'] = 'Teto SV'
        doc['voice_parts'][0]['notes'][0]['lyric'] = 'la'
        from vwa.formats.ustx_adapter import encode as encode_ustx
        src.write_bytes(encode_ustx(doc, src.read_bytes()))
        project_io.clear_source_cache()

        reloaded = ProjectNotes.load(src, allow_curve_edits=True)
        self.assertNotEqual(reloaded.sha256, project.sha256)
        restored = store.read(reloaded, source=src)
        self.assertTrue(restored['exists'])
        self.assertEqual(restored['data']['input_sha256'], reloaded.sha256)
        self.assertEqual(len(restored['data']['regions']), 1)
        self.assertEqual(restored['data']['regions'][0]['recipe']['preset'], 'gentle')
        reloaded.verify_regions(restored['data']['regions'])
        self.assertEqual(restored['data']['studio']['amounts']['loudness'], 0.85)
        self.assertEqual(restored['data']['studio']['amounts']['tension'], 0.4)
        self.assertEqual(restored['data']['studio']['muted_regions'], [restored['data']['regions'][0]['id']])
        # Stale note-ID edits from old SHA must NOT be carried over.
        self.assertEqual(restored['data']['options'].get('note_edits', []), [])

        # Verify song-directory (project.vwa.json) path also carries over across SHA changes.
        job_dir = self.root / 'song_job'
        (job_dir / 'exports').mkdir(parents=True)
        (job_dir / 'request.json').write_text('{}', encoding='utf-8')
        job_src = fixture(job_dir / 'exports/voices.ustx', 'ustx')
        job_proj = ProjectNotes.load(job_src, allow_curve_edits=True)
        job_region = job_proj.region(
            job_proj.editable[0], job_proj.minimum, job_proj.maximum,
            {'preset': 'bold', 'strength': 0.8, 'pitch': True},
        )
        store.write(job_proj, {
            'schema_version': 2,
            'input_sha256': job_proj.sha256,
            'regions': [job_region],
            'options': engine.settings({}),
            'studio': {'amounts': {'loudness': 0.72, 'tension': 0.5, 'breathiness': 0.6}, 'muted_regions': []},
        }, job=str(job_dir), source=job_src)

        jdoc = project_io.read_source(job_src).data
        jdoc['tracks'][0]['singer'] = 'External Singer'
        job_src.write_bytes(encode_ustx(jdoc, job_src.read_bytes()))
        project_io.clear_source_cache()
        job_reloaded = ProjectNotes.load(job_src, allow_curve_edits=True)
        job_restored = store.read(job_reloaded, job=str(job_dir), source=job_src)
        self.assertTrue(job_restored['exists'])
        self.assertEqual(len(job_restored['data']['regions']), 1)
        self.assertEqual(job_restored['data']['regions'][0]['recipe']['preset'], 'bold')
        self.assertEqual(job_restored['data']['studio']['amounts']['loudness'], 0.72)

    def test_b8_read_stable_source_retries_on_transient_errors_with_backoff(self):
        src = fixture(self.root / 'retry.svp', 'svp')
        real_raw = project_io._raw
        real_stat = project_io._stat

        # Case 1: Transient PermissionError x2 then success.
        sleeps = []
        calls = {'n': 0}

        def flaky_raw(path):
            calls['n'] += 1
            if calls['n'] <= 2:
                raise PermissionError('locked by external DAW')
            return real_raw(path)

        project_io.clear_source_cache()
        with patch.object(project_io.time, 'sleep', side_effect=sleeps.append), \
                patch.object(project_io, '_raw', side_effect=flaky_raw):
            snap = project_io.read_source(src)
        self.assertEqual(snap.format, 'svp')
        self.assertEqual(sleeps, [0.08, 0.16])

        # Case 2: Transient truncated parse ValueError x1 then success.
        sleeps.clear()
        calls['n'] = 0

        def truncated_once_raw(path):
            calls['n'] += 1
            if calls['n'] == 1:
                return b'{"version": 135, "trun'
            return real_raw(path)

        project_io.clear_source_cache()
        with patch.object(project_io.time, 'sleep', side_effect=sleeps.append), \
                patch.object(project_io, '_raw', side_effect=truncated_once_raw):
            snap = project_io.read_source(src)
        self.assertEqual(snap.format, 'svp')
        self.assertEqual(sleeps, [0.08])

        # Case 3: Stat changes mid-read once, then stabilizes on retry.
        sleeps.clear()
        stat_calls = {'n': 0}

        class _FakeStat:
            def __init__(self, base, mtime_ns):
                self.st_mtime_ns = mtime_ns
                self.st_size = base.st_size
                self.st_ctime_ns = base.st_ctime_ns
                self.st_dev = base.st_dev
                self.st_ino = base.st_ino

        def drifting_stat(path):
            stat_calls['n'] += 1
            info = real_stat(path)
            # First call (in read_source) sees mtime 1; verification call sees mtime 2; retries stabilize at 2.
            return _FakeStat(info, 1 if stat_calls['n'] == 1 else 2)

        project_io.clear_source_cache()
        with patch.object(project_io.time, 'sleep', side_effect=sleeps.append), \
                patch.object(project_io, '_stat', side_effect=drifting_stat):
            snap = project_io.read_source(src)
        self.assertEqual(snap.format, 'svp')
        self.assertEqual(sleeps, [0.08])

        # Case 4: Exhausting 3 retries raises the error after (0.08, 0.16, 0.32).
        sleeps.clear()
        project_io.clear_source_cache()
        with patch.object(project_io.time, 'sleep', side_effect=sleeps.append), \
                patch.object(project_io, '_raw', side_effect=PermissionError('still locked')):
            with self.assertRaises(PermissionError):
                project_io.read_source(src)
        self.assertEqual(sleeps, [0.08, 0.16, 0.32])


@unittest.skipUnless(_HAS_PYSIDE6, 'Requires PySide6')
class BidirectionalSyncQtTests(unittest.TestCase):
    """Qt controller tests covering A1, A2, A3, A7, and B10."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        project_io.clear_source_cache()

    @staticmethod
    def _wait_for(app, predicate, timeout=20.0):
        from time import monotonic, sleep
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            app.processEvents()
            if predicate():
                return
            sleep(0.02)
        raise AssertionError('Timed out waiting for async UI state')

    def _make_tuning(self):
        from PySide6.QtCore import QObject
        from PySide6.QtGui import QGuiApplication
        from vwa.ui.quick_tuning import QuickTuning
        from vwa.ui.quick_work import WorkerLane

        class _ToastParent(QObject):
            def __init__(self):
                super().__init__()
                self.toasts = []

            def pushToast(self, text, kind='info'):
                self.toasts.append((text, kind))

        app = QGuiApplication.instance() or QGuiApplication([])
        parent = _ToastParent()
        worker = WorkerLane(parent, 'tuning')
        tuning = QuickTuning(parent, worker, root=self.root / 'data')
        self.addCleanup(lambda p=parent, t=tuning, w=worker: (t.close(), w.close()))
        return app, parent, tuning

    def test_a1_and_b10_qt_save_inplace_watcher_suppression_conflict_and_flush_failure(self):
        from PySide6.QtCore import QUrl

        app, parent, tuning = self._make_tuning()
        src = fixture(self.root / 'song.ustx', 'ustx')
        tuning.load_song_project(str(src), '')
        self._wait_for(app, lambda: tuning.project is not None and not tuning.worker.kind)

        first_id = next(iter(tuning.project.notes))
        first_note = tuning.project.notes[first_id]
        tuning.editNoteGeometry(first_id, 'move', first_note['start'], 66, False)
        self.assertTrue(tuning.project.has_score_changes)

        # B10: Even if _flush_draft returns False, saveStudioProjectInPlace and exportStudioProject proceed!
        out_copy = self.root / 'song_copy.ustx'
        with patch.object(tuning, '_flush_draft', return_value=False):
            tuning.exportStudioProject(QUrl.fromLocalFile(str(out_copy)))
            self._wait_for(app, lambda: not tuning.worker.kind and out_copy.is_file())
            self.assertEqual(next(iter(ProjectNotes.load(out_copy).notes.values()))['pitch'], 66)

            ok = tuning.saveStudioProjectInPlace()
            self.assertTrue(ok)
            self._wait_for(app, lambda: not tuning.worker.kind and not tuning.project.has_score_changes)

        # Watcher must ignore VWA's own write; snapshot/sha256 refreshed; backup created.
        self.assertFalse(tuning.externalChange)
        self.assertEqual(tuning.project.sha256, file_hash(src))
        self.assertFalse(tuning._dirty)
        self.assertTrue(list((src.parent / '.vwa-backups').glob('song-*.ustx')))
        self.assertEqual(next(iter(ProjectNotes.load(src).notes.values()))['pitch'], 66)

        # B10: exportHostPortablePack also must not fail with draft-flush block.
        pack_dir = self.root / 'pack'
        with patch.object(tuning, '_flush_draft', return_value=False), \
                patch.object(tuning, '_run_host_finalizer', return_value={
                    'host_ready': True, 'file': str(pack_dir / 'song-final.ustx'),
                    'manifest_path': str(pack_dir / 'song-final.host_manifest.json'),
                    'blockers': [], 'warnings': [],
                }):
            self.assertTrue(tuning.exportHostPortablePack(QUrl.fromLocalFile(str(pack_dir))))

        # External conflict guard on saveStudioProjectInPlace.
        parent.toasts.clear()
        ext_doc = project_io.read_source(src).data
        ext_doc['tracks'][0]['singer'] = 'External Edit'
        from vwa.formats.ustx_adapter import encode as encode_ustx
        src.write_bytes(encode_ustx(ext_doc, src.read_bytes()))
        project_io.clear_source_cache()
        self.assertFalse(tuning.saveStudioProjectInPlace())
        self.assertTrue(tuning.externalChange)
        self.assertTrue(any(kind == 'warning' for _, kind in parent.toasts))
        self.assertEqual(project_io.read_source(src).data['tracks'][0]['singer'], 'External Edit')

    def test_a2_handoff_uses_canonical_watched_file_and_deterministic_cross_format(self):
        app, _parent, tuning = self._make_tuning()
        src = fixture(self.root / 'voices.ustx', 'ustx')
        tuning.load_song_project(str(src), '')
        self._wait_for(app, lambda: tuning.project is not None and not tuning.worker.kind)

        opened = []
        with patch('vwa.ui.quick_tuning_phrases.QDesktopServices.openUrl',
                   side_effect=lambda url: (opened.append(Path(url.toLocalFile()).resolve()), True)[1]):
            # Clean same-format handoff opens canonical watched file directly without any -VWA-uuid clone.
            tuning.phrases.handoff('ustx')
            self._wait_for(app, lambda: len(opened) == 1 and not tuning.worker.kind)
            self.assertEqual(opened[0], src.resolve())
            self.assertEqual(list(src.parent.glob('*-VWA-*')), [])

            # With unsaved edits: saves in-place first, then opens the exact canonical watched file.
            first_id = next(iter(tuning.project.notes))
            first_note = tuning.project.notes[first_id]
            tuning.editNoteGeometry(first_id, 'move', first_note['start'], 68, False)
            tuning.phrases.handoff('ustx')
            self._wait_for(app, lambda: len(opened) == 2 and not tuning.worker.kind)
            self.assertEqual(opened[1], src.resolve())
            self.assertEqual(list(src.parent.glob('*-VWA-*')), [])
            self.assertEqual(next(iter(ProjectNotes.load(src).notes.values()))['pitch'], 68)

        # Cross-format handoff to TuneLab uses deterministic <stem>.tlpx (never random hex).
        tlpx_targets = []

        def fake_ensure_tlpx(source_path, dest_path):
            dest = Path(dest_path)
            dest.write_text('{"tlpx": 1}', encoding='utf-8')
            tlpx_targets.append(dest.resolve())
            return dest

        with patch('vwa.formats.tunelab_bridge.ensure_tlpx_project', side_effect=fake_ensure_tlpx), \
                patch('vwa.formats.tunelab_bridge.open_project', return_value={'ok': True}):
            tuning.phrases.handoff('tlpx')
            self._wait_for(app, lambda: len(tlpx_targets) == 1 and not tuning.worker.kind)
            tuning.phrases.handoff('tlpx')
            self._wait_for(app, lambda: len(tlpx_targets) == 2 and not tuning.worker.kind)
        expected_tlpx = src.with_name('voices.tlpx').resolve()
        self.assertEqual(tlpx_targets, [expected_tlpx, expected_tlpx])

    def test_a3_qt_external_edit_keeps_reference_mode_active(self):
        app, _parent, tuning = self._make_tuning()
        job = self.root / 'ref_job'
        (job / 'exports/base').mkdir(parents=True)
        (job / 'audio').mkdir(parents=True)
        (job / 'request.json').write_text('{}', encoding='utf-8')
        vocal = job / 'audio/lead.wav'
        _write_test_vocal_wav(vocal)

        src = fixture(job / 'exports/voices.ustx', 'ustx')
        base = job / 'exports/base/voices.ustx'
        base.write_bytes(src.read_bytes())
        orig_sha = file_hash(src)
        (job / 'exports/report.json').write_text(json.dumps({
            'reference_handoff': {
                'expression_tier': 'full_reference',
                'dynamics_strength': 0.65,
                'base_outputs': {'ustx': 'exports/base/voices.ustx'},
                'tracks': [{'track_index': 0, 'voice': 'lead', 'audio_path': 'audio/lead.wav'}],
            },
        }), encoding='utf-8')
        (job / 'exports/receipts.json').write_text(json.dumps({
            'exports/voices.ustx': {
                'sha256': orig_sha,
                'base_output': 'exports/base/voices.ustx',
                'native_reference_changes': [{'track_index': 0, 'group_placement': 'p', 'parameter': 'dyn'}],
            },
            'exports/base/voices.ustx': {'kind': 'clean_base', 'sha256': file_hash(base)},
        }), encoding='utf-8')

        # External edit breaks old SHA.
        doc = project_io.read_source(src).data
        doc['tracks'][0]['singer'] = 'OpenUtau Singer'
        from vwa.formats.ustx_adapter import encode as encode_ustx
        src.write_bytes(encode_ustx(doc, src.read_bytes()))
        project_io.clear_source_cache()

        with patch.object(tuning, '_measure_reference'), patch.object(tuning, '_schedule_studio_curves'):
            tuning.load_song_project(str(src), str(job))
            self._wait_for(app, lambda: tuning.project is not None and not tuning.worker.kind)
            self.assertFalse(tuning._prepared_reference['base_verified'])
            tuning.setStudioModeKey('reference')
            opts = tuning._studio_options()
            self.assertEqual(opts['expression_mode'], 'reference')
            self.assertEqual(opts['reference_sources'][0]['path'], str(vocal.resolve()))

    def test_a7_qt_auto_reloads_when_clean_and_keeps_banner_when_dirty(self):
        from vwa.formats.ustx_adapter import encode as encode_ustx

        app, parent, tuning = self._make_tuning()
        src = fixture(self.root / 'watch.ustx', 'ustx')
        tuning.load_song_project(str(src), '')
        self._wait_for(app, lambda: tuning.project is not None and not tuning.worker.kind)

        # Persist a style region draft so project is clean (_dirty=False, has_score_changes=False).
        track = tuning.project.editable[0]
        region = tuning.project.region(
            track, tuning.project.minimum, tuning.project.maximum,
            {'preset': 'gentle', 'strength': 0.7, 'pitch': True},
        )
        tuning._regions = [region]
        tuning._dirty = True
        self.assertTrue(tuning._flush_draft())
        self.assertFalse(tuning._has_unsaved_local_edits())

        # External edit triggers debounced transparent auto-reload while preserving style regions!
        old_sha = tuning.project.sha256
        doc = project_io.read_source(src).data
        doc['tracks'][0]['singer'] = 'AutoSynced Singer'
        doc['voice_parts'][0]['notes'][0]['lyric'] = 'synced'
        src.write_bytes(encode_ustx(doc, src.read_bytes()))
        tuning._editor_saved(str(src))
        self._wait_for(app, lambda: tuning.project.sha256 != old_sha and not tuning.worker.kind)
        self.assertFalse(tuning.externalChange)
        self.assertEqual(len(tuning._regions), 1)
        self.assertEqual(tuning._regions[0]['recipe']['preset'], 'gentle')
        self.assertTrue(any('已自动同步外部编辑器改动' in msg for msg, _ in parent.toasts), parent.toasts)

        # When user HAS unsaved local edits, keep externalChange=True instead of discarding edits.
        first_id = next(iter(tuning.project.notes))
        first_note = tuning.project.notes[first_id]
        tuning.editNoteGeometry(first_id, 'move', first_note['start'], 70, False)
        self.assertTrue(tuning._has_unsaved_local_edits())
        doc2 = project_io.read_source(src).data
        doc2['tracks'][0]['singer'] = 'Second External Edit'
        src.write_bytes(encode_ustx(doc2, src.read_bytes()))
        tuning._editor_saved(str(src))
        self._wait_for(app, lambda: tuning.externalChange)
        self.assertTrue(tuning.project.has_score_changes)


if __name__ == '__main__':
    unittest.main()
