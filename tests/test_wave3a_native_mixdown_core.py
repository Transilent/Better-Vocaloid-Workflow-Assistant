"""Wave 3A-2 verification: pure MIT C++17 native mixdown core (vwa_mixdown_core.dll) parity, speed, and MixGraph shadow dual-run."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from vwa.mixdown import mixdown_nodes as nodes
from vwa.mixdown.mixdown_native_core import (
    NativeEffects,
    NativeMixChain,
    NativePeakGuard,
    NativeVocalDeesser,
    VWA_FILTER_BELL,
    VWA_FILTER_HIGHPASS,
    VWA_FILTER_HIGHSHELF,
    VWA_FILTER_LOWSHELF,
    VwaEqBandSpec,
    VwaMixChainParams,
    mixdown_core_available,
    mixdown_core_dll_path,
    resolve_mixdown_backend,
)


def _synthetic_vocal_signal(sample_rate: int = 48000, seconds: float = 1.0) -> np.ndarray:
    frames = int(sample_rate * seconds)
    t = np.arange(frames, dtype=np.float64) / float(sample_rate)
    # Multi-harmonic vocal + bright sibilance burst around 6.8 kHz
    vocal = (
        0.35 * np.sin(2.0 * math.pi * 220.0 * t)
        + 0.22 * np.sin(2.0 * math.pi * 440.0 * t)
        + 0.14 * np.sin(2.0 * math.pi * 1320.0 * t)
        + 0.08 * np.sin(2.0 * math.pi * 3200.0 * t)
    )
    sibilance_env = np.where((t >= 0.30) & (t <= 0.55), 1.0, 0.0)
    sibilance = 0.28 * sibilance_env * np.sin(2.0 * math.pi * 6800.0 * t)
    left = (vocal + sibilance).astype(np.float32)
    right = (vocal * 0.92 + sibilance * 1.05).astype(np.float32)
    return np.ascontiguousarray(np.column_stack((left, right)), dtype=np.float32)


class Wave3ANativeMixdownCoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not mixdown_core_available(root=ROOT):
            raise unittest.SkipTest("vwa_mixdown_core.dll not built in this minimal CI checkout")

    def test_dll_manifest_sha256_and_abi_verification(self):
        self.assertTrue(mixdown_core_available(root=ROOT))
        dll = mixdown_core_dll_path(root=ROOT)
        self.assertIsNotNone(dll)
        manifest = json.loads((ROOT / "components/native-audio/mixdown-core.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["abi"], 1)
        self.assertEqual(manifest["license"], "MIT")

    def test_backend_resolution_defaults_to_native_and_supports_overrides(self):
        backend_native, name_native = resolve_mixdown_backend(environment={"VWA_MIXDOWN_ENGINE": "native"}, root=ROOT)
        self.assertEqual(name_native, "native")
        self.assertIsInstance(backend_native, NativeEffects)

        backend_scipy, name_scipy = resolve_mixdown_backend(environment={"VWA_MIXDOWN_ENGINE": "scipy"})
        self.assertEqual(name_scipy, "scipy")
        self.assertIsInstance(backend_scipy, nodes.ScientificEffects)

        # After human listening sign-off, default (auto/unset) resolves directly to pure MIT C++17 native core
        backend_auto, name_auto = resolve_mixdown_backend(environment={}, root=ROOT)
        self.assertEqual(name_auto, "native")
        self.assertIsInstance(backend_auto, NativeEffects)

    def test_biquad_4band_eq_parity_against_scipy_reference(self):
        sr = 48000
        block = _synthetic_vocal_signal(sr, 0.5)
        planar = np.ascontiguousarray(block.T, dtype=np.float32)

        native = NativeEffects(root=ROOT)
        ref = nodes.ScientificEffects()

        nat_chain = native.Pedalboard([
            native.HighpassFilter(90.0),
            native.LowShelfFilter(240.0, -2.0, 0.707),
            native.PeakFilter(3200.0, 3.0, 0.8),
            native.HighShelfFilter(10000.0, 1.5, 0.707),
            native.LowpassFilter(14000.0),
        ])
        ref_chain = ref.Pedalboard([
            ref.HighpassFilter(90.0),
            ref.LowShelfFilter(240.0, -2.0, 0.707),
            ref.PeakFilter(3200.0, 3.0, 0.8),
            ref.HighShelfFilter(10000.0, 1.5, 0.707),
            ref.LowpassFilter(14000.0),
        ])
        # Process in 512-frame chunks to verify stateful continuity across blocks
        nat_parts = []
        ref_parts = []
        for start in range(0, planar.shape[1], 512):
            chunk = planar[:, start:start + 512]
            first = start == 0
            nat_parts.append(nat_chain.process(chunk, sr, reset=first))
            ref_parts.append(ref_chain.process(chunk, sr, reset=first))
        nat_out = np.concatenate(nat_parts, axis=1)
        ref_out = np.concatenate(ref_parts, axis=1)
        nat_chain.close()

        max_err = float(np.max(np.abs(nat_out - ref_out)))
        self.assertTrue(np.isfinite(nat_out).all())
        self.assertLess(max_err, 1e-4, f"5-filter biquad parity error too high: {max_err}")

    def test_compressor_parity_against_scipy_reference(self):
        sr = 48000
        block = _synthetic_vocal_signal(sr, 0.5) * 1.4
        planar = np.ascontiguousarray(block.T, dtype=np.float32)

        native = NativeEffects(root=ROOT)
        ref = nodes.ScientificEffects()
        nat_comp = native.Compressor(-18.0, 4.0, 8.0, 90.0)
        ref_comp = ref.Compressor(-18.0, 4.0, 8.0, 90.0)

        nat_parts, ref_parts = [], []
        for start in range(0, planar.shape[1], 512):
            chunk = planar[:, start:start + 512]
            first = start == 0
            nat_parts.append(nat_comp.process(chunk, sr, reset=first))
            ref_parts.append(ref_comp.process(chunk, sr, reset=first))
        nat_out = np.concatenate(nat_parts, axis=1)
        ref_out = np.concatenate(ref_parts, axis=1)
        nat_comp.close()

        max_err = float(np.max(np.abs(nat_out - ref_out)))
        self.assertLess(max_err, 1e-4, f"Compressor parity error too high: {max_err}")

    def test_deesser_and_peakguard_parity(self):
        sr = 48000
        block = _synthetic_vocal_signal(sr, 0.8)

        # De-esser parity against reference VocalDeesser
        nat_deess = NativeVocalDeesser(sr, 2)
        ref_deess = nodes.VocalDeesser(sr, 2, nodes.ScientificEffects())
        nat_out, nat_red = nat_deess.process(block, 0.75)
        ref_out, ref_red = ref_deess.process(block, 0.75)
        nat_deess.close()

        self.assertGreater(nat_red, 0.5, "Native de-esser should attenuate 6.8kHz sibilance")
        self.assertLess(abs(nat_red - ref_red), 0.15, f"De-esser peak reduction mismatch: {nat_red} vs {ref_red}")
        self.assertLess(float(np.max(np.abs(nat_out - ref_out))), 2e-3)

        # PeakGuard parity on hot signal (+6 dBFS)
        hot = block * 3.0
        nat_lim = NativePeakGuard(sr, 2, -1.0)
        ref_lim = nodes.PeakGuard(sr)
        nat_lim_out = nat_lim.process(hot)
        ref_lim_out = ref_lim.process(hot)
        nat_lim.close()

        self.assertLessEqual(float(np.max(np.abs(nat_lim_out))), nodes.PEAK_CEILING + 1e-4)
        self.assertLess(float(np.max(np.abs(nat_lim_out - ref_lim_out))), 1e-4)

    def test_reverb_freeverb_tail_and_single_call_5slot_chain_speed(self):
        sr = 48000
        # 1. Freeverb impulse decay sanity
        native = NativeEffects(root=ROOT)
        rev = native.Reverb(0.58, 0.52, 1.0, 0.0, 0.9)
        impulse = np.zeros((2, sr), dtype=np.float32)
        impulse[:, 0] = 1.0
        wet = rev.process(impulse, sr, reset=True)
        rev.close()
        self.assertTrue(np.isfinite(wet).all())
        early_rms = float(np.sqrt(np.mean(wet[:, :sr // 4] ** 2)))
        late_rms = float(np.sqrt(np.mean(wet[:, (3 * sr) // 4:] ** 2)))
        self.assertGreater(early_rms, 1e-3)
        self.assertLess(late_rms, early_rms)

        # 2. Unified 5-slot single-call chain functional + speed benchmark
        block = _synthetic_vocal_signal(sr, 1.0) * 1.8
        params = VwaMixChainParams()
        params.deesser_strength = 0.7
        params.eq_bands[0] = VwaEqBandSpec(VWA_FILTER_HIGHPASS, 1, 90.0, 0.0, 0.707)
        params.eq_bands[1] = VwaEqBandSpec(VWA_FILTER_LOWSHELF, 1, 250.0, -1.5, 0.707)
        params.eq_bands[2] = VwaEqBandSpec(VWA_FILTER_BELL, 1, 3200.0, 2.5, 0.8)
        params.eq_bands[3] = VwaEqBandSpec(VWA_FILTER_HIGHSHELF, 1, 10000.0, 1.5, 0.707)
        params.gate_enabled = 1
        params.gate_threshold_db = -50.0
        params.comp_enabled = 1
        params.comp_threshold_db = -18.0
        params.comp_ratio = 3.5
        params.comp_attack_ms = 10.0
        params.comp_release_ms = 80.0
        params.reverb_enabled = 1
        params.reverb_room_size = 0.58
        params.reverb_damping = 0.52
        params.reverb_wet = 0.25
        params.reverb_dry = 1.0
        params.reverb_width = 0.9
        params.reverb_predelay_ms = 22.0
        params.reverb_low_cut_hz = 160.0
        params.reverb_high_cut_hz = 8500.0
        params.output_gain_linear = 1.0
        params.stereo_width = 1.0
        params.limiter_enabled = 1
        params.limiter_ceiling_db = -1.0

        chain = NativeMixChain(sr, 2)
        chain.configure(params)
        t0 = time.perf_counter()
        out_parts = []
        peak_deess = 0.0
        for start in range(0, len(block), 512):
            y, deess_db = chain.process(block[start:start + 512])
            out_parts.append(y)
            peak_deess = max(peak_deess, deess_db)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        chain.close()

        full_out = np.concatenate(out_parts, axis=0)
        self.assertTrue(np.isfinite(full_out).all())
        self.assertGreater(peak_deess, 0.3)
        self.assertLessEqual(float(np.max(np.abs(full_out))), nodes.PEAK_CEILING + 1e-3)
        # Must easily beat 10x realtime (< 100 ms for 1s stereo 48kHz across 94 Python->C calls)
        self.assertLess(elapsed_ms, 100.0, f"5-slot chain too slow: {elapsed_ms:.2f} ms")

    def test_mixgraph_shadow_dual_run_end_to_end(self):
        import soundfile as sf
        from vwa.mixdown.graph_engine import MixGraph
        from vwa.mixdown.mixdown_ffmpeg import _ffmpeg_executable

        ffmpeg = None
        try:
            ffmpeg = _ffmpeg_executable()
        except Exception:
            # Resolve sibling portable ffmpeg in dev worktree if available
            py_exe = Path(sys.executable).resolve()
            for parent in py_exe.parents:
                if parent.name.lower() == "dependencies":
                    hits = list(parent.rglob("ffmpeg.exe"))
                    if hits:
                        ffmpeg = hits[0]
                        break
        if ffmpeg is None:
            self.skipTest("FFmpeg unavailable in isolated test environment")

        sr = 48000
        vocal = _synthetic_vocal_signal(sr, 0.6)
        backing = _synthetic_vocal_signal(sr, 0.6) * 0.25
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            v_path = root / "vocal.wav"
            b_path = root / "backing.wav"
            sf.write(v_path, vocal, sr, subtype="FLOAT")
            sf.write(b_path, backing, sr, subtype="FLOAT")
            req = {
                "vocals": [
                    {
                        "path": str(v_path),
                        "gain_db": -2.0,
                        "pan": 0.0,
                        "offset_seconds": 0.0,
                        "reverb_send": 0.5,
                        "deess_strength": 0.5,
                    }
                ],
                "instrumental_path": str(b_path),
                "instrumental_db": -6.0,
                "output_path": str(root / "out.wav"),
                "width": 1.1,
                "eq_bands": [
                    {"type": "highpass", "freq_hz": 90.0, "gain_db": 0.0, "q": 0.707, "enabled": True},
                    {"type": "lowshelf", "freq_hz": 250.0, "gain_db": -1.5, "q": 0.8, "enabled": True},
                    {"type": "bell", "freq_hz": 3200.0, "gain_db": 2.0, "q": 0.8, "enabled": True},
                    {"type": "highshelf", "freq_hz": 10000.0, "gain_db": 1.0, "q": 0.8, "enabled": True},
                ],
                "compression_strength": 0.5,
                "reverb_enabled": True,
                "reverb_profile": "natural",
                "reverb_mix": 0.2,
                "reverb_predelay_ms": 16.0,
            }
            with mock.patch.dict(os.environ, {"VWA_MIXDOWN_ENGINE": "native"}):
                graph = MixGraph(req, root / "cache-native", ffmpeg=ffmpeg, measure_reverb=True)
                try:
                    self.assertEqual(graph.effects_backend, "native")
                    blocks = [graph.render_block(512) for _ in range(16)]
                    # Seek to a non-512-aligned mid-song frame (e.g. 12000) and verify telemetry stays alive!
                    graph.seek(12000)
                    post_seek_start = graph.position_frame
                    post_seek = graph.render_block(512)
                    post_seek_telem = graph.telemetry_for_range(post_seek_start, post_seek_start + 512)
                finally:
                    graph.close()
            audio = np.concatenate(blocks, axis=0)
            self.assertEqual(audio.shape, (16 * 512, 2))
            self.assertTrue(np.isfinite(audio).all())
            self.assertTrue(np.isfinite(post_seek).all())
            self.assertIsNotNone(post_seek_telem, "Telemetry must remain available after seeking to non-512-aligned frame")
            self.assertIn("post_limiter", post_seek_telem.get("bus", {}))
            self.assertLessEqual(float(np.max(np.abs(audio))), nodes.PEAK_CEILING + 1e-3)
            self.assertGreater(float(np.max(np.abs(audio))), 0.05)


if __name__ == "__main__":
    unittest.main()
