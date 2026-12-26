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

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            wav = Path(tmp) / "mix.wav"
            sr = 44100
            samples = np.zeros((int(sr * 3.25), 2), dtype=np.float32)
            sf.write(str(wav), samples, sr)
            dur = video_mixdown._probe_audio_duration("ffmpeg", wav)
            self.assertIsNotNone(dur)
            self.assertAlmostEqual(dur, 3.25, places=2)

    def test_still_image_mux_passes_explicit_duration_t(self):
        import soundfile as sf

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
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


class PreparationRecommendationAndYueSyncTests(unittest.TestCase):
    def test_recommendation_cards_do_not_force_legacy_pytorch_on_speed_or_balanced(self):
        from vwa.preparation import preparation_commands, preparation_recommendation

        draft = preparation_commands.PreparationDraft()
        res = preparation_recommendation.Resources(
            ram=16 * 1024**3,
            output_free=50 * 1024**3,
            install_free=50 * 1024**3,
            vendor="NVIDIA",
            vram=8 * 1024**3,
            shared=8 * 1024**3,
            dml=True,
            cuda=True,
            preference="auto",
        )
        fake_rows = [
            {"id": "ffmpeg", "status": "ready", "title": "FFmpeg"},
            {"id": "rmvpe", "status": "ready", "title": "RMVPE"},
            {"id": "builtin", "status": "ready", "can_use": True, "title": "内置分离"},
            {"id": "duality_kara2", "status": "missing", "can_install": True, "download_bytes": 230 * 1024**2, "required_bytes": 300 * 1024**2, "title": "Mel-Band RoFormer 三轨"},
            {"id": "dereverb_foxjoy", "status": "missing", "can_install": True, "download_bytes": 90 * 1024**2, "required_bytes": 120 * 1024**2, "title": "FoxJoy 去混响"},
            {"id": "roformer", "status": "ready", "health": {"installed_runtimes": ["cuda"]}, "title": "BS-RoFormer（旧版 PyTorch）"},
            {"id": "tifa", "status": "ready", "title": "TiFA"},
            {"id": "chinese", "status": "ready", "title": "中文识别"},
        ]
        with (
            mock.patch.object(preparation_recommendation, "local_resources", return_value=res),
            mock.patch.object(
                preparation_recommendation.component_operations,
                "preparation_catalog",
                side_effect=lambda ids, alternate=None, check=None: [
                    row for row in fake_rows
                    if row["id"] in ids or (alternate and row["id"] == alternate[0])
                ],
            ),
        ):
            _, _, cards = preparation_recommendation.probe_recommendation_cards(draft, "en", "auto", lambda: False)

        # 极速出谱 must stay on fast built-in separation, never legacy PyTorch.
        self.assertEqual(cards["speed"]["separator"], "builtin")
        self.assertEqual(cards["speed"]["changes"]["separator_model"], "dual")
        self.assertEqual(cards["speed"]["changes"]["midi_steps"], 8)
        # 均衡翻调 must NOT silently push retired legacy PyTorch, and must show the modern Duality upgrade banner.
        self.assertEqual(cards["balanced"]["separator"], "builtin")
        self.assertEqual(cards["balanced"]["bs_banner"]["bundle_id"], "hq_separation")
        # 精细精修 also exposes the modern Duality upgrade banner.
        self.assertEqual(cards["quality"]["bs_banner"]["bundle_id"], "hq_separation")
        self.assertEqual(cards["quality"]["changes"]["midi_steps"], 32)

    def test_cantonese_supported_in_convert_svp_language_map(self):
        from vwa.formats.project_convert_worker import _build_output_options

        opts = _build_output_options("svp", language="yue", lyric_mode="adapt", source_stem="song")
        self.assertEqual(opts.get("language_override"), "cantonese")


if __name__ == "__main__":
    unittest.main()
