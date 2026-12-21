"""Lossless SVP group edits over the Stage 1 bindings."""
from copy import deepcopy
from operator import attrgetter
from uuid import NAMESPACE_URL, uuid5

import numpy as np

from .curve_codec import CurveCodecRegistry, validate_noop_roundtrip
from .edit_bindings import extract_editable_score
from .edit_ir import SplineAnchor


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


def translate_pitch_control(control, delta_time, delta_key):
    out = deepcopy(control)
    if out.get('type') in ('point', 'curve'):
        if delta_time:
            out['pos'] += delta_time
        if delta_key:
            out['pitch'] += delta_key
    return out


def transform_pitch_controls(controls, mappings):
    mappings = tuple(m for m in mappings if m.deleted or m.pitch_delta or m.old_start != m.new_start
                     or m.old_end != m.new_end or m.time_shift)
    ids = {c.get('id') for c in controls}
    result = []

    def owner(t):
        return next((m for m in mappings if m.old_start <= t < m.old_end), None)

    def project(t, m):
        if not m:
            return t
        if m.time_shift is not None:
            return t + m.time_shift
        return m.new_start + round((t-m.old_start)*(m.new_end-m.new_start)/(m.old_end-m.old_start))

    for index, control in enumerate(controls):
        kind = control.get('type')
        if kind not in ('curve', 'point'):
            result.append(deepcopy(control))
            continue
        origin = control['pos']
        points = control.get('points', []) if kind == 'curve' else []
        xs = [origin + x for x in points[::2]] or [origin]
        ys = points[1::2]
        cuts = sorted({x for m in mappings for x in (m.old_start, m.old_end) if xs[0] < x <= xs[-1]})
        primary = True
        for left, stop in zip([xs[0], *cuts], [*cuts, xs[-1]+1]):
            m = owner(left)
            if m and (m.deleted or m.new_end <= m.new_start):
                continue
            pos = left if cuts else origin
            out = translate_pitch_control(control, project(pos, m)-origin, m.pitch_delta if m else 0)
            if points and (cuts or m and m.new_end-m.new_start != m.old_end-m.old_start):
                right = stop-1
                grid = [left, *(x for x in xs if left < x < right), right]
                pairs = {project(x, m)-out['pos']: float(y) for x, y in zip(grid, np.interp(grid, xs, ys))}
                out['points'] = [v for pair in pairs.items() for v in pair]
            if not primary:
                seed = f"svp:{control.get('id')}:{index}:{left}:{stop}"
                while (key := str(uuid5(NAMESPACE_URL, seed))) in ids:
                    seed += '+'
                ids.add(key)
                out['id'] = key
            primary = False
            result.append(out)
    return result


def encode_automation_patch(group, channel, anchors, *, mode=None, preserve_existing_mode=True, default=None):
    if channel == 'systemPitchDelta':
        raise ValueError('System pitch is read-only')
    params = group.setdefault('parameters', {})
    old = params.get(channel, {})
    target = old.get('mode', 'linear') if old and preserve_existing_mode else mode or old.get('mode', 'linear')
    pairs = [(a.time, a.value) if isinstance(a, SplineAnchor) else a for a in anchors]
    curve = dict(old, mode=target, points=[v for pair in pairs for v in pair])
    if default is not None:
        curve['default'] = default
    params[channel] = curve
    return curve


def encode_pitch_patch(group, anchors=(), *, controls=None, mappings=None, **kwargs):
    if mappings is not None or controls is not None:
        source = group.get('pitchControls', []) if controls is None else controls
        group['pitchControls'] = transform_pitch_controls(source, mappings or ())
        return group['pitchControls']
    return encode_automation_patch(group, 'pitchDelta', anchors, **kwargs)


def _placements(source):
    if 'tracks' not in source:
        source = {'tracks': [{'mainGroup': source}]}
    score = extract_editable_score(source, 'svp')
    return (p for track in score.tracks for p in track.placements)


def decode_automation(source):
    return tuple(c for p in _placements(source) for c in p.curves)


def decode_pitch_controls(source):
    if isinstance(source, list):
        source = {'pitchControls': source}
    return tuple(s for p in _placements(source) for s in p.pitch_segments if s.kind in ('point', 'curve'))


class SvpCurveCodec:
    host = 'svp'
    verification_level = 'estimated'
    decode_automation = decode_curves = staticmethod(decode_automation)
    decode_pitch_controls = staticmethod(decode_pitch_controls)
    encode_automation_patch = staticmethod(encode_automation_patch)
    encode_pitch_patch = staticmethod(encode_pitch_patch)
    translate_pitch_control = staticmethod(translate_pitch_control)
    transform_pitch_controls = staticmethod(transform_pitch_controls)
    validate_round_trip = staticmethod(validate_noop_roundtrip)

    def decode_pitch_segments(self, source):
        return tuple(s for p in _placements(source) for s in p.pitch_segments)

    def evaluate_native(self, segment, times):
        if segment.kind == 'point':
            return np.full(len(times), segment.origin_pitch_cents)
        return segment.origin_pitch_cents + evaluate_anchors(
            segment.anchors, np.asarray(times)-segment.origin_time, mode=segment.interpolation,
            default=np.nan, discontinuity_before=True, discontinuity_after=True)


DEFAULT_REGISTRY = CurveCodecRegistry()
DEFAULT_REGISTRY.register(SvpCurveCodec())
