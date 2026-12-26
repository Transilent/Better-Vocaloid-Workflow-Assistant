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


EDITABLE_TOLERANCES = {
    **dict.fromkeys(('pitch', 'pitchDelta', 'pitd', 'toneShift'), 15.),
    **dict.fromkeys(('loudness', 'energy'), .45),
    **dict.fromkeys(('dynamics', 'DYN', 'D'), 2.5),
    'voicing': .015,
    **dict.fromkeys(('tension', 'breathiness', 'mouthOpening', 'gender', 'release'), .04),
}


def editable_tolerance(channel, fmt='svp'):
    if fmt == 'acep' and channel in ('pitchDelta', 'pitch'):
        return .15
    if fmt == 'ustx':
        from vwa.formats.ustx_adapter import CHANNELS, REFERENCE_CURVES
        for key, (name, scale, _, _) in (CHANNELS | REFERENCE_CURVES).items():
            if channel in (key, name):
                return EDITABLE_TOLERANCES.get(name, .04) * scale
    if fmt in ('vsqx', 'vpr', 'vprx'):
        if channel in ('loudness', 'dynamics', 'DYN', 'D', 'breathiness'):
            return 2.5
    return EDITABLE_TOLERANCES.get(channel, .04)


def editable_budget(channel):
    if channel in ('pitch', 'pitchDelta', 'pitd', 'pitchBend', 'PIT', 'P', 'toneShift'):
        return 8
    return 6 if channel in ('loudness', 'energy', 'dynamics', 'DYN', 'D', 'dyn', 'ene') else 4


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
                       tolerance=None, enforce_budget=False, max_points_per_note=None):
    mode = mode or ('cosine' if channel in ('breathiness', 'release') else 'cubic')
    enforce_budget = enforce_budget or max_points_per_note is not None
    limits = tolerance if tolerance is not None else (
        editable_tolerance(channel) if enforce_budget else FIT_TOLERANCES[channel])
    if isinstance(limits, (int, float)):
        limits = Tolerance(limits, limits / 2)
    peak, rms = Tolerance(**limits) if isinstance(limits, dict) else limits
    x, y = np.asarray(times), np.asarray(values, float)
    if (not x.size or x.ndim != 1 or x.shape != y.shape or not np.all(np.diff(x) > 0)
            or not np.isfinite(x).all() or not np.isfinite(y).all()):
        raise ValueError('Expected finite samples at increasing times')
    ptp = float(np.ptp(y))
    if tolerance is None and ptp > 1e-6:
        # Never let a fixed absolute tolerance flatten a subtle but genuine curve.
        cap_peak = max(1e-5, ptp * .35)
        if peak > cap_peak:
            peak = cap_peak
            rms = min(rms, peak / 2)
    before = len(x)
    spans = tuple(note_spans)
    for limit in (max_anchors, max_points_per_note):
        if limit is not None and (type(limit) is not int or limit < 2):
            raise ValueError('Expected an anchor budget of at least two')
    budget = max_anchors or (6 * len(spans) + 1 if spans else max(6, before // 5))
    if enforce_budget and (max_points_per_note or not max_anchors):
        cap = (max_points_per_note or editable_budget(channel)) * max(1, len(spans))
        if max_points_per_note is None and max_anchors is None:
            cap = max(32, cap)
        budget = min(max_anchors or cap, cap)
    pins = {}
    for a in pinned_anchors:
        if not isinstance(a, SplineAnchor):
            a = SplineAnchor(f'pin:{a[0]}', *a)
        pins[a.time] = replace(a, pinned=True)
    guards = set(protected_times) | pins.keys()
    if not enforce_budget:
        guards.update(t for span in spans for t in span)
    if any(t < x[0] or t > x[-1] for t in pins):
        raise ValueError('Pinned anchor outside sampled domain')
    guards = {t for t in guards if x[0] <= t <= x[-1]}
    salient_time = None
    if ptp > 1e-6 and (not enforce_budget or budget >= 3):
        endpoint_vals = [float(y[0]), float(y[-1]), *(float(a.value) for a in pins.values())]
        if max(endpoint_vals) - min(endpoint_vals) <= 1e-6:
            salient_idx = int(np.argmax(np.abs(y - y[0])))
            if abs(float(y[salient_idx] - y[0])) > 1e-6:
                salient_time = x[salient_idx].item()
    capped = False
    if enforce_budget:
        required = set(pins) | {x[0], x[-1]}
        if salient_time is not None and len(required | {salient_time}) <= budget:
            required.add(salient_time)
            guards.add(salient_time)
        if len(required) > budget:
            raise ValueError('Pinned anchors and endpoints exceed the anchor budget')
        if len(required | guards) > budget:
            optional = sorted(guards - required)
            # Reserve at least half the remaining budget for real waveform peaks.
            max_optional = max(0, min(len(optional), (budget - len(required)) // 2))
            if max_optional > 0:
                chosen = np.linspace(0, len(optional) - 1, max_optional, dtype=int)
                guards = required | {optional[i] for i in chosen}
            else:
                guards = set(required)
            capped = True
    elif salient_time is not None:
        guards.add(salient_time)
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
    # With a hard cap let the worst-residual heap rank turns, including jumps.
    d = np.diff(y) if not enforce_budget else np.empty(0)
    for i in np.flatnonzero(abs(d) > max(peak * 2, 6 * np.median(abs(d)) if d.size else 0)):
        fixed.update((int(i), int(i + 1)))
    slope = d / np.diff(x) if d.size else d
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
    while heap:
        negative, a, version, i = heapq.heappop(heap)
        if live.get(a) != version:
            continue
        if -negative <= peak and energy <= len(x)*rms**2:
            break
        if enforce_budget and len(knots) >= budget:
            capped = True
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
    if enforce_budget and len(knots) >= budget and (maximum > peak or actual > rms):
        capped = True
    if not capped and not (maximum <= peak and actual <= rms):
        raise ValueError('Quantized native curve exceeds error budget')
    times = [a.time for a in anchors]
    counts = [bisect_right(times, b) - bisect_left(times, a) for a, b in spans]
    expanded = len(knots) > budget
    metrics = dict(max_error=maximum, rms_error=actual,
                   points_before=before, points_after=len(knots), reduction_ratio=1-len(knots)/before,
                   median_handles_per_note=float(np.median(counts)) if counts else 0.,
                   vibrato_budget_expanded=expanded, verification_level='estimated')
    receipt = dict(metrics, mode_after=mode, anchor_budget=budget, budget_capped=capped,
                   reason='anchor_budget' if capped else 'rapid_modulation_or_protected_anchors' if expanded else '')
    return FitResult(anchors, mode, receipt=receipt, **metrics)


def decimate_pairs(pairs, start, end, mode, options):
    """Keep the original edge segments, including Hermite tangent neighbours."""
    lo, hi = bisect_left(pairs, (start,)), bisect_left(pairs, (end,))
    if mode in ('pchip', 'cubic'):
        lo += int(lo > 0)
        hi -= int(hi < len(pairs))
    if hi - lo < 3:
        return pairs, {}
    if not options.get('enforce_budget'):
        options = dict(options, enforce_budget=True, max_anchors=hi-lo)
    fit = fit_editable_curve(*zip(*pairs[lo:hi]), mode=mode, **options)
    kept = {k.time for k in fit.anchors}
    result = pairs[:lo] + [point for point in pairs[lo:hi] if point[0] in kept] + pairs[hi:]
    return result, fit.receipt
