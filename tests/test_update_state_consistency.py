#!/usr/bin/env python3
"""Regression tests for VWA 4.0.5 update availability/plan/recovery consistency.

Run against an isolated checkout or installed source tree:

    set VWA_TEST_SOURCE=C:\\path\\to\\v4.0.5-checkout
    python tests\\test_update_state_consistency.py -v

The tests never touch the real D:\\VWA installation: every fixture is created
under a TemporaryDirectory and module-level roots are patched for its duration.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import zipfile

SOURCE_ROOT = Path(__file__).resolve().parents[1]
for entry in (SOURCE_ROOT / 'src', SOURCE_ROOT):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))
if os.environ.get('VWA_TEST_QT6_ROOT'):
    qt_root = Path(os.environ['VWA_TEST_QT6_ROOT'])
    if qt_root.is_dir() and str(qt_root) not in sys.path:
        sys.path.append(str(qt_root))

from vwa.app import updater  # noqa: E402
from vwa.state import workspace_settings  # noqa: E402
from tools import update_apply  # noqa: E402

try:
    from vwa.ui.quick_support import QuickSupport  # noqa: E402
except (ImportError, OSError) as _quick_error:  # pragma: no cover - depends on optional Qt runtime
    QuickSupport = None
    QUICK_IMPORT_ERROR = _quick_error
else:
    QUICK_IMPORT_ERROR = None


NOTES = '修复 VSQX 干声破音与音尾截断、GPU 曲线分批渲染；本轮更新说明。'


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_fixture(base: Path, version: str = '4.0.5', channel: str = 'stable'):
    """Create a minimal Quick installation root accepted by installed_for_program_update()."""
    root = base / 'VWA'
    root.mkdir(parents=True)
    meta = {
        'version': version,
        'channel': channel,
        'desktop_frontend': 'quick',
        'qt_version': '6.10.3',
    }
    (root / 'version.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    (root / 'dependencies').mkdir()
    manifest = root / 'dependencies/manifest.json'
    manifest.write_text('{"entries":[]}', encoding='utf-8')
    (root / 'VWA.exe').write_bytes(b'fixture-launcher')
    dll = root / 'runtime/qt6/PySide6/plugins/platforms/qwindows.dll'
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b'fixture-qt')
    runtime_sha = _sha(manifest.read_bytes())
    return root, runtime_sha


def make_inventory(root: Path, version: str, *, notes: str = NOTES, full_package_required: bool = False):
    runtime_sha = _sha((root / 'dependencies/manifest.json').read_bytes())
    inventory = {
        'version': version,
        'channel': 'stable',
        'release_notes': notes,
        'desktop_frontend': 'quick',
        'qt_version': '6.10.3',
        'min_inplace_version': '4.0.0',
        'target_runtime_sha256': runtime_sha,
        'program_update': {
            'name': 'VWA-Program-Update.zip',
            'bytes': 1234,
            'sha256': 'a' * 64,
            'runtime_sha256': runtime_sha,
            'desktop_frontend': 'quick',
            'qt_version': '6.10.3',
        },
    }
    if full_package_required:
        inventory['full_package_required'] = True
        inventory['full_package_notice'] = '需要下载完整便携包。'
    return inventory


def make_release_payload(root: Path, version: str, *, notes: str = NOTES,
                         full_package_required: bool = False, runtime_sha: str | None = None):
    runtime_sha = runtime_sha or _sha((root / 'dependencies/manifest.json').read_bytes())
    item = {
        'name': 'VWA-Program-Update.zip',
        'bytes': 1234,
        'sha256': 'a' * 64,
        'runtime_sha256': runtime_sha,
        'desktop_frontend': 'quick',
        'qt_version': '6.10.3',
    }
    return {
        'version': version,
        'available': True,
        'notes': notes,
        'url': updater.RELEASES + '/tag/v' + version,
        'update': item,
        'full_package_required': full_package_required,
        'full_package_notice': '需要下载完整便携包。' if full_package_required else '',
        'channel': 'stable',
        'requested_channel': 'stable',
        'installed_channel': 'stable',
    }


def new_state():
    """Construct SettingsState without reading/writing real user configuration."""
    state = workspace_settings.SettingsState.__new__(workspace_settings.SettingsState)
    state.sources = ('direct', 'auto')
    state.values = {
        'theme': 'dark',
        'download_source': 'direct',
        'update_channel': 'stable',
        'check_for_updates': True,
        'auto_download_updates': False,
        'auto_restart_updates': False,
    }
    state.preferences = {}
    state.release = {}
    state.update_plan = None
    state.pending_version = ''
    state.pending_notes = ''
    state.last_update_result = {}
    state.just_updated = {}
    state.restart_pending = False
    state.recovered_pending = False
    state.pending_banner_dismissed = False
    state.silent_download_state = ''
    state.silent_download_done = 0
    state.silent_download_total = 0
    state.large_update_available = False
    state.large_update_bytes = 0
    state.auto_restart_active = False
    state.restart_deferred = False
    state.restart_remaining = None
    state.operation_blockers = ()
    state.update = {'update_open': False, 'update_state': 'idle', 'message': '', 'done': 0, 'total': 0}
    state.tour_open = False
    state.tour_step = 0
    state.tour_mode = 'scenarios'
    state.whats_new_open = False
    return state


def write_pending(root: Path, version: str, *, stage_name: str = 'stage-test',
                  runtime_sha: str | None = None, write_plan: bool = True):
    runtime_sha = runtime_sha or _sha((root / 'dependencies/manifest.json').read_bytes())
    stage = root / 'cache/updates' / stage_name
    files = stage / 'files'
    files.mkdir(parents=True)
    plan = {
        'root': str(root), 'version': version, 'runtime_sha256': runtime_sha,
        'desktop_frontend': 'quick', 'qt_version': '6.10.3',
        'entries': [], 'state': 'ready',
    }
    plan_path = stage / 'plan.json'
    if write_plan:
        plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding='utf-8')
        receipt = {
            'plan': str(plan_path), 'version': version,
            'plan_sha256': _sha(plan_path.read_bytes()),
        }
        (root / 'cache/updates/pending.json').write_text(json.dumps(receipt), encoding='utf-8')
    downloads = root / 'cache/updates/downloads'
    downloads.mkdir(parents=True, exist_ok=True)
    archive = downloads / 'VWA-Program-Update.zip'
    archive.write_bytes(b'PK-fixture-update-archive')
    return plan_path, stage, archive


class _Signal:
    def __init__(self):
        self.emitted = 0

    def emit(self, *args):
        self.emitted += 1


class _Timer:
    def __init__(self):
        self.stopped = 0

    def stop(self):
        self.stopped += 1


class _FakeOwner:
    def __init__(self):
        self.closeReady = _Signal()


class _FakeSupport:
    """Minimal attribute surface used by QuickSupport._apply_restart_plan()."""

    def __init__(self, state):
        self.state = state
        self._restart_timer = _Timer()
        self.startupChanged = _Signal()
        self.workChanged = _Signal()
        self.owner = _FakeOwner()
        self._error_calls = []

    def _active_operation_names(self):
        return ()

    def _error(self, error):
        self._error_calls.append(str(error))
        self.state.update.update(update_state='failed', message=str(error)[:1600])
        self.startupChanged.emit()


class UpdateStateConsistencyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='vwa-update-state-test-')
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root, self.runtime_sha = make_fixture(self.base, '4.0.5')
        self._patches = [
            mock.patch.object(updater, 'ROOT', self.root),
            mock.patch.object(workspace_settings, 'ROOT', self.root),
            mock.patch.object(workspace_settings, 'DATA_ROOT', self.root),
        ]
        for patch in self._patches:
            patch.start()
            self.addCleanup(patch.stop)

    def _reader(self, payload):
        def reader(url, source, **kwargs):
            if url == updater.RELEASES + '/latest/download/release-assets.json':
                return json.dumps(payload, ensure_ascii=False)
            raise OSError('unexpected URL: ' + url)
        return reader

    def test_compatible_update_requires_strictly_newer_target(self):
        self.assertIsNone(updater.compatible_update(make_inventory(self.root, '4.0.5'), root=self.root))
        self.assertIsNone(updater.compatible_update(make_inventory(self.root, '4.0.4'), root=self.root))
        newer = updater.compatible_update(make_inventory(self.root, '4.0.6'), root=self.root)
        self.assertIsInstance(newer, dict)
        self.assertEqual(newer.get('name'), 'VWA-Program-Update.zip')

    def test_static_latest_same_version_has_no_actions_or_notes(self):
        release = updater.check_release('direct', reader=self._reader(make_inventory(self.root, '4.0.5')),
                                        channel='stable')
        self.assertFalse(release['available'])
        self.assertIsNone(release['update'])
        self.assertEqual(release['notes'], '')
        self.assertFalse(release['full_package_required'])

        state = new_state()
        state.set_release(release, startup=False)
        view = state.startup_view
        self.assertEqual(view['update_state'], 'current')
        self.assertEqual(view['message'], '暂无可用更新。')
        self.assertEqual(view['notes'], '')
        self.assertFalse(view['can_update'])
        self.assertFalse(view['apply_ready'])
        self.assertFalse(view['can_full_migrate'])

    def test_beta_channel_manifest_same_version_has_no_notes_even_when_update_none(self):
        manifest = {
            'schema': 1,
            'channels': {
                'stable': {'version': '4.0.5', 'notes': NOTES, 'assets_url': ''},
                'beta': {'version': '4.0.5', 'notes': NOTES, 'assets_url': ''},
            },
        }

        def reader(url, source, **kwargs):
            if url == updater.CHANNELS_URL:
                return json.dumps(manifest, ensure_ascii=False)
            raise OSError('unexpected URL: ' + url)

        release = updater.check_release('direct', reader=reader, channel='beta')
        self.assertFalse(release['available'])
        self.assertIsNone(release['update'])
        self.assertEqual(release['notes'], '')

    def test_rest_fallback_same_version_has_no_notes(self):
        body = {'tag_name': 'v4.0.5', 'prerelease': False, 'draft': False, 'body': NOTES}

        def reader(url, source, **kwargs):
            if url == updater.RELEASES + '/latest/download/release-assets.json':
                raise OSError('no static inventory')
            if url == updater.API:
                return json.dumps(body, ensure_ascii=False)
            raise OSError('unexpected URL: ' + url)

        release = updater.check_release('direct', reader=reader, channel='stable')
        self.assertFalse(release['available'])
        self.assertIsNone(release['update'])
        self.assertEqual(release['notes'], '')

    def test_newer_full_package_stays_available_without_download_or_migration_duplication(self):
        root, _ = make_fixture(self.base / 'newer-full', '4.0.4')
        with mock.patch.object(updater, 'ROOT', root), \
                mock.patch.object(workspace_settings, 'ROOT', root), \
                mock.patch.object(workspace_settings, 'DATA_ROOT', root):
            release = updater.check_release(
                'direct', reader=self._reader(make_inventory(root, '4.0.5', full_package_required=True)),
                channel='stable')
            self.assertTrue(release['available'])
            self.assertIsNone(release['update'])
            self.assertTrue(release['full_package_required'])
            self.assertIn('完整便携包', release['full_package_notice'])
            state = new_state()
            state.set_release(release, startup=False)
            view = state.startup_view
            self.assertFalse(view['can_update'])
            self.assertTrue(view['can_full_migrate'])
            self.assertEqual(view['notes'], NOTES)

    def test_legacy_release_guidance_remains_visible_without_actions(self):
        release = updater._release_from_inventory({
            'version': None,
            'archive': {'name': 'VWA-Windows-x64.zip'},
            'parts': ['part-1'],
        })
        self.assertTrue(release.get('legacy'))
        self.assertFalse(release.get('available'))
        self.assertIsNone(release.get('update'))
        state = new_state()
        state.set_release(release, startup=False)
        view = state.startup_view
        self.assertIn('尚未提供自动更新信息', view['notes'])
        self.assertFalse(view['can_update'])
        self.assertFalse(view['apply_ready'])
        self.assertFalse(view['can_full_migrate'])

    def test_prepare_update_rejects_unavailable_release_before_download(self):
        calls = []

        def downloader(*args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError('downloader must not be called for an unavailable release')

        release = make_release_payload(self.root, '4.0.5')
        release['available'] = False
        with mock.patch.dict(os.environ, {'VWA_TESTING': '0'}):
            with self.assertRaises(ValueError):
                updater.prepare_update(release, source='direct', root=self.root, downloader=downloader)
        self.assertEqual(calls, [])
        self.assertFalse((self.root / 'cache/updates/pending.json').exists())

    def test_prepare_program_update_rejects_not_newer_before_download(self):
        item = make_release_payload(self.root, '4.0.5')['update']
        calls = []

        def downloader(*args, **kwargs):
            calls.append(True)
            raise AssertionError('downloader must not be called for target <= installed')

        with self.assertRaises(ValueError):
            update_apply.prepare_program_update('4.0.5', item, self.root, downloader=downloader)
        self.assertEqual(calls, [])
        self.assertFalse((self.root / 'cache/updates/pending.json').exists())

    def test_prepare_runtime_patch_rejects_not_newer_before_download(self):
        item = {
            'name': 'VWA-Runtime-Patch.zip',
            'bytes': 2345,
            'sha256': 'b' * 64,
            'source_runtime_sha256': self.runtime_sha,
            'target_runtime_sha256': 'c' * 64,
            'desktop_frontend': 'quick',
            'qt_version': '6.10.3',
        }
        calls = []

        def downloader(*args, **kwargs):
            calls.append(True)
            raise AssertionError('downloader must not be called for target <= installed')

        with self.assertRaises(ValueError):
            update_apply.prepare_runtime_patch('4.0.5', item, self.root, downloader=downloader)
        self.assertEqual(calls, [])
        self.assertFalse((self.root / 'cache/updates/pending.json').exists())

    def test_prepare_update_still_stages_a_real_newer_package(self):
        old_root, runtime_sha = make_fixture(self.base / 'positive', '4.0.4')
        target_version = '4.0.5'
        archive = self.base / 'VWA-Program-Update.zip'
        required = sorted(update_apply.QUICK_PROGRAM_REQUIRED)
        entries = []
        contents = {}
        for name in required:
            if name == 'version.json':
                data = json.dumps({
                    'version': target_version, 'channel': 'stable',
                    'desktop_frontend': 'quick', 'qt_version': '6.10.3',
                }, ensure_ascii=False, indent=2).encode('utf-8')
            else:
                data = (SOURCE_ROOT / name).read_bytes()
            contents[name] = data
            entries.append({'file': name, 'bytes': len(data), 'sha256': _sha(data)})
        inventory = {
            'version': target_version, 'runtime_sha256': runtime_sha,
            'desktop_frontend': 'quick', 'qt_version': '6.10.3', 'entries': entries,
        }
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            for name, data in contents.items():
                zf.writestr(name, data)
            zf.writestr('update-inventory.json', json.dumps(inventory, ensure_ascii=False))
        package = archive.read_bytes()
        release = {
            'version': target_version, 'available': True, 'notes': NOTES,
            'update': {
                'name': archive.name, 'bytes': len(package), 'sha256': _sha(package),
                'runtime_sha256': runtime_sha, 'desktop_frontend': 'quick', 'qt_version': '6.10.3',
            },
            'full_package_required': False,
        }
        downloads = []

        def downloader(record, folder, report, cancel, source=None):
            downloads.append(record['name'])
            folder.mkdir(parents=True, exist_ok=True)
            destination = folder / record['name']
            shutil.copyfile(archive, destination)
            return destination

        with mock.patch.object(updater, 'ROOT', old_root), \
                mock.patch.object(workspace_settings, 'ROOT', old_root), \
                mock.patch.object(workspace_settings, 'DATA_ROOT', old_root):
            plan = updater.prepare_update(release, source='direct', root=old_root, downloader=downloader)
            self.assertTrue(Path(plan).is_file())
            self.assertEqual(downloads, ['VWA-Program-Update.zip'])
            receipt = updater.pending_update(old_root)
            self.assertIsInstance(receipt, dict)
            self.assertEqual(receipt.get('version'), target_version)
            recovery = workspace_settings.load_update_recovery(old_root)
            self.assertIsInstance(recovery.get('pending'), dict)
            state = new_state()
            self.assertTrue(state.restore_update_recovery(recovery))
            view = state.startup_view
            self.assertTrue(view['apply_ready'])
            self.assertFalse(view['can_update'])
            self.assertFalse(view['can_full_migrate'])
            self.assertEqual(view['notes'], NOTES)
            self.assertTrue(view['pending_banner_visible'])
            # A fresh apply receives the staged 4.0.5 plan on a 4.0.4 fixture.
            applied = update_apply.apply_update(plan)
            self.assertEqual(applied.get('state'), 'passed')
            self.assertEqual(json.loads((old_root / 'version.json').read_text(encoding='utf-8'))['version'],
                             target_version)
            self.assertFalse((old_root / 'cache/updates/pending.json').exists())

    def test_set_update_plan_rejects_same_version_and_cleans_cache(self):
        state = new_state()
        state.set_release(make_release_payload(self.root, '4.0.6'), startup=False)
        plan, stage, archive = write_pending(self.root, '4.0.5')
        accepted = state.set_update_plan(plan, '4.0.5')
        self.assertFalse(accepted)
        self.assertIsNone(state.update_plan)
        self.assertFalse(state.restart_pending)
        self.assertEqual(state.update['update_state'], 'failed')
        self.assertIn('请重新检查更新', state.update['message'])
        view = state.startup_view
        self.assertFalse(view['apply_ready'])
        self.assertFalse(view['can_update'])
        self.assertFalse(view['can_full_migrate'])
        self.assertEqual(view['notes'], '')
        self.assertFalse((self.root / 'cache/updates/pending.json').exists())
        self.assertFalse(stage.exists())
        self.assertFalse(archive.exists())

    def test_set_release_reconciles_stale_pending_instead_of_keeping_apply_ready(self):
        state = new_state()
        # Simulate a stale plan whose target has just become the installed version.
        plan, stage, archive = write_pending(self.root, '4.0.5')
        state.update_plan = plan
        state.pending_version = '4.0.5'
        state.pending_notes = NOTES
        state.restart_pending = True
        state.recovered_pending = True
        state.release = {
            'version': '4.0.5', 'available': True, 'update': None,
            'notes': NOTES, 'pending_plan': str(plan),
        }
        release = updater.check_release('direct', reader=self._reader(make_inventory(self.root, '4.0.5')),
                                        channel='stable')
        state.set_release(release, startup=False)
        view = state.startup_view
        self.assertEqual(view['update_state'], 'current')
        self.assertEqual(view['notes'], '')
        self.assertFalse(view['can_update'])
        self.assertFalse(view['apply_ready'])
        self.assertFalse(view['can_full_migrate'])
        self.assertIsNone(state.update_plan)
        self.assertFalse(stage.exists())
        self.assertFalse(archive.exists())

    def test_pending_target_not_newer_is_superseded_and_cache_cleaned(self):
        plan, stage, archive = write_pending(self.root, '4.0.5')
        prior_result = {'state': 'passed', 'version': '4.0.5', 'files': 396}
        (self.root / 'cache/updates/last-result.json').write_text(json.dumps(prior_result), encoding='utf-8')

        self.assertIsNone(updater.pending_update(self.root))
        self.assertFalse((self.root / 'cache/updates/pending.json').exists())
        rejected = json.loads((self.root / 'cache/updates/pending-rejected.json').read_text(encoding='utf-8'))
        self.assertEqual(rejected['state'], 'superseded')
        self.assertEqual(rejected['reason'], 'target_not_newer')
        self.assertEqual(rejected['version'], '4.0.5')
        self.assertEqual(rejected['installed_version'], '4.0.5')
        self.assertEqual(json.loads((self.root / 'cache/updates/last-result.json').read_text(encoding='utf-8')),
                         prior_result)
        # Recovery reclaims stale stage/archive once the superseded receipt is observed.
        workspace_settings.load_update_recovery(self.root)
        self.assertFalse(stage.exists())
        self.assertFalse(archive.exists())

    def test_legacy_failed_target_not_newer_receipt_is_suppressed_and_cleaned(self):
        (self.root / 'cache/updates').mkdir(parents=True)
        legacy = {
            'state': 'failed', 'reason': 'target_not_newer', 'version': '4.0.5',
            'installed_version': '4.0.5',
            'error': '更新目标 4.0.5 不高于当前安装版本 4.0.5，已忽略旧 pending；暂存文件已保留。',
        }
        (self.root / 'cache/updates/last-result.json').write_text(json.dumps(legacy, ensure_ascii=False),
                                                                   encoding='utf-8')
        (self.root / 'cache/updates/pending-rejected.json').write_text(json.dumps({
            'state': 'rejected', 'reason': 'target_not_newer', 'version': '4.0.5',
            'installed_version': '4.0.5', 'message': legacy['error'],
        }, ensure_ascii=False), encoding='utf-8')
        stage = self.root / 'cache/updates/stage-legacy'
        (stage / 'files').mkdir(parents=True)
        archive = self.root / 'cache/updates/downloads/VWA-Program-Update.zip'
        archive.parent.mkdir(parents=True)
        archive.write_bytes(b'PK-legacy')

        recovery = workspace_settings.load_update_recovery(self.root)
        self.assertIsNone(recovery['pending'])
        self.assertIsNone(recovery['last_result'])
        self.assertIsNone(recovery['just_updated'])
        rewritten = json.loads((self.root / 'cache/updates/last-result.json').read_text(encoding='utf-8'))
        self.assertEqual(rewritten['state'], 'superseded')
        rewritten_rejected = json.loads(
            (self.root / 'cache/updates/pending-rejected.json').read_text(encoding='utf-8'))
        self.assertEqual(rewritten_rejected['state'], 'superseded')
        self.assertEqual(rewritten_rejected['installed_version'], '4.0.5')
        self.assertFalse(stage.exists())
        self.assertFalse(archive.exists())

        state = new_state()
        state.restore_update_recovery(recovery)
        view = state.startup_view
        self.assertNotIn('上次更新未完成', view['message'])
        self.assertFalse(view['apply_ready'])

    def test_valid_newer_pending_still_restores_and_keeps_cache(self):
        plan, stage, archive = write_pending(self.root, '4.0.6')
        (self.root / 'cache/updates/last-notice.json').write_text(
            json.dumps({'version': '4.0.6', 'notes': NOTES}, ensure_ascii=False), encoding='utf-8')
        recovery = workspace_settings.load_update_recovery(self.root)
        self.assertIsInstance(recovery.get('pending'), dict)
        self.assertEqual(recovery['pending']['version'], '4.0.6')
        self.assertTrue(stage.exists())
        self.assertTrue(archive.exists())

        state = new_state()
        self.assertTrue(state.restore_update_recovery(recovery))
        view = state.startup_view
        self.assertTrue(view['apply_ready'])
        self.assertTrue(view['pending_banner_visible'])
        self.assertEqual(view['pending_version'], '4.0.6')
        self.assertEqual(view['notes'], NOTES)
        self.assertFalse(view['can_update'])
        self.assertFalse(view['can_full_migrate'])

    def test_newer_release_supersedes_valid_pending_and_discards_old_cache(self):
        plan, stage, archive = write_pending(self.root, '4.0.6')
        state = new_state()
        self.assertTrue(state.restore_update_recovery({
            'pending': {'version': '4.0.6', 'plan': str(plan), 'notes': NOTES},
            'last_result': None, 'just_updated': None,
        }))
        self.assertTrue(state.startup_view['apply_ready'])
        state.set_release(make_release_payload(self.root, '4.0.7', notes='4.0.7 更新说明'), startup=False)
        view = state.startup_view
        self.assertEqual(view['version'], '4.0.7')
        self.assertEqual(view['notes'], '4.0.7 更新说明')
        self.assertTrue(view['can_update'])
        self.assertFalse(view['apply_ready'])
        self.assertFalse(view['can_full_migrate'])
        self.assertEqual(view['update_state'], 'available')
        self.assertIsNone(state.update_plan)
        self.assertFalse(state.restart_pending)
        self.assertFalse((self.root / 'cache/updates/pending.json').exists())
        self.assertFalse(stage.exists())
        self.assertFalse(archive.exists())

    def test_genuine_failed_receipt_still_surfaces(self):
        (self.root / 'cache/updates').mkdir(parents=True)
        failure = {
            'state': 'failed', 'reason': 'checksum_mismatch', 'version': '4.0.6',
            'installed_version': '4.0.5', 'error': '程序更新包校验失败。',
        }
        (self.root / 'cache/updates/last-result.json').write_text(
            json.dumps(failure, ensure_ascii=False), encoding='utf-8')
        recovery = workspace_settings.load_update_recovery(self.root)
        self.assertIsInstance(recovery['last_result'], dict)
        self.assertEqual(recovery['last_result']['reason'], 'checksum_mismatch')
        state = new_state()
        state.restore_update_recovery(recovery)
        view = state.startup_view
        self.assertEqual(view['last_update_error_code'], 'checksum_mismatch')
        self.assertIn('校验', view['message'])
        self.assertEqual(view['update_state'], 'failed')
        self.assertFalse(view['apply_ready'])

    def test_restore_update_recovery_rechecks_target_version(self):
        plan, stage, archive = write_pending(self.root, '4.0.5')
        recovery = {
            'pending': {'version': '4.0.5', 'plan': str(plan), 'notes': NOTES},
            'last_result': None,
            'just_updated': None,
        }
        state = new_state()
        self.assertFalse(state.restore_update_recovery(recovery))
        view = state.startup_view
        self.assertFalse(view['apply_ready'])
        self.assertIsNone(state.update_plan)
        self.assertFalse((self.root / 'cache/updates/pending.json').exists())
        self.assertFalse(stage.exists())
        self.assertFalse(archive.exists())

    def test_auto_restart_stops_and_clears_when_target_becomes_installed(self):
        plan, stage, archive = write_pending(self.root, '4.0.6')
        state = new_state()
        self.assertTrue(state.restore_update_recovery({
            'pending': {'version': '4.0.6', 'plan': str(plan), 'notes': NOTES},
            'last_result': None, 'just_updated': None,
        }))
        self.assertTrue(state.begin_auto_restart())
        self.assertTrue(state.auto_restart_active)
        state.restart_remaining = 0
        # Simulate the installation completing through another path while countdown runs.
        meta = json.loads((self.root / 'version.json').read_text(encoding='utf-8'))
        meta['version'] = '4.0.6'
        (self.root / 'version.json').write_text(json.dumps(meta), encoding='utf-8')
        self.assertFalse(state.tick_auto_restart(()))
        self.assertFalse(state.auto_restart_active)
        self.assertFalse(state.restart_pending)
        self.assertIsNone(state.update_plan)
        self.assertEqual(state.update['update_state'], 'failed')
        self.assertIn('请重新检查更新', state.update['message'])
        self.assertFalse(state.startup_view['apply_ready'])
        self.assertFalse((self.root / 'cache/updates/pending.json').exists())
        self.assertFalse(stage.exists())

    def test_apply_helper_classifies_not_newer_as_superseded(self):
        plan, stage, archive = write_pending(self.root, '4.0.5')
        with self.assertRaises(ValueError) as caught:
            update_apply.apply_update(plan)
        self.assertEqual(type(caught.exception).__name__, 'SupersededUpdate')
        self.assertFalse((self.root / 'cache/updates/pending.json').exists())
        last = json.loads((self.root / 'cache/updates/last-result.json').read_text(encoding='utf-8'))
        self.assertEqual(last.get('state'), 'superseded')
        self.assertEqual(last.get('reason'), 'target_not_newer')
        self.assertEqual(last.get('installed_version'), '4.0.5')
        rejected = json.loads((self.root / 'cache/updates/pending-rejected.json').read_text(encoding='utf-8'))
        self.assertEqual(rejected.get('state'), 'superseded')
        # The next startup recognises the superseded receipt and removes the orphan cache.
        recovery = workspace_settings.load_update_recovery(self.root)
        self.assertIsNone(recovery['last_result'])
        self.assertFalse(stage.exists())
        self.assertFalse(archive.exists())

    def test_apply_helper_main_preserves_superseded_disposition(self):
        plan, stage, archive = write_pending(self.root, '4.0.5')
        argv = ['update_apply.py', '--plan', str(plan), '--parent', '0', '--launcher-parent', '0']
        with mock.patch.object(sys, 'argv', argv), \
                mock.patch.object(update_apply, 'wait_for_exit'), \
                mock.patch.object(update_apply.subprocess, 'Popen') as popen:
            rc = update_apply.main()
        self.assertEqual(rc, 1)
        popen.assert_called_once()
        last = json.loads((self.root / 'cache/updates/last-result.json').read_text(encoding='utf-8'))
        self.assertEqual(last.get('state'), 'superseded')
        self.assertEqual(last.get('reason'), 'target_not_newer')
        self.assertEqual(last.get('version'), '4.0.5')
        self.assertEqual(last.get('installed_version'), '4.0.5')
        recovery = workspace_settings.load_update_recovery(self.root)
        self.assertIsNone(recovery['last_result'])
        self.assertFalse(stage.exists())
        self.assertFalse(archive.exists())

    def test_discard_pending_plan_finds_data_root_for_velopack_marker(self):
        data_root = self.base / 'data-root'
        marker = data_root / 'cache/updates/velopack-pending.json'
        marker.parent.mkdir(parents=True)
        marker.write_text('{"kind":"velopack","version":"4.0.6"}', encoding='utf-8')
        app_root = self.base / 'app-root'
        app_root.mkdir()
        updater.discard_pending_plan(app_root, marker)
        self.assertFalse(marker.exists())

    @unittest.skipIf(QuickSupport is None, f'QuickSupport unavailable: {QUICK_IMPORT_ERROR}')
    def test_apply_failure_rolls_back_all_plan_state_and_cache(self):
        state = new_state()
        plan, stage, archive = write_pending(self.root, '4.0.6')
        self.assertTrue(state.restore_update_recovery({
            'pending': {'version': '4.0.6', 'plan': str(plan), 'notes': NOTES},
            'last_result': None, 'just_updated': None,
        }))
        self.assertTrue(state.startup_view['apply_ready'])
        fake = _FakeSupport(state)
        with mock.patch.dict(os.environ, {'VWA_TESTING': '0'}), \
                mock.patch.object(updater, 'restart_to_apply',
                                  side_effect=ValueError('待安装计划已变化，请重新检查更新。')):
            self.assertFalse(QuickSupport._apply_restart_plan(fake))
        self.assertEqual(fake._error_calls, [])
        self.assertGreaterEqual(fake._restart_timer.stopped, 1)
        self.assertIsNone(state.update_plan)
        self.assertEqual(state.pending_version, '')
        self.assertEqual(state.pending_notes, '')
        self.assertFalse(state.restart_pending)
        self.assertFalse(state.recovered_pending)
        self.assertFalse(state.pending_banner_dismissed)
        self.assertFalse(state.auto_restart_active)
        self.assertFalse(state.restart_deferred)
        self.assertIsNone(state.restart_remaining)
        self.assertEqual(state.operation_blockers, ())
        self.assertEqual(state.update['update_state'], 'failed')
        self.assertEqual(state.update['message'], '更新计划已失效，请重新检查更新。')
        view = state.startup_view
        self.assertFalse(view['apply_ready'])
        self.assertFalse(view['can_update'])
        self.assertFalse(view['can_full_migrate'])
        self.assertFalse(view['pending_banner_visible'])
        self.assertEqual(view['notes'], '')
        self.assertFalse((self.root / 'cache/updates/pending.json').exists())
        self.assertFalse(stage.exists())
        self.assertFalse(archive.exists())

        # A second application attempt cannot repeat the old failure loop.
        before = fake.startupChanged.emitted
        with mock.patch.object(updater, 'restart_to_apply') as restart:
            self.assertFalse(QuickSupport._apply_restart_plan(fake))
            restart.assert_not_called()
        self.assertEqual(state.update['message'], '更新计划已失效，请重新检查更新。')
        self.assertGreater(fake.startupChanged.emitted, before)

    @unittest.skipIf(QuickSupport is None, f'QuickSupport unavailable: {QUICK_IMPORT_ERROR}')
    def test_transient_apply_launch_error_keeps_valid_plan_for_retry(self):
        state = new_state()
        plan, stage, archive = write_pending(self.root, '4.0.6')
        self.assertTrue(state.restore_update_recovery({
            'pending': {'version': '4.0.6', 'plan': str(plan), 'notes': NOTES},
            'last_result': None, 'just_updated': None,
        }))
        fake = _FakeSupport(state)
        with mock.patch.dict(os.environ, {'VWA_TESTING': '0'}), \
                mock.patch.object(updater, 'restart_to_apply',
                                  side_effect=PermissionError(13, 'Access is denied')):
            self.assertFalse(QuickSupport._apply_restart_plan(fake))
        self.assertTrue(state.startup_view['apply_ready'])
        self.assertIsNotNone(state.update_plan)
        self.assertTrue(state.restart_pending)
        self.assertEqual(state.update['update_state'], 'downloaded')
        self.assertIn('启动失败', state.update['message'])
        self.assertIn('可重试', state.update['message'])
        self.assertGreaterEqual(fake._restart_timer.stopped, 1)
        self.assertEqual(fake._error_calls, [])
        self.assertTrue((self.root / 'cache/updates/pending.json').exists())
        self.assertTrue(stage.exists())
        self.assertTrue(archive.exists())

        # Once the transient launch failure is gone, the retained plan works.
        with mock.patch.dict(os.environ, {'VWA_TESTING': '0'}), \
                mock.patch.object(updater, 'restart_to_apply', return_value=None):
            self.assertTrue(QuickSupport._apply_restart_plan(fake))
        self.assertEqual(fake.owner.closeReady.emitted, 1)

    def test_qml_exposes_notes_only_for_available_release_and_gates_failed_actions(self):
        settings = (SOURCE_ROOT / 'src/quick_ui/SettingsPage.qml').read_text(encoding='utf-8')
        startup = (SOURCE_ROOT / 'src/quick_ui/StartupCards.qml').read_text(encoding='utf-8')
        self.assertTrue('readonly property bool actionable: page.update.update_state !== "failed"' in settings,
                        'SettingsPage.qml must make failed state non-actionable')
        self.assertTrue('readonly property bool showDownload: !!page.update.can_update && !page.update.apply_ready' in settings,
                        'SettingsPage.qml must derive download from can_update')
        self.assertTrue('&& actionable && page.update.update_state !== "downloading"' in settings,
                        'SettingsPage.qml must gate download on failed/updating state')
        self.assertTrue('readonly property bool showFullMigrate: !!page.update.can_full_migrate && !page.update.apply_ready && actionable' in settings,
                        'SettingsPage.qml must gate full migration on failed state')
        self.assertTrue('readonly property bool updateActionable: !!cards.update.apply_ready' in startup,
                        'StartupCards.qml must use the shared action predicate')
        self.assertTrue('visible: cards.updateActionable' in startup,
                        'StartupCards.qml must render its action from updateActionable')


if __name__ == '__main__':
    unittest.main(verbosity=2)
