"""Updater routing, exit data-safety, download self-heal, and CapabilityRegistry tests."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import update_apply as ua
from vwa.app import capability_registry, parallel_download, updater
from vwa.app.vwa_config import load_validated_config, save_config_changes
from vwa.app.vwa_net import _proxy_preferences
from vwa.preparation.preparation_capabilities import (
    separation_requirements,
    separation_uses_mdx,
)
from vwa.preparation.preparation_commands import PreparationDraft
from vwa.state.workspace_controller import WorkspaceController
from vwa.state.workspace_settings import SettingsState


class UpdaterAndDownloadHardeningTests(unittest.TestCase):
    def test_auto_stable_routes_modelscope_first_even_with_custom_reader(self):
        visited = []
        channels = json.dumps({
            'schema': 1,
            'channels': {
                'stable': {
                    'version': '4.3.0',
                    'channel': 'stable',
                    'notes': 'v4.3.0',
                    'mirror_bases': [{
                        'id': 'modelscope',
                        'base_url': 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/' + ('b' * 40) + '/v4.3.0',
                        'priority': 5,
                        'region': 'cn',
                    }],
                }
            },
        })

        def reader(url, route, **kwargs):
            visited.append(url)
            if url == updater.MODELSCOPE_CHANNELS_URL:
                return channels
            raise OSError('simulated timeout fetching release-assets.json')

        with patch.object(updater, 'current_version', return_value='4.2.4'), \
             patch.object(updater, 'current_channel', return_value='stable'):
            rel = updater.check_release('auto', reader=reader, channel='stable')

        self.assertEqual(visited[0], updater.MODELSCOPE_CHANNELS_URL)
        self.assertTrue(rel['available'])
        self.assertIsNone(rel['update'])
        self.assertEqual(rel['status'], 'metadata_unavailable')
        self.assertIn('simulated timeout', rel['metadata_error'])

        # UI state must NOT falsely treat metadata_unavailable as "full package required".
        state = SettingsState((('自动', 'auto'),))
        with patch.object(SettingsState, 'installed_quick_frontend', return_value=True):
            state.set_release(rel, startup=False)
            view = state.startup_view
        self.assertFalse(view['can_full_migrate'])
        self.assertEqual(view['error_code'], 'network_error')
        self.assertIn('暂时无法读取更新清单', view['message'])

    def test_custom_proxy_url_persists_across_reload_and_vwa_net(self):
        with tempfile.TemporaryDirectory(prefix='vwa-proxy-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            save_config_changes({'network_proxy_mode': 'custom', 'proxy_url': 'http://127.0.0.1:7897'}, root)
            cfg, _ = load_validated_config(root)
            self.assertEqual(cfg['proxy_url'], 'http://127.0.0.1:7897')
            self.assertEqual(cfg['network_storage']['proxy_url'], 'http://127.0.0.1:7897')
            mode, url = _proxy_preferences(root)
            self.assertEqual((mode, url), ('custom', 'http://127.0.0.1:7897'))
            save_config_changes({'proxy_url': ''}, root)
            mode2, url2 = _proxy_preferences(root)
            self.assertEqual((mode2, url2), ('custom', ''))

    def test_parallel_download_self_heals_corrupt_segments_once(self):
        payload = b'VWA-SEGMENTS-SELF-HEAL-PAYLOAD' * 200
        digest = hashlib.sha256(payload).hexdigest()
        item = {
            'name': 'fixture.bin',
            'bytes': len(payload),
            'sha256': digest,
            'url': 'https://example.invalid/fixture.bin',
        }
        with tempfile.TemporaryDirectory(prefix='vwa-pdl-', ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp)
            stage = folder / 'fixture.bin.segments'
            stage.mkdir()
            (stage / 'segments.json').write_text('{corrupt-json', encoding='utf-8')
            (stage / 'data.part').write_bytes(b'short')

            class FakeResponse:
                def __init__(self, start, end):
                    self.status = 206
                    self._buf = payload[start:end + 1]
                    self._pos = 0
                    self.headers = {'Content-Range': f'bytes {start}-{end}/{len(payload)}'}
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def read1(self, n):
                    chunk = self._buf[self._pos:self._pos + n]
                    self._pos += len(chunk)
                    return chunk
                read = read1

            def opener(req, timeout=30, **kwargs):
                hdr = req.get_header('Range')
                assert hdr and hdr.startswith('bytes=')
                start_s, end_s = hdr[6:].split('-')
                return FakeResponse(int(start_s), int(end_s))

            out = parallel_download.download(
                item, folder, lambda *a: None, workers=2, segment_bytes=2048,
                routes=('https://example.invalid/fixture.bin',), opener=opener,
            )
            self.assertEqual(out.read_bytes(), payload)
            self.assertFalse(stage.exists())

    def test_update_apply_reparse_allows_onedrive_and_preserves_pending_pre_swap(self):
        class FakeStat:
            st_file_attributes = 1024
            st_reparse_tag = 0x9000601A  # IO_REPARSE_TAG_CLOUD (OneDrive)

        class FakeJunctionStat:
            st_file_attributes = 1024
            st_reparse_tag = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT

        with tempfile.TemporaryDirectory(prefix='vwa-reparse-', ignore_cleanup_errors=True) as tmp:
            p = Path(tmp) / 'file.txt'
            p.write_text('ok', encoding='utf-8')
            self.assertFalse(ua._is_link_reparse(p, FakeStat()))
            self.assertTrue(ua._is_link_reparse(p, FakeJunctionStat()))

        self.assertTrue(ua._should_preserve_pending('installation_busy'))
        self.assertTrue(ua._should_preserve_pending('wait_exit_timeout'))
        self.assertTrue(ua._should_preserve_pending('disk_space_insufficient'))
        self.assertFalse(ua._should_preserve_pending('permission_or_file_lock', touched=True, rolled_back=True))
        self.assertFalse(ua._should_preserve_pending('plan_invalid'))
        self.assertFalse(ua._should_preserve_pending('package_integrity_failed'))

    def test_update_apply_busy_wait_polls_before_giving_up(self):
        calls = ['busy', 'busy', '']
        with patch.object(ua, 'installation_busy', side_effect=lambda _root: calls.pop(0) if calls else ''):
            self.assertEqual(ua._wait_until_not_busy(Path('.'), timeout=1.0, poll=0.01), '')

    def test_main_qml_install_button_never_silently_discards_chorus(self):
        root = Path(__file__).resolve().parents[1]
        qml = (root / 'src/quick_ui/Main.qml').read_text(encoding='utf-8')
        idx = qml.index('objectName: "pendingUpdateInstallButton"')
        snippet = qml[idx:idx + 520]
        self.assertIn('applyUpdate()', snippet)
        self.assertNotIn('discardChorusOnExit = true', snippet)

    def test_update_exit_handshake_blocks_helper_until_chorus_decision(self):
        try:
            from vwa.ui.quick_support import QuickSupport
        except ImportError:
            self.skipTest('PySide6 not installed in pure-Python L0 environment')

        class FakeSignal:
            def __init__(self): self.calls = 0
            def emit(self): self.calls += 1

        class FakeOwner:
            chorusHasUnsavedChanges = True
            _pending_update_apply = False
            closeReady = FakeSignal()
            updateExitNeedsDecision = FakeSignal()
            def _save_all_and_flush(self, *, notify=False): return True

        class FakeSupport:
            _apply_restart_plan = QuickSupport._apply_restart_plan
            def __init__(self):
                self.owner = FakeOwner()
                self.startupChanged = FakeSignal()
                self.state = SettingsState((('自动', 'auto'),))
                self.state.update_plan = Path('dummy-plan.json')
                self.state.pending_version = '4.3.0'
                self.state.restart_pending = True
            def _active_operation_names(self): return ()

        sup = FakeSupport()
        with patch.object(SettingsState, 'installed_quick_frontend', return_value=True), \
             patch.object(updater, 'restart_to_apply') as spawn:
            self.assertFalse(sup._apply_restart_plan(from_auto_restart=False))
            spawn.assert_not_called()
            self.assertTrue(sup.owner._pending_update_apply)
            self.assertEqual(sup.owner.updateExitNeedsDecision.calls, 1)
            self.assertEqual(sup.owner.closeReady.calls, 0)
            self.assertIsNotNone(sup.state.update_plan)

            sup.owner._pending_update_apply = False
            self.assertFalse(sup._apply_restart_plan(from_auto_restart=True))
            spawn.assert_not_called()
            self.assertTrue(sup.state.restart_deferred)
            self.assertIsNotNone(sup.state.update_plan)


class CapabilityRegistryAndPreflightTests(unittest.TestCase):
    def test_separation_plan_parity_fixes_duality_and_roformer_mdx_bugs(self):
        for mode in ('duality', 'duality_karaoke'):
            req = {'voice_mode': mode}
            needs_uvr, needs_kara = separation_uses_mdx(req, {'separation'})
            self.assertFalse(needs_uvr, f'{mode} must never require uvr_inst')
            self.assertFalse(needs_kara, f'{mode} must never require builtin')
            ids = [r.component_id for r in separation_requirements(req, {'separation'})]
            self.assertIn('duality_kara2', ids)
            self.assertNotIn('uvr_inst', ids)
            if mode == 'duality_karaoke':
                self.assertIn('roformer_onnx', ids)

        for mode, second in (('roformer_onnx', 'roformer_onnx'), ('roformer', 'roformer')):
            req = {'voice_mode': mode}
            needs_uvr, needs_kara = separation_uses_mdx(req, {'separation'})
            self.assertTrue(needs_uvr, f'{mode} cascade must require uvr_inst')
            self.assertFalse(needs_kara)
            ids = [r.component_id for r in separation_requirements(req, {'separation'})]
            self.assertEqual(ids, ['uvr_inst', second])

        needs_uvr, needs_kara = separation_uses_mdx({'voice_mode': 'single'}, {'separation'})
        self.assertTrue(needs_uvr)
        self.assertFalse(needs_kara)

        needs_uvr, needs_kara = separation_uses_mdx({'voice_mode': 'dual'}, {'separation'})
        self.assertTrue(needs_uvr)
        self.assertTrue(needs_kara)

        needs_uvr, needs_kara = separation_uses_mdx({'voice_mode': 'single', 'single_separator': 'duality'}, {'separation'})
        self.assertFalse(needs_uvr)
        self.assertFalse(needs_kara)

    def test_capability_registry_unknown_state_and_deduplication(self):
        reg = capability_registry.DEFAULT_CAPABILITY_REGISTRY
        req = capability_registry.CapabilityRequest(
            workflow='preparation',
            action='execute',
            requirements=(
                capability_registry.Requirement('duality_kara2', stage='separation'),
                capability_registry.Requirement('rmvpe', stage='midi'),
                capability_registry.Requirement('dereverb_foxjoy', stage='midi', kind='optional'),
            ),
        )
        plan_unknown = reg.plan(req, {}, generation=1)
        self.assertFalse(plan_unknown.ready)
        self.assertIn('duality_kara2', plan_unknown.missing_ids)
        self.assertIn('rmvpe', plan_unknown.missing_ids)
        self.assertNotIn('dereverb_foxjoy', plan_unknown.missing_ids)

        inv = {
            'duality_kara2': capability_registry.ComponentHealth('duality_kara2', 'ready'),
            'rmvpe': capability_registry.ComponentHealth('rmvpe', 'ready'),
            'dereverb_foxjoy': capability_registry.ComponentHealth('dereverb_foxjoy', 'missing'),
        }
        plan_ready = reg.plan(req, inv, generation=2)
        self.assertTrue(plan_ready.ready)
        self.assertEqual(plan_ready.state, 'ready')

        inv_missing = {
            'duality_kara2': capability_registry.ComponentHealth(
                'duality_kara2', 'missing', missing_bytes=100, reserve_bytes=None),
            'rmvpe': capability_registry.ComponentHealth('rmvpe', 'ready'),
        }
        plan_missing = reg.plan(req, inv_missing, generation=3)
        self.assertIsNone(plan_missing.reserve_bytes)
        self.assertIn('space_unknown', plan_missing.blocking_codes)

    def test_workspace_controller_and_preparation_request_agree_on_core_with_duality(self):
        ready_set = {'ffmpeg', 'export_engine', 'expression', 'duality_kara2', 'game', 'rmvpe', 'tifa', 'romaji_asr', 'kashi_g2p'}
        all_ids = tuple(capability_registry.COMPONENT_METADATA)
        rows = [
            {
                'id': cid,
                'title': cid,
                'status': 'ready' if cid in ready_set else 'missing',
                'can_install': cid not in ready_set,
                'download_bytes': 0 if cid in ready_set else 1024,
                'required_bytes': 1024,
                'installed_bytes': 1024 if cid in ready_set else 0,
            }
            for cid in all_ids
        ]
        ctrl = WorkspaceController({})
        ctrl.draft = PreparationDraft(voice_mode='duality').edit('language', 'ja')
        ctrl.rows = rows
        ctrl.rows_runtime = ctrl.runtime
        plan = ctrl.component_plan
        self.assertTrue(plan['ready'])
        self.assertEqual(plan['missingIds'], [])
        self.assertNotIn('uvr_inst', plan['allRequired'])

        ctrl.draft = PreparationDraft(voice_mode='roformer_onnx').edit('language', 'ja')
        plan2 = ctrl.component_plan
        self.assertIn('uvr_inst', plan2['missingIds'])
        self.assertIn('roformer_onnx', plan2['missingIds'])

    def test_task_features_omits_mdx_for_duality_and_includes_for_roformer(self):
        from vwa.app.dependency_profiles import group, task_features

        self.assertEqual(group('dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx'), 'uvr_inst')
        self.assertEqual(group('models/UVR_MDXNET_KARA_2.onnx'), 'builtin')
        self.assertEqual(group('models/来源说明.md'), 'core')

        f_duality = task_features({'voice_mode': 'duality'}, {'separation'})
        self.assertNotIn('uvr_inst', f_duality)
        self.assertNotIn('builtin', f_duality)

        f_roformer = task_features({'voice_mode': 'roformer_onnx'}, {'separation'})
        self.assertIn('uvr_inst', f_roformer)
        self.assertNotIn('builtin', f_roformer)

        f_dual = task_features({'voice_mode': 'dual'}, {'separation'})
        self.assertIn('uvr_inst', f_dual)
        self.assertIn('builtin', f_dual)


if __name__ == '__main__':
    unittest.main()
