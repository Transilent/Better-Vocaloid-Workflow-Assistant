"""Adaptive sampling verified against the EditIR native preview."""
from bisect import bisect_left, bisect_right, insort
from dataclasses import dataclass, replace
import heapq
from typing import NamedTuple

import numpy as np

from vwa.formats.edit_ir import SplineAnchor
from vwa.tuning.curve_evaluator import evaluate_anchors


class Tolerance(NamedTuple):
    max_abs: float
    rms: float


FIT_TOLERANCES = {
    **dict.fromkeys(('pitch', 'pitchDelta', 'toneShift'), Tolerance(3., 1.)),
    'loudness': Tolerance(.12, .05),
    **dict.fromkeys(('tension', 'breathiness', 'mouthOpening', 'gender', 'release'), Tolerance(.012, .005)),
    'voicing': Tolerance(.01, .004),
    'ace_normalized': Tolerance(.008, .003),
    'vocaloid_7bit': Tolerance(1., .5),
}


@dataclass(frozen=True)
class FitResult:
    anchors: tuple[SplineAnchor, ...]
    target_mode: str
    max_error: float
    rms_error: float
    points_before: int
    points_after: int
    reduction_ratio: float
    median_handles_per_note: float
    vibrato_budget_expanded: bool
    verification_level: str
    receipt: dict


def fit_editable_curve(times, values, *, channel='loudness', mode=None, note_spans=(),
                       protected_times=(), pinned_anchors=(), quantizer=None, max_anchors=None,
                       tolerance=None):
    mode = mode or ('cosine' if channel in ('breathiness', 'release') else 'cubic')
    limits = tolerance or FIT_TOLERANCES[channel]
    peak, rms = Tolerance(**limits) if isinstance(limits, dict) else limits
    x, y = np.asarray(times), np.asarray(values, float)
    if (not x.size or x.ndim != 1 or x.shape != y.shape or not np.all(np.diff(x) > 0)
            or not np.isfinite(x).all() or not np.isfinite(y).all()):
        raise ValueError('Expected finite samples at increasing times')
    before = len(x)
    spans = tuple(note_spans)
    pins = {}
    for a in pinned_anchors:
        if not isinstance(a, SplineAnchor):
            a = SplineAnchor(f'pin:{a[0]}', *a)
        pins[a.time] = replace(a, pinned=True)
    guards = set(protected_times) | pins.keys() | {t for span in spans for t in span}
    if any(t < x[0] or t > x[-1] for t in pins):
        raise ValueError('Pinned anchor outside sampled domain')
    guards = {t for t in guards if x[0] <= t <= x[-1]}
    if guards:
        grid = np.union1d(x, list(guards))
        y = np.interp(grid, x, y)
        x = grid
    fixed = {0, len(x) - 1}
    for t in guards:
        i = int(x.searchsorted(t))
        fixed.add(i)
        if t in pins:
            y[i] = pins[t].value
    # Protect jumps, turns and the steepest part of salient S-shaped transitions.
    d = np.diff(y)
    for i in np.flatnonzero(abs(d) > max(peak * 2, 6 * np.median(abs(d)) if d.size else 0)):
        fixed.update((int(i), int(i + 1)))
    slope = d / np.diff(x)
    bend = np.diff(slope)
    radius = min(8, max(1, len(x) // 8))
    turns = (slope[1:] * slope[:-1] <= 0) & (slope[1:] != slope[:-1])
    for i in np.flatnonzero(turns) + 1:
        if np.ptp(y[max(0, i-radius):i+radius+1]) >= peak:
            fixed.add(int(i))
    for i in np.flatnonzero(bend[1:] * bend[:-1] < 0) + 1:
        if abs(d[i]) * radius > peak and abs(slope[i]) > max(abs(slope[i-1]), abs(slope[i+1])):
            fixed.add(int(i))

    knots = sorted(fixed)
    cache = {}

    def anchor(i):
        if i not in cache:
            t = x[i].item()
            a = pins.get(t) or SplineAnchor(f'{channel}:{i}', t, float(y[i]), pinned=t in guards)
            if quantizer:
                a = replace(a, value=float(quantizer(a.value)))
            cache[i] = a
        return cache[i]

    # Each span owns [left, right). A Hermite derivative depends on one
    # adjacent span per side. Invalidate stale heap records by generation.
    errors = np.zeros(len(x))
    heap, live = [], {}
    generation = 0
    energy = 0.

    def refresh(j):
        nonlocal generation, energy
        for k in range(max(0, j-2), min(len(knots)-1, j+2)):
            a, b = knots[k:k+2]
            local = [anchor(i) for i in knots[max(0, k-1):k+3]]
            residual = evaluate_anchors(local, x[a:b], mode=mode) - y[a:b]
            energy += float(residual @ residual - errors[a:b] @ errors[a:b])
            errors[a:b] = residual
            generation += 1
            live[a] = generation
            if b > a + 1:
                i = a + 1 + int(np.argmax(abs(residual[1:])))
                heapq.heappush(heap, (-abs(errors[i]), a, generation, i))

    errors[-1] = anchor(len(x)-1).value - y[-1]
    energy = errors[-1] ** 2
    for j in range(2, len(knots)+2, 4):
        refresh(j)
    budget = max_anchors or (6 * len(spans) + 1 if spans else max(6, before // 5))
    while heap:
        negative, a, version, i = heapq.heappop(heap)
        if live.get(a) != version:
            continue
        if -negative <= peak and energy <= len(x)*rms**2:
            break
        insort(knots, i)
        refresh(bisect_left(knots, i))

    # Recheck only the joined interval and its two derivative neighbours.
    for j in range(len(knots)-2, 0, -1):
        if knots[j] in fixed:
            continue
        a, b = knots[max(0, j-2)], knots[min(len(knots)-1, j+2)]
        local = [anchor(i) for i in knots[max(0, j-3):j] + knots[j+1:j+4]]
        residual = evaluate_anchors(local, x[a:b], mode=mode) - y[a:b]
        candidate = energy + float(residual @ residual - errors[a:b] @ errors[a:b])
        if candidate <= len(x)*rms**2 and np.max(abs(residual)) <= peak:
            knots.pop(j)
            errors[a:b] = residual
            energy = candidate
    anchors = tuple(map(anchor, knots))
    residual = evaluate_anchors(anchors, x, mode=mode) - y
    maximum, actual = float(np.max(abs(residual))), float(np.sqrt(np.mean(residual**2)))
    if not (maximum <= peak and actual <= rms):
        raise ValueError('Quantized native curve exceeds error budget')
    times = [a.time for a in anchors]
    counts = [bisect_right(times, b) - bisect_left(times, a) for a, b in spans]
    expanded = len(knots) > budget
    metrics = dict(max_error=maximum, rms_error=actual,
                   points_before=before, points_after=len(knots), reduction_ratio=1-len(knots)/before,
                   median_handles_per_note=float(np.median(counts)) if counts else 0.,
                   vibrato_budget_expanded=expanded, verification_level='estimated')
    receipt = dict(metrics, mode_after=mode, anchor_budget=budget,
                   reason='rapid_modulation_or_protected_anchors' if expanded else '')
    return FitResult(anchors, mode, receipt=receipt, **metrics)
