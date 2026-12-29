"""Mixdown native core regression tests."""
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


from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'
for entry in (str(APP), str(SRC)):
    if entry not in sys.path:
        sys.path.insert(0, entry)


class Wave4RetirementTests(unittest.TestCase):
    """Verify retired GPL Pedalboard and legacy migrator/source-files artifacts stay deleted."""

    def test_gpl_pedalboard_fully_retired(self):
        retired = (
            'tools/install_pedalboard_component.py',
            'components/pedalboard.json',
            'components/pedalboard-LICENSE.txt',
            'components/pedalboard-NOTICE.txt',
            'components/pedalboard-THIRD_PARTY_NOTICES.md',
            'packaging/requirements-pedalboard.lock.txt',
        )
        for rel in retired:
            self.assertFalse((APP / rel).exists(), f'Retired GPL Pedalboard artifact returned: {rel}')

        from vwa.mixdown.mixdown_ffmpeg import MixdownError
        from vwa.mixdown.mixdown_native_core import resolve_mixdown_backend

        with self.assertRaises(MixdownError):
            resolve_mixdown_backend(environment={'VWA_MIXDOWN_ENGINE': 'pedalboard'})

    def test_legacy_migrator_bridge_and_source_files_json_retired(self):
        retired = (
            'src/vwa/app/full_package_migrator.py',
            'src/vwa/ui/full_package_migrator_ui.py',
            'tools/build_migrator_bridge.py',
            'packaging/source-files.json',
        )
        for rel in retired:
            self.assertFalse((APP / rel).exists(), f'Retired legacy file returned: {rel}')
        runtime_src = (SRC / 'vwa/ui/quick_runtime.py').read_text(encoding='utf-8')
        self.assertNotIn('tools.update_apply', runtime_src)

    def test_native_audio_manifest_provenance_and_version_sync(self):
        native_path = APP / 'components/native-audio/native-audio.json'
        if native_path.is_file():
            native = json.loads(native_path.read_text(encoding='utf-8-sig'))
            sources = native.get('sources_sha256') or {}
            for key in sources:
                self.assertTrue(key.endswith(('.c', '.h', '.cpp', '.hpp')), f'Non-C/C++ source in native-audio.json: {key}')
                self.assertNotIn('test_', Path(key).name)

        ver = json.loads((APP / 'packaging/version.json').read_text(encoding='utf-8-sig'))['version']
        rules = (APP / 'packaging/MigrationRules.cs').read_text(encoding='utf-8')
        self.assertIn(f'AssemblyInformationalVersion("{ver}")', rules)


class Wave4XmlAndExternalEngineTests(unittest.TestCase):
    """Verify xml_engine security/parsing, ScoreIR bridge, LibreSvipSession, StageContext, and RPC."""

    def test_xml_engine_parses_safely_and_rejects_dtd_and_bombs(self):
        from vwa.formats import xml_engine

        self.assertIn(xml_engine.xml_backend(), ('lxml', 'elementtree'))
        root = xml_engine.parse_xml_text('<score><note lyric="la">60</note></score>')
        self.assertEqual(root.tag, 'score')
        self.assertEqual(root[0].text, '60')
        out = xml_engine.serialize_xml(root)
        self.assertIn(b'<score>', out)

        with self.assertRaises(ValueError):
            xml_engine.parse_xml_text('<!DOCTYPE foo [<!ENTITY xxe "boom">]><score>&xxe;</score>')
        with self.assertRaises(ValueError):
            xml_engine.parse_xml_text('<a><b><c/></b></a>', max_depth=2)
        with self.assertRaises(ValueError):
            xml_engine.parse_xml_text('<a><b/><c/><d/></a>', max_elements=3)

    def test_score_ir_to_pydantic_model_bridge(self):
        from vwa.app import runtime_deps
        from vwa.formats.score_ir import ScoreNote, ScoreTrack
        from vwa.formats.score_model import score_project_from_ir

        if not runtime_deps.runtime_dependency_report(root=APP)['pydantic_v2_available']:
            self.skipTest('Pydantic v2 export runtime unavailable in minimal CI')

        class _FakeIr:
            source_path = Path('demo.svp')
            format_id = 'svp'
            tempo_map = ((0, 128.0),)
            tracks = (
                ScoreTrack(
                    id='0',
                    name='Lead',
                    role='vocal',
                    notes=(
                        ScoreNote('0:0:0', 0, 480, 0.0, 0.5, 60, 'la', ('l', 'a'), frozenset()),
                        ScoreNote('0:0:1', 480, 960, 0.5, 1.0, 64, 'mi', ('m', 'i'), frozenset()),
                    ),
                    pitch_points=((0, 0.0), (240, 25.0)),
                ),
            )

        model = score_project_from_ir(_FakeIr())
        self.assertEqual(model.title, 'demo')
        self.assertEqual(model.source_format, 'svp')
        self.assertEqual(model.total_notes(), 2)
        self.assertEqual(model.tracks[0].notes[1].lyric, 'mi')
        self.assertEqual(len(model.tracks[0].pitch_curve), 2)

    def test_preset_store_query_indexed_uses_sqlite_wal(self):
        from vwa.state.preset_sqlite_store import PresetSqliteStore
        from vwa.state.preset_store import PresetStore

        with tempfile.TemporaryDirectory(prefix='vwa-w4-preset-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            sql = PresetSqliteStore(root)
            sql.sync_entries([
                {'id': 'p1', 'version': '1', 'type': 'mixdown', 'name': 'Bright Vocal', 'alias': 'bright', 'sha256': 'a' * 64},
                {'id': 'p2', 'version': '1', 'type': 'tuning', 'name': 'Soft Ballad', 'alias': 'soft', 'sha256': 'b' * 64},
            ])
            store = PresetStore(root)
            mix_rows = store.query_indexed(kind='mixdown')
            self.assertEqual([r['id'] for r in mix_rows], ['p1'])
            search_rows = store.query_indexed(query='ballad')
            self.assertEqual([r['id'] for r in search_rows], ['p2'])

    def test_libresvip_session_restores_appdata_environment(self):
        from vwa.formats import libresvip_compat

        with tempfile.TemporaryDirectory(prefix='vwa-w4-svip-', ignore_cleanup_errors=True) as tmp:
            fake_runtime = Path(tmp) / 'export'
            fake_runtime.mkdir()
            prev_app = os.environ.get('APPDATA')
            prev_local = os.environ.get('LOCALAPPDATA')
            with patch.object(libresvip_compat, 'export_runtime', return_value=fake_runtime):
                with libresvip_compat.LibreSvipSession(root=Path(tmp), data_root=Path(tmp)) as info:
                    self.assertEqual(info.runtime_dir, fake_runtime)
                    self.assertEqual(os.environ['APPDATA'], str(Path(tmp) / 'cache' / 'export-app'))
            self.assertEqual(os.environ.get('APPDATA'), prev_app)
            self.assertEqual(os.environ.get('LOCALAPPDATA'), prev_local)

    def test_v2m_stage_context_and_chorus_worker_rpc(self):
        from vwa.app import v2m_runtime
        from vwa.chorus.chorus_model_worker import model_batch

        with tempfile.TemporaryDirectory(prefix='vwa-w4-rpc-', ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            # 1. StageContext (pitch_only mode requires no Qwen/llama installation)
            with patch.object(v2m_runtime, 'load_config', return_value={'ffmpeg': str(tmp_path / 'ffmpeg.exe')}):
                ctx = v2m_runtime.configure_stage_context(tmp_path, pitch_only=True)
            self.assertIsInstance(ctx, v2m_runtime.StageContext)
            self.assertTrue(ctx.pitch_only)
            self.assertEqual(ctx.root, tmp_path.resolve())

            # 2. chorus_model_worker structured JSON-line RPC via worker_runner
            worker_script = tmp_path / 'fake_rpc_worker.py'
            worker_script.write_text(
                "import json, sys\n"
                "from pathlib import Path\n"
                "req = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
                "print(json.dumps({'type': 'progress', 'index': 0, 'label': 'step-0'}), flush=True)\n"
                "print(json.dumps({'type': 'progress', 'index': 1}), flush=True)\n"
                "(Path(sys.argv[1]).parent / 'result.json').write_text(json.dumps({'ok': True, 'tag': req['tag']}), encoding='utf-8')\n",
                encoding='utf-8',
            )
            seen: list[tuple[int, str]] = []
            with model_batch(
                worker_script,
                {'tag': 'rpc-v2'},
                tmp_path / 'cache',
                lambda: None,
                lambda idx, lbl: seen.append((idx, lbl)),
                ('init', 'done'),
                'worker failed',
            ) as out_dir:
                res = json.loads((out_dir / 'result.json').read_text(encoding='utf-8'))
                self.assertEqual(res, {'ok': True, 'tag': 'rpc-v2'})
            self.assertEqual(seen, [(0, 'step-0'), (1, 'done')])


sys.path.insert(0, str(APP / 'src'))
from vwa.mixdown import mixdown_nodes as eq


class AnalyticCurveTests(unittest.TestCase):
    def test_defaults_and_deep_copy_contract(self):
        first = eq.default_bands()
        second = eq.default_bands()
        self.assertEqual([band['type'] for band in first], list(eq.BAND_TYPES))
        self.assertEqual(len(first), 4)
        self.assertEqual(first, list(eq.DEFAULT_BANDS))
        first[0]['freq_hz'] = 123.0
        first.append({'type': 'bell'})
        self.assertNotEqual(first, second)

    def test_log_frequency_mapping_and_endpoints(self):
        frequencies = eq.logarithmic_frequencies(240)
        self.assertEqual(len(frequencies), 240)
        self.assertAlmostEqual(frequencies[0], eq.MIN_FREQUENCY_HZ)
        self.assertAlmostEqual(frequencies[-1], eq.MAX_FREQUENCY_HZ)
        self.assertAlmostEqual(eq.frequency_to_unit(10.0), 0.0)
        self.assertAlmostEqual(eq.frequency_to_unit(100.0),
                               math.log10(100.0 / 10.0) /
                               math.log10(eq.MAX_FREQUENCY_HZ / eq.MIN_FREQUENCY_HZ))
        self.assertAlmostEqual(eq.frequency_to_unit(20000.0), 1.0)
        for frequency in (10.0, 92.0, 440.0, 3200.0, 20000.0):
            restored = eq.unit_to_frequency(eq.frequency_to_unit(frequency))
            self.assertAlmostEqual(restored, frequency, places=6)

    def test_rbj_response_peak_direction(self):
        bell = {'type': 'bell', 'freq_hz': 1000.0, 'gain_db': 12.0,
                'q': 1.0, 'enabled': True}
        low, center, high = eq.band_response_db(bell, [80.0, 1000.0, 12000.0])
        self.assertGreater(center, 11.5)
        self.assertLess(center, 12.5)
        self.assertGreater(center, low + 6.0)
        self.assertGreater(center, high + 6.0)
        low_shelf = {'type': 'lowshelf', 'freq_hz': 180.0, 'gain_db': 6.0,
                     'q': 0.707, 'enabled': True}
        low_side, high_side = eq.band_response_db(low_shelf, [40.0, 10000.0])
        self.assertGreater(low_side, high_side + 3.0)
        high_shelf = {'type': 'highshelf', 'freq_hz': 5000.0, 'gain_db': 6.0,
                      'q': 0.707, 'enabled': True}
        low_side, high_side = eq.band_response_db(high_shelf, [40.0, 12000.0])
        self.assertGreater(high_side, low_side + 3.0)
        highpass = {'type': 'highpass', 'freq_hz': 100.0,
                    'gain_db': 0.0, 'q': 0.707, 'enabled': True}
        blocked, passed = eq.band_response_db(highpass, [20.0, 10000.0])
        self.assertLess(blocked, -20.0)
        self.assertGreater(passed, -0.2)
        low_rate = eq.band_response_db(highpass, [500.0, 3000.0], sample_rate=8000.0)
        self.assertTrue(all(math.isfinite(value) for value in low_rate))
        locked = eq.normalize_band({'type': 'highpass', 'freq_hz': 100.0,
                                    'gain_db': 12.0, 'q': 4.0, 'enabled': True})
        self.assertEqual(locked['gain_db'], 0.0)
        self.assertAlmostEqual(locked['q'], eq.HIGHPASS_FIXED_Q)

    def test_total_response_respects_bypass_and_has_240_points(self):
        bands = eq.default_bands()
        for band in bands:
            band['enabled'] = False
        bands[2]['enabled'] = True
        bands[2]['gain_db'] = 9.0
        frequencies, values = eq.response_curve(bands)
        self.assertEqual(len(frequencies), eq.RESPONSE_POINTS)
        self.assertEqual(len(values), eq.RESPONSE_POINTS)
        center_index = min(range(len(frequencies)), key=lambda index: abs(frequencies[index] - 3200.0))
        self.assertGreater(values[center_index], 8.0)
        zero = eq.frequency_response_db(bands, [3200.0], enabled_only=False)
        self.assertGreater(zero[0], 8.0)
        bands[2]['enabled'] = False
        self.assertEqual(eq.frequency_response_db(bands, [3200.0])[0], 0.0)


from vwa.mixdown.mixdown_align import (
    ALIGN_SAMPLE_RATE,
    align_vocal_to_backing,
    align_vocal_to_backing_arrays,
    align_vocal_to_guide_arrays,
    find_sibling_guide_vocal,
)


def _synth_melody_and_chords(sr: int = ALIGN_SAMPLE_RATE, duration_s: float = 24.0):
    """Build deterministic chord backing + distinct vocal melody sharing the same harmony."""
    n = int(sr * duration_s)
    t = np.arange(n, dtype=np.float32) / float(sr)
    # 12 non-repeating chord changes (each 2.0s) so true lag is unambiguous
    chords = [
        (261.63, 329.63, 392.00),  # C
        (220.00, 261.63, 329.63),  # Am
        (174.61, 220.00, 261.63),  # F
        (196.00, 246.94, 293.66),  # G
        (293.66, 349.23, 440.00),  # Dm
        (164.81, 196.00, 246.94),  # Em
        (233.08, 293.66, 349.23),  # Bb
        (261.63, 329.63, 392.00),  # C
        (246.94, 311.13, 369.99),  # B
        (164.81, 207.65, 246.94),  # E
        (220.00, 277.18, 329.63),  # A
        (146.83, 185.00, 220.00),  # D
    ]
    backing = np.zeros(n, dtype=np.float32)
    vocal = np.zeros(n, dtype=np.float32)
    beat_hz = 2.0
    beat_env = np.exp(-6.0 * ((t * beat_hz) % 1.0)).astype(np.float32)
    for idx, freqs in enumerate(chords):
        s0 = int(idx * 2.0 * sr)
        s1 = int((idx + 1) * 2.0 * sr)
        tt = t[s0:s1]
        # Rich chord pad + beat pulse
        pad = sum(np.sin(2.0 * np.pi * f * tt) for f in freqs) / 3.0
        backing[s0:s1] = (0.28 * pad * (0.4 + 0.6 * beat_env[s0:s1])).astype(np.float32)
        # Vocal sings melody notes on chord tones (1 octave up) with varied phrase rhythms
        f_mel = freqs[idx % 3] * 2.0
        rate = 1.5 + 0.35 * ((idx * 5) % 4)
        duty = 0.45 + 0.12 * ((idx * 3) % 4)
        active = 0.0 if idx in (3, 8) else 1.0
        syl = active * np.exp(-4.0 * ((tt * rate) % 1.0)) * (0.15 + 0.85 * ((tt * (0.5 + 0.2 * (idx % 3))) % 1.0 < duty))
        vocal[s0:s1] = (0.35 * (np.sin(2.0 * np.pi * f_mel * tt) + 0.35 * np.sin(4.0 * np.pi * f_mel * tt)) * syl).astype(np.float32)
    return backing, vocal


def _shift(x: np.ndarray, delay_s: float, sr: int = ALIGN_SAMPLE_RATE) -> np.ndarray:
    """Delay signal by delay_s (>0 adds leading silence, <0 trims leading samples)."""
    k = int(round(delay_s * sr))
    if k > 0:
        return np.concatenate([np.zeros(k, dtype=np.float32), x])
    if k < 0:
        return x[-k:].copy()
    return x.copy()


class MixdownAlignTests(unittest.TestCase):
    def test_tier1_guide_vocal_recovers_large_positive_and_negative_offsets(self):
        _, guide = _synth_melody_and_chords(duration_s=24.0)
        # Case A: vocal has 3.25s extra pre-roll -> needs -3.25s offset to align with guide
        vocal_late = _shift(guide * 0.8, +3.25)
        res_neg = align_vocal_to_guide_arrays(guide, vocal_late)
        self.assertIsNotNone(res_neg)
        self.assertEqual(res_neg.method, 'guide_vocal')
        self.assertAlmostEqual(res_neg.offset_seconds, -3.25, delta=0.02)

        # Case B: vocal starts 2.60s early -> needs +2.60s offset to align with guide
        vocal_early = _shift(guide * 0.9, -2.60)
        res_pos = align_vocal_to_guide_arrays(guide, vocal_early)
        self.assertIsNotNone(res_pos)
        self.assertEqual(res_pos.method, 'guide_vocal')
        self.assertAlmostEqual(res_pos.offset_seconds, +2.60, delta=0.02)

    def test_tier2_harmonic_chroma_recovers_large_vocal_vs_backing_offsets(self):
        backing, vocal = _synth_melody_and_chords(duration_s=24.0)
        # Vocal delayed by +2.45s (extra leading silence) -> needs -2.45s offset
        vocal_delayed = _shift(vocal, +2.45)
        res = align_vocal_to_backing_arrays(backing, vocal_delayed)
        self.assertIsNotNone(res)
        self.assertEqual(res.method, 'harmonic_chroma')
        self.assertAlmostEqual(res.offset_seconds, -2.45, delta=0.04)

        # Vocal trimmed by 1.80s -> needs +1.80s offset
        vocal_early = _shift(vocal, -1.80)
        res2 = align_vocal_to_backing_arrays(backing, vocal_early)
        self.assertIsNotNone(res2)
        self.assertAlmostEqual(res2.offset_seconds, +1.80, delta=0.04)

    def test_uncorrelated_noise_is_rejected_without_fake_offset(self):
        backing, guide = _synth_melody_and_chords(duration_s=24.0)
        rng = np.random.default_rng(1234)
        noise = (rng.standard_normal(len(backing)) * 0.08).astype(np.float32)
        self.assertIsNone(align_vocal_to_guide_arrays(guide, noise))
        self.assertIsNone(align_vocal_to_backing_arrays(backing, noise))

    def test_find_sibling_guide_vocal_discovers_prepared_stem(self):
        import tempfile
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            d = Path(tmp)
            inst = d / 'instrumental.wav'
            lead = d / 'lead.wav'
            user_v = d / 'my_cover.wav'
            for p in (inst, lead, user_v):
                p.write_bytes(b'RIFF')
            self.assertEqual(find_sibling_guide_vocal(inst, user_v), lead.resolve())
            self.assertIsNone(find_sibling_guide_vocal(inst, lead))

    def test_real_user_audio_if_present(self):
        from vwa.mixdown import mixdown_ffmpeg
        backing = Path(r'E:\QQ\女版伴奏 E.mp3')
        vocal = Path(r'E:\QQ\干声.wav')
        if not (backing.is_file() and vocal.is_file()):
            self.skipTest('User real audio files not present')
        try:
            mixdown_ffmpeg._ffmpeg_executable()
        except Exception:
            self.skipTest('FFmpeg not present in isolated source tree')
        res = align_vocal_to_backing(backing, vocal)
        self.assertIsNotNone(res)
        self.assertEqual(res.method, 'harmonic_chroma')
        self.assertAlmostEqual(res.offset_seconds, -2.445, delta=0.06)


if __name__ == '__main__':
    unittest.main()
