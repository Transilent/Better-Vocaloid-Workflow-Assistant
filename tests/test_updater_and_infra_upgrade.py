"""L0 unit tests for the v4 updater, runtime patch, full-update push, storage, and diagnostics."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

APP = Path(__file__).resolve().parents[1]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from vwa.app import vwa_config as appearance_state
from vwa.app import operation_diagnostics
from vwa.state import storage
from vwa.app import updater
from vwa.state import workspace_settings
from tools import update_apply as ua


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_quick_root(root: Path, *, version: str = '4.0.0', extra_deps: dict[str, bytes] | None = None) -> tuple[str, dict]:
    (root / 'version.json').write_text(
        json.dumps({'version': version, 'channel': 'stable', 'desktop_frontend': 'quick', 'qt_version': '6.10.3'}),
        encoding='utf-8',
    )
    (root / 'dependencies').mkdir(parents=True, exist_ok=True)
    dep_files = {
        'dependencies/export/libresvip/__init__.py': b'__version__ = "2.9.2"\n',
        'dependencies/export/libresvip/old_mod.py': b'legacy = True\n',
        'dependencies/ffmpeg/ffmpeg.exe': b'FFMPEG_OLD',
    }
    if extra_deps:
        dep_files.update(extra_deps)
    manifest_entries = []
    for rel, raw in sorted(dep_files.items()):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
        manifest_entries.append({'file': rel, 'bytes': len(raw), 'sha256': _sha(raw)})
    manifest = {'format': 1, 'entries': manifest_entries}
    mraw = json.dumps(manifest, indent=2).encode('utf-8')
    (root / 'dependencies/manifest.json').write_bytes(mraw)
    for rel, raw in (
        ('src/launch.py', b'# launch old\n'),
        ('src/vwa/ui/quick_app.py', b'# quick old\n'),
        ('src/vwa/ui/quick_runtime.py', b'# runtime old\n'),
        ('src/quick_ui/Main.qml', b'Item {}\n'),
        ('src/vwa/app/updater.py', b'# updater old\n'),
        ('tools/update_apply.py', (APP / 'tools/update_apply.py').read_bytes()),
        ('src/vwa/app/obsolete_module.py', b'# old removable module\n'),
        ('src/vwa/app/user_edited_obsolete.py', b'# user customized\n'),
        ('config.json', b'{"theme":"dark"}'),
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    return _sha(mraw), manifest


class UpdaterAndInfraUpgradeTests(unittest.TestCase):
    def test_01_layered_allowlist_policy_and_security_boundaries(self):
        # Future Quick app modules & QML views are allowed without editing ROOT_FILES
        for allowed in (
            'src/vwa/app/future_feature_service.py',
            'src/quick_ui/FuturePanel.qml',
            'src/quick_ui/FutureHelper.js',
            'assets/new-icon.svg',
            'assets/i18n/ko.json',
            'components/native-audio/vwa_chorus_pitch.dll',
        ):
            ua.validate_file({'file': allowed, 'bytes': 128, 'sha256': 'a' * 64})

        # Unlisted scripts, docs, nested assets, and user data remain strictly rejected
        for forbidden in (
            'docs/Unlisted.md',
            'tools/evil.ps1',
            'tools/Setup-AgentMCP.ps1.bak',
            'packaging/evil.json',
            'assets/sub/evil.svg',
            'config.json',
            'jobs/song.mid',
            'dependencies/export/x.py',
            'components/native-audio/evil.dll',
            '../escape.py',
        ):
            with self.assertRaises(ValueError, msg=f'Should reject {forbidden}'):
                ua.validate_file({'file': forbidden, 'bytes': 128, 'sha256': 'a' * 64})
        # Every archive entry is validated before checking the required canonical set.
        with self.assertRaises(ValueError):
            ua.validate_file({'file': 'app.py', 'bytes': 1, 'sha256': '0' * 64})
        with self.assertRaises(ValueError):
            ua.validate_quick_program(set(ua.QUICK_PROGRAM_REQUIRED) | {'runtime/qt6/PySide6.dll'})

    def test_02_program_update_removed_cleanup_stale_temp_self_heal_and_rollback(self):
        with tempfile.TemporaryDirectory(prefix='vwa-up-rem-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            runtime_sha, _ = _make_quick_root(root)
            obsolete_bytes = (root / 'src/vwa/app/obsolete_module.py').read_bytes()
            # Simulate stale temp file left by a prior interrupted attempt while target is intact
            (root / 'src/launch.py.vwa-update').write_bytes(b'stale partial')

            payload_files = {
                'src/launch.py': b'# launch new\n',
                'src/vwa/ui/quick_app.py': b'# quick new\n',
                'src/vwa/ui/quick_runtime.py': b'# runtime new\n',
                'src/quick_ui/Main.qml': b'Item { objectName: "v22" }\n',
                'src/quick_ui/BrandNewPage.qml': b'Item { objectName: "new" }\n',
                'src/vwa/app/brand_new_module.py': b'VALUE = 42\n',
                'src/vwa/app/updater.py': b'# updater new\n',
                'tools/update_apply.py': (APP / 'tools/update_apply.py').read_bytes(),
                'version.json': json.dumps({
                    'version': '4.1.0', 'channel': 'stable', 'desktop_frontend': 'quick', 'qt_version': '6.10.3'
                }).encode('utf-8'),
            }
            for required in ua.QUICK_PROGRAM_REQUIRED:
                payload_files.setdefault(required, b'canonical fixture')
            removed = [
                {'file': 'src/vwa/app/obsolete_module.py', 'bytes': len(obsolete_bytes), 'sha256': _sha(obsolete_bytes)},
                # Mismatched hash: user edited this file, so updater must skip deleting it
                {'file': 'src/vwa/app/user_edited_obsolete.py', 'bytes': 10, 'sha256': 'f' * 64},
            ]
            buf = io.BytesIO()
            entries = [{'file': k, 'bytes': len(v), 'sha256': _sha(v)} for k, v in payload_files.items()]
            with zipfile.ZipFile(buf, 'w') as zf:
                for k, v in payload_files.items():
                    zf.writestr(k, v)
                zf.writestr('update-inventory.json', json.dumps({
                    'version': '4.1.0', 'runtime_sha256': runtime_sha,
                    'desktop_frontend': 'quick', 'qt_version': '6.10.3',
                    'entries': entries, 'removed': removed,
                }))
            archive_bytes = buf.getvalue()
            release = {
                'version': '4.1.0', 'available': True, 'notes': 'Release notes 4.1.0',
                'update': {
                    'name': 'VWA-Program-Update.zip', 'bytes': len(archive_bytes),
                    'sha256': _sha(archive_bytes), 'runtime_sha256': runtime_sha,
                    'desktop_frontend': 'quick', 'qt_version': '6.10.3',
                },
            }

            def fake_dl(item, folder, progress, check, **kwargs):
                folder.mkdir(parents=True, exist_ok=True)
                p = folder / item['name']
                p.write_bytes(archive_bytes)
                return p

            plan = updater.prepare_update(release, root=root, downloader=fake_dl)
            # Verify last-notice.json was persisted for restart recovery
            notice = json.loads((root / 'cache/updates/last-notice.json').read_text(encoding='utf-8'))
            self.assertEqual(notice['version'], '4.1.0')
            self.assertIn('Release notes 4.1.0', notice['notes'])

            result = ua.apply_update(plan)
            self.assertEqual(result['state'], 'passed')
            self.assertEqual(result['removed'], 1)
            self.assertEqual(result['skipped_removals'], ['src/vwa/app/user_edited_obsolete.py'])
            self.assertFalse((root / 'src/vwa/app/obsolete_module.py').exists())
            self.assertTrue((root / 'src/vwa/app/user_edited_obsolete.py').is_file())
            self.assertTrue((root / 'src/vwa/app/brand_new_module.py').is_file())
            self.assertTrue((root / 'src/quick_ui/BrandNewPage.qml').is_file())
            self.assertFalse((root / 'src/launch.py.vwa-update').exists())
            self.assertEqual((root / 'config.json').read_bytes(), b'{"theme":"dark"}')

            # Write passed last-result and verify load_update_recovery surfaces just_updated + cleans old stages
            (root / 'cache/updates/last-result.json').write_text(json.dumps(result), encoding='utf-8')
            rec = workspace_settings.load_update_recovery(root)
            self.assertEqual(rec['just_updated']['version'], '4.1.0')
            self.assertIn('Release notes 4.1.0', rec['just_updated']['notes'])
            self.assertEqual(list((root / 'cache/updates').glob('stage-*')), [])

    def test_03_runtime_patch_4x_apply_and_boundary_guard(self):
        with tempfile.TemporaryDirectory(prefix='vwa-rpatch-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            src_sha, base_manifest = _make_quick_root(root)
            new_lib_bytes = b'__version__ = "2.10.0"\n'
            new_manifest_entries = [
                {'file': 'dependencies/export/libresvip/__init__.py', 'bytes': len(new_lib_bytes), 'sha256': _sha(new_lib_bytes)},
                {'file': 'dependencies/ffmpeg/ffmpeg.exe', 'bytes': len(b'FFMPEG_OLD'), 'sha256': _sha(b'FFMPEG_OLD')},
            ]
            new_manifest_bytes = json.dumps({'format': 1, 'entries': new_manifest_entries}, indent=2).encode('utf-8')
            dst_sha = _sha(new_manifest_bytes)
            old_mod_bytes = (root / 'dependencies/export/libresvip/old_mod.py').read_bytes()

            patch_files = {
                'version.json': json.dumps({
                    'version': '4.1.0', 'channel': 'stable', 'desktop_frontend': 'quick', 'qt_version': '6.10.3'
                }).encode('utf-8'),
                'dependencies/export/libresvip/__init__.py': new_lib_bytes,
                'dependencies/manifest.json': new_manifest_bytes,
            }
            removed = [
                {'file': 'dependencies/export/libresvip/old_mod.py', 'bytes': len(old_mod_bytes), 'sha256': _sha(old_mod_bytes)},
            ]
            buf = io.BytesIO()
            entries = [{'file': k, 'bytes': len(v), 'sha256': _sha(v)} for k, v in patch_files.items()]
            with zipfile.ZipFile(buf, 'w') as zf:
                for k, v in patch_files.items():
                    zf.writestr(k, v)
                zf.writestr('runtime-patch.json', json.dumps({
                    'version': '4.1.0', 'desktop_frontend': 'quick', 'qt_version': '6.10.3',
                    'source_runtime_sha256': src_sha, 'target_runtime_sha256': dst_sha,
                    'entries': entries, 'removed': removed,
                }))
            archive_bytes = buf.getvalue()
            inventory = {
                'version': '4.1.0',
                'desktop_frontend': 'quick',
                'qt_version': '6.10.3',
                'runtime_patches': [{
                    'name': 'VWA-Runtime-Patch-v4.1.0.zip',
                    'bytes': len(archive_bytes),
                    'sha256': _sha(archive_bytes),
                    'source_runtime_sha256': src_sha,
                    'target_runtime_sha256': dst_sha,
                    'desktop_frontend': 'quick',
                    'qt_version': '6.10.3',
                }],
            }
            chosen = updater.compatible_update(inventory, root=root)
            self.assertIsNotNone(chosen)
            self.assertEqual(chosen['kind'], 'runtime_patch')

            def fake_dl(item, folder, progress, check, **kwargs):
                folder.mkdir(parents=True, exist_ok=True)
                p = folder / item['name']
                p.write_bytes(archive_bytes)
                return p

            plan = updater.prepare_update({'version': '4.1.0', 'available': True, 'notes': 'LibreSVIP 2.10', 'update': chosen},
                                          root=root, downloader=fake_dl)
            res = ua.apply_update(plan)
            self.assertEqual(res['state'], 'passed')
            self.assertTrue(res['runtime_patched'])
            self.assertEqual(res['removed'], 1)
            self.assertEqual((root / 'dependencies/export/libresvip/__init__.py').read_bytes(), new_lib_bytes)
            self.assertFalse((root / 'dependencies/export/libresvip/old_mod.py').exists())
            self.assertEqual(_sha((root / 'dependencies/manifest.json').read_bytes()), dst_sha)

            # Out-of-scope dependency path (e.g. python core) must be rejected
            with self.assertRaises(ValueError):
                ua.validate_runtime_patch_entry({
                    'file': 'dependencies/vocal2midi/python/python.exe', 'bytes': 10, 'sha256': 'a' * 64
                })

    def test_04_full_package_notice_and_legacy_upgrade_floor(self):
        with tempfile.TemporaryDirectory(prefix='vwa-fullpush-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            _make_quick_root(root, version='3.0.0')
            notice = '【重要 · 本次需要全量更新】请保留 jobs/ 与 config.json，下载最新完整便携包。'
            inventory = {
                'version': '4.1.0',
                'desktop_frontend': 'quick',
                'qt_version': '6.10.3',
                'full_package_required': True,
                'full_package_notice': notice,
                'min_inplace_version': '4.1.0',
                'release_notes': notice + '\n\n更新内容列表',
            }
            # New client gets available=True, update=None, full_package_required=True
            with patch.object(updater, 'ROOT', root):
                rel = updater.check_release('auto', reader=lambda url, src: json.dumps(inventory).encode('utf-8'))
            self.assertTrue(rel['available'])
            self.assertIsNone(rel['update'])
            self.assertTrue(rel['full_package_required'])
            self.assertIn('jobs/', rel['full_package_notice'])

            # Older installs must see the notice without attempting in-place changes.
            del inventory['full_package_required']
            self.assertIsNone(updater.compatible_update(inventory, root=root))
            asset = {'name': 'VWA-Program-Update.zip', 'bytes': 1, 'sha256': '0' * 64}
            with self.assertRaisesRegex(ValueError, '在线安装器'):
                ua.prepare_program_update('4.1.0', asset, root, downloader=lambda *_: self.fail('legacy download'))

    def test_05_storage_expanded_caches_disk_precheck_and_redacted_diagnostic_bundle(self):
        with tempfile.TemporaryDirectory(prefix='vwa-infra-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            for sub in ('cache/chorus-cas/rmvpe', 'cache/v3', 'cache/updates/stage-old', 'cache/updates/stage-active'):
                (root / sub).mkdir(parents=True, exist_ok=True)
            (root / 'cache/chorus-cas/rmvpe/a.npz').write_bytes(b'1234')
            (root / 'cache/v3/track.wav').write_bytes(b'5678')
            active_plan = root / 'cache/updates/stage-active/plan.json'
            active_plan.write_text('{}', encoding='utf-8')
            (root / 'cache/updates/pending.json').write_text(
                json.dumps({'plan': str(active_plan), 'version': '4.1.0'}), encoding='utf-8'
            )
            (root / 'cache/updates/stage-old/plan.json').write_text('{}', encoding='utf-8')

            with patch.object(storage, 'ROOT', root), patch.object(storage, 'job_directories', return_value=[]):
                rows = storage.candidates()
            paths = {Path(r['path']).resolve() for r in rows}
            self.assertIn((root / 'cache/chorus-cas').resolve(), paths)
            self.assertIn((root / 'cache/v3').resolve(), paths)
            self.assertIn((root / 'cache/updates/stage-old').resolve(), paths)
            self.assertNotIn((root / 'cache/updates/stage-active').resolve(), paths)

            # require_free_space rejects impossible requirement with ENOSPC & Chinese guidance
            with self.assertRaises(OSError) as ctx:
                storage.require_free_space(root, 10**18, '测试导出')
            self.assertIn('可用空间不足', str(ctx.exception))

            # Diagnostic bundle redacts user home and app root
            (root / 'launcher.log').write_text(
                f'Error in C:\\Users\\SecretAlice\\Desktop\\song.wav under {root}\\jobs\\t1\n',
                encoding='utf-8',
            )
            bundle_path = root / 'diag-out.zip'
            operation_diagnostics.export_diagnostic_bundle(
                bundle_path, f'Summary path C:\\Users\\SecretAlice\\file.wav {root}', root=root
            )
            self.assertTrue(bundle_path.is_file())
            with zipfile.ZipFile(bundle_path) as zf:
                names = set(zf.namelist())
                self.assertTrue({'summary.txt', 'launcher-tail.txt', 'update-state.json', 'dependency-quick-check.json'} <= names)
                tail = zf.read('launcher-tail.txt').decode('utf-8')
                summ = zf.read('summary.txt').decode('utf-8')
                self.assertNotIn('SecretAlice', tail)
                self.assertNotIn('SecretAlice', summ)
                self.assertIn('<USER_HOME>', tail)
                self.assertIn('<VWA_ROOT>', tail)

    def test_06_appearance_render_backend_and_launcher_exit_code_2(self):
        self.assertEqual(appearance_state.normalize_appearance({'render_backend': 'software'})['render_backend'], 'software')
        self.assertEqual(appearance_state.normalize_appearance({'render_backend': 'invalid'})['render_backend'], 'auto')
        launcher_cs = (APP / 'tools/windows/Launcher.cs').read_text(encoding='utf-8')
        self.assertIn('ExitCode != 2', launcher_cs)

    def test_07_silent_update_eligibility_large_threshold_and_next_launch_banner(self):
        small_rel = {
            'version': '9.0.1', 'available': True,
            'update': {'name': 'VWA-Program-Update.zip', 'bytes': 12 * 1024 * 1024},
        }
        large_rel = {
            'version': '9.1.0', 'available': True,
            'update': {'name': 'VWA-Runtime-Patch.zip', 'bytes': 220 * 1024 * 1024},
        }
        self.assertTrue(updater.is_silent_download_eligible(small_rel))
        self.assertFalse(updater.is_silent_download_eligible(large_rel))

        from vwa.preparation.download_sources import update_source_options
        state = workspace_settings.SettingsState(update_source_options())
        state.values['auto_download_updates'] = True
        with patch.object(workspace_settings.SettingsState, 'installed_quick_frontend', return_value=True):
            # Small update on startup: suppresses modal dialog so silent download can run invisibly
            state.set_release(small_rel, startup=True)
            self.assertFalse(state.startup_view['update_open'])
            self.assertFalse(state.startup_view['large_update_available'])

            # Staging silently in current session: sets ready badge, does NOT pop next-launch banner yet
            self.assertTrue(state.set_silent_update_plan(Path('C:/fake/plan.json'), '9.0.1'))
            self.assertTrue(state.startup_view['update_ready_in_session'])
            self.assertFalse(state.startup_view['pending_banner_visible'])

            # On next launch: restore_update_recovery marks recovered_pending=True -> non-blocking top banner visible
            next_state = workspace_settings.SettingsState(update_source_options())
            self.assertTrue(next_state.restore_update_recovery({
                'pending': {'version': '9.0.1', 'plan': 'C:/fake/plan.json', 'notes': 'bugfixes'},
            }))
            self.assertTrue(next_state.open_recovered_pending())
            self.assertTrue(next_state.startup_view['pending_banner_visible'])
            self.assertFalse(next_state.startup_view['update_open'])
            next_state.dismiss_pending_banner()
            self.assertFalse(next_state.startup_view['pending_banner_visible'])

            # Large update (>= 150 MB): never auto-downloaded silently; surfaces large_update_available prompt
            large_state = workspace_settings.SettingsState(update_source_options())
            large_state.values['auto_download_updates'] = True
            large_state.set_release(large_rel, startup=True)
            self.assertTrue(large_state.startup_view['large_update_available'])
            self.assertIn('220', large_state.startup_view['large_update_size'])
            self.assertFalse(large_state.startup_view['update_open'])

    def test_08_tuning_non_destructive_three_layer_composition(self):
        from vwa.formats.ustx_tuning import encode
        from vwa.tuning import tuning_workflow
        from vwa.tuning.tuning_timeline import ProjectNotes

        doc = {
            'name': 'layer_test', 'ustx_version': '0.10', 'resolution': 480,
            'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
            'tempos': [{'position': 0, 'bpm': 120}],
            'tracks': [{'track_name': 'Lead'}],
            'voice_parts': [{
                'track_no': 0, 'position': 0, 'duration': 2400,
                'notes': [
                    {'position': 0, 'duration': 480, 'tone': 60, 'lyric': '春'},
                    {'position': 480, 'duration': 480, 'tone': 62, 'lyric': '风'},
                ],
                'curves': [],
            }],
            'wave_parts': [],
        }
        with tempfile.TemporaryDirectory(prefix='vwa-layer-', ignore_cleanup_errors=True) as tmp:
            p = Path(tmp) / 'song.ustx'
            p.write_bytes(encode(doc, b''))
            proj = ProjectNotes.load(p)
            first_note = proj.visible([proj.editable[0]], 0.0, 99.0)[0]
            region = proj.region(first_note['trackId'], 0.0, 2.0, {'preset': 'bold', 'strength': 0.8, 'pitch': True})
            session = tuning_workflow.create_session(p, Path(tmp) / 'session')
            # Combine note lyric edit + regional style + hand-drawn pitch stroke in one pass!
            opts = {
                'track_indices': [0],
                'expression_mode': 'preserve',
                'style_regions': [region['recipe']],
                'note_edits': [{'note_id': first_note['id'], 'lyric': '夏'}],
                'pitch_strokes': [{'note_id': first_note['id'], 'points': [[100, 45], [240, 85], [380, 45]]}],
            }
            res = tuning_workflow.run_session(session, opts)
            self.assertTrue(Path(res['output']).is_file())
            reloaded = ProjectNotes.load(Path(res['output']))
            reloaded_first = reloaded.visible([reloaded.editable[0]], 0.0, 99.0)[0]
            self.assertEqual(reloaded_first['lyric'], '夏')
            self.assertTrue(res['report']['curve_changes'], 'Expected automatic style + hand-drawn pitch stroke curves')
            self.assertIn('hand_pitch', res['report'])

    def test_09_settings_update_actions_no_deadlock_and_reminder_suppressed_on_about(self):
        settings_qml = (APP / 'src/quick_ui/SettingsAboutTab.qml').read_text(encoding='utf-8')
        self.assertNotIn('download.visible || applyUpdate.visible', settings_qml)
        self.assertIn('objectName: "settingsDownloadUpdate"', settings_qml)
        self.assertIn('objectName: "settingsFullMigrate"', settings_qml)
        self.assertIn('page.controller.startFullMigration()', settings_qml)

        startup_qml = (APP / 'src/quick_ui/StartupCards.qml').read_text(encoding='utf-8')
        self.assertIn('objectName: "updateDirectAction"', startup_qml)
        self.assertIn('const up = cards.update', startup_qml)

        # Verify QuickBridge._offer_update_reminder suppresses modal when already on updates/about
        bridge_src = (APP / 'src/vwa/ui/quick_bridge.py').read_text(encoding='utf-8')
        self.assertIn("if self.state.route == 'updates' and self._settings_tab == 'about':", bridge_src)

    def test_10_packaged_layout_can_import_update_tools_without_repo_root_on_syspath(self):
        # Regression: packaged installs put only <install>/src on sys.path (src/launch.py), while
        # updater.compatible_update lazily imports tools.update_apply from the install root. Dev
        # checkouts had the repository root on PYTHONPATH, so real 4.0.0 installs raised
        # ModuleNotFoundError: tools and silently broke update compatibility / full-package notices.
        import subprocess
        src = str(APP / 'src')
        code = (
            'import sys; '
            f'sys.path.insert(0, {src!r}); '
            'import vwa.app.updater; '
            'import tools.update_apply; '
            'print("PACKAGED_UPDATE_IMPORT_OK")'
        )
        env = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
        env['PYTHONUTF8'] = '1'
        # -I isolates the child from cwd/PYTHONPATH, leaving stdlib + the single <install>/src entry.
        result = subprocess.run([sys.executable, '-I', '-B', '-c', code], capture_output=True, text=True,
                                cwd=str(APP), env=env, timeout=180)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('PACKAGED_UPDATE_IMPORT_OK', result.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
