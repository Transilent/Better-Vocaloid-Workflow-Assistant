"""Isolated M6B tests for breath tolerance, song-anchored phoneme timing, falsetto gate, and ablation harness."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from scipy.signal import butter, sosfiltfilt
import soundfile as sf

from vwa.analysis.vocal_analyzer import PitchResult
from vwa.tuning.mimicry_ablation import classify_phone, overlap_f1, run_ablation
from vwa.tuning.vocal_expression import detect_breaths, estimate_phoneme_timing
from vwa.tuning.vocal_timbre import detect_falsetto


class M6BDspRefinementTests(unittest.TestCase):
    def test_breath_tolerates_minor_edge_bleed_but_rejects_voiced_and_constant_noise(self):
        rate = 24000
        t = np.arange(3 * rate) / rate
        rng = np.random.default_rng(612)
        sos = butter(6, [1500, 5600], btype='bandpass', fs=rate, output='sos')
        noise = sosfiltfilt(sos, rng.standard_normal(len(t)))
        # Wide 0.50s studio inhalation sitting before note at 1.40s
        breath = (t >= 0.85) & (t < 1.35)
        wave = np.zeros(len(t))
        wave[breath] = 0.08 * noise[breath] * np.hanning(breath.sum())
        notes = [(0.05, 0.72), (1.40, 2.20)]
        for a, b in notes:
            m = (t >= a) & (t < b)
            wave[m] = 0.14 * np.sin(2 * np.pi * 220 * t[m])
        with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            wav = Path(tmp) / 'wide_breath.wav'
            sf.write(wav, wave, rate)
            # 2 frames (20ms) of RMVPE voiced edge bleed at breath boundary must still pass
            voiced_edge = np.zeros(300, dtype=bool)
            voiced_edge[85:87] = True
            voiced_edge[134:136] = True
            pitch_edge = PitchResult(0.01, np.where(voiced_edge, 64.0, 0.0), voiced_edge)
            events = detect_breaths(wav, notes, rmvpe_pitch=pitch_edge)
            self.assertEqual(len(events), 1, events)
            self.assertLessEqual(events[0]['end'] - events[0]['start'], 0.45 + 1e-6)
            self.assertGreaterEqual(events[0]['end'] - events[0]['start'], 0.15 - 1e-6)
            # Heavily voiced interior (>30%) must still be rejected
            voiced_heavy = np.zeros(300, dtype=bool)
            voiced_heavy[95:125] = True
            pitch_heavy = PitchResult(0.01, np.where(voiced_heavy, 64.0, 0.0), voiced_heavy)
            self.assertEqual(detect_breaths(wav, notes, rmvpe_pitch=pitch_heavy), [])
            # Constant noise must still be rejected
            const = Path(tmp) / 'const.wav'
            sf.write(const, 0.06 * noise, rate)
            self.assertEqual(detect_breaths(const, notes), [])

    def test_phoneme_timing_song_anchored_reduces_ballad_saturation_while_keeping_short_clips_exact(self):
        # Short 2-note clip (< 6 consonants) keeps exact fixed reference behavior
        short_phones = [
            {'start': 0.40, 'end': 0.62, 'phone': 's', 'kind': 'unvoiced_consonant'},
            {'start': 0.62, 'end': 0.94, 'phone': 'a', 'kind': 'vowel'},
            {'start': 1.00, 'end': 1.02, 'phone': 'n', 'kind': 'voiced_consonant'},
            {'start': 1.02, 'end': 1.35, 'phone': 'e', 'kind': 'vowel'},
        ]
        short_out = estimate_phoneme_timing([(0.62, 0.94), (1.02, 1.35)], short_phones, strength=1.0)
        self.assertEqual([r['phonemeDuration'][0] for r in short_out['notes']], [1.45, 0.65])

        # Slow ballad with 8 elongated voiced consonants (110ms..190ms): song-anchored ref preserves contrast
        ballad_phones, ballad_notes = [], []
        t = 0.20
        for d in (0.10, 0.12, 0.14, 0.15, 0.16, 0.18, 0.19, 0.21):
            ballad_phones.append({'start': t, 'end': t + d, 'phone': 'n', 'kind': 'voiced_consonant'})
            ballad_phones.append({'start': t + d, 'end': t + d + 0.35, 'phone': 'a', 'kind': 'vowel'})
            ballad_notes.append((t + d, t + d + 0.35, 62))
            t += d + 0.50
        ballad_out = estimate_phoneme_timing(ballad_notes, ballad_phones, strength=0.6)
        durs = [r['phonemeDuration'][0] for r in ballad_out['notes']]
        self.assertEqual(len(durs), 8)
        self.assertLess(sum(1 for v in durs if v == 1.45), 2, durs)
        self.assertGreater(float(np.std(durs)), 0.10, durs)

    def test_falsetto_rejects_short_micro_blips_under_120ms_and_keeps_sustained_flips(self):
        t = np.arange(300) * 0.01
        blip = (t >= 0.90) & (t < 0.99)      # 90ms micro-blip -> must be rejected
        sustained = (t >= 1.50) & (t < 1.85)  # 350ms real falsetto -> must be kept
        shape = {
            'h1_h2': np.where(blip | sustained, 20.0, 2.0),
            'rolloff': np.where(blip | sustained, -30.0, -9.0),
        }
        frames = np.column_stack((
            t,
            np.where(sustained, -4.0, 0.0),
            np.where(sustained, -15.0, -30.0),
            np.full(len(t), 0.93),
            np.full(len(t), -24.0),
            np.where(t >= 0.80, 74.0, 62.0),
            np.ones(len(t), dtype=bool),
        ))
        prob, rep = detect_falsetto(frames, shape)
        self.assertEqual(rep['status'], 'detected')
        self.assertEqual(len(rep['events']), 1, rep['events'])
        self.assertGreaterEqual(rep['events'][0]['start'], 1.45)
        self.assertFalse(prob[blip].any())

    def test_ablation_helpers_and_synthetic_smoke(self):
        self.assertEqual(classify_phone('AA1'), 'vowel')
        self.assertEqual(classify_phone('SH'), 'unvoiced_consonant')
        self.assertEqual(classify_phone('m'), 'voiced_consonant')
        sc = overlap_f1([(1.0, 1.4), (3.0, 3.3)], [(1.05, 1.45)])
        self.assertEqual((sc['tp'], sc['fp'], sc['fn']), (1, 1, 0))
        with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            out = Path(tmp) / 'm6b'
            payload = run_ablation(synthetic_smoke=True, output_dir=out, strength=0.6)
            self.assertEqual(payload['mode'], 'synthetic_smoke')
            self.assertEqual(len(payload['tracks']), 1)
            row = payload['tracks'][0]
            self.assertEqual(row['auto_breath']['count_with_rmvpe'], 1)
            self.assertTrue(row['loudness_compensation']['applied'])
            self.assertGreaterEqual(row['phoneme_timing']['matched_notes'], 2)
            self.assertTrue((out / 'ablation_metrics.json').is_file())
            self.assertTrue((out / 'ablation_report.md').is_file())


if __name__ == '__main__':
    unittest.main()
