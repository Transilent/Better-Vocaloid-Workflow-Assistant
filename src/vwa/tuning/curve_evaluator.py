"""NumPy preview of native curves. Cubic smoothness is estimated."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from operator import attrgetter

import numpy as np

from vwa.formats.edit_ir import PitchSegment, SplineAnchor

_time = attrgetter("time")


def _hermite(x, y, i, u, monotone):
    # PCHIP follows the weighted harmonic mean in SciPy's PchipInterpolator
    # documentation (BSD-3-Clause), as used in VWA's manual pitch layer.
    h = np.diff(x)
    d = np.diff(y) / h
    m = np.r_[d[0], (d[:-1] + d[1:]) / 2, d[-1]]
    if monotone and len(d) > 1:
        a, b = d[:-1], d[1:]
        w = 2 * h[1:] + h[:-1]
        v = h[1:] + 2 * h[:-1]
        m[1:-1] = np.divide((w + v) * a * b, w * b + v * a, out=np.zeros_like(a), where=a * b > 0)
        for j, k in ((0, 1), (-1, -2)):
            slope = d[j] + h[j] * (d[j] - d[k]) / (h[j] + h[k])
            m[j] = np.sign(d[j]) * np.clip(np.sign(d[j]) * slope, 0, 3 * abs(d[j]))
    return (
        y[i] + (y[i + 1] - y[i]) * u * u * (3 - 2 * u) + h[i] * u * (1 - u) * ((1 - u) * m[i] - u * m[i + 1])
    )


def evaluate_anchors(
    anchors, times, *, mode="linear", default=0.0, discontinuity_before=False, discontinuity_after=False
):
    t = np.asarray(times)
    if not anchors or not t.size:
        return np.full(t.shape, default, dtype=float)
    anchors = sorted(anchors, key=_time)
    anchors = list({a.time: a for a in anchors}.values())
    x = np.array([a.time for a in anchors])
    y = np.array([a.value for a in anchors], float)
    index = np.searchsorted(x, t, side="right") - 1
    if mode == "step" or len(x) == 1:
        out = y[index.clip(0)]
    else:
        i = index.clip(0, len(x) - 2)
        u = ((t - x[i]) / (x[i + 1] - x[i])).clip(0, 1)
        if mode in ("cubic", "pchip"):
            out = _hermite(x, y, i, u, mode == "pchip")
        else:
            if mode == "cosine":
                roles = np.array([a.role for a in anchors])[i]
                u = np.select(
                    [roles == "l", roles == "i", roles == "o"],
                    [u, np.sin(u * np.pi / 2), 1 - np.cos(u * np.pi / 2)],
                    default=(1 - np.cos(u * np.pi)) / 2,
                )
            elif mode != "linear":
                raise ValueError(mode)
            out = y[i] + (y[i + 1] - y[i]) * u
    return np.where(
        ((index < 0) & (discontinuity_before or mode == "step")) | ((t > x[-1]) & discontinuity_after),
        default,
        out,
    )


def _visible(curve, start, end):
    for i in range(bisect_right(curve._ends, start), len(curve.segments)):
        s = curve.segments[i]
        if s.start >= end:
            break
        if s.end > start:
            yield s


def _window(segment, start, end, times):
    anchors = segment.anchors
    lo = bisect_left(anchors, start, key=_time)
    hi = bisect_left(anchors, end, key=_time)
    if segment._buffers and hi - lo > 5 * times.size:
        x = np.frombuffer(segment._buffers[0], np.int64)
        right = np.searchsorted(x, times, side="right")
        # Hermite derivatives need one extra neighbour at each end.
        indices = (right[..., None] + np.arange(-2, 2)).clip(0, len(x) - 1)
        return tuple(anchors[i] for i in np.unique(indices))
    return anchors[max(0, lo - 2) : hi + 2]


def _voiced(meta, t):
    events = meta.get("vuv")
    if not events:
        return True
    x, y = map(np.asarray, zip(*events))
    return np.r_[1, y][np.searchsorted(x, t, side="right")] > 0


def evaluate_curve(curve, times, *, default=None):
    t = np.asarray(times)
    fill = curve.default if default is None else default
    out = np.full(t.shape, fill, float)
    if t.size:
        lo, hi = int(t.min()), int(t.max()) + 1
        for s in _visible(curve, lo, hi):
            mask = (t >= s.start) & (t < s.end) & _voiced(s.metadata, t)
            out[mask] = evaluate_anchors(
                _window(s, lo, hi, t[mask]),
                t[mask],
                mode=s.mode,
                default=fill,
                discontinuity_before=s.discontinuity_before,
                discontinuity_after=s.discontinuity_after,
            )
    return out


def evaluate_pitch_segment(segment, times):
    t = np.asarray(times) - segment.origin_time
    if segment.kind == "point":
        return np.full(t.shape, segment.origin_pitch_cents)
    if not t.size:
        return np.empty(t.shape)
    step = segment.interpolation == "step"
    default = segment.metadata.get("default", 0.0) if step else np.nan
    values = evaluate_anchors(
        _window(segment, int(t.min()), int(t.max()) + 1, t),
        t,
        mode=segment.interpolation,
        default=default,
        discontinuity_before=True,
        discontinuity_after=not step,
    )
    valid = _voiced(segment.metadata, t)
    if "end" in segment.metadata:
        valid = valid & (t < segment.metadata["end"])
    return np.where(valid, values + segment.origin_pitch_cents, np.nan)


@dataclass(frozen=True, slots=True)
class ViewportProjection:
    times: np.ndarray
    values_min: np.ndarray
    values_max: np.ndarray
    visible_anchors: tuple[SplineAnchor, ...]
    segment_count: int
    verification_level: str


def project_viewport(curve_or_segment, start_time, end_time, pixel_width):
    if pixel_width <= 0 or end_time <= start_time:
        raise ValueError("Expected a positive viewport")
    span = end_time - start_time
    times = start_time + np.floor(np.arange(pixel_width) * (span / pixel_width)).astype(np.int64)
    obj = curve_or_segment
    pitch = isinstance(obj, PitchSegment)
    if pitch:
        samples = evaluate_pitch_segment(obj, times)
        origin, base = obj.origin_time, obj.origin_pitch_cents
        segments = (
            (obj,)
            if (obj.kind == "point" and start_time <= origin < end_time)
            or (
                obj.anchors
                and obj.anchors[0].time + origin < end_time
                and (obj.interpolation == "step" or obj.anchors[-1].time + origin >= start_time)
            )
            else ()
        )
    else:
        samples = evaluate_curve(obj, times)
        origin = base = 0
        segments = tuple(_visible(obj, start_time, end_time))
    low, high = samples.copy(), samples.copy()
    visible = []
    for s in segments:
        anchors = s.anchors
        lo = bisect_left(anchors, start_time - origin, key=_time)
        hi = bisect_left(anchors, end_time - origin, key=_time)
        if hi <= lo:
            continue
        rows = anchors[lo:hi]
        visible.append(rows)
        if s._buffers and not s.metadata.get("vuv"):
            x = np.frombuffer(s._buffers[0], np.int64)[lo:hi]
            y = np.frombuffer(s._buffers[1], np.float64)[lo:hi]
            edges = (
                start_time - origin + np.ceil(np.arange(pixel_width) * (span / pixel_width)).astype(np.int64)
            )
            indices = np.searchsorted(x, edges)
            occupied = np.diff(indices, append=len(x)) > 0
            starts = indices[occupied]
            low[occupied] = np.fmin(low[occupied], np.fmin.reduceat(y, starts) + base)
            high[occupied] = np.fmax(high[occupied], np.fmax.reduceat(y, starts) + base)
            continue
        x = np.fromiter(map(_time, rows), np.int64, count=len(rows)) + origin
        y = np.fromiter(map(attrgetter("value"), rows), float, count=len(rows)) + base
        buckets = np.minimum(((x - start_time) * (pixel_width / span)).astype(np.int64), pixel_width - 1)
        y = np.where(_voiced(s.metadata, x), y, np.nan)
        np.fmin.at(low, buckets, y)
        np.fmax.at(high, buckets, y)
    points = visible[0] if len(visible) == 1 else tuple(a for rows in visible for a in rows)
    return ViewportProjection(times, low, high, points, len(segments), "estimated")
