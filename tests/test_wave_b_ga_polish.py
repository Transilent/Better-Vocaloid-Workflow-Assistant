"""Wave B GA polish regression tests.

Covers:
1. SV2 pitchControls gap preservation & ACEP2 pointsVUV muting in tuning_native_pitch.
2. USTX expression track_no guard and ACEP2 empty-track serialization logic.
3. ACE Studio bridge flag-injection hardening, JSON banner skip & geometry validation.
4. Mixdown native core auto-mode fallback to ScientificEffects on DLL failure.
5. Video preview_alignment still-image (-loop 1 + even-dimension scale) command construction.
6. Config canonicalization preserving beta channel when updates.channel is omitted.
7. Preparation recommendation preferring duality_kara2.
8. Pinned ModelScope mirror wiring for qwen_runtime, FoxJoy dereverb, and UVR MDX models.
9. QML UI/Liquid Glass contracts (UiToastStack no live blurSource binding on UiGlassSurface,
   UiSegmentedControl visibility gate, no hardcoded switch widths, copyDiagnosticsWhenReady).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


class WaveBPitchAndFormatTests(unittest.TestCase):
    def test_sv2_pitch_controls_split_per_item_no_cross_note_ramp(self):
        from vwa.tuning import tuning_native_pitch

        part = {
            'pitchControls': [
                {'type': 'point', 'pos': 480, 'pitch': 60.0},
                {'type': 'curve', 'pos': 2400, 'pitch': 64.0, 'points': [0, 0.0, 240, 1.0]},
            ]
        }
        curves = tuning_native_pitch._collect({}, 'svp', part)
        self.assertEqual(len(curves), 2)
        self.assertEqual(curves[0].mode, 'absolute_anchors')
        self.assertEqual(curves[1].mode, 'absolute_anchors')
        # Point at 480 and curve at 2400..2640 must NOT be merged into one curve across the 1920-tick gap.
        self.assertEqual(len(curves[0].positions), 1)
        self.assertEqual(len(curves[1].positions), 2)

    def test_acep2_anchors_mute_unvoiced_points_vuv_no_spike(self):
        from vwa.tuning import tuning_native_pitch

        part = {
            'parameters': {
                'pitchDelta': [
                    {
                        'type': 'anchor',
                        'points': [[0, 60.0], [120, 60.5], [240, 0.0], [360, 62.0]],
                    }
                ],
                'pointsVUV': [[0, 1.0], [200, 0.0], [320, 1.0]],
            }
        }
        curves = tuning_native_pitch._collect({}, 'acep', part)
        self.assertEqual(len(curves), 2)
        # All emitted anchor values should be valid MIDI-semitone * 100 values (> 5000), never 0 / -6000 spikes.
        for curve in curves:
            self.assertTrue(all(v > 5000.0 for v in curve.values), f'Unexpected low pitch value: {curve.values}')

    def test_project_convert_worker_guards_ustx_track_no_and_empty_acep2(self):
        worker_src = (ROOT / 'src/vwa/formats/project_convert_worker.py').read_text(encoding='utf-8')
        # Guard present before indexing track_list in _write_ustx_expressions
        self.assertIn('if not isinstance(track_no, int) or not 0 <= track_no < len(project.track_list):', worker_src)
        # SV1 multi-tempo normalization present
        self.assertIn('skip_tempo_list', worker_src)


class WaveBAceBridgeTests(unittest.TestCase):
    def test_ace_bridge_response_skips_banner_lines(self):
        from vwa.formats import ace_bridge

        payload = 'ACE Studio CLI v1.2\n[warn] loading bridge...\n{"ok": true, "state": "bridge-ready"}\n'
        parsed = ace_bridge._response(payload)
        self.assertEqual(parsed.get('state'), 'bridge-ready')

    def test_ace_bridge_probe_kwarg_prevents_help_flag_injection(self):
        from vwa.formats import ace_bridge

        captured = []

        class _FakeProc:
            returncode = 0

            def __init__(self, cmd, **kwargs):
                captured.append(cmd)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def communicate(self, timeout=None):
                if '--help' in captured[-1] and '--json' not in captured[-1]:
                    return b'Usage: --track-index --with-tempo --with-time-signatures --pos', b''
                return b'{"ok": true}', b''

        with mock.patch.object(ace_bridge, 'find_cli', return_value=Path('C:/fake/acestudio-cli.exe')), \
                mock.patch('subprocess.Popen', side_effect=_FakeProc):
            call = ace_bridge._client(lambda: False)
            # Passing '--help' as a user argument WITHOUT probe=True MUST still append '--json'
            call('track', 'create', '--name', '--help')
            self.assertIn('--json', captured[-1])
            # Passing probe=True omits '--json' and returns raw help text
            text = call('import', 'file', '--help', probe=True)
            self.assertNotIn('--json', captured[-1])
            self.assertIn('--track-index', text)

    def test_ace_bridge_geometry_rejects_malformed_notes(self):
        from vwa.formats import ace_bridge

        with self.assertRaises(RuntimeError):
            ace_bridge._geometry([{'pos': 'bad', 'dur': 100}], {'pos': 0, 'dur': 480}, {'notes': []})


class WaveBMixdownAndVideoTests(unittest.TestCase):
    def test_mixdown_auto_falls_back_to_scientific_on_dll_error(self):
        from vwa.mixdown import mixdown_native_core

        with mock.patch.dict(os.environ, {'VWA_MIXDOWN_ENGINE': 'auto'}), \
                mock.patch.object(mixdown_native_core, 'NativeEffects', side_effect=OSError('missing dll')):
            effects, backend_name = mixdown_native_core.resolve_mixdown_backend(root=ROOT)
            self.assertEqual(backend_name, 'scipy')
            self.assertEqual(type(effects).__name__, 'ScientificEffects')

    def test_preview_alignment_still_image_uses_loop_and_even_scale(self):
        from vwa.delivery import video_mixdown

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            img = root / 'cover.png'
            img.write_bytes(b'\x89PNG\r\n\x1a\n' + b'\x00' * 16)
            mix = root / 'mix.wav'
            mix.write_bytes(b'RIFF' + b'\x00' * 40)
            out_path = root / 'preview.mp4'

            recorded_cmds = []

            class _FakeProc:
                returncode = 0

                def __init__(self, cmd, **kwargs):
                    recorded_cmds.append(cmd)
                    Path(cmd[-1]).write_bytes(b'\x00' * 128)

                def poll(self):
                    return 0

                def communicate(self, timeout=None):
                    return b'', b''

            with mock.patch.object(video_mixdown, 'load_config', return_value={'ffmpeg': 'ffmpeg.exe'}), \
                    mock.patch('subprocess.Popen', side_effect=_FakeProc):
                result = video_mixdown.preview_alignment(str(img), str(mix), 0.0, out_path, lambda: False)
                self.assertTrue(Path(result).is_file())
                self.assertTrue(recorded_cmds)
                cmd = recorded_cmds[0]
                self.assertIn('-loop', cmd)
                self.assertIn('1', cmd)
                self.assertTrue(any('trunc(iw/2)*2' in str(arg) for arg in cmd), f'Missing even-dim scale in {cmd}')


class WaveBConfigRecommendationAndMirrorTests(unittest.TestCase):
    def test_config_canonical_preserves_beta_channel_when_omitted(self):
        from vwa.app import vwa_config

        with mock.patch.object(
            vwa_config,
            'installation_version_data',
            return_value={'version': '4.0.0-beta.5', 'channel': 'beta'},
        ):
            canon = vwa_config._canonical({'schema_version': 4, 'updates': {}})
            self.assertEqual(canon['updates']['channel'], 'beta')

    def test_recommendation_prefers_duality_kara2(self):
        from vwa.preparation import preparation_recommendation

        resources = SimpleNamespace(preference='auto')
        choice = preparation_recommendation._preferred_roformer_candidate(resources)
        self.assertEqual(choice[0], 'duality_kara2')
        self.assertEqual(choice[1], 'webgpu')

        cpu_choice = preparation_recommendation._preferred_roformer_candidate(SimpleNamespace(preference='cpu'))
        self.assertEqual(cpu_choice[0], 'duality_kara2')
        self.assertEqual(cpu_choice[1], 'cpu')

    def test_qwen_runtime_pack_and_mirrors_pinned_to_modelscope_commit(self):
        from vwa.app import feature_components
        from vwa.preparation import dereverb_analysis, download_sources

        _spec, _items, rt_items = feature_components._validated('chinese', ROOT)
        self.assertEqual(len(rt_items), 19)
        asset = feature_components._runtime_archive_asset('chinese', ROOT, rt_items)
        self.assertIsNotNone(asset)
        self.assertIn('Transilent/vwa-release-mirror/resolve/6b98eb7f4fdebbe4e04f18cbcefe14083286fd22', asset['url'])

        for item in (dereverb_analysis.MODEL_SPEC, dereverb_analysis.META_SPEC):
            urls = download_sources.component_download_urls(item, 'auto')
            self.assertIn('Transilent/vwa-release-mirror/resolve/6b98eb7f4fdebbe4e04f18cbcefe14083286fd22', urls[0])
            self.assertTrue(any('pengzhendong' in u for u in urls[1:]), f'Missing fallback mirror in {urls}')

        # Verify UVR MDX entries in runtime-features.json put Transilent mirror at priority 1
        rf = json.loads((ROOT / 'components/runtime-features.json').read_text(encoding='utf-8'))
        by_sha = {row['sha256']: row['mirrors'] for row in rf['component_mirrors']}
        for sha in (
            'bf32e15105a09c0f7dddd2b67346146334d6f3ecb399ed7638eba2ab07cbf5f4',
            '317554b07fe1ea5279a77f2b1520a41ea4b93432560c4ffd08792c30fddf9adc',
        ):
            mirrors = by_sha[sha]
            self.assertEqual(mirrors[0]['priority'], 1)
            self.assertIn('Transilent/vwa-release-mirror/resolve/6b98eb7f4fdebbe4e04f18cbcefe14083286fd22', mirrors[0]['url'])
            self.assertGreaterEqual(len(mirrors), 2)


class WaveBUiContractTests(unittest.TestCase):
    def test_qml_liquid_glass_and_switch_width_hygiene(self):
        toast_qml = (ROOT / 'src/quick_ui/UiToastStack.qml').read_text(encoding='utf-8')
        # Keep no-op property Item blurSource for call-site compatibility, but never bind blurSource inside UiGlassSurface
        glass_block = re.search(r'UiGlassSurface\s*\{[^}]*\}', toast_qml)
        self.assertIsNotNone(glass_block)
        self.assertNotIn('blurSource', glass_block.group(0))

        seg_qml = (ROOT / 'src/quick_ui/core/UiSegmentedControl.qml').read_text(encoding='utf-8')
        self.assertIn('segments.visible', seg_qml)

        for rel in (
            'src/quick_ui/PreparationPage.qml',
            'src/quick_ui/ProjectConvertPage.qml',
            'src/quick_ui/SettingsPage.qml',
        ):
            text = (ROOT / rel).read_text(encoding='utf-8')
            self.assertIsNone(
                re.search(r'UiCheckBox\s*\{[^}]*implicitWidth\s*:\s*(?:35|40|45)\b', text),
                f'Found hardcoded switch implicitWidth in {rel}',
            )

        support_py = (ROOT / 'src/vwa/ui/quick_support.py').read_text(encoding='utf-8')
        self.assertIn('def copyDiagnosticsWhenReady(', support_py)


class WaveBPostDshRegressionTests(unittest.TestCase):
    def test_foxjoy_install_and_component_lock_no_cancelled_collision(self):
        from vwa.preparation import dereverb_analysis

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            owned = Path(tmp) / 'dereverb-foxjoy'
            # Must expose _component_lock for component_operations uninstall
            with dereverb_analysis._component_lock(owned) as locked:
                self.assertEqual(locked, owned)

            # Fake download writes exact expected sizes so install() runs end-to-end with callable check
            def _fake_download(item, folder, update, check, source='auto'):
                folder = Path(folder)
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / item['name']
                # Create sparse/sized dummy file matching expected byte size for metadata check
                with target.open('wb') as f:
                    f.seek(item['bytes'] - 1)
                    f.write(b'\x00')
                return target

            with mock.patch.object(dereverb_analysis, 'download', side_effect=_fake_download):
                st = dereverb_analysis.install(
                    progress=lambda *_a: None,
                    check=lambda: False,
                    root=owned,
                )
                self.assertTrue(st['ready'])

            # Cancellation callable must raise InterruptedError (not TypeError: Path(function))
            with self.assertRaises(InterruptedError):
                dereverb_analysis.install(
                    progress=lambda *_a: None,
                    check=lambda: True,
                    root=owned,
                    force=True,
                )

    def test_curve_statistics_accepts_numpy_scalars(self):
        import numpy as np
        from vwa.tuning.vocal_expression import curve_statistics

        params = {'loudness': {'points': [np.int64(0), np.float64(0.0), np.int64(480), np.float32(1.5)]}}
        stats = curve_statistics(params, 'loudness', require_variation=True)
        self.assertEqual(stats['point_count'], 2)
        self.assertTrue(stats['has_variation'])

    def test_installer_prewarm_and_retired_pedalboard_contracts(self):
        dl_cs = (ROOT / 'packaging/online-installer/DownloadEngine.cs').read_text(encoding='utf-8')
        self.assertIn('sys.pycache_prefix = sys.argv[1]', dl_cs)
        mig_cs = (ROOT / 'packaging/online-installer/MigrationEngine.cs').read_text(encoding='utf-8')
        self.assertIn('IsRetiredOptionalSubdir', mig_cs)
        self.assertLess(mig_cs.index('result.ReceiptPath = WriteReceipt('), mig_cs.index('result.CleanedOldApp = CleanupOldAppBody('))

    def test_shell_accelerator_reports_amd_intel_nvidia_and_cpu_honestly(self):
        from vwa.app import gpu_backend

        amd = [{'name': 'AMD Radeon RX 7800 XT', 'vendor': 'AMD', 'dedicated_vram_bytes': 16 << 30, 'shared_vram_bytes': 0, 'is_software': False}]
        intel = [{'name': 'Intel Arc A770', 'vendor': 'Intel', 'dedicated_vram_bytes': 16 << 30, 'shared_vram_bytes': 0, 'is_software': False}]
        nv = [{'name': 'NVIDIA GeForce RTX 4070', 'vendor': 'NVIDIA', 'dedicated_vram_bytes': 12 << 30, 'shared_vram_bytes': 0, 'is_software': False}]

        # AMD GPU with auto / webgpu / dml must never falsely report CPU
        res_amd_webgpu = gpu_backend.describe_shell_accelerator('webgpu', cuda_ready=False, adapters=amd, webgpu_runtime_ready=True)
        self.assertEqual(res_amd_webgpu['label'], 'AMD WebGPU / DirectML')
        self.assertEqual(res_amd_webgpu['badge'], 'WebGPU')
        self.assertTrue(res_amd_webgpu['gpu_active'])
        self.assertEqual(res_amd_webgpu['gpu_name'], 'AMD Radeon RX 7800 XT')

        res_amd_auto_dml = gpu_backend.describe_shell_accelerator('auto', cuda_ready=False, adapters=amd, webgpu_runtime_ready=False)
        self.assertEqual(res_amd_auto_dml['label'], 'AMD DirectML')
        self.assertEqual(res_amd_auto_dml['badge'], 'DirectML')
        self.assertTrue(res_amd_auto_dml['gpu_active'])

        res_intel_auto = gpu_backend.describe_shell_accelerator('auto', cuda_ready=False, adapters=intel, webgpu_runtime_ready=True)
        self.assertEqual(res_intel_auto['label'], 'Intel WebGPU / DirectML')
        self.assertEqual(res_intel_auto['badge'], 'WebGPU')
        self.assertTrue(res_intel_auto['gpu_active'])

        res_nv_cuda = gpu_backend.describe_shell_accelerator('auto', cuda_ready=True, adapters=nv, webgpu_runtime_ready=False)
        self.assertEqual(res_nv_cuda['label'], 'NVIDIA CUDA')
        self.assertEqual(res_nv_cuda['badge'], 'CUDA')
        self.assertTrue(res_nv_cuda['gpu_active'])

        # Explicit CPU or no hardware GPU reports CPU with gpu_active=False
        res_forced_cpu = gpu_backend.describe_shell_accelerator('cpu', cuda_ready=True, adapters=amd, webgpu_runtime_ready=True)
        self.assertEqual(res_forced_cpu['label'], 'CPU')
        self.assertEqual(res_forced_cpu['badge'], 'CPU')
        self.assertFalse(res_forced_cpu['gpu_active'])

        res_no_gpu = gpu_backend.describe_shell_accelerator('auto', cuda_ready=False, adapters=[], webgpu_runtime_ready=False)
        self.assertEqual(res_no_gpu['label'], 'CPU')
        self.assertFalse(res_no_gpu['gpu_active'])

    def test_transcription_quality_never_shuts_down_cached_game_model(self):
        import ast

        tq_src = (ROOT / 'src/vwa/analysis/transcription_quality.py').read_text(encoding='utf-8')
        tree = ast.parse(tq_src)
        shutdown_calls = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == 'shutdown'
        ]
        self.assertEqual(shutdown_calls, [], f'Found unexpected .shutdown() call(s) on lines {shutdown_calls}')
        self.assertIn('def load_game_safe(', tq_src)

    def test_retry_with_cpu_preserves_completed_separation_devices(self):
        from vwa.app import error_recovery

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            req = {
                'voice_mode': 'duality',
                'roformer_device': 'webgpu',
                'tools': {'separation_device': 'dml', 'midi_device': 'dml'},
            }
            (job / 'request.json').write_text(json.dumps(req), encoding='utf-8')
            status = {
                'state': 'failed',
                'current_step': 'midi',
                'steps': {'separation': {'state': 'done'}, 'midi': {'state': 'failed'}},
            }
            (job / 'status.json').write_text(json.dumps(status), encoding='utf-8')

            error_recovery.retry_with_cpu(job)
            updated = json.loads((job / 'request.json').read_text(encoding='utf-8'))
            self.assertEqual(updated['tools']['midi_device'], 'cpu')
            self.assertEqual(updated['tools']['separation_device'], 'dml')
            self.assertEqual(updated['roformer_device'], 'webgpu')

            # When separation itself failed, all separation devices must switch to cpu
            status['current_step'] = 'separation'
            status['steps']['separation']['state'] = 'failed'
            (job / 'status.json').write_text(json.dumps(status), encoding='utf-8')
            error_recovery.retry_with_cpu(job)
            updated2 = json.loads((job / 'request.json').read_text(encoding='utf-8'))
            self.assertEqual(updated2['tools']['separation_device'], 'cpu')
            self.assertEqual(updated2['roformer_device'], 'cpu')

    def test_diagnostic_bundle_includes_redacted_failed_job_trace_without_lyrics(self):
        import zipfile
        from vwa.app import operation_diagnostics as diag

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'jobs' / 'Local_PrivateSongTitle_20261214'
            job.mkdir(parents=True)
            (job / 'status.json').write_text(json.dumps({
                'state': 'failed',
                'current_step': 'midi',
                'planned_steps': ['audio', 'separation', 'midi'],
                'elapsed_seconds': 1521,
                'steps': {'separation': {'state': 'done'}, 'midi': {'state': 'failed'}},
                'error': 'midi_voices 失败（退出码 1）；详情见 midi_voices.log。',
            }, ensure_ascii=False), encoding='utf-8')
            (job / 'midi_voices.log').write_text(
                '[VWA Voice] backing\n'
                '  Waiting for ASR batch 1/2...\n'
                'PRIVATE_LYRIC_LINE_MUST_NOT_LEAK\n'
                '  ASR batch 1/2 done in 11.20s\n'
                '--- Stage 3/3: Loading GAME model ---\n'
                f'Reusing cached GAME model from {job}\\models\\GAME\n'
                'Traceback (most recent call last):\n'
                '  File "onnx_runtime.py", line 76, in infer_batch\n'
                '    enc_out = self._sessions["encoder"].run()\n'
                "KeyError: 'encoder'\n",
                encoding='utf-8',
            )
            bundle = root / 'diag.zip'
            receipt = diag.export_diagnostic_bundle(bundle, 'VWA: 4.0.0', root=root)
            self.assertIn('last-failed-job/status.json', receipt['files'])
            self.assertIn('last-failed-job/failure-trace.txt', receipt['files'])
            with zipfile.ZipFile(bundle) as zf:
                trace = zf.read('last-failed-job/failure-trace.txt').decode('utf-8')
                status_text = zf.read('last-failed-job/status.json').decode('utf-8')
            self.assertIn("KeyError: 'encoder'", trace)
            self.assertIn('--- Stage 3/3: Loading GAME model ---', trace)
            self.assertNotIn('PRIVATE_LYRIC_LINE_MUST_NOT_LEAK', trace)
            self.assertNotIn('Local_PrivateSongTitle_20261214', trace)
            self.assertNotIn('Local_PrivateSongTitle_20261214', status_text)


if __name__ == '__main__':
    unittest.main()
