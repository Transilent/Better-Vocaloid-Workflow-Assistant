"""Streaming parity, model contract and audition-only plan regressions."""
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import soundfile as sf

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


if __name__ == '__main__':
    unittest.main()
