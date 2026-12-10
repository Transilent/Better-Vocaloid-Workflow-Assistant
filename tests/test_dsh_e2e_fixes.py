"""Regression tests for Stage-3 audited findings from harness-e2e-20261210."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from vwa.delivery import video_mixdown


class StillImageDeliveryDurationTests(unittest.TestCase):
    def test_probe_audio_duration_reads_wav_precisely(self):
        import soundfile as sf

        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "mix.wav"
            sr = 44100
            samples = np.zeros((int(sr * 3.25), 2), dtype=np.float32)
            sf.write(str(wav), samples, sr)
            dur = video_mixdown._probe_audio_duration("ffmpeg", wav)
            self.assertIsNotNone(dur)
            self.assertAlmostEqual(dur, 3.25, places=2)

    def test_still_image_mux_passes_explicit_duration_t(self):
        import soundfile as sf

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job = root / "job"
            job.mkdir()
            cover = root / "cover.png"
            cover.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
            mix = root / "mix.wav"
            sr = 44100
            sf.write(str(mix), np.zeros((int(sr * 4.5), 2), dtype=np.float32), sr)
            out = root / "out.mp4"

            captured = []

            def fake_run(argv, *_args, **_kwargs):
                captured.append(list(argv))
                if "-n" in argv:
                    Path(argv[-1]).write_bytes(b"\x00" * 2048)

            with (
                mock.patch.object(video_mixdown, "load_config", return_value={"ffmpeg": "ffmpeg"}),
                mock.patch("vwa.state.storage.require_free_space"),
                mock.patch("vwa.preparation.pipeline.run_process", side_effect=fake_run),
            ):
                video_mixdown._render(
                    job, cover, mix, out, offset=0.0, normalize=False,
                )

            mux_cmds = [cmd for cmd in captured if "-loop" in cmd]
            self.assertEqual(len(mux_cmds), 1)
            cmd = mux_cmds[0]
            self.assertIn("-t", cmd)
            t_val = float(cmd[cmd.index("-t") + 1])
            self.assertTrue(math.isclose(t_val, 4.5, abs_tol=0.05))
            self.assertIn("-shortest", cmd)


class PreparationMissingComponentPlanTests(unittest.TestCase):
    def test_duality_karaoke_missing_plan_lists_both_separators(self):
        from vwa.state.workspace_controller import WorkspaceController

        from dataclasses import replace

        ctrl = WorkspaceController()
        ctrl.draft = replace(
            ctrl.draft,
            separator_model="duality_karaoke",
            fields={**ctrl.draft.fields, "target": "project", "expression_tier": "full_reference"},
        )
        rows = [
            {"id": "builtin", "status": "ready", "title": "内置分离"},
            {"id": "duality_kara2", "status": "missing", "title": "Mel-Band RoFormer 三轨"},
            {"id": "roformer_onnx", "status": "missing", "title": "BS-RoFormer ONNX"},
            {"id": "expression", "status": "missing", "title": "WORLD 分析器"},
            {"id": "chinese", "status": "ready", "title": "中文识别"},
        ]
        ctrl.set_catalog(ctrl.runtime, rows, onnx_precision=ctrl.onnx_precision)
        plan = ctrl.component_plan
        self.assertTrue(plan["ready"])
        self.assertIn("duality_kara2", plan["missingIds"])
        self.assertIn("roformer_onnx", plan["missingIds"])
        self.assertIn("expression", plan["missingIds"])
        self.assertTrue(plan["builtinReady"])


class PreparationAndSliderQmlSourceTests(unittest.TestCase):
    def test_preparation_page_guards_missing_components_and_svp_width(self):
        root = Path(__file__).resolve().parents[1]
        prep = (root / "src/quick_ui/PreparationPage.qml").read_text(encoding="utf-8")
        self.assertIn("separatorComponentIds", prep)
        self.assertIn("refreshPreparationPlan", prep)
        self.assertIn("implicitWidth: 424", prep)
        slider = (root / "src/quick_ui/UiSlider.qml").read_text(encoding="utf-8")
        self.assertIn("sliderPrecisionArea", slider)
        self.assertIn("preventStealing: true", slider)


if __name__ == "__main__":
    unittest.main()
