"""Pure-Python L0 unit tests for SeparatorEngine registry and modularized preparation pipeline."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

APP = Path(__file__).resolve().parents[1]
for candidate in (APP / "src", APP):
    text = str(candidate)
    if text not in sys.path:
        sys.path.insert(0, text)

os.environ.setdefault("BVWA_TESTING", "1")
os.environ.setdefault("VWA_TESTING", "1")

from vwa.preparation import pipeline, separation_stages, separator_registry
from vwa.preparation.separation_stages import SeparationContext, SeparationPassResult
from vwa.preparation.separator_registry import (
    DEFAULT_SEPARATOR_REGISTRY,
    SeparatorEngine,
    SeparatorRegistry,
    SeparatorSpec,
    fallback_chain,
    list_separators,
    register_separator,
    require_separator_ready,
    resolve_separator,
    unregister_separator,
    validate_separator_selection,
)


class SeparatorRegistryTests(unittest.TestCase):
    def test_builtin_registry_lookup_and_invariants(self):
        all_specs = list_separators()
        ids = [spec.id for spec in all_specs]
        self.assertEqual(ids, ["single", "dual", "duality", "duality_karaoke", "roformer_onnx", "roformer"])

        for spec in all_specs:
            self.assertIsInstance(spec, SeparatorEngine)
            self.assertIs(resolve_separator(spec.id), spec)

        # runtime.amd_roformer_onnx_isolation: default production must never require PyTorch/CUDA,
        # and WebGPU engines must stay isolated from bundled DirectML.
        defaults = [spec for spec in all_specs if spec.production_default]
        self.assertEqual([spec.id for spec in defaults], ["dual"])
        self.assertFalse(defaults[0].requires_pytorch)
        self.assertEqual(defaults[0].backend, "onnx_dml")

        webgpu_specs = list_separators(backend="onnx_webgpu")
        self.assertEqual({spec.id for spec in webgpu_specs}, {"duality", "duality_karaoke"})
        for spec in webgpu_specs:
            self.assertTrue(spec.isolated_runtime)
            self.assertFalse(spec.requires_pytorch)

        roformer_onnx_spec = resolve_separator("roformer_onnx")
        self.assertTrue(roformer_onnx_spec.isolated_runtime)
        self.assertFalse(roformer_onnx_spec.requires_pytorch)
        self.assertTrue(roformer_onnx_spec.experimental)

        # PM-057: Starter Bundle duality/duality_karaoke must not require MDX uvr_inst vocals model.
        for duality_id in ("duality", "duality_karaoke"):
            spec = resolve_separator(duality_id)
            self.assertFalse(spec.requires_mdx_vocals)
            self.assertFalse(spec.requires_mdx_karaoke)

        # Production filter excludes experimental and legacy PyTorch engines.
        prod_ids = {spec.id for spec in list_separators(production_only=True)}
        self.assertEqual(prod_ids, {"single", "dual", "duality", "duality_karaoke"})
        self.assertNotIn("roformer", prod_ids)
        self.assertNotIn("roformer_onnx", prod_ids)

        single_ids = {spec.id for spec in list_separators(supports_single=True)}
        self.assertEqual(single_ids, {"single", "duality", "roformer_onnx", "roformer"})

        isolated_ids = {spec.id for spec in list_separators(isolated_only=True)}
        self.assertEqual(isolated_ids, {"duality", "duality_karaoke", "roformer_onnx", "roformer"})

    def test_single_separator_resolution_and_validation(self):
        self.assertEqual(resolve_separator("single", single_separator="duality").id, "duality")
        self.assertEqual(resolve_separator("single", single_separator="roformer_onnx").id, "roformer_onnx")
        self.assertEqual(resolve_separator("dual").id, "dual")

        # duality_karaoke normalizes legacy independent flow to cascade.
        eff, flow = validate_separator_selection("duality_karaoke", None, "independent")
        self.assertEqual((eff, flow), ("duality_karaoke", "cascade"))

        eff, flow = validate_separator_selection("roformer_onnx", None, "independent")
        self.assertEqual((eff, flow), ("roformer_onnx", "independent"))

        eff, flow = validate_separator_selection("single", "duality", "cascade")
        self.assertEqual((eff, flow), ("duality", "cascade"))

        eff, flow = validate_separator_selection("import", None, "cascade")
        self.assertEqual((eff, flow), ("import", "cascade"))

        with self.assertRaises(ValueError):
            validate_separator_selection("single", "duality_karaoke", "cascade")
        with self.assertRaises(ValueError):
            validate_separator_selection("dual", "duality", "cascade")
        with self.assertRaises(ValueError):
            validate_separator_selection("dual", None, "independent")
        with self.assertRaises(ValueError):
            validate_separator_selection("unknown_mode", None, "cascade")

    def test_fallback_ordering_and_availability_resolution(self):
        chain_dk = [spec.id for spec in fallback_chain("duality_karaoke")]
        self.assertEqual(chain_dk, ["duality_karaoke", "duality", "roformer_onnx", "dual", "single"])

        chain_rf = [spec.id for spec in fallback_chain("roformer")]
        self.assertEqual(chain_rf, ["roformer", "roformer_onnx", "duality", "dual", "single"])

        # Walk fallback chain when preferred engine is unavailable.
        resolved = resolve_separator(
            "duality_karaoke",
            require_available=True,
            availability=lambda spec: spec.id in ("roformer_onnx", "dual"),
        )
        self.assertEqual(resolved.id, "roformer_onnx")

        resolved_builtin = resolve_separator(
            "duality_karaoke",
            require_available=True,
            availability=lambda spec: spec.id == "dual",
        )
        self.assertEqual(resolved_builtin.id, "dual")

        with self.assertRaises(LookupError):
            resolve_separator("duality_karaoke", require_available=True, availability=lambda _spec: False)

        with self.assertRaises(ValueError):
            resolve_separator("nonexistent_engine")

        with self.assertRaises(KeyError):
            fallback_chain("nonexistent_engine")

    def test_custom_engine_registration_validation_and_isolated_registry(self):
        custom_reg = SeparatorRegistry()
        ready_calls: list[str] = []

        fallback_spec = SeparatorSpec(
            id="base_mdx",
            name="Base MDX",
            backend="onnx_dml",
            supports_single_mode=True,
            require_ready=lambda: ready_calls.append("base_mdx"),
        )
        demucs_spec = SeparatorSpec(
            id="demucs_v4",
            name="HTDemucs v4 (Custom)",
            backend="onnx_webgpu",
            isolated_runtime=True,
            requires_pytorch=False,
            supports_single_mode=True,
            fallback_order=("base_mdx",),
            require_ready=lambda: (_ for _ in ()).throw(FileNotFoundError("not installed")),
        )
        register_separator(fallback_spec, registry=custom_reg)
        register_separator(demucs_spec, registry=custom_reg)

        # Duplicate registration rejected without replace=True.
        with self.assertRaises(ValueError):
            register_separator(demucs_spec, registry=custom_reg)

        # Default availability probes check_ready() and falls back cleanly.
        chosen = resolve_separator("demucs_v4", require_available=True, registry=custom_reg)
        self.assertEqual(chosen.id, "base_mdx")
        self.assertEqual(ready_calls, ["base_mdx"])

        # require_separator_ready invokes check_ready() and is a no-op for 'import'.
        require_separator_ready("import", registry=custom_reg)
        require_separator_ready("base_mdx", registry=custom_reg)
        self.assertEqual(ready_calls, ["base_mdx", "base_mdx"])

        # Replace updates existing spec cleanly; unregister removes it.
        updated = SeparatorSpec(
            id="demucs_v4",
            name="HTDemucs v4 Updated",
            backend="onnx_webgpu",
            isolated_runtime=True,
            fallback_order=("base_mdx",),
        )
        register_separator(updated, replace=True, registry=custom_reg)
        self.assertEqual(resolve_separator("demucs_v4", registry=custom_reg).name, "HTDemucs v4 Updated")
        self.assertTrue(unregister_separator("demucs_v4", registry=custom_reg))
        self.assertFalse(unregister_separator("demucs_v4", registry=custom_reg))

        # Guardrails reject invalid specs.
        with self.assertRaises(ValueError):
            register_separator(
                SeparatorSpec(id="bad_webgpu", name="Bad", backend="onnx_webgpu", isolated_runtime=False),
                registry=custom_reg,
            )
        with self.assertRaises(ValueError):
            register_separator(
                SeparatorSpec(
                    id="bad_default", name="Bad", backend="pytorch_legacy",
                    requires_pytorch=True, production_default=True,
                ),
                registry=custom_reg,
            )
        with self.assertRaises(ValueError):
            register_separator(SeparatorSpec(id="import", name="Reserved", backend="onnx_dml"), registry=custom_reg)
        with self.assertRaises(ValueError):
            register_separator(
                SeparatorSpec(id="self_loop", name="Loop", backend="onnx_dml", fallback_order=("self_loop",)),
                registry=custom_reg,
            )

    def test_custom_engine_executes_through_pipeline_separate(self):
        sr = 44100
        frames = 4410
        t = np.arange(frames, dtype=np.float32) / sr
        lead = np.tile((0.20 * np.sin(2.0 * np.pi * 440.0 * t))[:, None], (1, 2)).astype(np.float32)
        backing = np.tile((0.06 * np.sin(2.0 * np.pi * 660.0 * t))[:, None], (1, 2)).astype(np.float32)
        vocals = (lead + backing).astype(np.float32)
        inst = np.tile((0.10 * np.sin(2.0 * np.pi * 110.0 * t))[:, None], (1, 2)).astype(np.float32)
        mix = (vocals + inst).astype(np.float32)

        invoked: list[str] = []

        def custom_executor(ctx: SeparationContext) -> SeparationPassResult:
            invoked.append(ctx.mode)
            out_dir = ctx.stage_root / "custom_out"
            out_dir.mkdir(parents=True, exist_ok=True)
            for name, wave in (
                ("vocals.wav", vocals),
                ("instrumental.wav", inst),
                ("lead.wav", lead),
                ("backing.wav", backing),
            ):
                sf.write(str(out_dir / name), wave, sr, subtype="FLOAT")
            ctx.stage_signatures["pass1"] = "custom-sig-v1"
            return SeparationPassResult(
                raw_vocals_path=out_dir / "vocals.wav",
                raw_inst_path=out_dir / "instrumental.wav",
                raw_lead_path=out_dir / "lead.wav",
                raw_backing_path=out_dir / "backing.wav",
                report={"method": "custom_demucs_test", "engine": "custom-test"},
            )

        custom_spec = SeparatorSpec(
            id="demucs_test_plugin",
            name="Demucs Test Plugin",
            backend="onnx_webgpu",
            isolated_runtime=True,
            requires_pytorch=False,
            supports_single_mode=False,
            supports_dual_mode=True,
            executor=custom_executor,
        )
        register_separator(custom_spec)
        self.addCleanup(unregister_separator, "demucs_test_plugin")

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / "Local_custom_sep"
            (job / "audio").mkdir(parents=True)
            sf.write(str(job / "audio/source.wav"), mix, sr, subtype="FLOAT")
            request = {
                "voice_mode": "demucs_test_plugin",
                "partition_policy": "raw",
                "analysis_dereverb": False,
                "tools": {},
            }
            with patch.object(pipeline, "resolve_tools", return_value={}):
                pipeline.separate(job, request)

            self.assertEqual(invoked, ["demucs_test_plugin"])
            report = json.loads((job / "separation-report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["method"], "custom_demucs_test")
            self.assertEqual(report["stage_signatures"]["pass1"], "custom-sig-v1")
            for stem in ("vocals.wav", "instrumental.wav", "lead.wav", "backing.wav"):
                self.assertEqual(sf.info(str(job / "audio" / stem)).frames, frames)

    def test_pipeline_backward_compatible_exports_and_size_bounds(self):
        expected_symbols = (
            "ROOT",
            "HEADERS",
            "STEPS",
            "BilibiliDownloadError",
            "SeparatorEngine",
            "SeparatorSpec",
            "register_separator",
            "resolve_separator",
            "list_separators",
            "singer_candidate",
            "create_job_from_spec",
            "create_job",
            "verified_download_reuse",
            "reuse_download",
            "_reuse_download_locked",
            "get_view",
            "job_lock",
            "run_process",
            "terminate_tree",
            "check_audio",
            "prepare_metadata",
            "_bilibili_cid",
            "_bilibili_retry_media",
            "_bilibili_mirror_variants",
            "_bilibili_route_info",
            "_bilibili_download_with_fallback",
            "download",
            "audio_and_cover",
            "_read_sep_checkpoints",
            "_separation_diagnostics",
            "_run_model",
            "separate",
            "_NATIVE_CRASH_EXIT_CODES",
            "_native_crash_exit_code",
            "_worker_gpu_fault_reason",
            "_run_midi_worker",
            "_stem_levels",
            "_silent_backing",
            "midi",
            "ensure_merged_review_ustx",
            "subtitles",
            "exports",
            "requirements",
            "discard_obsolete_cancel_request",
            "run",
            "ensure_source_video",
            "planned_steps",
            "_run",
            "main",
            "direct_urlopen",
            "resolve_tools",
            "load_config",
            "validate_job_root",
            "remember_job",
            "validate_dependencies",
            "load_preparation_request",
            "read_preparation_status",
            "cancelled",
            "completed_voice",
        )
        for name in expected_symbols:
            self.assertTrue(hasattr(pipeline, name), f"Missing backward-compatible export pipeline.{name}")

        # Verify pipeline.py modularization metrics and separate() size bound.
        pipeline_path = APP / "src/vwa/preparation/pipeline.py"
        pipeline_text = pipeline_path.read_text(encoding="utf-8")
        pipeline_lines = len(pipeline_text.splitlines())
        self.assertLessEqual(pipeline_lines, 1200, f"pipeline.py too large: {pipeline_lines} lines")

        tree = ast.parse(pipeline_text)
        sep_fn = next(
            node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "separate"
        )
        sep_lines = sep_fn.end_lineno - sep_fn.lineno + 1
        self.assertLessEqual(sep_lines, 150, f"separate() too large: {sep_lines} lines")

        # Verify every new helper module respects <= 1000 line ratchet.
        for mod_name in ("separator_registry.py", "separation_stages.py", "media_acquisition.py", "midi_stage.py", "pipeline_cli.py"):
            mod_path = APP / "src/vwa/preparation" / mod_name
            mod_lines = len(mod_path.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(mod_lines, 1000, f"{mod_name} exceeds 1000 lines: {mod_lines}")

        # Pure-Python L0 test: zero Qt modules loaded.
        loaded_qt = [m for m in sys.modules if m.split(".")[0] in ("PySide6", "PyQt6", "PyQt5")]
        self.assertEqual(loaded_qt, [], f"Unexpected Qt modules loaded: {loaded_qt}")
        self.assertIsNotNone(DEFAULT_SEPARATOR_REGISTRY)
        self.assertIsNotNone(separation_stages)
        self.assertIsNotNone(separator_registry)


if __name__ == "__main__":
    unittest.main()
