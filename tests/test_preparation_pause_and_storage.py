"""Tests for Batch 1A (DirectML/ONNX guards), Batch 3 (safe pause/resume), and Batch 4 (custom job storage)."""
from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

APP = Path(__file__).resolve().parents[1]
SRC = APP / "src"
for entry in (str(APP), str(SRC)):
    if entry not in sys.path:
        sys.path.insert(0, entry)


class DirectMLHardeningTests(unittest.TestCase):
    def test_no_bare_ort_inference_session_without_providers(self):
        roots = [APP / "src" / "vwa", APP / "dependencies" / "vocal2midi2" / "inference"]
        violations = []
        for root in roots:
            if not root.is_dir():
                continue
            for path in root.rglob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    func = node.func
                    is_ort_session = (
                        (isinstance(func, ast.Attribute) and func.attr == "InferenceSession")
                        or (isinstance(func, ast.Name) and func.id == "InferenceSession")
                    )
                    if not is_ort_session:
                        continue
                    kw_names = {kw.arg for kw in node.keywords if kw.arg}
                    if "providers" not in kw_names and len(node.args) < 3:
                        rel = path.relative_to(APP).as_posix()
                        # device_utils.py explicitly uses ORT add_provider_for_devices() on WebGPU
                        if rel == "dependencies/vocal2midi2/inference/device_utils.py" and "sess_options" in kw_names:
                            continue
                        violations.append(f"{rel}:{node.lineno}")
        self.assertEqual(violations, [], f"Bare InferenceSession calls without explicit providers=: {violations}")

    def test_asr_timeout_triggers_local_fallback(self):
        from vwa.preparation.pipeline import _worker_gpu_fault_reason
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            (job/'midi_lead.log').write_text('TimeoutError: ASR batch 4/16 timed out after 420s', encoding='utf8')
            self.assertIn('ASR batch', _worker_gpu_fault_reason(job, 'midi_lead', RuntimeError('exit')))

    def test_worker_gpu_fault_reason_detects_native_and_log_dml_errors(self):
        from vwa.preparation.pipeline import _worker_gpu_fault_reason

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            # Native 0xC0000005 crash exit code
            reason = _worker_gpu_fault_reason(job, "midi_voices", RuntimeError("midi_voices 失败（退出码 3221225477）；详情见 midi_voices.log。"))
            self.assertIsNotNone(reason)
            self.assertIn("0xC0000005", reason)

            # Python-level DirectML exception inside log with exit code 1
            (job / "midi_lead.log").write_text(
                "Loading model...\nRuntimeError: DmlExecutionProvider failed: 0x887A0005 device removed\n",
                encoding="utf-8",
            )
            reason = _worker_gpu_fault_reason(job, "midi_lead", RuntimeError("midi_lead 失败（退出码 1）；详情见 midi_lead.log。"))
            self.assertIsNotNone(reason)

            # Non-GPU error should NOT trigger silent CPU retry
            (job / "midi_other.log").write_text(
                "ValueError: unsupported sample rate 12345\n",
                encoding="utf-8",
            )
            self.assertIsNone(_worker_gpu_fault_reason(job, "midi_other", RuntimeError("midi_other 失败（退出码 1）；详情见 midi_other.log。")))


class PreparationSafePauseTests(unittest.TestCase):
    def test_pause_vs_cancel_flag_precedence(self):
        from vwa.app.vwa_io import PausedError, cancellation_requested, cancelled, pause_requested

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            self.assertFalse(pause_requested(job))
            self.assertFalse(cancellation_requested(job))

            # Pause flag raises PausedError (subclass of InterruptedError)
            (job / "pause.flag").write_text("", encoding="utf-8")
            self.assertTrue(pause_requested(job))
            self.assertTrue(cancellation_requested(job))
            with self.assertRaises(PausedError):
                cancelled(job)

            # Cancel flag takes precedence over pause flag
            (job / "cancel.flag").write_text("", encoding="utf-8")
            with self.assertRaises(InterruptedError) as ctx:
                cancelled(job)
            self.assertNotIsInstance(ctx.exception, PausedError)

            # Tokenized pause flag
            (job / "cancel.flag").unlink()
            (job / "pause.flag").unlink()
            token = "a" * 32
            with mock.patch.dict(os.environ, {"VWA_RUN_CANCEL_TOKEN": token}):
                (job / f".pause-{token}.flag").write_text("", encoding="utf-8")
                self.assertTrue(pause_requested(job))
                with self.assertRaises(PausedError):
                    cancelled(job)

    def test_paused_state_contract_recovery_and_stale_flag_cleanup(self):
        from vwa.app.error_recovery import failure
        from vwa.app.vwa_io import PausedError
        from vwa.preparation import pipeline
        from vwa.state import project_state, task_contract

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / "Local_pause_test"
            job.mkdir()
            (job / "request.json").write_text(
                json.dumps({
                    "version": 3,
                    "source_kind": "local",
                    "source_title": "TestSong",
                    "input_file": "input/source.wav",
                    "language": "zh",
                    "lyrics": "",
                    "recognize_lyrics": False,
                    "voice_mode": "single",
                    "tools": {"python": sys.executable, "ffmpeg": sys.executable, "mdx_model": sys.executable, "mdx_metadata": sys.executable},
                    "workflow_graph": {"nodes": ["metadata", "download", "audio", "separation"], "edges": []},
                    "audio_formats": ["wav"],
                    "project_formats": [],
                }),
                encoding="utf-8",
            )
            (job / "pause.flag").write_text("", encoding="utf-8")

            with mock.patch.object(pipeline, "validate_dependencies", return_value=None):
                with mock.patch.object(pipeline, "planned_steps", return_value=(
                    [("metadata", "准备本地音乐资料", lambda j, r: (_ for _ in ()).throw(PausedError("paused")))],
                    "separation",
                    "separation",
                )):
                    # Clear pause.flag just before step so _run enters metadata and hits PausedError inside step
                    (job / "pause.flag").unlink()
                    with self.assertRaises(PausedError):
                        pipeline._run(job, None)

            status = project_state.read_preparation_status(job)
            self.assertEqual(status["state"], "paused")
            self.assertNotIn("error", status)
            self.assertEqual(status["steps"]["metadata"]["state"], "paused")
            self.assertEqual(task_contract.handoff(job), "continue")

            rec = failure(job)
            self.assertEqual(rec["title"], "任务已暂停")
            self.assertEqual(rec["action"], "resume")

            # A pause.flag older than terminal paused status is cleaned up on resume
            flag = job / "pause.flag"
            flag.write_text("", encoding="utf-8")
            status_path = job / "project.vwa.json"
            if not status_path.is_file():
                status_path = job / "status.json"
            old_ns = status_path.stat().st_mtime_ns - 5_000_000_000
            os.utime(flag, ns=(old_ns, old_ns))
            self.assertTrue(pipeline.discard_obsolete_cancel_request(job))
            self.assertFalse(flag.exists())

    def test_separation_pass1_checkpoint_skips_recompute_after_pause(self):
        from vwa.app.vwa_io import PausedError
        from vwa.preparation import mdx, pipeline
        from vwa.tuning import vocal_partition

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / "Local_sep_resume"
            audio_dir = job / "audio"
            audio_dir.mkdir(parents=True)
            sr = 44100
            frames = 4410
            wave = np.zeros((frames, 2), dtype=np.float32)
            wave[:, 0] = 0.2
            sf.write(str(audio_dir / "source.wav"), wave, sr, subtype="FLOAT")

            request = {
                "voice_mode": "dual",
                "tools": {
                    "mdx_model": "dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx",
                    "mdx_metadata": "dependencies/models/mdx-model-data.json",
                    "chorus_model": "models/UVR_MDXNET_KARA_2.onnx",
                    "chorus_metadata": "models/mdx-model-data.json",
                    "mdx_overlap": 0.5,
                    "mdx_denoise": True,
                },
            }

            calls = []

            def fake_separate(src, out_dir, cfg, j, output_names=("vocals.wav", "instrumental.wav")):
                calls.append(tuple(output_names))
                if output_names == ("lead.wav", "backing.wav") and len(calls) == 2:
                    raise PausedError("paused during pass2")
                for name in output_names:
                    sf.write(str(Path(out_dir) / name), wave * 0.5, sr, subtype="FLOAT")
                return {"model": Path(cfg["mdx_model"]).name, "names": list(output_names)}

            with mock.patch.object(mdx, "separate", side_effect=fake_separate), \
                 mock.patch.object(vocal_partition, "repair", return_value={"repaired": True}):
                with self.assertRaises(PausedError):
                    pipeline.separate(job, request)
                self.assertTrue((job / "separation-checkpoints.json").is_file())
                self.assertEqual(calls, [("vocals.wav", "instrumental.wav"), ("lead.wav", "backing.wav")])

                # Resume: Pass 1 must be skipped, only Pass 2 runs
                pipeline.separate(job, request)
                self.assertEqual(calls, [
                    ("vocals.wav", "instrumental.wav"),
                    ("lead.wav", "backing.wav"),
                    ("lead.wav", "backing.wav"),
                ])
                self.assertTrue((job / "separation-report.json").is_file())
                self.assertFalse((job / "separation-checkpoints.json").is_file())


class CustomJobStorageTests(unittest.TestCase):
    def _patch_root(self, fake_root: Path):
        from vwa.app import common, vwa_config, vwa_paths
        from vwa.preparation import pipeline
        from vwa.state import task_store

        stack = []
        for mod in (vwa_paths, vwa_config, common, pipeline, task_store):
            for attr, value in (
                ("ROOT", fake_root),
                ("DATA_ROOT", fake_root),
                ("COMPONENTS_ROOT", fake_root),
                ("DEFAULT_JOBS_ROOT", fake_root / "jobs"),
            ):
                if hasattr(mod, attr):
                    p = mock.patch.object(mod, attr, value)
                    p.start()
                    stack.append(p)
        return stack

    def test_custom_output_dir_registration_and_validation(self):
        from vwa.app import common
        from vwa.preparation import pipeline
        from vwa.state import task_store

        # Windows' default TEMP is inside AppData, a forbidden task root.
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp).resolve()
            fake_root = base / "app"
            (fake_root / "jobs").mkdir(parents=True)
            (fake_root / "src").mkdir(parents=True)
            (fake_root / "cache").mkdir(parents=True)
            custom_root = base / "external_jobs"
            custom_root.mkdir()
            orphan_parent = base / "moved_archive"
            orphan_job = orphan_parent / "Local_20261201-120000-000001"
            orphan_job.mkdir(parents=True)
            (orphan_job / "request.json").write_text(
                json.dumps({"version": 3, "source_kind": "local", "source_title": "ArchivedSong"}),
                encoding="utf-8",
            )
            single_parent = base / "single_box"
            single_job = single_parent / "Local_20261201-120000-000002"
            single_job.mkdir(parents=True)
            (single_job / "request.json").write_text(
                json.dumps({"version": 3, "source_kind": "local", "source_title": "SingleSong"}),
                encoding="utf-8",
            )

            patches = self._patch_root(fake_root)
            try:
                # 1. Forbidden paths rejected
                with self.assertRaises(ValueError):
                    common.validate_job_root(fake_root)
                with self.assertRaises(ValueError):
                    common.validate_job_root(fake_root / "src")
                with self.assertRaises(ValueError):
                    common.validate_job_root(fake_root / "cache")

                # 2. Save custom default output dir -> create_job(parent=None) MUST use it!
                common.save_output_directory(custom_root)
                self.assertEqual(common.output_directory(), custom_root.resolve())

                audio_file = base / "demo.wav"
                sf.write(str(audio_file), np.zeros((4410, 2), dtype=np.float32), 44100)
                created = pipeline.create_job(
                    local_music=str(audio_file),
                    voice_mode="single",
                    recognize_lyrics=False,
                    parent=None,
                )
                self.assertEqual(created.parent.resolve(), custom_root.resolve())
                self.assertIn(created.resolve(), common.job_directories())
                self.assertEqual(task_store.record(created)["path"], created.resolve())

                # 3. Register external parent folder & single task folder
                info_root = common.register_job_folder(orphan_parent)
                self.assertEqual(info_root["kind"], "root")
                self.assertEqual(info_root["found"], 1)
                info_single = common.register_job_folder(single_job)
                self.assertEqual(info_single["kind"], "job")

                # 4. Wipe volatile cache/ui-state.json -> durable config.json keeps all registered folders!
                ui_state_path = fake_root / "cache" / "ui-state.json"
                if ui_state_path.exists():
                    ui_state_path.unlink()
                found = set(common.job_directories())
                self.assertIn(created.resolve(), found)
                self.assertIn(orphan_job.resolve(), found)
                self.assertIn(single_job.resolve(), found)

                # 5. Reset output directory restores default jobs while keeping custom_root registered
                restored = common.reset_output_directory()
                self.assertEqual(restored, (fake_root / "jobs").resolve())
                self.assertIn(created.resolve(), common.job_directories())

                # 6. Unregister custom root works without deleting files on disk; default root refused
                with self.assertRaises(ValueError):
                    common.unregister_job_root(fake_root / "jobs")
                self.assertTrue(common.unregister_job_root(orphan_parent))
                self.assertTrue(orphan_job.is_dir())
                self.assertNotIn(orphan_job.resolve(), common.job_directories())

                # 7. Missing/offline root in config does not crash job_directories or registered_job_roots
                cfg = common.load_config(False)
                from vwa.app.vwa_config import save_config_changes
                save_config_changes(
                    {"registered_job_roots": [*cfg.get("registered_job_roots", []), str(base / "offline_drive_missing")]},
                    fake_root,
                )
                roots_view = common.registered_job_roots()
                offline = [row for row in roots_view if "offline_drive_missing" in row["path"]]
                self.assertEqual(len(offline), 1)
                self.assertFalse(offline[0]["exists"])
                self.assertTrue(offline[0]["removable"])
                _ = common.job_directories()  # must not raise
            finally:
                for p in reversed(patches):
                    p.stop()


if __name__ == "__main__":
    unittest.main()
