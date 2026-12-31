"""Absolute PCM frame arithmetic. Round once, at the destination clock."""
from fractions import Fraction
import math
from typing import Sequence


def _integer(value, *, positive=False):
    if type(value) is not int or (positive and value <= 0):
        raise ValueError('Invalid integer frame or rate')
    return value


def _rate(value):
    return _integer(value, positive=True)


def scale_frames(value: int, numerator: int, denominator: int) -> int:
    return round(Fraction(_integer(value) * _integer(numerator), _rate(denominator)))


def seconds_to_frames(seconds: float, sample_rate: int) -> int:
    return round(Fraction(str(seconds)) * _rate(sample_rate))


def frames_to_seconds(frames: int, sample_rate: int) -> float:
    return _integer(frames) / _rate(sample_rate)


def map_frame(source_frame: int, source_rate: int, mix_rate: int, offset_frames: int = 0,
              scale_num: int = 1, scale_den: int = 1) -> int:
    return _integer(offset_frames) + scale_frames(
        source_frame, _rate(mix_rate) * _rate(scale_num), _rate(source_rate) * _rate(scale_den))


def output_frame(mix_frame: int, sample_rate: int, fps_num: int, fps_den: int = 1) -> int:
    return scale_frames(mix_frame, _rate(fps_num), _rate(sample_rate) * _rate(fps_den))


def karaoke_centiseconds(boundaries: Sequence[int], sample_rate: int) -> list[int]:
    rate = _rate(sample_rate)
    if any(b < a for a, b in zip(boundaries, boundaries[1:])):
        raise ValueError('Karaoke boundaries must be ordered')
    points = [scale_frames(frame, 100, rate) for frame in boundaries]
    return [b - a for a, b in zip(points, points[1:])]


def classify_alignment_windows(window_offsets_ms, correlations, *, confirmed=False,
                               min_correlation=.55, verified_ms=20, estimated_ms=40):
    """Require three independent observations even when the user confirms an offset."""
    offsets, scores = list(window_offsets_ms), list(correlations)
    if (len(offsets) != 3 or len(scores) != 3
            or not all(type(v) in (int, float) and math.isfinite(v) for v in offsets + scores)
            or not all(min_correlation <= c <= 1 for c in scores)):
        return dict(status='unresolved', warnings=['Three reliable alignment windows are required.'])
    spread = max(offsets) - min(offsets)
    warnings = []
    if spread > estimated_ms:
        status = 'unresolved'
        warnings.append('Excessive alignment drift. Check the source mix.')
    elif spread > verified_ms:
        status = 'estimated'
        warnings.append('Alignment drift requires manual confirmation.')
    else:
        status = 'confirmed' if confirmed else 'verified'
    return dict(status=status, warnings=warnings, spread_ms=spread, offset_ms=sorted(offsets)[1])
