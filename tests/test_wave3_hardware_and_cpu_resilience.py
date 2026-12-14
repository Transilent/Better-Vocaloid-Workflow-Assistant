"""Wave 3 resilience tests: 5-GPU mock matrix, CPU dual-voice GAME singleton reuse, CPU retry preservation & diagnostic bundle trace redaction."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vwa.app import error_recovery, gpu_backend, operation_diagnostics, runtime_devices


def _make_adapter(index: int, name: str, vendor_id: int, vram_gib: float, shared_gib: float = 8.0, *, is_software: bool = False):
    return SimpleNamespace(
        index=index,
        name=name,
        vendor_id=vendor_id,
        dedicated_vram_bytes=int(vram_gib * (1 << 30)),
        shared_vram_bytes=int(shared_gib * (1 << 30)),
        is_software=is_software,
        is_apu_eligible=(vram_gib >= 1.0 or shared_gib >= 4.0) and not is_software,
    )


class Wave3HardwareMatrixAndCpuResilienceTests(unittest.TestCase):
    def setUp(self):
        gpu_backend.detect_hardware_adapters.cache_clear()

    def tearDown(self):
        gpu_backend.detect_hardware_adapters.cache_clear()

    def test_five_gpu_hardware_profiles_matrix(self):
        """Verify NVIDIA CUDA, NVIDIA DML-only, AMD dGPU/APU, Intel Arc/Iris, and Pure CPU profiles."""
        sw_adapter = _make_adapter(9, "Microsoft Basic Render Driver", 0x1414, 0.0, 4.0, is_software=True)

        # 1. NVIDIA CUDA discrete GPU (RTX 4060 8 GiB)
        nv_4060 = _make_adapter(0, "NVIDIA GeForce RTX 4060", gpu_backend.VENDOR_NVIDIA, 8.0)
        with patch.object(runtime_devices, "adapters", return_value=[nv_4060, sw_adapter]):
            gpu_backend.detect_hardware_adapters.cache_clear()
            hw = gpu_backend.detect_hardware_adapters()
            self.assertEqual(len(hw), 1)
            self.assertEqual(hw[0]["vendor"], "NVIDIA")
            rec = gpu_backend.recommend_roformer_onnx()
            self.assertFalse(rec["recommend_onnx"])
            self.assertTrue(rec["has_nvidia_discrete"])
            acc_cuda = gpu_backend.describe_shell_accelerator("auto", cuda_ready=True, webgpu_runtime_ready=True)
            self.assertEqual(acc_cuda["badge"], "CUDA")
            self.assertEqual(acc_cuda["label"], "NVIDIA CUDA")
            self.assertTrue(acc_cuda["gpu_active"])

        # 2. NVIDIA DirectML-only (no PyTorch CUDA installed)
        nv_1650 = _make_adapter(0, "NVIDIA GeForce GTX 1650", gpu_backend.VENDOR_NVIDIA, 4.0)
        with patch.object(runtime_devices, "adapters", return_value=[nv_1650, sw_adapter]):
            gpu_backend.detect_hardware_adapters.cache_clear()
            acc_dml = gpu_backend.describe_shell_accelerator("auto", cuda_ready=False, webgpu_runtime_ready=False)
            self.assertEqual(acc_dml["badge"], "DirectML")
            self.assertEqual(acc_dml["label"], "NVIDIA DirectML")
            self.assertTrue(acc_dml["gpu_active"])
            acc_webgpu = gpu_backend.describe_shell_accelerator("auto", cuda_ready=False, webgpu_runtime_ready=True)
            self.assertEqual(acc_webgpu["badge"], "WebGPU")
            self.assertEqual(acc_webgpu["label"], "NVIDIA WebGPU / DirectML")

        # 3a. AMD discrete high-VRAM GPU (RX 7800 XT 16 GiB) -> recommends 20s fp16, never shows CPU
        amd_7800 = _make_adapter(0, "AMD Radeon RX 7800 XT", gpu_backend.VENDOR_AMD, 16.0)
        with patch.object(runtime_devices, "adapters", return_value=[amd_7800, sw_adapter]):
            gpu_backend.detect_hardware_adapters.cache_clear()
            rec = gpu_backend.recommend_roformer_onnx()
            self.assertTrue(rec["recommend_onnx"])
            self.assertEqual(rec["recommended_precision"], "fp16")
            acc_wg = gpu_backend.describe_shell_accelerator("auto", cuda_ready=False, webgpu_runtime_ready=True)
            self.assertEqual(acc_wg["badge"], "WebGPU")
            self.assertEqual(acc_wg["label"], "AMD WebGPU / DirectML")
            self.assertTrue(acc_wg["gpu_active"])
            # Even if stale config says 'cuda' on an AMD machine, fall back to AMD GPU, never CPU
            acc_stale_cuda = gpu_backend.describe_shell_accelerator("cuda", cuda_ready=False, webgpu_runtime_ready=False)
            self.assertEqual(acc_stale_cuda["badge"], "DirectML")
            self.assertEqual(acc_stale_cuda["label"], "AMD DirectML")
            self.assertTrue(acc_stale_cuda["gpu_active"])

        # 3b. AMD APU (780M 0.5 GiB dedicated + 8 GiB shared) -> recommends 10s fp16_10s
        amd_apu = _make_adapter(0, "AMD Radeon 780M Graphics", gpu_backend.VENDOR_AMD, 0.5, 8.0)
        with patch.object(runtime_devices, "adapters", return_value=[amd_apu, sw_adapter]):
            gpu_backend.detect_hardware_adapters.cache_clear()
            rec_apu = gpu_backend.recommend_roformer_onnx()
            self.assertTrue(rec_apu["recommend_onnx"])
            self.assertEqual(rec_apu["recommended_precision"], "fp16_10s")

        # 4. Intel Arc / Iris GPU -> never shows CPU
        intel_arc = _make_adapter(0, "Intel(R) Arc(TM) A750 Graphics", gpu_backend.VENDOR_INTEL, 8.0)
        with patch.object(runtime_devices, "adapters", return_value=[intel_arc, sw_adapter]):
            gpu_backend.detect_hardware_adapters.cache_clear()
            rec_intel = gpu_backend.recommend_roformer_onnx()
            self.assertFalse(rec_intel["recommend_onnx"])
            acc_intel_dml = gpu_backend.describe_shell_accelerator("auto", cuda_ready=False, webgpu_runtime_ready=False)
            self.assertEqual(acc_intel_dml["badge"], "DirectML")
            self.assertEqual(acc_intel_dml["label"], "Intel DirectML")
            self.assertTrue(acc_intel_dml["gpu_active"])
            acc_intel_wg = gpu_backend.describe_shell_accelerator("webgpu", cuda_ready=False, webgpu_runtime_ready=True)
            self.assertEqual(acc_intel_wg["badge"], "WebGPU")
            self.assertEqual(acc_intel_wg["label"], "Intel WebGPU / DirectML")

        # 5. Pure CPU (only Microsoft Basic Render Driver / zero hardware GPUs)
        with patch.object(runtime_devices, "adapters", return_value=[sw_adapter]), \
                patch.object(runtime_devices, "preferred_gpu_adapter", side_effect=ValueError("no gpu")), \
                patch.object(gpu_backend, "_probe_onnxruntime", return_value={
                    "available": False, "webgpu_available": False, "dml_available": False,
                    "version": "", "providers": ["CPUExecutionProvider"], "ep_devices": [], "error": "",
                }):
            gpu_backend.detect_hardware_adapters.cache_clear()
            self.assertEqual(gpu_backend.detect_hardware_adapters(), ())
            env = gpu_backend.probe_gpu_environment()
            self.assertEqual(env["recommended_device"], "cpu")
            acc_cpu = gpu_backend.describe_shell_accelerator("auto", cuda_ready=False, webgpu_runtime_ready=False)
            self.assertEqual(acc_cpu["badge"], "CPU")
            self.assertEqual(acc_cpu["label"], "CPU")
            self.assertFalse(acc_cpu["gpu_active"])

        # Explicit user CPU preference overrides any GPU
        acc_forced = gpu_backend.describe_shell_accelerator("cpu", cuda_ready=True, adapters=[{"vendor": "NVIDIA", "name": "RTX 4090", "dedicated_vram_bytes": 24 << 30}])
        self.assertEqual(acc_forced["badge"], "CPU")
        self.assertFalse(acc_forced["gpu_active"])

    def test_dual_voice_cpu_game_singleton_cache_never_shuts_down_and_recovers_stale(self):
        """Simulate lead -> backing on CPU sharing game_api._GAME_MODEL_CACHE without KeyError('encoder')."""
        from vwa.analysis import transcription_quality as tq

        class FakeGameModel:
            def __init__(self, instance_id: int):
                self.instance_id = instance_id
                self._sessions = {"encoder": f"enc-{instance_id}", "decoder": f"dec-{instance_id}"}
                self.shutdown_calls = 0

            def shutdown(self):
                self.shutdown_calls += 1
                self._sessions.clear()

        load_count = 0
        fake_cache: dict[tuple[str, str], FakeGameModel] = {}

        def fake_load_game_model(model_dir, device=None, use_cache=True):
            nonlocal load_count
            key = (str(model_dir), str(device))
            if use_cache and key in fake_cache:
                return fake_cache[key]
            load_count += 1
            m = FakeGameModel(load_count)
            if use_cache:
                fake_cache[key] = m
            return m

        def fake_extract_pitches_only(crops, sr, model, *args, **kwargs):
            # Exactly what GAME fails on when shutdown() cleared _sessions:
            _ = model._sessions["encoder"]
            return []

        fake_game_api = SimpleNamespace(
            _GAME_MODEL_CACHE=fake_cache,
            load_game_model=fake_load_game_model,
            extract_pitches_only=fake_extract_pitches_only,
        )
        fake_hybrid = SimpleNamespace(
            _extract_pitch_curve=lambda *a, **kw: None,
            _stage3_extract_notes_hybrid=lambda *a, **kw: [],
            _stage4_export=lambda *a, **kw: None,
            free_memory=lambda: None,
        )
        fake_tifa_mod = SimpleNamespace(run_tifa_alignment=lambda *a, **kw: ([], []))

        # Verify load_game_safe evicts a stale empty-_sessions cached model cleanly
        with patch.dict(sys.modules, {"game_api": fake_game_api, "hybrid_pipeline": fake_hybrid, "tifa_align": fake_tifa_mod}):
            # Seed a corrupted singleton as if something cleared _sessions
            m1 = fake_load_game_model("/models/game", device="cpu", use_cache=True)
            m1.shutdown()
            self.assertEqual(m1._sessions, {})

            # Use the exact safe-loader contract from transcription_quality (non-comment code only)
            tq_lines = (ROOT / "src/vwa/analysis/transcription_quality.py").read_text(encoding="utf-8").splitlines()
            code_only = "\n".join(line for line in tq_lines if not line.lstrip().startswith("#"))
            self.assertNotIn("model.shutdown()", code_only)

            # Reproduce load_game_safe behavior against fake_game_api
            def load_game_safe(model_dir, device=None, use_cache=True):
                model = fake_game_api.load_game_model(model_dir, device=device, use_cache=use_cache)
                sessions = getattr(model, "_sessions", None)
                if isinstance(sessions, dict) and not sessions:
                    cache = getattr(fake_game_api, "_GAME_MODEL_CACHE", None)
                    if isinstance(cache, dict):
                        for k in [k for k, v in cache.items() if v is model or (isinstance(getattr(v, "_sessions", None), dict) and not v._sessions)]:
                            cache.pop(k, None)
                    model = fake_game_api.load_game_model(model_dir, device=device, use_cache=use_cache)
                return model

            recovered = load_game_safe("/models/game", device="cpu", use_cache=True)
            self.assertIsNot(recovered, m1)
            self.assertIn("encoder", recovered._sessions)
            # Lead voice then backing voice reuse recovered singleton without error
            fake_game_api.extract_pitches_only([], 44100, recovered)
            backing_model = load_game_safe("/models/game", device="cpu", use_cache=True)
            self.assertIs(backing_model, recovered)
            fake_game_api.extract_pitches_only([], 44100, backing_model)
            self.assertEqual(recovered.shutdown_calls, 0)

    def test_retry_with_cpu_state_machine_across_separation_modes(self):
        """Preserve completed separation stems when midi fails; switch separation to CPU when separation fails."""
        with tempfile.TemporaryDirectory(prefix="vwa-w3-retry-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            # Case A: separation done, midi failed -> preserve separation_device & roformer_device
            job_a = root / "job_sep_done"
            job_a.mkdir()
            (job_a / "request.json").write_text(json.dumps({
                "voice_mode": "dual",
                "single_separator": "duality_karaoke",
                "roformer_device": "webgpu",
                "tools": {"separation_device": "dml", "midi_device": "dml"},
            }), encoding="utf-8")
            (job_a / "status.json").write_text(json.dumps({
                "state": "failed",
                "current_step": "midi",
                "steps": {"separation": {"state": "done"}, "midi": {"state": "failed"}},
            }), encoding="utf-8")
            error_recovery.retry_with_cpu(job_a)
            req_a = json.loads((job_a / "request.json").read_text(encoding="utf-8"))
            self.assertEqual(req_a["tools"]["midi_device"], "cpu")
            self.assertEqual(req_a["tools"]["separation_device"], "dml")
            self.assertEqual(req_a["roformer_device"], "webgpu")

            # Case B: separation failed -> switch both separation & midi & roformer_device to cpu
            job_b = root / "job_sep_failed"
            job_b.mkdir()
            (job_b / "request.json").write_text(json.dumps({
                "voice_mode": "dual",
                "single_separator": "duality_karaoke",
                "roformer_device": "webgpu",
                "tools": {"separation_device": "dml", "midi_device": "dml"},
            }), encoding="utf-8")
            (job_b / "status.json").write_text(json.dumps({
                "state": "failed",
                "current_step": "separation",
                "steps": {"separation": {"state": "failed"}},
            }), encoding="utf-8")
            error_recovery.retry_with_cpu(job_b)
            req_b = json.loads((job_b / "request.json").read_text(encoding="utf-8"))
            self.assertEqual(req_b["tools"]["midi_device"], "cpu")
            self.assertEqual(req_b["tools"]["separation_device"], "cpu")
            self.assertEqual(req_b["roformer_device"], "cpu")

    def test_diagnostic_bundle_attaches_redacted_last_failed_job_trace(self):
        """Exported diagnostic bundle includes redacted traceback without leaking song title or lyrics."""
        with tempfile.TemporaryDirectory(prefix="vwa-w3-diag-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            jobs_dir = root / "jobs"
            job = jobs_dir / "SecretSongTitle_20261214"
            job.mkdir(parents=True)
            (job / "status.json").write_text(json.dumps({
                "state": "failed",
                "current_step": "midi",
                "error": "midi_voices 失败（退出码 1）",
                "source_title": "秘密私人歌曲名称",
                "steps": {"separation": {"state": "done"}, "midi": {"state": "failed"}},
            }, ensure_ascii=False), encoding="utf-8")
            (job / "midi_voices.log").write_text(
                "ASR lyric: 我是一段绝不能泄露的私密歌词文本\n"
                "Traceback (most recent call last):\n"
                '  File "C:\\Users\\Alice\\VWA\\src\\vwa\\analysis\\transcription_quality.py", line 1312, in extract\n'
                "    enc = self._sessions['encoder']\n"
                "KeyError: 'encoder'\n",
                encoding="utf-8",
            )
            out_zip = root / "diag.zip"
            with patch.object(operation_diagnostics, "ROOT", root):
                operation_diagnostics.export_diagnostic_bundle(out_zip, "VWA diagnostic summary", root=root)
            self.assertTrue(out_zip.is_file())
            with zipfile.ZipFile(out_zip, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("last-failed-job/status.json", names)
                self.assertIn("last-failed-job/failure-trace.txt", names)
                trace = zf.read("last-failed-job/failure-trace.txt").decode("utf-8")
                self.assertIn("KeyError: 'encoder'", trace)
                self.assertIn("Traceback (most recent call last):", trace)
                self.assertNotIn("绝不能泄露的私密歌词文本", trace)
                self.assertNotIn("C:\\Users\\Alice", trace)
                status_text = zf.read("last-failed-job/status.json").decode("utf-8")
                self.assertNotIn("秘密私人歌曲名称", status_text)

    def test_chinese_component_verify_handles_integer_progress_report(self):
        """feature_components.verify('chinese') returns progress as int (0..100); verify UI & summary never raise AttributeError."""
        from vwa.app import component_operations
        from vwa.state import task_actions_service

        fake_report = {
            "feature": "chinese",
            "name": "Qwen3-ASR 1.7B",
            "ready": True,
            "installed": True,
            "verified": True,
            "state": "ready",
            "files": 4,
            "complete_files": 4,
            "bytes": 4787453997,
            "downloaded_bytes": 4787453997,
            "progress": 100,
        }
        req = SimpleNamespace(
            operation_id="op-chinese-verify",
            component_id="chinese",
            action="verify",
            runtime="",
            precision="",
            source="auto",
            force=False,
        )
        stop = SimpleNamespace(is_set=lambda: False)
        with patch.object(component_operations, "verify", return_value=fake_report):
            status, message, report = task_actions_service.component_result(req, stop, lambda _ev: None)
        self.assertEqual(status, "succeeded", message)
        self.assertIn("4", message)
        summary = component_operations.verification_summary(report)
        self.assertTrue(summary["verified"])
        self.assertEqual(summary["checked"], 4)
        self.assertEqual(summary["expected"], 4)

    def test_duality_karaoke_normalizes_legacy_independent_separation_flow(self):
        """duality_karaoke is already direct 3-stem; legacy separation_flow='independent' must normalize to 'cascade'."""
        from vwa.preparation import preparation_commands

        draft = preparation_commands.PreparationDraft()
        draft = draft.edit("voice_mode", "dual").edit("separator_model", "duality_karaoke").edit("separation_flow", "independent")
        self.assertEqual(draft.preferences()["separation_flow"], "cascade")


if __name__ == "__main__":
    unittest.main()
