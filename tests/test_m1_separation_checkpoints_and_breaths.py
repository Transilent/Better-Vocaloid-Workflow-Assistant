"""Regression tests for M1 immutable separation stage caches, policy decoupling, and breath F0/stereo fixes."""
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


if __name__ == '__main__':
    unittest.main()
