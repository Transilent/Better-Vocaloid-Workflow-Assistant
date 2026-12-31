"""PCM clocks and absolute quantization."""
from fractions import Fraction
import unittest

from vwa.delivery.timebase import (
    classify_alignment_windows, frames_to_seconds, karaoke_centiseconds, map_frame,
    output_frame, scale_frames, seconds_to_frames,
)


class TimebaseTests(unittest.TestCase):
    def test_karaoke_centiseconds_do_not_accumulate_drift(self):
        points = [173 + i * 727 for i in range(36001)]
        durations = karaoke_centiseconds(points, 44100)
        total = round(Fraction(points[0], 441))
        for point, duration in zip(points[1:], durations, strict=True):
            total += duration
            self.assertEqual(total, round(Fraction(point, 441)))
        self.assertEqual(karaoke_centiseconds([0, 1, 2], 48000), [0, 0])
        with self.assertRaises(ValueError):
            karaoke_centiseconds([5, 2], 48000)

    def test_affine_map_rounds_once_and_supports_ntsc(self):
        for frame in (-1234567, 0, 1, 100000000000000007):
            mapped = map_frame(frame, 44100, 48000, -480, 1001, 1000)
            expected = round(Fraction(frame * 48000 * 1001, 44100 * 1000)) - 480
            self.assertEqual(mapped, expected)
            self.assertEqual(output_frame(mapped, 48000, 30000, 1001),
                             round(Fraction(mapped * 30000, 48000 * 1001)))
        self.assertEqual(seconds_to_frames(.125, 48000), 6000)
        self.assertEqual(frames_to_seconds(-6000, 48000), -.125)
        for denominator in (False, 0, -1, 1.25):
            with self.assertRaises(ValueError):
                scale_frames(1, 1, denominator)

    def test_external_mix_drift_requires_confirmation(self):
        for spread, status in ((20, 'verified'), (21, 'estimated'), (40, 'estimated'), (41, 'unresolved')):
            result = classify_alignment_windows([-5, 1, spread - 5], [.9, .95, .91])
            self.assertEqual(result['status'], status)
            self.assertEqual(bool(result['warnings']), spread > 20)
        for scores in ([.9, .1, .9], [.9], [.9, float('nan'), .9]):
            self.assertEqual(classify_alignment_windows([1, 2, 3], scores)['status'], 'unresolved')
        self.assertEqual(classify_alignment_windows([1, 2, 3], [.9] * 3, confirmed=True)['status'], 'confirmed')


if __name__ == '__main__':
    unittest.main()
