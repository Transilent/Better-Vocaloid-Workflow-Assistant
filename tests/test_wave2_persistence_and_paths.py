"""Wave 2 Sub-Package 2.4 regression suite: backups, recovery, paths, and SQLite index."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'
for entry in (SRC, APP, APP / 'tests'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

os.environ.setdefault('VWA_TESTING', '1')
os.environ.setdefault('BVWA_TESTING', '1')
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

if 'PySide6' not in sys.modules:
    from vwa.ui.quick_runtime import configure_quick_runtime

    for candidate in (
        os.environ.get('VWA_TEST_QT6_ROOT', ''),
        str(APP / 'runtime/qt6'),
        str(APP.parent / 'preview/vwa/runtime/qt6'),
    ):
        if candidate and Path(candidate).is_dir():
            configure_quick_runtime(APP, candidate, software=True)
            break

from PySide6.QtCore import QCoreApplication, QObject  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

from vwa.app import common, vwa_config  # noqa: E402
from vwa.chorus.chorus_project import ChorusProject, Recording  # noqa: E402
from vwa.state import project_state, task_contract, task_index, task_store, ui_state  # noqa: E402
from vwa.ui.quick_ux_hub import QuickUxHub  # noqa: E402


def _ensure_qt():
    return QGuiApplication.instance() or QCoreApplication.instance() or QGuiApplication([sys.argv[0]])


def _write_pcm16_wav(path: Path, frames: int = 4800, rate: int = 48000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(b'\x00\x00\x01\x00' * frames)
    return path


class Wave2PersistenceAndPathsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_qt()

    def test_project_state_backups_recovery_corrupt_and_future_readonly(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-proj-', ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'jobs/song-alpha'
            for title in ('v1', 'v2', 'v3', 'v4'):
                project_state.update_project(job, {'title': title})

            proj_file = job / project_state.PROJECT_FILE
            bak1 = job / (project_state.PROJECT_FILE + '.bak-1')
            bak2 = job / (project_state.PROJECT_FILE + '.bak-2')
            bak3 = job / (project_state.PROJECT_FILE + '.bak-3')
            self.assertTrue(proj_file.is_file() and bak1.is_file() and bak2.is_file())
            self.assertFalse(bak3.exists())
            self.assertEqual(json.loads(proj_file.read_text(encoding='utf-8'))['title'], 'v4')
            self.assertEqual(json.loads(bak1.read_text(encoding='utf-8'))['title'], 'v3')
            self.assertEqual(json.loads(bak2.read_text(encoding='utf-8'))['title'], 'v2')

            # Corrupt primary -> auto-fallback to .bak-1 and preserve .corrupt-* artifact.
            proj_file.write_text('{truncated', encoding='utf-8')
            recovered = project_state.read_project(job)
            self.assertEqual(recovered['title'], 'v3')
            self.assertEqual(project_state.consume_project_recovery(job), 'bak-1')
            corrupt_files = list(job.glob(project_state.PROJECT_FILE + '.corrupt-*'))
            self.assertEqual(len(corrupt_files), 1)
            self.assertEqual(corrupt_files[0].read_text(encoding='utf-8'), '{truncated')

            # Delete .bak-1 and corrupt primary again -> falls back to .bak-2.
            bak1.unlink()
            proj_file.write_text('{"schema_version": "bad"}', encoding='utf-8')
            recovered2 = project_state.read_project(job)
            self.assertEqual(recovered2['title'], 'v2')
            self.assertEqual(project_state.consume_project_recovery(job), 'bak-2')

            # Future schema read-only protection.
            future_doc = {'schema_version': project_state.SCHEMA_VERSION + 7, 'title': 'Future Song'}
            future_raw = json.dumps(future_doc, indent=2)
            proj_file.write_text(future_raw, encoding='utf-8')
            with self.assertRaises(ValueError):
                project_state.read_project(job)
            ro_doc = project_state.read_project(job, allow_future_readonly=True)
            self.assertTrue(ro_doc['future_readonly'])
            self.assertEqual(ro_doc['title'], 'Future Song')
            self.assertEqual(ro_doc['schema_version'], project_state.SCHEMA_VERSION + 7)
            with self.assertRaises(ValueError):
                project_state.update_project(job, {'title': 'Overwrite Attempt'})
            self.assertEqual(proj_file.read_text(encoding='utf-8'), future_raw)

    def test_config_backups_corrupt_quarantine_and_obsolete_cleanup(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-cfg-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            cfg_file = root / 'config.json'
            vwa_config.save_config_changes({'theme': 'dark'}, root)
            vwa_config.save_config_changes({'theme': 'light'}, root)
            vwa_config.save_config_changes({'theme': 'system'}, root)
            self.assertTrue((root / 'config.json.bak-1').is_file())
            self.assertTrue((root / 'config.json.bak-2').is_file())

            cfg_file.write_text('{broken-json', encoding='utf-8')
            loaded, warnings = vwa_config.load_validated_config(root)
            self.assertEqual(loaded['theme'], 'light')
            self.assertTrue(any('config_recovered_from_bak-1' in w for w in warnings))
            self.assertTrue(list(root.glob('config.json.corrupt-*')))

            # Stale signalsmith_8khz + ghfast cleanup (while preserving unrelated legacy values).
            v4_stale = {
                'schema_version': vwa_config.CONFIG_SCHEMA_VERSION,
                'chorus_pitch_engine': 'signalsmith_8khz',
                'hardware': {'chorus_pitch_engine': 'signalsmith_8khz'},
                'network_storage': {'preferred_mirror': 'ghfast'},
            }
            cfg_file.write_text(json.dumps(v4_stale), encoding='utf-8')
            cleaned, _ = vwa_config.load_validated_config(root, persist_migration=True)
            self.assertNotIn('chorus_pitch_engine', cleaned)
            self.assertNotIn('chorus_pitch_engine', cleaned['hardware'])
            self.assertEqual(cleaned['download_source'], 'mirror')
            persisted = json.loads(cfg_file.read_text(encoding='utf-8'))
            self.assertNotIn('chorus_pitch_engine', persisted)
            self.assertNotIn('chorus_pitch_engine', persisted['hardware'])

            # Check UI state backups & corrupt recovery as well.
            ui_state.save_ui_state({'last_page': 'tuning'}, root)
            ui_state.save_ui_state({'last_page': 'chorus'}, root)
            ui_file = root / ui_state.UI_STATE_REL
            self.assertTrue((root / 'cache/ui-state.json.bak-1').is_file())
            ui_file.write_text('{corrupt-ui', encoding='utf-8')
            ui_state._UI_STATE_CACHE.invalidate(root)
            self.assertEqual(ui_state.load_last_route(root), 'tuning')
            self.assertTrue(list((root / 'cache').glob('ui-state.json.corrupt-*')))

            # Verify templates cleaned up.
            example_cfg = json.loads((APP / 'packaging/config.example.json').read_text(encoding='utf-8'))
            self.assertNotIn('chorus_pitch_engine', example_cfg.get('hardware', {}))
            self.assertEqual(example_cfg['hardware']['alignment_engine'], 'tifa')
            self.assertIs(example_cfg['updates']['auto_download'], True)
            features = json.loads((APP / 'components/runtime-features.json').read_text(encoding='utf-8'))
            self.assertNotIn('core_repair_archive', features)

    def test_ux_hub_select_audio_output_device_persists_through_hardware_schema(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-uxdev-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vwa_config.save_config_changes({'audio_output_device': 'Old-Speaker'}, root)
            toasts = []

            class _BridgeStub(QObject):
                def pushToast(self, msg, _lvl='info'):
                    toasts.append(msg)

            bridge = _BridgeStub()
            hub = QuickUxHub(bridge, root=root)
            self.assertEqual(hub.selectedAudioOutputDevice, 'Old-Speaker')

            hub.selectAudioOutputDevice('Studio-DAC-USB')
            self.assertEqual(hub.selectedAudioOutputDevice, 'Studio-DAC-USB')
            reloaded, _ = vwa_config.load_validated_config(root=root, persist_migration=False)
            self.assertEqual(reloaded['audio_output_device'], 'Studio-DAC-USB')
            self.assertEqual(reloaded['hardware']['audio_device_id'], 'Studio-DAC-USB')

            fresh_hub = QuickUxHub(bridge, root=root)
            self.assertEqual(fresh_hub.selectedAudioOutputDevice, 'Studio-DAC-USB')
            fresh_hub.selectAudioOutputDevice('')
            reloaded_default, _ = vwa_config.load_validated_config(root=root, persist_migration=False)
            self.assertEqual(reloaded_default['audio_output_device'], '')
            self.assertEqual(reloaded_default['hardware']['audio_device_id'], 'auto')

    def test_layout_roots_jobs_prefix_and_vwachorus_directory_rename(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-layout-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            # Test both velopack_portable and velopack_installed modes in isolated subprocesses.
            for mode in ('velopack_portable', 'velopack_installed'):
                install = root / mode / 'current'
                install.mkdir(parents=True)
                (install.parent / 'Update.exe').write_bytes(b'upd')
                if mode == 'velopack_portable':
                    (install.parent / '.portable').write_text('', encoding='utf-8')
                local_app = root / f'{mode}-localapp'
                user_home = root / f'{mode}-home'
                local_app.mkdir(parents=True, exist_ok=True)
                user_home.mkdir(parents=True, exist_ok=True)
                probe = f"import os, sys\nfrom pathlib import Path\nsys.path.insert(0, {str(SRC)!r})\n" + r"""
import vwa
from vwa.app.vwa_paths import app_path, saved_path

roots = vwa.resolve_layout_roots(Path(os.environ['TEST_APP_ROOT']))
expected_mode = os.environ['EXPECTED_MODE']
assert roots.mode == expected_mode, (roots.mode, expected_mode)

vwa.DEFAULT_JOBS_ROOT = roots.default_jobs_root
vwa.DATA_ROOT = roots.data_root
vwa.COMPONENTS_ROOT = roots.components_root
from vwa.app import vwa_paths
vwa_paths.DEFAULT_JOBS_ROOT = roots.default_jobs_root
vwa_paths.DATA_ROOT = roots.data_root
vwa_paths.COMPONENTS_ROOT = roots.components_root
vwa_paths.ROOT = roots.app_root

song_audio = roots.default_jobs_root / 'song-42' / 'audio' / 'vocals.wav'
assert vwa_paths.saved_path(song_audio) == '@jobs/song-42/audio/vocals.wav'
assert vwa_paths.app_path('@jobs/song-42/audio/vocals.wav') == song_audio.resolve()
assert vwa_paths.app_path('@/jobs/song-42/audio/vocals.wav') == song_audio.resolve()
try:
    vwa_paths.app_path('@jobs/../escape.wav')
    raise AssertionError('traversal accepted')
except ValueError:
    pass
print('PATHS_OK')
"""
                env = {
                    'PATH': os.environ.get('PATH', ''),
                    'SYSTEMROOT': os.environ.get('SYSTEMROOT', ''),
                    'PYTHONUTF8': '1',
                    'PYTHONDONTWRITEBYTECODE': '1',
                    'LOCALAPPDATA': str(local_app),
                    'USERPROFILE': str(user_home),
                    'TEST_APP_ROOT': str(install),
                    'EXPECTED_MODE': mode,
                }
                res = subprocess.run([sys.executable, '-B', '-c', probe], capture_output=True, text=True, env=env, check=True)
                self.assertIn('PATHS_OK', res.stdout)

            # .vwachorus directory rename portability + backups.
            jobs_root = root / 'jobs_root'
            job_wav = _write_pcm16_wav(jobs_root / 'shared-song/audio/backing.wav')
            dir_a = root / 'chorus-folder-a'
            local_wav = _write_pcm16_wav(dir_a / 'stems/lead.wav')
            with patch('vwa.chorus.chorus_project.DEFAULT_JOBS_ROOT', jobs_root):
                from vwa.app import vwa_paths
                with patch.object(vwa_paths, 'DEFAULT_JOBS_ROOT', jobs_root):
                    rec_local = Recording.read(local_wav, 'vocal', identity='lead')
                    rec_job = Recording.read(job_wav, 'backing', identity='bg')
                    project = ChorusProject('Portable Song', 'proj-1', 48000, (rec_local, rec_job))
                    saved_file = project.save(dir_a / 'song.vwachorus')
                    raw_doc = json.loads(saved_file.read_text(encoding='utf-8'))
                    self.assertEqual(raw_doc['tracks'][0]['path'], 'stems/lead.wav')
                    self.assertEqual(raw_doc['tracks'][1]['path'], '@jobs/shared-song/audio/backing.wav')

                    # Save a second time to create .bak-1.
                    project2 = ChorusProject('Portable Song v2', 'proj-1', 48000, (rec_local, rec_job))
                    project2.save(saved_file)
                    self.assertTrue((dir_a / 'song.vwachorus.bak-1').is_file())

                    # Rename parent directory and verify open succeeds transparently.
                    dir_b = root / 'chorus-folder-renamed'
                    dir_a.rename(dir_b)
                    reopened = ChorusProject.open(dir_b / 'song.vwachorus')
                    self.assertEqual(reopened.title, 'Portable Song v2')
                    self.assertEqual(Path(reopened.tracks[0].path).resolve(), (dir_b / 'stems/lead.wav').resolve())
                    self.assertEqual(Path(reopened.tracks[1].path).resolve(), job_wav.resolve())

                    # Corrupt primary after rename -> fallback to .bak-1 and keep .corrupt-*.
                    renamed_file = dir_b / 'song.vwachorus'
                    renamed_file.write_text('{bad-chorus', encoding='utf-8')
                    recovered = ChorusProject.open(renamed_file)
                    self.assertEqual(recovered.title, 'Portable Song')
                    self.assertTrue(list(dir_b.glob('song.vwachorus.corrupt-*')))

    def test_task_store_hot_refresh_query_only_and_case_insensitive_keys(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-task-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'jobs/SongOne'
            job.mkdir(parents=True)
            (job / 'request.json').write_text('{"source_title":"SongOne"}', encoding='utf-8')

            with patch.object(common, 'ROOT', root), patch.object(task_store, 'ROOT', root):
                with patch.object(task_contract, 'handoff', return_value='audio_ready') as handoff:
                    first = task_store.records()
                    self.assertEqual(len(first), 1)
                    self.assertEqual(handoff.call_count, 1)

                with (
                    patch.object(task_contract, 'handoff', side_effect=AssertionError('handoff called on hot refresh')),
                    patch.object(common, 'job_directories', return_value=[job]),
                    patch.object(Path, 'resolve', side_effect=AssertionError('resolve called on hot refresh')),
                ):
                    second = task_store.records()
                    self.assertEqual(len(second), 1)

                # Test query_only enforcement instead of ?mode=ro.
                conns = []
                real_connect = sqlite3.connect

                def capture_conn(*args, **kwargs):
                    conn = real_connect(*args, **kwargs)
                    conns.append(conn)
                    return conn

                with patch.object(sqlite3, 'connect', side_effect=capture_conn) as connect:
                    entries, healthy = task_index.load_cached_entries(root)
                    self.assertTrue(healthy)
                    self.assertFalse(str(connect.call_args.args[0]).endswith('?mode=ro'))
                    self.assertFalse(bool(connect.call_args.kwargs.get('uri', False)))
                # Open readonly check directly on PRAGMA query_only connection.
                with real_connect(str(task_index.index_path(root)), timeout=0.05) as ro_conn:
                    ro_conn.execute('PRAGMA query_only = ON')
                    with self.assertRaises(sqlite3.OperationalError):
                        ro_conn.execute("INSERT INTO meta(key, value) VALUES('x', 'y')")

                # Case-insensitive keys must not duplicate rows on Windows / NOCASE schema.
                upper_key = str(job).upper()
                lower_key = str(job).lower()
                sample = {
                    upper_key: {
                        'stamps': {'request.json': [10, 20]},
                        'row': {'title': 'Song Upper', 'request': {}, 'status': {}, 'modified': 100.0},
                    },
                    lower_key: {
                        'stamps': {'request.json': [10, 20]},
                        'row': {'title': 'Song Lower', 'request': {}, 'status': {}, 'modified': 200.0},
                    },
                }
                self.assertTrue(task_index.sync_entries(root, sample))
                with real_connect(str(task_index.index_path(root)), timeout=0.05) as check_conn:
                    count = check_conn.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]
                self.assertEqual(count, 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
