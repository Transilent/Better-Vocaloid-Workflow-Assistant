"""Regression tests for VWA 4.0 cross-stage workflow handoffs & wiring fixes (Batch 1)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[1]
if str(APP / 'src') not in sys.path:
    sys.path.insert(0, str(APP / 'src'))
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

os.environ.setdefault('BVWA_TESTING', '1')
os.environ.setdefault('VWA_TESTING', '1')
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

for _qt_dir in (
    os.environ.get('VWA_TEST_QT6_ROOT', ''),
    r'C:\vwa\workspace\preview\vwa\runtime\qt6',
    str(APP / 'runtime/qt6'),
):
    if _qt_dir and Path(_qt_dir).is_dir() and _qt_dir not in sys.path:
        sys.path.insert(0, _qt_dir)

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from vwa.mixdown.mixdown_workspace_state import MixdownWorkspaceState
from vwa.state import draft_recovery
from vwa.state.project_state import read_project, update_project
from vwa.ui.quick_chorus import QuickChorus
from vwa.ui.quick_history import QuickHistory
from vwa.ui.quick_mixdown import QuickMixdown
from vwa.ui.quick_recovery import QuickRecoveryBridge
from vwa.ui.quick_song_workspace import QuickSongWorkspace, _song_files
from vwa.ui.quick_ux_hub import QuickUxHub


def _ensure_qt_app():
    return QGuiApplication.instance() or QGuiApplication([])


def _wait_for_song_file(workspace, name):
    for _ in range(100):
        if any(row['name'] == name for group in workspace.files for row in group['files']):
            return
        QTest.qWait(25)
    raise AssertionError(f'Song file did not appear after refresh: {name}')


def _write_dummy_wav(path: Path, seconds: float = 0.25, sr: int = 16000) -> Path:
    import struct
    import wave

    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(seconds * sr)
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(struct.pack('<' + 'h' * frames, *([0] * frames)))
    return path


class _DummySignalObj(QObject):
    changed = Signal()
    preparationTaskChanged = Signal()
    activityChanged = Signal()


class WorkflowHandoffWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_qt_app()

    def test_chorus_collect_prepared_assets_finds_tuning_stage_score(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'song-a'
            lead = _write_dummy_wav(job / 'audio' / 'lead.wav')
            inst = _write_dummy_wav(job / 'audio' / 'instrumental.wav')
            svp = job / 'exports' / 'lead.svp'
            svp.parent.mkdir(parents=True, exist_ok=True)
            svp.write_text('{}', encoding='utf-8')
            update_project(job, {
                'title': 'Song A',
                'preparation': {
                    'status': 'done',
                    'stems': {'lead': str(lead), 'instrumental': str(inst)},
                    'projects': [str(svp)],
                },
            })
            doc = read_project(job)
            from vwa.state.project_state import resolve_paths
            groups = _song_files(job, resolve_paths(job, doc))
            # Confirm .svp was reclassified into 'tuning' stage in _song_files
            tuning_files = [r['path'] for g in groups if g['stage'] == 'tuning' for r in g['files']]
            self.assertIn(str(svp.resolve()), tuning_files)
            # And QuickChorus._collect_prepared_assets STILL finds it alongside stems!
            entries, score_path = QuickChorus._collect_prepared_assets(groups)
            entry_map = {p.name: role for p, role in entries}
            self.assertEqual(entry_map.get('lead.wav'), 'vocal')
            self.assertEqual(entry_map.get('instrumental.wav'), 'backing')
            self.assertEqual(Path(score_path).resolve(), svp.resolve())

    def test_history_file_action_chorus_uses_valid_roles_and_skip_song_apply(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'song-b'
            lead = _write_dummy_wav(job / 'audio' / 'lead.wav')
            inst = _write_dummy_wav(job / 'audio' / 'instrumental.wav')
            score = job / 'exports' / 'lead.ustx'
            score.parent.mkdir(parents=True, exist_ok=True)
            score.write_text('name: test\n', encoding='utf-8')

            nav_calls = []
            chorus_audio = []
            chorus_score = []

            class _FakeSongs(QObject):
                changed = Signal()

            class _FakeBridge(QObject):
                taskChanged = Signal()
                taskListChanged = Signal()
                def __init__(self):
                    super().__init__()
                    self.selectedTaskId = str(job)
                    self.chorus = mock.MagicMock()
                    self.chorus.importAudio.side_effect = lambda role, urls: chorus_audio.append((role, urls))
                    self.chorus.importScore.side_effect = lambda url: chorus_score.append(url)
                    self.songs = _FakeSongs(self)
                    self.state = mock.MagicMock(task_rows=[{'jobId': str(job)}])
                def _task_rows(self):
                    return self.state.task_rows
                def navigate(self, dest, **kwargs):
                    nav_calls.append((dest, kwargs))
                def pushToast(self, *_args):
                    pass

            bridge = _FakeBridge()
            hist = QuickHistory(bridge)
            hist._job = str(job)
            hist._groups = [{
                'stage': 'preparation',
                'files': [
                    {'path': str(lead), 'actions': [{'id': 'chorus', 'text': '修音'}]},
                    {'path': str(inst), 'actions': [{'id': 'chorus', 'text': '修音'}]},
                    {'path': str(score), 'actions': [{'id': 'chorus', 'text': '修音'}]},
                ],
            }]
            with mock.patch.object(hist, 'use', return_value=True):
                hist.fileAction('chorus', str(lead))
                hist.fileAction('chorus', str(inst))
                hist.fileAction('chorus', str(score))

            self.assertEqual([r for r, _ in chorus_audio], ['vocal', 'backing'])
            self.assertEqual(len(chorus_score), 1)
            self.assertTrue(all(kw.get('skip_song_apply') is True for dest, kw in nav_calls if dest == 'chorus'))

    def test_mixdown_draft_persists_per_track_fx_and_bypass(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            vocal = _write_dummy_wav(Path(tmp) / 'lead.wav')
            state = MixdownWorkspaceState()
            state.set_source('vocal-1', vocal)
            state.set_track_effect('vocal-1', 'bypass', True)
            state.set_track_effect('vocal-1', 'threshold', -22.5)
            state.set_track_effect('vocal-1', 'room', 'plate')
            state.set_track_effect('vocal-1', 'wet', 0.28)
            state.set_track_band('vocal-1', 2, {'freq_hz': 3400.0, 'gain_db': 3.5, 'q': 1.4})

            payload = draft_recovery.mixdown_state_to_draft(state)
            restored = MixdownWorkspaceState()
            count = draft_recovery.apply_mixdown_draft(restored, payload)
            self.assertEqual(count, 1)
            v = next(row for row in restored.tracks if row['id'] == 'vocal-1')
            self.assertTrue(v['bypass'])
            self.assertAlmostEqual(v['fx']['threshold'], -22.5, places=1)
            self.assertEqual(v['fx']['room'], 'plate')
            self.assertAlmostEqual(v['fx']['wet'], 0.28, places=2)
            self.assertAlmostEqual(v['fx']['bands'][2]['gain_db'], 3.5, places=1)

    def test_mixdown_discover_song_stems_prefers_chorus_exports_and_includes_instrumental(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'song-c'
            lead = _write_dummy_wav(job / 'audio' / 'lead.wav')
            inst = _write_dummy_wav(job / 'audio' / 'instrumental.wav')
            fixed = _write_dummy_wav(job / 'chorus-out' / 'lead_fixed.wav')
            update_project(job, {
                'preparation': {'stems': {'lead': str(lead), 'instrumental': str(inst)}},
                'chorus': {'last_export_paths': [str(fixed)]},
            })
            backing, vocals = QuickMixdown._discover_song_stems(job)
            self.assertEqual(backing, inst.resolve())
            self.assertEqual(vocals, [fixed.resolve()])

            # Without chorus exports, falls back to preparation stems
            update_project(job, {'chorus': {'last_export_paths': []}})
            backing2, vocals2 = QuickMixdown._discover_song_stems(job)
            self.assertEqual(backing2, inst.resolve())
            self.assertEqual(vocals2, [lead.resolve()])

    def test_mixdown_open_studio_delivery_chains_register_then_compose(self):
        class _FakeWorker(QObject):
            changed = Signal()
            kind = ''
            def cancel(self):
                pass
        parent = _DummySignalObj()
        dummy_worker = _FakeWorker(parent)
        mix = QuickMixdown(parent, dummy_worker)
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                # Job-backed unregistered mix chains registerMix -> composeVideo.
                mix._state.job = Path(tmp) / 'song-handoff'
                mix._registered_mix_id = ''
                mix._view = {'canRegister': True, 'canComposeVideo': False}
                called = []
                with mock.patch.object(mix, 'registerMix', side_effect=lambda: called.append('register')), \
                     mock.patch.object(mix, 'composeVideo', side_effect=lambda: called.append('compose')):
                    mix.openStudioDelivery()
                self.assertEqual(called, ['register'])
                self.assertTrue(mix._compose_after_register)

                # Standalone (no song job) skips registration and opens delivery directly.
                mix._state.job = None
                called.clear()
                with mock.patch.object(mix, 'registerMix', side_effect=lambda: called.append('register')), \
                     mock.patch.object(mix, 'composeVideo', side_effect=lambda: called.append('compose')):
                    mix.openStudioDelivery()
                self.assertEqual(called, ['compose'])
                self.assertFalse(mix._compose_after_register)

                # Already-registered job mix also opens delivery directly without re-registering.
                mix._state.job = Path(tmp) / 'song-handoff'
                mix._registered_mix_id = 'mix-001'
                called.clear()
                with mock.patch.object(mix, 'registerMix', side_effect=lambda: called.append('register')), \
                     mock.patch.object(mix, 'composeVideo', side_effect=lambda: called.append('compose')):
                    mix.openStudioDelivery()
                self.assertEqual(called, ['compose'])
                self.assertFalse(mix._compose_after_register)
        finally:
            mix.close()

    def test_recovery_does_not_create_orphan_jobs_for_standalone_external_files(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / 'app'
            jobs_dir = root / 'jobs'
            jobs_dir.mkdir(parents=True)
            ext_wav = _write_dummy_wav(Path(tmp) / 'external' / 'standalone.wav')

            class _FakeMix(QObject):
                viewChanged = Signal()
                tracksChanged = Signal()

            state = MixdownWorkspaceState()
            state.set_source('vocal-1', ext_wav)
            fake_mix = _FakeMix()
            fake_mix._state = state

            rec = QuickRecoveryBridge(None, None, fake_mix, root=root, check_existing=False)
            try:
                rec.flush_all()
                # Must NOT create any orphan directory under jobs/
                self.assertEqual(list(jobs_dir.iterdir()), [])
                # Must save crash-recovery draft under cache/recovery/
                self.assertTrue(draft_recovery.has_draft('mixdown', root=root))
            finally:
                rec.close()

    def test_song_workspace_record_stage_output_persists_without_creating_orphan(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'song-d'
            svp_in = job / 'exports' / 'lead.svp'
            svp_out = job / 'exports' / 'lead_tuned.svp'
            svp_in.parent.mkdir(parents=True, exist_ok=True)
            svp_in.write_text('{}', encoding='utf-8')
            svp_out.write_text('{}', encoding='utf-8')
            update_project(job, {'title': 'Song D', 'preparation': {'projects': [str(svp_in)]}})

            bridge = _DummySignalObj()
            bridge.state = mock.MagicMock(available_routes=('processing', 'tuning'))
            bridge.preparationTask = {}
            bridge.preparationBusy = False
            bridge.workBusy = False
            bridge.chorusHasUnsavedChanges = False
            with mock.patch('vwa.ui.quick_song_workspace.load_ui_state', return_value={}):
                ws = QuickSongWorkspace(bridge)
            try:
                ws._set_job(job, persist=False)
                ok = ws.record_stage_output('tuning', {'last_export_path': str(svp_out)}, job=job)
                self.assertTrue(ok)
                saved = read_project(job)
                self.assertEqual(Path(saved['tuning']['last_export_path']).name, 'lead_tuned.svp')
                _wait_for_song_file(ws, 'lead_tuned.svp')
                all_names = [f['name'] for g in ws.files for f in g['files']]
                self.assertIn('lead_tuned.svp', all_names)
            finally:
                ws.close()

    def test_prep_queue_runs_primary_song_first_without_duplication(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            a = _write_dummy_wav(root / 'a.wav')
            b = _write_dummy_wav(root / 'b.wav')
            c = _write_dummy_wav(root / 'c.wav')

            started = []
            chosen = []

            class _FakeDraft:
                fields = {'input_mode': 'local'}
                music_path = str(a)

            class _FakeBridge(QObject):
                activityChanged = Signal()
                def __init__(self):
                    super().__init__()
                    self._closed = False
                    self.workBusy = False
                    self.preparationBusy = False
                    self.preparationTask = {'state': 'idle'}
                    self.state = mock.MagicMock(draft=_FakeDraft())
                def loaded_panel(self, _name):
                    return None
                def pushToast(self, *_args):
                    pass
                def setPreparationField(self, *_args):
                    pass
                def chooseMusic(self, url):
                    chosen.append(Path(url.toLocalFile()).name)
                    self.state.draft.music_path = url.toLocalFile()
                def startPreparation(self):
                    started.append(Path(self.state.draft.music_path).name)

            bridge = _FakeBridge()
            ux = QuickUxHub(bridge, root=root)
            ux.enqueuePreparation(QUrl.fromLocalFile(str(b)))
            ux.enqueuePreparation(QUrl.fromLocalFile(str(c)))
            self.assertEqual(len(ux.prepQueue), 2)

            # First startPrepQueue runs active primary song 'a.wav' without popping 'b.wav' yet
            self.assertTrue(ux.startPrepQueue())
            self.assertEqual(started, ['a.wav'])
            self.assertEqual(len(ux.prepQueue), 2)

            # Simulate 'a.wav' completing -> queue automatically advances to 'b.wav'
            bridge.preparationBusy = True
            bridge.activityChanged.emit()
            bridge.preparationBusy = False
            bridge.preparationTask = {'state': 'done'}
            bridge.activityChanged.emit()
            self.assertEqual(started, ['a.wav', 'b.wav'])
            self.assertEqual(len(ux.prepQueue), 1)

    def test_artifact_drawer_send_file_to_uses_zero_race_routing(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'song-e'
            lead = _write_dummy_wav(job / 'audio' / 'lead.wav')
            inst = _write_dummy_wav(job / 'audio' / 'instrumental.wav')
            svp = job / 'exports' / 'lead.svp'
            svp.parent.mkdir(parents=True, exist_ok=True)
            svp.write_text('{}', encoding='utf-8')
            update_project(job, {
                'title': 'Song E',
                'preparation': {
                    'stems': {'lead': str(lead), 'instrumental': str(inst)},
                    'projects': [str(svp)],
                },
            })

            nav_calls = []
            chorus_audio = []
            chorus_score = []
            mix_sources = []

            bridge = _DummySignalObj()
            bridge.state = mock.MagicMock(available_routes=('processing', 'tuning', 'chorus', 'audio_mixdown'))
            bridge.preparationTask = {}
            bridge.preparationBusy = False
            bridge.workBusy = False
            bridge.chorusHasUnsavedChanges = False
            bridge.navigate = lambda dest, **kw: nav_calls.append((dest, kw))
            bridge.chorus = mock.MagicMock()
            bridge.chorus.importAudio.side_effect = lambda role, urls: chorus_audio.append(role)
            bridge.chorus.importScore.side_effect = lambda url: chorus_score.append(url.toLocalFile())
            bridge.mixdown = mock.MagicMock()
            bridge.mixdown.tracks = [{'id': 'instrumental'}, {'id': 'vocal-1'}]
            bridge.mixdown.chooseSource.side_effect = lambda tid, url: mix_sources.append((tid, Path(url.toLocalFile()).name))

            with mock.patch('vwa.ui.quick_song_workspace.load_ui_state', return_value={}):
                ws = QuickSongWorkspace(bridge)
            try:
                ws._set_job(job, persist=False)
                ws._refresh_files()
                _wait_for_song_file(ws, 'lead.svp')
                # Every file row exposes stage handoff actions
                all_rows = {f['name']: f for g in ws.files for f in g['files']}
                self.assertIn('tuning', [a['id'] for a in all_rows['lead.svp']['actions']])
                self.assertIn('chorus', [a['id'] for a in all_rows['lead.wav']['actions']])
                self.assertIn('audio_mixdown', [a['id'] for a in all_rows['instrumental.wav']['actions']])

                ws.sendFileTo('tuning', str(svp.resolve()))
                ws.sendFileTo('chorus', str(svp.resolve()))
                ws.sendFileTo('chorus', str(lead.resolve()))
                ws.sendFileTo('chorus', str(inst.resolve()))
                ws.sendFileTo('audio_mixdown', str(inst.resolve()))
                ws.sendFileTo('audio_mixdown', str(lead.resolve()))

                self.assertEqual(chorus_audio, ['vocal', 'backing'])
                self.assertEqual(len(chorus_score), 1)
                self.assertEqual(mix_sources, [('instrumental', 'instrumental.wav'), ('vocal-1', 'lead.wav')])
                # Tuning uses tuning_source, chorus & mixdown use skip_song_apply=True
                self.assertEqual(nav_calls[0][0], 'tuning')
                self.assertTrue(nav_calls[0][1].get('tuning_source'))
                self.assertTrue(all(kw.get('skip_song_apply') is True for dest, kw in nav_calls[1:]))
            finally:
                ws.close()

    def test_convert_link_to_current_song_links_external_output(self):
        from vwa.ui.quick_convert import QuickConvert
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'song-f'
            update_project(job, {'title': 'Song F'})
            ext_out = Path(tmp) / 'converted' / 'out.ustx'
            ext_out.parent.mkdir(parents=True, exist_ok=True)
            ext_out.write_text('name: converted\n', encoding='utf-8')

            toasts = []
            bridge = _DummySignalObj()
            bridge.state = mock.MagicMock(available_routes=('processing', 'project_convert'))
            bridge.preparationTask = {}
            bridge.preparationBusy = False
            bridge.workBusy = False
            bridge.chorusHasUnsavedChanges = False
            bridge.pushToast = lambda msg, level='info': toasts.append((msg, level))
            with mock.patch('vwa.ui.quick_song_workspace.load_ui_state', return_value={}):
                ws = QuickSongWorkspace(bridge)
            bridge.songs = ws
            conv = QuickConvert(bridge)
            try:
                # Without active song, returns False and warns user
                self.assertFalse(conv.linkToCurrentSong(str(ext_out)))
                self.assertTrue(any(lvl == 'warning' for _, lvl in toasts))

                # With active song, links file into project.vwa.json and refreshes files
                ws._set_job(job, persist=False)
                self.assertTrue(conv.linkToCurrentSong(str(ext_out)))
                _wait_for_song_file(ws, 'out.ustx')
                all_names = [f['name'] for g in ws.files for f in g['files']]
                self.assertIn('out.ustx', all_names)
                internal_out = job / 'converted.ustx'
                internal_out.write_text('name: internal\n', encoding='utf-8')
                self.assertTrue(conv.linkToCurrentSong(str(internal_out)))
                _wait_for_song_file(ws, 'converted.ustx')
                all_names = [f['name'] for g in ws.files for f in g['files']]
                self.assertIn('converted.ustx', all_names)
            finally:
                conv.close()
                ws.close()

    def test_tuning_draft_keeps_export_and_recovers_external_source(self):
        from types import SimpleNamespace
        from vwa.tuning.tuning_timeline import TuningState

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            source = root / 'independent.ustx'
            source.write_text('name: external\n', encoding='utf-8')
            project = SimpleNamespace(sha256='f' * 64, project={'path': str(source)})
            draft = {'schema_version': 2, 'input_sha256': project.sha256}
            store = TuningState(root)
            store.write(project, draft, source=source)
            self.assertFalse((root / 'jobs').exists())
            self.assertTrue(store.read(project, source=source)['exists'])

            job = root / 'jobs' / 'known'
            output = root / 'edited.ustx'
            update_project(job, {'tuning': {'last_export_path': str(output)}})
            store.write(project, draft, job=job, source=source)
            self.assertEqual(read_project(job)['tuning']['last_export_path'], str(output))


if __name__ == '__main__':
    unittest.main()
