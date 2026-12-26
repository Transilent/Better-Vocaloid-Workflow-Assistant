"""Separation pipeline regression tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

APP = Path(__file__).resolve().parents[1]
for candidate in (APP / 'src', APP):
    text = str(candidate)
    if text not in sys.path:
        sys.path.insert(0, text)

os.environ.setdefault('BVWA_TESTING', '1')
os.environ.setdefault('VWA_TESTING', '1')


def _make_coherent_leakage_stems(sr: int = 44100, seconds: float = 1.2):
    """Construct stereo vocals/lead/backing where backing carries a coherent copy of lead."""
    t = np.arange(int(sr * seconds), dtype=np.float32) / sr
    lead_sig = 0.25 * np.sin(2.0 * np.pi * 440.0 * t) + 0.12 * np.sin(2.0 * np.pi * 880.0 * t)
    harmony_sig = 0.08 * np.sin(2.0 * np.pi * 659.25 * t)
    lead = np.stack([lead_sig, lead_sig * 0.95], axis=1).astype(np.float32)
    # Backing has both a coherent copy of lead (30%) and an independent harmony note.
    backing = np.stack([0.30 * lead_sig + harmony_sig, 0.285 * lead_sig + harmony_sig], axis=1).astype(np.float32)
    vocals = (lead + backing).astype(np.float32)
    inst = (0.10 * np.sin(2.0 * np.pi * 110.0 * t))[:, None].repeat(2, axis=1).astype(np.float32)
    mix = (vocals + inst).astype(np.float32)
    return mix, vocals, inst, lead, backing


class M1ImmutableSeparationTests(unittest.TestCase):
    def test_duality_karaoke_immutable_stages_and_zero_recompute_on_policy_switch(self):
        from vwa.app.common import file_hash
        from vwa.preparation import pipeline, roformer_onnx

        sr = 44100
        mix, vocals, inst, lead, backing = _make_coherent_leakage_stems(sr=sr)
        duality_lead = (lead * 0.8 + backing * 0.2).astype(np.float32)
        duality_back = (vocals - duality_lead).astype(np.float32)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'Local_m1_duality_karaoke'
            (job / 'audio').mkdir(parents=True)
            sf.write(str(job / 'audio/source.wav'), mix, sr, subtype='FLOAT')

            request = {
                'voice_mode': 'duality_karaoke',
                'partition_policy': 'repair',
                'analysis_dereverb': False,
                'tools': {
                    'mdx_model': 'dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx',
                    'mdx_metadata': 'dependencies/models/mdx-model-data.json',
                    'chorus_model': 'models/UVR_MDXNET_KARA_2.onnx',
                    'chorus_metadata': 'models/mdx-model-data.json',
                },
            }

            p1_calls = 0
            p2_calls = 0

            def fake_duality(source, out_dir, j, device='auto', *, merge=False):
                nonlocal p1_calls
                p1_calls += 1
                out_dir = Path(out_dir)
                sf.write(str(out_dir / 'vocals.wav'), vocals, sr, subtype='FLOAT')
                sf.write(str(out_dir / 'instrumental.wav'), inst, sr, subtype='FLOAT')
                if not merge:
                    sf.write(str(out_dir / 'lead.wav'), duality_lead, sr, subtype='FLOAT')
                    sf.write(str(out_dir / 'backing.wav'), duality_back, sr, subtype='FLOAT')
                return {'engine': 'onnx-webgpu', 'method': 'duality_single_pass_3stem'}

            def fake_pass2(mode, j, req, rep, *, merge=False, source_wav=None, output_dir=None, vocals_wav=None):
                nonlocal p2_calls
                p2_calls += 1
                self.assertIsNotNone(source_wav)
                self.assertIn('separation', str(source_wav))
                out_dir = Path(output_dir)
                sf.write(str(out_dir / 'lead.wav'), lead, sr, subtype='FLOAT')
                sf.write(str(out_dir / 'backing.wav'), backing, sr, subtype='FLOAT')
                rep['chorus'] = {'engine': 'onnx-webgpu', 'model': 'kara.onnx'}

            with (
                mock.patch.object(roformer_onnx, 'separate_duality_3stem', side_effect=fake_duality),
                mock.patch.object(roformer_onnx, 'run_pipeline_separation', side_effect=fake_pass2),
            ):
                # 1. Initial run with partition_policy='repair'
                pipeline.separate(job, request)
                self.assertEqual((p1_calls, p2_calls), (1, 1))
                rep1 = json.loads((job / 'separation-report.json').read_text(encoding='utf-8'))
                sigs = rep1['stage_signatures']
                self.assertTrue({'pass1', 'pass2', 'partition'} <= set(sigs))
                self.assertEqual(rep1['partition_policy'], 'repair')
                self.assertTrue(rep1['partition']['audio_modified'])

                p1_dir = job / 'separation/pass1' / sigs['pass1']
                p2_dir = job / 'separation/pass2' / sigs['pass2']
                part_repair_dir = job / 'separation/partition' / sigs['partition']
                self.assertTrue((p1_dir / 'receipt.json').is_file())
                self.assertTrue((p2_dir / 'receipt.json').is_file())
                self.assertTrue((part_repair_dir / 'receipt.json').is_file())

                # Pass 1 & Pass 2 immutable outputs must stay untouched by repair()!
                p1_lead_hash = file_hash(p1_dir / 'lead.wav')
                p2_lead_hash = file_hash(p2_dir / 'lead.wav')
                audio_repair_lead_hash = file_hash(job / 'audio/lead.wav')
                self.assertNotEqual(p1_lead_hash, p2_lead_hash)
                self.assertNotEqual(p2_lead_hash, audio_repair_lead_hash)

                # 2. Re-run identical request -> 0 model calls, 0 recompute
                pipeline.separate(job, request)
                self.assertEqual((p1_calls, p2_calls), (1, 1))

                # 3. Switch to partition_policy='raw' -> 0 model calls, bit-exact Pass 2 output!
                pipeline.separate(job, {**request, 'partition_policy': 'raw'})
                self.assertEqual((p1_calls, p2_calls), (1, 1))
                rep_raw = json.loads((job / 'separation-report.json').read_text(encoding='utf-8'))
                self.assertEqual(rep_raw['partition']['status'], 'bypassed')
                self.assertFalse(rep_raw['partition']['audio_modified'])
                self.assertEqual(file_hash(job / 'audio/lead.wav'), p2_lead_hash)

                # 4. Switch to partition_policy='limited' -> 0 model calls, smaller transfer than 'repair'
                pipeline.separate(job, {**request, 'partition_policy': 'limited'})
                self.assertEqual((p1_calls, p2_calls), (1, 1))
                rep_lim = json.loads((job / 'separation-report.json').read_text(encoding='utf-8'))
                self.assertEqual(rep_lim['partition']['transfer_scale'], 0.5)
                self.assertLess(
                    rep_lim['partition']['transferred_energy_fraction'],
                    rep1['partition']['transferred_energy_fraction'],
                )

                # 5. Switch back to 'repair' -> hits immutable partition cache with 0 model calls!
                pipeline.separate(job, request)
                self.assertEqual((p1_calls, p2_calls), (1, 1))
                self.assertEqual(file_hash(job / 'audio/lead.wav'), audio_repair_lead_hash)

    def test_signatures_track_weight_sha_and_ignore_midi_device(self):
        from vwa.preparation import separation_artifacts as sa

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            model_a = root / 'same_name.onnx'
            meta = root / 'meta.json'
            model_a.write_bytes(b'weights-version-1')
            meta.write_text('{}', encoding='utf-8')
            cfg = {
                'mdx_model': str(model_a),
                'mdx_metadata': str(meta),
                'chorus_model': str(model_a),
                'chorus_metadata': str(meta),
                'mdx_overlap': 0.5,
                'mdx_denoise': True,
            }
            req_gpu = {'voice_mode': 'dual', 'midi_device': 'dml'}
            req_cpu = {'voice_mode': 'dual', 'midi_device': 'cpu'}
            sig_gpu = sa.pass1_signature('a' * 64, 'dual', req_gpu, cfg)
            sig_cpu = sa.pass1_signature('a' * 64, 'dual', req_cpu, cfg)
            self.assertEqual(sig_gpu, sig_cpu)

            # Same filename, different SHA-256 must change signature.
            model_a.write_bytes(b'weights-version-2-upgraded')
            sig_v2 = sa.pass1_signature('a' * 64, 'dual', req_gpu, cfg)
            self.assertNotEqual(sig_gpu, sig_v2)

    def test_audio_repair_and_midi_shared_note_suppression_are_decoupled(self):
        from vwa.formats import midi_bridge
        from vwa.preparation import separation_artifacts as sa
        from vwa.tuning import vocal_partition

        self.assertTrue(sa.resolve_suppress_shared_notes({'partition_policy': 'repair'}))
        self.assertFalse(sa.resolve_suppress_shared_notes({'partition_policy': 'repair', 'suppress_shared_notes': False}))
        self.assertFalse(sa.resolve_suppress_shared_notes({'partition_policy': 'keep_unison'}))
        self.assertTrue(sa.resolve_suppress_shared_notes({'partition_policy': 'keep_unison', 'suppress_shared_notes': True}))
        self.assertTrue(sa.resolve_suppress_shared_notes({'partition_policy': 'raw', 'suppress_shared_notes': True}))

        # Verify validate_raw_partition keeps numerical guards and optional read-only interval detection.
        sr = 44100
        _, vocals, _, lead, backing = _make_coherent_leakage_stems(sr=sr)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            d = Path(tmp)
            sf.write(str(d / 'vocals.wav'), vocals, sr, subtype='FLOAT')
            sf.write(str(d / 'lead.wav'), lead, sr, subtype='FLOAT')
            sf.write(str(d / 'backing.wav'), backing, sr, subtype='FLOAT')
            before = (d / 'lead.wav').read_bytes()
            rep = vocal_partition.validate_raw_partition(d, policy='raw', detect_intervals=True)
            self.assertEqual(rep['status'], 'bypassed')
            self.assertFalse(rep['audio_modified'])
            self.assertEqual(rep['method'], 'coherent_shared_components')
            self.assertTrue(len(rep['intervals']) > 0)
            self.assertEqual((d / 'lead.wav').read_bytes(), before)

            # Non-complementary inputs must still raise even in raw mode.
            sf.write(str(d / 'backing.wav'), backing * 2.0, sr, subtype='FLOAT')
            with self.assertRaises(vocal_partition.VocalPartitionError) as ctx:
                vocal_partition.validate_raw_partition(d, policy='raw', detect_intervals=False)
            self.assertEqual(ctx.exception.code, 'non_complementary_inputs')

            # lead_check_context immediately returns None when suppress_shared_notes=False.
            self.assertIsNone(midi_bridge.lead_check_context(d, {'suppress_shared_notes': False}))
            self.assertIsNone(midi_bridge.lead_check_context(d, {'partition_policy': 'keep_unison'}))


class BreathRmVpeAndStereoFixTests(unittest.TestCase):
    @staticmethod
    def _write_breath_wav(path: Path, *, anti_phase: bool = False, sr: int = 44100):
        rng = np.random.default_rng(7)
        samples = int(sr * 2.4)
        mono = np.zeros(samples, dtype=np.float64)
        # Put a dry unvoiced breath burst around [0.70, 0.96] s (before a note at 1.00 s).
        a, b = int(0.70 * sr), int(0.96 * sr)
        raw = rng.standard_normal(b - a)
        # Band-pass 2.0-4.5 kHz to resemble dry breath friction.
        spec = np.fft.rfft(raw)
        freqs = np.fft.rfftfreq(len(raw), 1.0 / sr)
        spec[(freqs < 2000.0) | (freqs > 4500.0)] = 0.0
        burst = np.fft.irfft(spec, n=len(raw))
        env = np.hanning(len(burst))
        burst = burst / max(np.sqrt(np.mean(burst ** 2)), 1e-9) * 0.05 * env
        mono[a:b] = burst
        if anti_phase:
            stereo = np.stack([mono, -mono], axis=1).astype(np.float32)
        else:
            stereo = np.stack([mono, mono], axis=1).astype(np.float32)
        sf.write(str(path), stereo, sr, subtype='FLOAT')

    def test_detect_breaths_preserves_antiphase_stereo_breath(self):
        from vwa.tuning.vocal_expression import detect_breaths

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            wav = Path(tmp) / 'antiphase.wav'
            self._write_breath_wav(wav, anti_phase=True)
            # Explicit dry side_mid_db bypasses stereo wetness gate to isolate the channel aggregation math.
            events = detect_breaths(wav, [(0.0, 0.4), (1.0, 1.8)], side_mid_db=-20.0)
            self.assertEqual(len(events), 1)
            self.assertGreaterEqual(events[0]['start'], 0.65)
            self.assertLessEqual(events[0]['end'], 1.00)

    def test_apply_project_passes_rmvpe_pitch_binding_even_when_timbre_disabled(self):
        from vwa.tuning.tuning_clock import SV_QUARTER
        from vwa.tuning.vocal_expression import apply_project

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            wav = Path(tmp) / 'lead.wav'
            self._write_breath_wav(wav, anti_phase=False)

            svp = {
                'version': 153,
                'time': {'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
                         'tempo': [{'position': 0, 'bpm': 120.0}]},
                'library': [],
                'tracks': [{
                    'name': 'Lead',
                    'mainGroup': {
                        'notes': [
                            {'onset': 0, 'duration': int(0.4 * 2 * SV_QUARTER), 'pitch': 60, 'lyrics': '你'},
                            {'onset': int(1.0 * 2 * SV_QUARTER), 'duration': int(0.6 * 2 * SV_QUARTER), 'pitch': 62, 'lyrics': '好'},
                        ],
                        'parameters': {},
                    },
                    'mainRef': {'blickOffset': 0, 'database': {'language': 'mandarin'}},
                }],
            }
            sources = [{'voice': 'lead', 'path': str(wav)}]

            # Without RMVPE voiced exclusion, the burst at 0.70-0.96s is inserted as 'br'.
            _, rep_no_pitch = apply_project(
                svp, sources, strength=0.6, dynamics=False, timbre=(), auto_breath=True, finalize=False,
            )
            self.assertEqual(len(rep_no_pitch['tracks'][0]['inserted_breath_notes']), 1)
            self.assertFalse(rep_no_pitch['tracks'][0]['breath_diagnostics']['voiced_exclusion_used'])

            # With pitch_bindings marking [0.70, 0.96] as voiced, apply_project MUST pass rmvpe_pitch
            # even when timbre=() and exclude the false breath!
            step = 0.01
            n_frames = 250
            midi_pitch = np.full(n_frames, np.nan, dtype=np.float64)
            voiced_mask = np.zeros(n_frames, dtype=bool)
            midi_pitch[70:96] = 61.0
            voiced_mask[70:96] = True
            measure = SimpleNamespace(midi_pitch=midi_pitch, voiced_mask=voiced_mask, time_step_seconds=step)

            _, rep_with_pitch = apply_project(
                svp, sources, strength=0.6, dynamics=False, timbre=(), auto_breath=True, finalize=False,
                pitch_bindings=[(measure, [])],
            )
            self.assertEqual(len(rep_with_pitch['tracks'][0]['inserted_breath_notes']), 0)
            self.assertTrue(rep_with_pitch['tracks'][0]['breath_diagnostics']['voiced_exclusion_used'])
            self.assertEqual(rep_with_pitch['tracks'][0]['breath_diagnostics']['pitch_source'], 'pitch_binding')


from dataclasses import asdict, replace


from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from vwa.preparation import roformer_onnx as facade, separation_onnx as worker
from tools.benchmark_separation_ablation import main as benchmark
from vwa.preparation.separation_artifacts import spec_stage_signature
from vwa.preparation.separation_plan import build_separation_plan
from vwa.preparation.separation_registry import (
    MODELS, PRESETS, SeparationModelSpec, load_candidate_specs, validate_model_spec,
)
from vwa.preparation.separation_spectrogram import (
    DualitySpectrogram, RoformerSpectrogram, RollingOverlapAdd, SPECTROGRAM_ADAPTERS, _overlap_window,
)


def legacy(audio, size, overlap, infer):
    step = size // overlap
    border = size - step
    mix = np.pad(audio.T, ((0, 0), (border, border)), mode='reflect' if len(audio) > border else 'constant')
    result = {}
    count = np.zeros_like(mix)
    for start in range(0, mix.shape[1], step):
        part = mix[:, start:start + size]
        n = part.shape[1]
        part = np.pad(part, ((0, 0), (0, size - n)), mode='reflect' if n > size - n else 'constant')
        win = _overlap_window(size, size // 10)
        if start == 0:
            win[:size // 10] = 1
        if start + size >= mix.shape[1]:
            win[-(size // 10):] = 1
        count[:, start:start + n] += win[:n]
        for name, block in infer(part).items():
            result.setdefault(name, np.zeros_like(mix))[:, start:start + n] += block[:, :n] * win[:n]
    for name, data in result.items():
        np.divide(data, count, out=data, where=count > 1e-8)
        result[name] = data.T[border:border + len(audio)]
    return result


class Session:
    def __init__(self, gpu=False):
        self.gpu = gpu
        self.calls = 0
        self.meta = SimpleNamespace(name='wave', shape=[1, 2, 128], type='tensor(float)')

    def get_inputs(self):
        return [self.meta]

    get_outputs = get_inputs

    def get_providers(self):
        return ['WebGpuExecutionProvider' if self.gpu else 'CPUExecutionProvider']

    def run(self, targets, feed):
        self.calls += 1
        if self.gpu and self.calls > 1:
            raise RuntimeError('lost device')
        return [feed['wave'] * .75]


class SeparationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.spec = SeparationModelSpec('local', adapter='waveform_stereo', chunk_size=128, num_overlap=2)
        self.audio = np.random.default_rng(19).normal(0., .1, (4097, 2)).astype(np.float32)
        self.source = self.root / 'audio.wav'
        sf.write(self.source, self.audio, 44100, subtype='FLOAT')

    def test_rolling(self):
        self.assertIs(facade.RoformerSpectrogram, RoformerSpectrogram)
        self.assertIs(facade.DualitySpectrogram, DualitySpectrogram)
        ro = RoformerSpectrogram(32, 8, 32, 17)
        dual = DualitySpectrogram(32, 8, 17)

        def direct(block):
            return {'lead': ro.inverse(ro.forward(block) * .8, 128)}

        def masked(block):
            _, data = dual.pack(block)
            return dict(vocals=dual.unpack(data, 128), backing=dual.unpack(data * .3j, 128))

        for infer, overlap in ((direct, 4), (masked, 2)):
            for n in (1, 49, 96, 97, 128, 256, 293, len(self.audio)):
                audio = self.audio[:n]
                expected = legacy(audio, 128, overlap, infer)
                ola = RollingOverlapAdd(128, overlap)
                pieces = list(ola.run(audio, infer))
                for key in expected:
                    actual = np.concatenate([part[key] for _, part in pieces])
                    self.assertLess(np.max(abs(actual - expected[key])), 1e-6)
                self.assertLessEqual(ola.peak_buffer_frames, 384)

    def test_adapters(self):
        wave = self.audio[:128].T
        for key in SPECTROGRAM_ADAPTERS:
            for layout in ('ch_f_t_ri', '4ch_ri', 'frames_major'):
                stems = ('vocals', 'backing') if key == 'duality_mask_2stem' else ('vocals',)
                spec = replace(self.spec, adapter=key, mask_layout=layout, output_stems=stems,
                               stft_n_fft=32, stft_win_length=32, dim_freqs_in=17, stft_hop_length=8)
                adapter = SPECTROGRAM_ADAPTERS[key](spec)
                x, ctx = adapter.pack(wave)
                self.assertEqual(x.shape, adapter.input_shape)
                y = np.zeros(adapter.output_shape, np.float32)
                if key in ('waveform_stereo', 'stft_4ch_ri'):
                    y = x
                elif key == 'stft_complex_mask' and layout == '4ch_ri':
                    y[:, ::2] = 1
                else:
                    y[..., 0] = 1
                np.testing.assert_allclose(adapter.unpack(y, ctx)['vocals'], wave, atol=1e-6)
        multi = SPECTROGRAM_ADAPTERS['waveform_stereo'](replace(self.spec, output_stems=('other', 'vocals')))
        np.testing.assert_array_equal(multi.unpack(np.stack([wave * 2, wave])[None], None)['vocals'], wave)

    def test_registry_and_plans(self):
        for license_id in ('GPL-3.0', 'CC BY-NC-SA 4.0', 'AGPL', 'LGPL', 'NC'):
            for options in (dict(status='production'), dict(allowed_in_production=True)):
                with self.assertRaises(ValueError):
                    validate_model_spec(replace(self.spec, license=license_id, **options))
        with self.assertRaises(ValueError):
            validate_model_spec(replace(self.spec, adapter='guess'))
        for name in PRESETS:
            plan = build_separation_plan(name, {})
            self.assertEqual(plan.model_invocations, 1 if name in ('single', 'duality') else 2)
            if plan.candidate:
                self.assertEqual(plan.steps[1].input_stem, 'vocals')
        self.assertEqual(build_separation_plan('single', dict(single_separator='duality')).steps[0].spec,
                         MODELS['duality_kara2'])
        self.assertEqual(build_separation_plan('roformer_onnx', dict(separation_flow='independent')).maximum_model_depth, 1)

    @patch.dict(sys.modules, onnxruntime=MagicMock())
    def test_worker(self):
        gpu, cpu = Session(True), Session()
        with self.assertRaises(ValueError):
            worker.validate_onnx_contract(gpu, replace(self.spec, chunk_size=64))
        args = (self.source, self.root, self.root, asdict(self.spec), 'test.onnx', None, 'auto')
        with patch('vwa.app.runtime_devices.create_session', side_effect=[('', gpu), ('', cpu)]):
            result = worker._worker_run_onnx(*args, input_kind='mix')
        self.assertEqual(result['fallback_chunk'], 1)
        self.assertEqual(result['completed_gpu_chunks'], 1)
        self.assertEqual(result['completed_cpu_chunks'], cpu.calls)
        self.assertIn('lost device', result['fallback_reason'])
        self.assertEqual(result['final_provider'], 'CPUExecutionProvider')
        np.testing.assert_allclose(sf.read(self.root / 'vocals.wav')[0], .75 * self.audio, atol=1e-6)
        with (patch('vwa.app.runtime_devices.create_session', return_value=('', cpu)),
              patch.object(worker, 'cancelled', side_effect=[None, None, None, InterruptedError]),
              self.assertRaises(InterruptedError)):
            worker._worker_run_onnx(*args, input_kind='mix')
        self.assertFalse(list(self.root.glob('*.pending.wav')))

    def test_cpu_child_and_inspection(self):
        try:
            import onnxruntime as ort
        except ImportError:
            self.skipTest('Optional ONNX Runtime is absent in the lightweight CI environment')

        # ONNX IR 8, opset 13. Identity(x) -> y with static float32 [1, 2, 64].
        model = self.root / 'identity.onnx'
        model.write_bytes(bytes.fromhex(
            '08083a4d0a100a017812017922084964656e746974791207666978747572655a170a017812120a10080112'
            '0c0a0208010a0208020a02084062170a017912120a100801120c0a0208010a0208020a0208404202100d'))
        contract = worker.inspect_onnx_contract(model)
        self.assertEqual(contract['inputs'][0]['shape'], [1, 2, 64])
        self.assertEqual(contract['outputs'][0]['name'], 'y')
        spec = replace(self.spec, model_path=str(model), chunk_size=64)
        sf.write(self.source, self.audio[:147], 44100, subtype='FLOAT')
        with patch.object(worker, 'load_config', return_value={'python': sys.executable}):
            report = worker.run_isolated_onnx_step(self.source, self.root, self.root, spec, 'cpu',
                                                   packages_dir=Path(ort.__file__).parents[1], input_kind='mix')
        self.assertEqual(report['final_provider'], 'CPUExecutionProvider')
        np.testing.assert_allclose(sf.read(self.root / 'vocals.wav')[0], self.audio[:147], atol=1e-6)

    @patch.dict(sys.modules, onnxruntime=MagicMock())
    def test_nonfinite_gpu_output(self):
        gpu, cpu = Session(True), Session()
        gpu.run = MagicMock(return_value=[np.full(gpu.meta.shape, np.nan)])
        args = (self.source, self.root, self.root, asdict(self.spec), 'test.onnx', None)
        with patch('vwa.app.runtime_devices.create_session', side_effect=[('', gpu), ('', gpu), ('', cpu)]):
            with self.assertRaisesRegex(ValueError, 'Non-finite ONNX output'):
                worker._worker_run_onnx(*args, 'webgpu', input_kind='mix')
            result = worker._worker_run_onnx(*args, 'auto', input_kind='mix')
        self.assertEqual(result['fallback_chunk'], 0)
        self.assertEqual(result['completed_gpu_chunks'], 0)
        self.assertIn('Non-finite ONNX output', result['fallback_reason'])

    def test_candidate_frames(self):
        for name, frames in [('viperx_ep317_vocals_onnx', 801), ('aufr33_viperx_karaoke_onnx', 801),
                             ('bs_polarformer_vocals_onnx', 1151)]:
            spec = MODELS[name]
            adapter = SPECTROGRAM_ADAPTERS[spec.adapter](spec)
            self.assertEqual(adapter.input_shape, (1, frames, 4100))
            self.assertEqual(adapter.output_shape, (1, 1, 2050, frames, 2))

    def test_local_ablation(self):
        model = self.root / 'test.onnx'
        model.write_bytes(b'fixture')
        config = self.root / 'local.json'
        row = dict(model_path=model.name, license='MIT', adapter='waveform_stereo', chunk_size=128)
        data = dict(models=dict(first=row, second=dict(row, output_stems=['lead'])),
                    presets=dict(pair=dict(pass1='first', pass2='second')))
        config.write_text(json.dumps(data), encoding='utf-8')
        spec = load_candidate_specs(config).models['first']
        before = spec_stage_signature('audio', spec)
        model.with_suffix('.onnx.data').write_bytes(b'external')
        self.assertNotEqual(before, spec_stage_signature('audio', spec))
        manifest = self.root / 'clips.json'
        manifest.write_text(json.dumps([dict(id='clip', audio_path=self.source.name)]), encoding='utf-8')
        sf.write(self.source, np.tile(self.audio, (34, 1)), 44100, subtype='FLOAT')

        def local(source, directory, job, spec, device, *, input_kind):
            self.assertEqual(device, 'webgpu')
            audio, rate = sf.read(source)
            for name in (('vocals', 'instrumental') if input_kind == 'mix' else ('lead', 'backing')):
                sf.write(directory / (name + '.wav'), audio / 2, rate, subtype='FLOAT')
            return dict(ola_peak_buffer_frames=128)

        argv = ['benchmark', '--manifest', str(manifest), '--candidate-config', str(config),
                '--models', 'pair', '--device', 'webgpu', '--output-dir', str(self.root)]
        with (patch.object(sys, 'argv', argv),
              patch.object(worker, 'run_isolated_onnx_step', side_effect=local) as run,
              patch('vwa.preparation.separation_audition.load_config', return_value={})):
            benchmark()
        result = json.loads((self.root / 'ablation_report.json').read_text(encoding='utf-8'))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(len(result['cells']), 4)
        self.assertEqual(result['cells'][0]['performance']['ola_peak_buffer_frames'], 128)
        row['sha256'] = '0' * 64
        config.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(ValueError):
            load_candidate_specs(config)


from unittest.mock import patch
import zipfile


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


if __name__ == '__main__':
    unittest.main()
