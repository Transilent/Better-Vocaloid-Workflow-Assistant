"""Unit and integration tests for isolated experimental BS-RoFormer ONNX (10s/20s FP16)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'src'))
sys.path.insert(1, str(APP))

from vwa.app import component_operations as operations
from vwa.app import error_recovery
from vwa.app import gpu_backend
from vwa.app import optional_components
from vwa.preparation import preparation_commands
from vwa.preparation import roformer_onnx
from vwa.preparation import roformer_onnx_component as onnx_comp
from vwa.preparation import workflow
from vwa.state.workspace_controller import WorkspaceController


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RoformerOnnxExperimentalTest(unittest.TestCase):
    def test_manifest_exposes_only_10s_and_20s_fp16_and_experimental_flag(self):
        spec = onnx_comp.manifest()
        self.assertTrue(spec['experimental'])
        self.assertEqual(spec['precisions'], ['fp16_10s', 'fp16'])
        self.assertEqual(set(spec['weights'].keys()), {'fp16_10s', 'fp16'})
        self.assertNotIn('fp32', spec['weights'])
        for prec in ('fp16_10s', 'fp16'):
            item = spec['weights'][prec]
            self.assertEqual(len(item['sha256']), 64)
            self.assertGreater(item['bytes'], 100_000_000)
        self.assertEqual(len(spec['runtime_wheel']['sha256']), 64)
        self.assertIn('onnxruntime_webgpu-1.27.0', spec['runtime_wheel']['name'])

    def test_amd_vram_recommendation_matrix(self):
        def _run(adapters):
            with patch.object(gpu_backend.runtime_devices, 'adapters', return_value=adapters):
                return gpu_backend.recommend_roformer_onnx()

        # 1. Pure AMD 16 GiB (e.g. RX 9070 XT) -> recommend ONNX 20s FP16
        r16 = _run([SimpleNamespace(index=0, name='AMD Radeon RX 9070 XT', vendor_id=0x1002,
                                    dedicated_vram_bytes=16 * (1 << 30), shared_vram_bytes=16 * (1 << 30),
                                    is_software=False)])
        self.assertTrue(r16['recommend_onnx'])
        self.assertEqual(r16['recommended_precision'], 'fp16')

        # 2. Pure AMD 8 GiB (e.g. RX 7600) -> recommend ONNX 10s FP16
        r8 = _run([SimpleNamespace(index=0, name='AMD Radeon RX 7600', vendor_id=0x1002,
                                   dedicated_vram_bytes=8 * (1 << 30), shared_vram_bytes=16 * (1 << 30),
                                   is_software=False)])
        self.assertTrue(r8['recommend_onnx'])
        self.assertEqual(r8['recommended_precision'], 'fp16_10s')

        # 3. AMD APU (780M 512 MiB dedicated) -> recommend ONNX 10s FP16
        rapu = _run([SimpleNamespace(index=0, name='AMD Radeon 780M Graphics', vendor_id=0x1002,
                                     dedicated_vram_bytes=512 * (1 << 20), shared_vram_bytes=16 * (1 << 30),
                                     is_software=False)])
        self.assertTrue(rapu['recommend_onnx'])
        self.assertEqual(rapu['recommended_precision'], 'fp16_10s')

        # 4. Hybrid laptop with AMD iGPU + NVIDIA RTX 5070 dGPU -> do NOT recommend ONNX (prefer CUDA)
        r_hybrid = _run([
            SimpleNamespace(index=0, name='NVIDIA GeForce RTX 5070 Laptop GPU', vendor_id=0x10DE,
                            dedicated_vram_bytes=8 * (1 << 30), shared_vram_bytes=16 * (1 << 30),
                            is_software=False),
            SimpleNamespace(index=1, name='AMD Radeon(TM) 610M', vendor_id=0x1002,
                            dedicated_vram_bytes=512 * (1 << 20), shared_vram_bytes=8 * (1 << 30),
                            is_software=False),
        ])
        self.assertFalse(r_hybrid['recommend_onnx'])
        self.assertTrue(r_hybrid['has_nvidia_discrete'])
        self.assertIn('Mel-Band RoFormer', r_hybrid['reason'])

        # 5. Pure NVIDIA -> do NOT recommend ONNX
        r_nv = _run([SimpleNamespace(index=0, name='NVIDIA GeForce RTX 4060', vendor_id=0x10DE,
                                     dedicated_vram_bytes=8 * (1 << 30), shared_vram_bytes=16 * (1 << 30),
                                     is_software=False)])
        self.assertFalse(r_nv['recommend_onnx'])

    def test_safe_yaml_loader_accepts_tuples_and_blocks_code_execution(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            ok_yaml = Path(tmp) / 'ok.yaml'
            ok_yaml.write_text(
                'audio:\n  chunk_size: 441000\nmodel:\n  freqs_per_bands: !!python/tuple [2, 4, 8]\n'
                '  stft_n_fft: 2048\n  stft_hop_length: 512\n  stft_win_length: 2048\n  dim_freqs_in: 1025\n'
                'inference:\n  num_overlap: 4\n',
                encoding='utf-8',
            )
            cfg = roformer_onnx.load_roformer_audio_config(ok_yaml)
            self.assertEqual(cfg['chunk_size'], 441000)
            self.assertEqual(cfg['stft_hop_length'], 512)

            evil_yaml = Path(tmp) / 'evil.yaml'
            evil_yaml.write_text('x: !!python/object/apply:os.system ["echo pwned"]\n', encoding='utf-8')
            with self.assertRaises(yaml.YAMLError):
                roformer_onnx.load_roformer_audio_config(evil_yaml)

    def test_isolated_install_coexistence_strict_precision_and_verify(self):
        w10 = b'onnx-10s-fp16-bytes'
        w20 = b'onnx-20s-fp16-bytes'
        cfg_bytes = b'audio:\n  chunk_size: 882000\n'
        whl_bytes = b'fake-ort-webgpu-wheel'
        spec = {
            'format': 1,
            'component': 'bs-roformer-karaoke-onnx',
            'version': '1',
            'experimental': True,
            'precisions': ['fp16_10s', 'fp16'],
            'weights': {
                'fp16_10s': {'name': 'm.fp16_10s.onnx', 'precision': 'fp16_10s', 'url': 'fixture://10s',
                             'bytes': len(w10), 'sha256': _sha256(w10)},
                'fp16': {'name': 'm.fp16.onnx', 'precision': 'fp16', 'url': 'fixture://20s',
                         'bytes': len(w20), 'sha256': _sha256(w20)},
            },
            'config': {'name': 'config.yaml', 'url': 'fixture://cfg', 'bytes': len(cfg_bytes), 'sha256': _sha256(cfg_bytes)},
            'runtime_wheel': {'name': 'onnxruntime_webgpu-1.27.0.whl', 'url': 'fixture://whl',
                              'bytes': len(whl_bytes), 'sha256': _sha256(whl_bytes)},
            'install_bytes': {'fp16_10s': 100, 'fp16': 100},
        }
        payload_by_name = {'m.fp16_10s.onnx': w10, 'm.fp16.onnx': w20, 'config.yaml': cfg_bytes,
                           'onnxruntime_webgpu-1.27.0.whl': whl_bytes}
        downloads = []

        def fake_dl(item, folder, progress, check=None, source='auto'):
            downloads.append(item['name'])
            folder = Path(folder)
            folder.mkdir(parents=True, exist_ok=True)
            p = folder / item['name']
            p.write_bytes(payload_by_name[item['name']])
            return p

        def fake_extract(archive, directory, check=None):
            d = Path(directory)
            for rel, data in (
                ('onnxruntime/__init__.py', b'__version__ = "1.27.0"\n'),
                ('onnxruntime/capi/onnxruntime_pybind11_state.pyd', b'pyd'),
                ('onnxruntime/capi/onnxruntime.dll', b'dll'),
            ):
                p = d / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)

        class _Proc:
            returncode = 0

            def communicate(self, timeout=None):
                return b'COMPONENT_PROBE={"onnxruntime":"1.27.0","webgpu_available":true}\n', None

            def poll(self):
                return 0

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / 'bs-roformer-onnx'
            manifest_path = Path(tmp) / 'roformer-onnx.json'
            manifest_path.write_text(json.dumps(spec), encoding='utf-8')
            with patch.object(onnx_comp, 'MANIFEST', manifest_path), \
                 patch.object(onnx_comp, 'manifest', return_value=spec), \
                 patch.object(onnx_comp, 'download', side_effect=fake_dl), \
                 patch.object(onnx_comp, 'extract_wheel', side_effect=fake_extract), \
                 patch.object(onnx_comp, 'load_config', return_value={'python': sys.executable}), \
                 patch.object(onnx_comp.subprocess, 'Popen', return_value=_Proc()), \
                 patch.object(onnx_comp.shutil, 'disk_usage', return_value=SimpleNamespace(free=10**18)):
                st1 = onnx_comp.install('fp16_10s', progress=lambda *a: None, root=root)
                self.assertTrue(st1['ready'])
                self.assertEqual(st1['installed_precisions'], ['fp16_10s'])
                # Also install fp16 (20s): must coexist and reuse config.yaml
                downloads.clear()
                st2 = onnx_comp.install('fp16', progress=lambda *a: None, root=root)
                self.assertEqual(st2['installed_precisions'], ['fp16_10s', 'fp16'])
                self.assertNotIn('config.yaml', downloads)
                # Strict precision loading from installed.json (never silently picks 10s for 20s dir)
                m20, p20, _ = roformer_onnx.resolve_installed_model(root / 'current-fp16', spec)
                self.assertEqual((m20.name, p20), ('m.fp16.onnx', 'fp16'))
                m10, p10, _ = roformer_onnx.resolve_installed_model(root / 'current-fp16_10s', spec)
                self.assertEqual((m10.name, p10), ('m.fp16_10s.onnx', 'fp16_10s'))
                # Full SHA-256 verify passes
                ver = onnx_comp.full_verify(root, precision='fp16')
                self.assertTrue(ver['verified'])
                # PyTorch optional_components directory stays 100% isolated
                self.assertNotEqual(onnx_comp.COMPONENT, optional_components.COMPONENT)

    def test_default_disabled_and_workflow_controller_integration(self):
        # Default workflow MUST remain built-in 'dual', never experimental roformer_onnx
        self.assertEqual(workflow.DEFAULT_OPTIONS['voice_mode'], 'dual')
        draft = preparation_commands.PreparationDraft()
        self.assertEqual(draft.voice_mode, 'dual')
        self.assertEqual(draft.separator_model, 'dual')

        # Explicitly selecting roformer_onnx validates cleanly
        draft_onnx = draft.edit('separator_model', 'roformer_onnx').edit('roformer_device', 'webgpu')
        prefs = draft_onnx.preferences()
        self.assertEqual(prefs['voice_mode'], 'roformer_onnx')
        self.assertEqual(prefs['roformer_device'], 'webgpu')

        # Retry with CPU resets roformer_onnx device to cpu
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            req = Path(tmp) / 'request.json'
            req.write_text(json.dumps({'voice_mode': 'roformer_onnx', 'roformer_device': 'webgpu', 'tools': {}}), encoding='utf-8')
            error_recovery.retry_with_cpu(tmp)
            updated = json.loads(req.read_text(encoding='utf-8'))
            self.assertEqual(updated['roformer_device'], 'cpu')

        # WorkspaceController tracks onnx_precision and marks roformer_onnx missing until installed
        ctrl = WorkspaceController(initial_onnx_precision='fp16_10s')
        ctrl.draft = ctrl.draft.edit('separator_model', 'roformer_onnx').edit('recognize_lyrics', False)
        rows = [
            {'id': 'builtin', 'title': 'Karaoke 2', 'summary': '', 'status_text': '已就绪',
             'status': 'ready', 'model': 'dual', 'can_use': True, 'can_install': False, 'can_verify': False},
            {'id': 'roformer_onnx', 'title': 'BS-RoFormer ONNX（实验性）', 'summary': '', 'status_text': '未安装',
             'status': 'missing', 'health': {'installed_precisions': []},
             'model': 'roformer_onnx', 'can_use': False, 'can_install': True, 'can_verify': False},
        ]
        self.assertTrue(ctrl.set_catalog('cpu', rows, onnx_precision='fp16_10s'))
        self.assertEqual(ctrl.component_plan['missingIds'], ['roformer_onnx'])
        self.assertTrue(ctrl.set_onnx_precision('fp16'))
        self.assertEqual(ctrl.onnx_precision, 'fp16')

    def test_wave3_duality_stft_workflow_and_controller_wiring(self):
        import numpy as np
        from vwa.preparation import dereverb_analysis, ort_webgpu_runtime
        from vwa.app import component_operations

        # 1. DualitySpectrogram STFT/iSTFT round-trip accuracy
        spec = roformer_onnx.DualitySpectrogram(n_fft=2048, hop_length=441, frames=1100)
        rng = np.random.default_rng(42)
        wave = rng.standard_normal((2, spec.chunk_samples)).astype(np.float32) * 0.25
        arr, packed = spec.pack(wave)
        self.assertEqual(arr.shape, (1, 2050, 1100, 2))
        recon = spec.unpack(packed, target_length=wave.shape[1])
        self.assertEqual(recon.shape, wave.shape)
        # Interior samples (excluding edge padding window) must match tightly
        err = float(np.max(np.abs(recon[:, 2048:-2048] - wave[:, 2048:-2048])))
        self.assertLess(err, 1e-4)

        # 2. PreparationDraft & workflow support duality, duality_karaoke, analysis_dereverb
        draft = preparation_commands.PreparationDraft()
        self.assertTrue(draft.fields['analysis_dereverb'])
        draft_d = draft.edit('separator_model', 'duality').edit('analysis_dereverb', False)
        prefs_d = draft_d.preferences()
        self.assertEqual(prefs_d['voice_mode'], 'duality')
        self.assertFalse(prefs_d['analysis_dereverb'])
        draft_dk = draft.edit('separator_model', 'duality_karaoke').edit('roformer_device', 'cuda')
        prefs_dk = draft_dk.preferences()
        self.assertEqual(prefs_dk['voice_mode'], 'duality_karaoke')
        self.assertEqual(prefs_dk['roformer_device'], 'auto')

        # 3. Retry with CPU handles duality & duality_karaoke
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            for mode in ('duality', 'duality_karaoke'):
                req = Path(tmp) / 'request.json'
                req.write_text(json.dumps({'voice_mode': mode, 'roformer_device': 'webgpu', 'tools': {}}), encoding='utf-8')
                error_recovery.retry_with_cpu(tmp)
                updated = json.loads(req.read_text(encoding='utf-8'))
                self.assertEqual(updated['roformer_device'], 'cpu')

        # 4. WorkspaceController component_plan maps duality -> duality_kara2 and duality_karaoke -> both
        ctrl = WorkspaceController()
        rows = [
            {'id': 'builtin', 'title': 'Karaoke 2', 'summary': '', 'status_text': '已就绪',
             'status': 'ready', 'model': 'dual', 'can_use': True, 'can_install': False, 'can_verify': False},
            {'id': 'duality_kara2', 'title': 'Mel-Band RoFormer 三轨', 'summary': '', 'status_text': '未安装',
             'status': 'missing', 'health': {}, 'model': 'duality', 'can_use': False, 'can_install': True, 'can_verify': False},
            {'id': 'roformer_onnx', 'title': 'BS-RoFormer ONNX', 'summary': '', 'status_text': '未安装',
             'status': 'missing', 'health': {'installed_precisions': []},
             'model': 'roformer_onnx', 'can_use': False, 'can_install': True, 'can_verify': False},
        ]
        ctrl.set_catalog('cpu', rows)
        ctrl.draft = ctrl.draft.edit('separator_model', 'duality').edit('recognize_lyrics', False)
        self.assertEqual(ctrl.component_plan['missingIds'], ['duality_kara2'])
        ctrl.draft = ctrl.draft.edit('separator_model', 'duality_karaoke').edit('recognize_lyrics', False)
        self.assertEqual(ctrl.component_plan['missingIds'], ['duality_kara2', 'roformer_onnx'])

        # 5. Component catalog includes duality_kara2 & dereverb_foxjoy
        self.assertIn('duality_kara2', component_operations.COMPONENT_IDS)
        self.assertIn('dereverb_foxjoy', component_operations.COMPONENT_IDS)

        # 6. Dereverb gating and non-destructive skip when uninstalled
        self.assertFalse(dereverb_analysis.should_dereverb({'side_mid_db': -18.5, 'leak_ratio': 0.01})[0])
        self.assertTrue(dereverb_analysis.should_dereverb({'side_mid_db': -8.5, 'leak_ratio': 0.01})[0])
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            lead = job / 'audio/lead.wav'
            lead.parent.mkdir(parents=True)
            lead.write_bytes(b'original-lead-untouched')
            with patch.object(dereverb_analysis, 'available', return_value=False):
                res = dereverb_analysis.maybe_prepare_analysis_vocal(
                    job, {'voice_mode': 'duality', 'analysis_dereverb': True},
                    {'dry_vocal_health': {'side_mid_db': -6.0}},
                )
            self.assertEqual(res['status'], 'skipped')
            self.assertEqual(res['reason'], 'model_not_installed')
            self.assertEqual(lead.read_bytes(), b'original-lead-untouched')

        # 7. Shared ort_webgpu_runtime detects packages cleanly
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            rt_root = Path(tmp) / 'ort-webgpu'
            pkg = rt_root / 'current/packages/onnxruntime/capi'
            pkg.mkdir(parents=True)
            f1 = rt_root / 'current/packages/onnxruntime/__init__.py'
            f2 = pkg / 'onnxruntime_pybind11_state.pyd'
            f1.write_bytes(b'# stub\n')
            f2.write_bytes(b'pyd-stub')
            wspec = ort_webgpu_runtime.wheel_spec()
            (rt_root / 'current/installed.json').write_text(
                json.dumps({
                    'version': '1.27.0',
                    'wheel_sha256': wspec['sha256'],
                    'critical_files': [
                        {'file': 'packages/onnxruntime/__init__.py', 'bytes': f1.stat().st_size},
                        {'file': 'packages/onnxruntime/capi/onnxruntime_pybind11_state.pyd', 'bytes': f2.stat().st_size},
                    ],
                }),
                encoding='utf-8',
            )
            st = ort_webgpu_runtime.status(root=rt_root)
            self.assertTrue(st['ready'])
            self.assertEqual(st['source'], 'shared')


if __name__ == '__main__':
    unittest.main()
