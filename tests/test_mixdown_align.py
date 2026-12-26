"""Unit and real-audio tests for multi-source Mixdown vocal-to-backing alignment."""
from __future__ import annotations

from pathlib import Path
import unittest

import numpy as np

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
