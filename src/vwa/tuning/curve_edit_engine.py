"""Transactional local SVP edits in native blick coordinates."""
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from vwa.formats.edit_ir import SplineAnchor
from vwa.formats.svp_curve_codec import encode_automation_patch
from vwa.tuning.curve_evaluator import evaluate_anchors
from vwa.tuning.curve_fit import FIT_TOLERANCES, fit_editable_curve


@dataclass
class PatchReceipt:
    status: Literal['applied', 'skipped', 'conflict', 'unsupported']
    channel: str
    mode_before: str
    mode_after: str
    points_before: int
    points_after: int
    max_error: float = 0.
    rms_error: float = 0.
    untouched_max_drift: float = 0.
    reason: str = ''
    detail: dict = field(default_factory=dict)


def _anchors(pairs):
    return tuple(a if isinstance(a, SplineAnchor) else SplineAnchor(str(i), *a)
                 for i, a in enumerate(pairs))


OUTSIDE_DRIFT_TOLERANCE = 1e-3


class CurveEditEngine:
    @staticmethod
    def splice(curve, start, end, samples):
        """Explicit point edits replace knots exactly, without adding fit guards."""
        from bisect import bisect_left
        from .edit_policy import HardBoundaryError
        raw = curve['points']
        if (curve.get('mode', 'linear') not in ('linear', 'cosine', 'cubic')
                or any(not start <= x < end or abs(y) > 1200 for x, y in samples)
                or any(a[0] >= b[0] for a, b in zip(samples, samples[1:]))):
            raise HardBoundaryError('INVALID_GEOMETRY')
        times = raw[::2]
        i, j = bisect_left(times, start), bisect_left(times, end)
        raw[2*i:2*j] = [v for point in samples for v in point]
        return dict(status='applied', channel='pitchDelta', points_before=len(times), points_after=len(raw)//2)

    @staticmethod
    def patch_region(curve, start, end, *, channel='loudness', samples=(), anchors=(), pinned=False,
                     drift_tolerance=OUTSIDE_DRIFT_TOLERANCE):
        """Commit to the lane after pinning exterior support knots and checking perceptual drift."""
        mode = curve.get('mode', 'linear')
        raw = curve.get('points', [])
        count = len(raw)//2
        receipt = PatchReceipt('skipped', channel, mode, mode, count, count)
        if channel not in FIT_TOLERANCES or mode not in ('linear', 'cubic', 'cosine') or len(raw)%2:
            receipt.status, receipt.reason = 'unsupported', 'unknown_lane_or_mode'
            return receipt
        explicit = _anchors(anchors)
        selected = {a.time: a for a in (*_anchors(samples), *explicit) if start <= a.time < end}
        if not selected:
            receipt.reason = 'no_samples_in_region'
            return receipt
        old = _anchors(zip(raw[::2], raw[1::2]))
        default = curve.get('default', float(channel == 'voicing'))
        times = sorted(selected)
        values = [selected[x].value for x in times]
        pins = [a for a in explicit if (pinned or a.pinned) and a.time in selected]
        fit = fit_editable_curve(times, values, channel=channel, mode=mode, pinned_anchors=pins)
        receipt.detail = fit.receipt
        kept = {a.time: a for a in old if not start <= a.time < end}
        left_outside = [a.time for a in old if a.time < start]
        right_outside = [a.time for a in old if a.time >= end]
        if mode != 'linear' and old:
            # Pin boundary guards and the 2 nearest outside support knots so
            # cubic/cosine tangent coupling stays strictly localized to the edit edge.
            width = 2 if mode == 'cubic' else 1
            inside = [a for a in old if start <= a.time < end]
            for a in inside[:width] + inside[-width:]:
                if a.time < times[0] or a.time > times[-1]:
                    kept[a.time] = a
            edges = [start - 1, end]
            if left_outside and left_outside[-1] < start - 2:
                edges.append(start - 2)
            if right_outside and right_outside[0] > end + 1:
                edges.append(end + 1)
            for x, y in zip(edges, evaluate_anchors(old, edges, mode=mode, default=default)):
                kept.setdefault(x, SplineAnchor('guard', x, float(y)))
        else:
            edges = [start-1, end]
            for x, y in zip(edges, evaluate_anchors(old, edges, mode=mode, default=default)):
                kept.setdefault(x, SplineAnchor('guard', x, float(y)))
        base_kept = dict(kept)
        kept.update({a.time: a for a in fit.anchors})
        new = sorted(kept.values(), key=lambda a: a.time)
        # Four probes per polynomial piece catch changes in neighbouring tangents.
        knots = np.unique([start, end, *(a.time for a in old), *kept])
        grid = np.r_[knots, *(knots[:-1]+u*np.diff(knots) for u in (.25, .5, .75))]
        outside = grid[(grid <= start-1) | (grid >= end)]
        drift_all = (evaluate_anchors(new, outside, mode=mode, default=default)
                     - evaluate_anchors(old, outside, mode=mode, default=default))
        max_all = float(np.max(abs(drift_all), initial=0))
        receipt.untouched_max_drift = 0.0 if max_all <= 1e-12 else max_all
        if mode != 'linear' and old:
            # Beyond the 2 nearest pinned outside support knots, the untouched
            # curve must remain within the perceptually transparent tolerance.
            left_pin = left_outside[-2] if len(left_outside) >= 2 else None
            right_pin = right_outside[1] if len(right_outside) >= 2 else None
            mask = np.zeros(grid.shape, dtype=bool)
            if left_pin is not None:
                mask |= grid <= left_pin
            if right_pin is not None:
                mask |= grid >= right_pin
            far = grid[mask]
            drift = (evaluate_anchors(new, far, mode=mode, default=default)
                     - evaluate_anchors(old, far, mode=mode, default=default)) if far.size else np.empty(0)
        else:
            drift = drift_all
        maximum = float(np.max(abs(drift), initial=0))
        if maximum > float(drift_tolerance):
            receipt.status, receipt.reason = 'conflict', 'outside_interpolation_changed'
            receipt.detail['candidate_drift'] = maximum
            return receipt
        residual = evaluate_anchors(new, times, mode=mode) - values
        receipt.max_error = float(np.max(abs(residual)))
        receipt.rms_error = float(np.sqrt(np.mean(residual**2)))
        peak, rms = FIT_TOLERANCES[channel]
        if receipt.max_error > peak or receipt.rms_error > rms:
            # Retry with explicit sample pinning so boundary guard tangents never swallow strokes.
            retry_kept = dict(base_kept)
            retry_kept.update({x: selected[x] for x in times})
            new = sorted(retry_kept.values(), key=lambda a: a.time)
            residual = evaluate_anchors(new, times, mode=mode) - values
            receipt.max_error = float(np.max(abs(residual)))
            receipt.rms_error = float(np.sqrt(np.mean(residual**2)))
            if receipt.max_error > peak or receipt.rms_error > rms:
                receipt.status, receipt.reason = 'conflict', 'guard_influence'
                return receipt
        group = {'parameters': {channel: curve}}
        curve.update(encode_automation_patch(group, channel, new))
        receipt.status, receipt.points_after = 'applied', len(new)
        return receipt
