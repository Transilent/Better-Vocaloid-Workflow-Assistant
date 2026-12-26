"""Regression suite for VWA 4.0.0 GA Wave A P0 blockers."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zipfile

APP = Path(__file__).resolve().parents[1]
for _entry in (str(APP), str(APP / 'src')):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)


class WaveAGABlockersTests(unittest.TestCase):
    def test_v2m_runtime_pitch_only_skips_qwen_dll_and_exports_env(self):
        from vwa.app import v2m_runtime

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / 'v2m'
            root.mkdir()
            with patch.object(v2m_runtime, 'load_config', return_value={'ffmpeg': str(root / 'ffmpeg.exe')}), \
                 patch.object(v2m_runtime, 'DATA_ROOT', Path(tmp)), \
                 patch.object(v2m_runtime, 'ROOT', Path(tmp)):
                ctx = v2m_runtime.configure_stage_context(root, pitch_only=True)
                self.assertTrue(ctx.pitch_only)
                self.assertIsNone(ctx.qwen_bin_dir)
                self.assertEqual(os.environ.get('VOCALFLOW_V2M_PITCH_ONLY'), '1')
                os.environ.pop('VOCALFLOW_V2M_ROOT', None)
                os.environ.pop('VOCALFLOW_V2M_PITCH_ONLY', None)

    def test_feature_components_tracks_and_installs_qwen_runtime_files(self):
        from vwa.app import feature_components as features

        rev = 'b' * 40
        weight_payload = b'qwen-weight-fixture'
        dll_payload = b'llama-dll-fixture'
        weight_rel = 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml/w.onnx'
        dll_rel = 'dependencies/vocal2midi/inference/qwen3asr_dml/bin/llama.dll'

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            archive_src = root / 'qwen-rt.zip'
            with zipfile.ZipFile(archive_src, 'w') as zf:
                zf.writestr('VWA/' + dll_rel, dll_payload)
            archive_bytes = archive_src.read_bytes()
            archive_sha = hashlib.sha256(archive_bytes).hexdigest()

            rt_entry = {
                'file': dll_rel,
                'bytes': len(dll_payload),
                'sha256': hashlib.sha256(dll_payload).hexdigest(),
            }
            w_entry = {
                'file': weight_rel,
                'bytes': len(weight_payload),
                'sha256': hashlib.sha256(weight_payload).hexdigest(),
                'url': f'https://huggingface.co/fixture/Qwen3/resolve/{rev}/w.onnx',
            }
            rt_inv_sha = hashlib.sha256(
                json.dumps([rt_entry], sort_keys=True, separators=(',', ':')).encode('utf-8')
            ).hexdigest()
            manifest_doc = {
                'format': 1,
                'features': {
                    'chinese': {
                        'name': 'Qwen3 fixture',
                        'files': [w_entry],
                        'bytes': len(weight_payload),
                        'revision': rev,
                        'runtime_files': [rt_entry],
                        'runtime_bytes': len(dll_payload),
                    },
                },
                'core_repair_packs': {
                    'qwen_runtime': {
                        'inventory_sha256': rt_inv_sha,
                        'asset': {
                            'name': 'VWA-Repair-qwen_runtime.zip',
                            'bytes': len(archive_bytes),
                            'sha256': archive_sha,
                            'url': f'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev}/qwen_runtime.zip',
                        },
                    },
                },
            }
            (root / 'components').mkdir(parents=True)
            (root / 'components/runtime-features.json').write_text(json.dumps(manifest_doc), encoding='utf-8')
            # Place weight file ONLY (simulate Core user who downloaded 4.71 GB weights without DLLs)
            w_target = root / weight_rel
            w_target.parent.mkdir(parents=True)
            w_target.write_bytes(weight_payload)

            dep_entries = [
                {'file': weight_rel, 'bytes': len(weight_payload), 'sha256': w_entry['sha256']},
                {'file': dll_rel, 'bytes': len(dll_payload), 'sha256': rt_entry['sha256']},
            ]

            def fake_download(item, folder, progress, check=None, source='auto'):
                dst = Path(folder) / item['name']
                dst.write_bytes(archive_bytes)
                return dst

            with patch.object(features, 'ROOT', root), \
                 patch.object(features, 'effective_data_root', return_value=root), \
                 patch.object(features, 'effective_components_root', return_value=root), \
                 patch.object(features, 'dependency_manifest', return_value={'entries': dep_entries}), \
                 patch('vwa.app.optional_components.download', side_effect=fake_download):
                before = features.status('chinese')
                self.assertFalse(before['ready'])
                self.assertFalse(before['runtime_ready'])
                self.assertEqual(before['runtime_missing'], [dll_rel])

                res = features.install('chinese', lambda *a: None, source='auto')
                self.assertTrue(res['ready'])
                after = features.status('chinese')
                self.assertTrue(after['ready'])
                self.assertTrue(after['runtime_ready'])
                self.assertEqual((root / dll_rel).read_bytes(), dll_payload)

    def test_runtime_devices_webgpu_auto_falls_back_to_cpu(self):
        from vwa.app import runtime_devices

        created = []

        class FakeSessionOptions:
            pass

        class FakeSession:
            def __init__(self, path, sess_options=None, providers=None):
                created.append((path, sess_options, list(providers or ())))
                self._providers = list(providers or ())

            def get_providers(self):
                return self._providers

        fake_ort = types.SimpleNamespace(
            SessionOptions=FakeSessionOptions,
            InferenceSession=FakeSession,
        )

        fake_mod = types.SimpleNamespace(
            select_preferred_gpu_adapter=types.SimpleNamespace(
                __call__=lambda: types.SimpleNamespace(name='NVIDIA RTX 4060'),
                cache_clear=lambda: None,
            ),
            _enumerate_dxgi_adapters=lambda: [types.SimpleNamespace(name='NVIDIA RTX 4060', is_software=False)],
            create_onnx_session=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('Dawn init failed')),
        )
        # Callable object with cache_clear
        class _AdapterFn:
            def __call__(self):
                return types.SimpleNamespace(name='NVIDIA RTX 4060')
            def cache_clear(self):
                pass
        fake_mod.select_preferred_gpu_adapter = _AdapterFn()

        opts_built = []
        def factory():
            o = FakeSessionOptions()
            opts_built.append(o)
            return o

        with patch.object(runtime_devices, 'device_module', return_value=fake_mod), \
             patch.dict(sys.modules, {'onnxruntime': fake_ort}):
            provider, sess = runtime_devices.create_session(
                'model.onnx', factory(), {}, 'webgpu',
                label='Test', allow_cpu_fallback=True, options_factory=factory,
            )
            self.assertEqual(provider, 'cpu')
            self.assertEqual(sess.get_providers(), ['CPUExecutionProvider'])
            # Must have built a fresh SessionOptions for the CPU fallback
            self.assertEqual(len(opts_built), 2)
            self.assertIs(created[-1][1], opts_built[-1])

            # Explicit webgpu (allow_cpu_fallback=False) still raises
            with self.assertRaises(RuntimeError):
                runtime_devices.create_session(
                    'model.onnx', factory(), {}, 'webgpu',
                    label='Test', allow_cpu_fallback=False, options_factory=factory,
                )

    def test_split_root_does_not_shadow_vocal2midi_code_dir(self):
        from vwa.app import common

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            app_root = Path(tmp) / 'app'
            comp_root = Path(tmp) / 'comp'
            (app_root / 'dependencies/vocal2midi2/application').mkdir(parents=True)
            (comp_root / 'dependencies/vocal2midi2/models/tifa-1.0-onnx').mkdir(parents=True)

            def fake_resolve(rel):
                cand = comp_root / rel
                return cand if cand.exists() else (app_root / rel)

            with patch.object(common, 'ROOT', app_root), \
                 patch.object(common, 'resolve_component_path', side_effect=fake_resolve):
                tools = common.resolve_tools({'vocal2midi': 'dependencies/vocal2midi2'})
                self.assertEqual(Path(tools['vocal2midi']).resolve(), (app_root / 'dependencies/vocal2midi2').resolve())

    def test_diagnostic_redaction_strips_forward_slash_users_drives_and_secrets(self):
        from vwa.app.operation_diagnostics import redact_diagnostic_text

        sample = (
            'warn file:///C:/Users/Alice/Desktop/song.wav\n'
            'path C:/Users/Alice/AppData/Local/VWA\n'
            'song D:\\PrivateSongs\\secret_track.wav\n'
            'proxy http://alice:supersecret@proxy.example.com:8080\n'
            'Cookie: SESSDATA=abc123456; bili_jct=def789012\n'
            'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig12345\n'
            'token=ghp_1234567890abcdef123456\n'
            'sys C:\\Windows\\System32\\ntdll.dll\n'
        )
        redacted = redact_diagnostic_text(sample)
        self.assertNotIn('Alice', redacted)
        self.assertNotIn('PrivateSongs', redacted)
        self.assertNotIn('supersecret', redacted)
        self.assertNotIn('abc123456', redacted)
        self.assertNotIn('def789012', redacted)
        self.assertNotIn('sig12345', redacted)
        self.assertNotIn('ghp_1234567890abcdef123456', redacted)
        self.assertIn('C:\\Windows\\System32\\ntdll.dll', redacted)

    def test_ipc_name_normalizes_extended_prefix_and_fallback_probe_persists(self):
        from vwa.ui import quick_app

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            normal = Path(tmp)
            extended = Path('\\\\?\\' + str(normal.resolve())) if os.name == 'nt' else normal
            self.assertEqual(quick_app._ipc_server_name(normal), quick_app._ipc_server_name(extended))

            # Fallback confirmation persists across launches (no alternating crash loop)
            quick_app._mark_graphics_probe_ok(normal, auto_fallback=True)
            with patch.dict(os.environ, {'VWA_TESTING': '0'}):
                use_sw, auto_fb = quick_app._begin_graphics_probe(
                    normal, requested_software=False, check_mode=False,
                    appearance={'render_backend': 'auto'},
                )
                self.assertTrue(use_sw)
                self.assertTrue(auto_fb)
                # Explicit d3d11 clears fallback_confirmed
                use_sw2, auto_fb2 = quick_app._begin_graphics_probe(
                    normal, requested_software=False, check_mode=False,
                    appearance={'render_backend': 'd3d11'},
                )
                self.assertFalse(use_sw2)
                self.assertFalse(auto_fb2)

    def test_build_update_catalog_omits_portable_variants_while_stamping_standalone_metadata(self):
        from tools import build_update_catalog as cat

        rev = 'c' * 40
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp)
            manifest = folder / 'manifest.json'
            manifest.write_text('{"entries":[]}', encoding='utf-8')
            rt_sha = cat.digest(manifest)
            core_zip = folder / 'VWA-Windows-x64-Core.zip'
            core_zip.write_bytes(b'PK\x05\x06' + b'\x00' * 18)
            core_meta = {
                'version': '4.0.0',
                'variant': 'core',
                'archive': {
                    'name': core_zip.name,
                    'bytes': core_zip.stat().st_size,
                    'sha256': cat.digest(core_zip),
                },
                'parts': [],
                'layout_root': 'VWA',
                'runtime_sha256': rt_sha,
            }
            (folder / 'portable-metadata-core.json').write_text(json.dumps(core_meta), encoding='utf-8')
            built = cat.build(
                folder, '4.0.0',
                portable_variants=None,
                target_manifest=manifest,
                channel='stable',
                full_package_required=True,
                full_package_notice='Use VWA-Setup-4.0.0-x64.exe',
            )
            self.assertNotIn('portable_variants', built)
            self.assertNotIn('portable_downloads', built)
            self.assertTrue(built['full_package_required'])
            mirrors = [{
                'id': 'modelscope',
                'base_url': f'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{rev}/v4.0.0',
                'priority': 10,
                'region': 'cn',
            }]
            stamped = cat.stamp_mirrors(
                folder, '4.0.0', mirrors,
                channel='stable',
                target_manifest=manifest,
            )
            self.assertNotIn('portable_variants', stamped)
            self.assertNotIn('portable_downloads', stamped)
            stamped_core = json.loads((folder / 'portable-metadata-core.json').read_text(encoding='utf-8'))
            self.assertEqual(stamped_core['mirror_bases'][0]['id'], 'modelscope')


if __name__ == '__main__':
    unittest.main()
