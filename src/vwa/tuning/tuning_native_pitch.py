"""Viewport rendering of authored pitch controls, independent of write targets."""

from dataclasses import dataclass
import math

import numpy as np

from vwa.tuning.tuning_expression_helpers import _curve_points
from vwa.tuning.tuning_native import at_path
from vwa.tuning.tuning_note_detail import VIBRATO_PATHS


POINT_BUDGET = 128


@dataclass(frozen=True)
class Curve:
    mode: str
    positions: np.ndarray
    values: np.ndarray
    baseline: float = 0.


def _curve(mode, positions, values, baseline=0.):
    return Curve(mode, np.asarray(positions), np.asarray(values, dtype=float), baseline)


def _pairs(values):
    return (list(zip(values[::2], values[1::2])) if isinstance(values, list) and len(values) % 2 == 0
            else [])


def _number(value):
    return type(value) in (int, float) and -2**62 < value < 2**62


def _anchors(pairs, scale=1., *, mode='anchors'):
    points = sorted((x, y * scale) for x, y in pairs if _number(x) and _number(y))
    if not points:
        return None
    xs, ys = zip(*points)
    return _curve(mode, xs, ys)


def extract_native_pitch_segments(data, fmt, **options):
    from vwa.formats.edit_bindings import extract_editable_score
    return tuple(extract_editable_score(data, fmt, **options).pitch_segments.values())


def evaluate_pitch_viewport(segment, start_time, end_time, pixel_width):
    from vwa.tuning.curve_evaluator import project_viewport
    return project_viewport(segment, start_time, end_time, pixel_width)


def has_authored_pitch(data, format, part):
    """Check presence without materializing SVP curves for the renderer."""
    if format != 'svp':
        return bool(_collect(data, format, part))
    params = part.get('parameters')
    param = params.get('pitchDelta') if isinstance(params, dict) else None
    if param is not None:
        try:
            if _curve_points(param, track_index=None, channel='pitchDelta', source='style', collect=False):
                return True
        except ValueError:
            pass
    controls = part.get('pitchControls')
    for item in controls if isinstance(controls, list) else ():
        if not isinstance(item, dict) or not _number(item.get('pos')) or not _number(item.get('pitch')):
            continue
        if item.get('type') == 'point':
            return True
        if item.get('type') == 'curve' and any(_number(x) and _number(y) for x, y in _pairs(item.get('points'))):
            return True
    return False


def _collect(data, format, part):
    if format == 'svp':
        params = part.get('parameters')
        param = params.get('pitchDelta') if isinstance(params, dict) else None
        result = []
        try:
            points = _curve_points(param, track_index=None, channel='pitchDelta', source='style') if param is not None else []
        except ValueError:
            points = []
        if points:
            xs, ys = zip(*points)
            result.append(_curve('linear' if param.get('mode') == 'linear' else 'anchors', xs, ys))
        controls = part.get('pitchControls')
        for item in controls if isinstance(controls, list) else []:
            if not isinstance(item, dict) or not _number(item.get('pos')) or not _number(item.get('pitch')):
                continue
            pos, key = item['pos'], item['pitch']
            if item.get('type') == 'point':
                result.append(_curve('absolute_anchors', [pos], [float(key) * 100.]))
            elif item.get('type') == 'curve':
                pts = sorted((pos + x, key + y) for x, y in _pairs(item.get('points'))
                             if _number(x) and _number(y))
                if pts:
                    xs, ys = zip(*pts)
                    result.append(_curve('absolute_anchors', xs, np.asarray(ys, dtype=float) * 100.))
        return tuple(result)
    if format == 'ustx':
        from vwa.formats.ustx_adapter import _native_curve
        _, points, _ = _native_curve(data, part, 'pitd')
        return (_curve('ustx', points['xs'], points['ys']),) if points and points['xs'] else ()
    if format in ('vpr', 'vprx', 'vsqx'):
        from vwa.formats.vpr_adapter import CONTROLLERS, PBS, PIT, _curve as controller
        from vwa.formats.vocaloid_pitch import PBS_SPEC, PIT_SPEC, step_values

        def _lenient_events(part_dict, ctrl_name):
            _, parsed = controller(part_dict, ctrl_name)
            if parsed is not None:
                return parsed['events']
            # VOCALOID / LibreSVIP files legitimately emit same-tick step resets.
            controls = part_dict.get('controllers') if isinstance(part_dict, dict) else None
            if not isinstance(controls, list):
                return None
            matches = [c for c in controls if isinstance(c, dict) and c.get('name') == ctrl_name]
            if not matches:
                return []
            if len(matches) != 1 or not isinstance(matches[0].get('events'), list):
                return None
            _, low, high = CONTROLLERS[ctrl_name]
            collapsed = []
            for ev in matches[0]['events']:
                if not isinstance(ev, dict) or not isinstance(ev.get('pos'), int) or type(ev.get('value')) is not int:
                    return None
                if ev['pos'] < 0 or not low <= ev['value'] <= high:
                    return None
                if collapsed and ev['pos'] < collapsed[-1]['pos']:
                    return None
                if collapsed and ev['pos'] == collapsed[-1]['pos']:
                    collapsed[-1] = {'pos': ev['pos'], 'value': ev['value']}
                else:
                    collapsed.append({'pos': ev['pos'], 'value': ev['value']})
            return collapsed

        bend_events = _lenient_events(part, PIT)
        sens_events = _lenient_events(part, PBS)
        if not bend_events or sens_events is None:
            return ()
        ticks = np.asarray(sorted({row['pos'] for stream in (bend_events, sens_events) for row in stream}))
        values = step_values(ticks, bend_events, PIT_SPEC[0]) * step_values(ticks, sens_events, PBS_SPEC[0])
        return (_curve('held', ticks, values * (100. / 8192.)),)
    if format == 'acep':
        from vwa.formats.acep_adapter import PITCH_CHANNEL
        params = part.get('parameters')
        if not isinstance(params, dict):
            return ()
        raw_segments = params.get(PITCH_CHANNEL, [])
        if isinstance(raw_segments, dict):
            segments = [raw_segments]
        elif isinstance(raw_segments, list) and raw_segments and not any(isinstance(x, dict) for x in raw_segments):
            segments = [{'type': 'curve', 'points': raw_segments}]
        else:
            segments = raw_segments if isinstance(raw_segments, list) else []

        def _coerce_float(val):
            if val is None or type(val) is bool:
                return np.nan
            if type(val) in (int, float):
                return float(val) if math.isfinite(val) else np.nan
            if isinstance(val, str):
                try:
                    num = float(val.strip())
                except ValueError:
                    return np.nan
                return num if math.isfinite(num) else np.nan
            return np.nan

        voiced = []
        for vrow in params.get('vuv', []) if isinstance(params.get('vuv'), list) else []:
            if (isinstance(vrow, dict) and type(vrow.get('offset')) is int
                    and isinstance(vrow.get('values'), list) and vrow['values']):
                vvals = np.asarray([_coerce_float(x) for x in vrow['values']], dtype=float)
                voiced.append((vrow['offset'], vvals == 0.))

        from vwa.formats.project_convert_compat import _parse_acep_anchor_runs

        vuv_pairs = []
        raw_vuv = params.get('pointsVUV')
        if isinstance(raw_vuv, list) and len(raw_vuv) >= 2:
            if isinstance(raw_vuv[0], (list, tuple)):
                vuv_iter = ((p[0], p[1]) for p in raw_vuv if isinstance(p, (list, tuple)) and len(p) >= 2)
            else:
                vuv_iter = _pairs(raw_vuv)
            for raw_t, raw_v in vuv_iter:
                t_val, v_val = _coerce_float(raw_t), _coerce_float(raw_v)
                if math.isfinite(t_val) and math.isfinite(v_val):
                    vuv_pairs.append((t_val, v_val))
            vuv_pairs.sort(key=lambda pair: pair[0])

        def _is_vuv_muted(tick_val: float) -> bool:
            if not vuv_pairs:
                return False
            # Step-hold lookup on sorted pointsVUV
            lo, hi = 0, len(vuv_pairs) - 1
            idx = -1
            while lo <= hi:
                mid = (lo + hi) // 2
                if vuv_pairs[mid][0] <= tick_val:
                    idx = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            return idx >= 0 and vuv_pairs[idx][1] == 0.0

        result = []
        for row in segments:
            if not isinstance(row, dict):
                continue
            row_type = str(row.get('type') or '').lower()
            has_points = isinstance(row.get('points'), list) and bool(row.get('points'))
            if row_type in ('anchor', 'curve', 'sparse') or (has_points and row_type != 'data'):
                for run in _parse_acep_anchor_runs(row.get('points')):
                    sub: list[tuple[float, float]] = []
                    for t_val, y_val in run:
                        if _is_vuv_muted(t_val):
                            if sub:
                                xs, ys = zip(*sub)
                                result.append(_curve('absolute_anchors', xs, np.asarray(ys, dtype=float) * 100.))
                                sub = []
                        else:
                            sub.append((t_val, y_val))
                    if sub:
                        xs, ys = zip(*sub)
                        result.append(_curve('absolute_anchors', xs, np.asarray(ys, dtype=float) * 100.))
            elif (row_type in ('data', '') and type(row.get('offset')) is int
                  and isinstance(row.get('values'), list) and row['values']):
                start = row['offset']
                values = np.asarray([_coerce_float(x) for x in row['values']], dtype=float) * 100.
                if not np.any(np.isfinite(values)):
                    continue
                end = start + len(values)
                for origin, silent in voiced:
                    a, b = max(start, origin), min(end, origin + len(silent))
                    if a < b:
                        values[a - start:b - start][silent[a - origin:b - origin]] = np.nan
                result.append(_curve('sampled', np.arange(start, end), values))
        return tuple(result)
    from vwa.formats.acep_adapter import _uf_curve
    raw = _uf_curve(part)
    if raw and raw['ticks']:
        values = np.asarray(raw['values'], dtype=float) * 100.
        if raw['isAbsolute']:
            # Zero is a break in LibreSVIP's repeated-tick segments. In other
            # native UFData, numeric zero is an actual absolute key.
            if any(a == b for a, b in zip(raw['ticks'], raw['ticks'][1:])):
                values[values == 0.] = np.nan
            return (_curve('absolute', raw['ticks'], values, baseline=np.nan),)
        return (_curve('held', raw['ticks'], values),)
    return ()


def sample_authored_pitch(curves, positions, key):
    """Evaluate supported native controls without viewport thinning."""
    if any(curve.mode in ('anchors', 'absolute_anchors') for curve in curves):
        return None
    for curve in curves:
        xs, ys = curve.positions, curve.values
        if curve.mode == 'sampled' and not np.all((positions >= xs[0]) & (positions <= xs[-1])):
            continue
        if curve.mode in ('held', 'absolute'):
            owners = np.searchsorted(xs, positions, side='right')
            result = np.full(len(positions), curve.baseline)
            known = owners > 0
            result[known] = ys[owners[known] - 1]
            return result - key * 100. if curve.mode == 'absolute' else result
        if curve.mode == 'ustx':
            from vwa.formats.ustx_adapter import _native_samples
            return _native_samples(np.rint(positions).astype(np.int64), xs, ys)
        return np.interp(positions, xs, ys)
    return None


def sample_conversion_pitch(curves, positions, key):
    """Evaluate all authored pitch curve modes (including SV2 pitchControls & ACEP anchors)
    for format conversion, returning ``(absolute_cents, active_mask)``.
    """
    positions = np.asarray(positions, dtype=float)
    n = len(positions)
    if n == 0 or not curves:
        return np.full(n, np.nan, dtype=float), np.zeros(n, dtype=bool)
    delta = np.zeros(n, dtype=float)
    abs_override = np.full(n, np.nan, dtype=float)
    active = np.zeros(n, dtype=bool)
    for curve in curves:
        xs = np.asarray(curve.positions, dtype=float)
        ys = np.asarray(curve.values, dtype=float)
        if xs.size == 0 or ys.size == 0:
            continue
        if curve.mode in ('absolute_anchors', 'absolute'):
            in_span = (positions >= xs[0]) & (positions <= xs[-1])
            if not np.any(in_span):
                continue
            if curve.mode == 'absolute_anchors':
                vals = np.interp(positions[in_span], xs, ys)
            else:
                owners = np.searchsorted(xs, positions[in_span], side='right')
                vals = np.full(int(np.count_nonzero(in_span)), curve.baseline, dtype=float)
                known = owners > 0
                vals[known] = ys[owners[known] - 1]
            finite = np.isfinite(vals)
            if np.any(finite):
                idx = np.flatnonzero(in_span)[finite]
                abs_override[idx] = vals[finite]
                active[idx] = True
        elif curve.mode in ('linear', 'anchors'):
            in_span = (positions >= xs[0]) & (positions <= xs[-1])
            if not np.any(in_span):
                continue
            vals = np.interp(positions[in_span], xs, ys)
            finite = np.isfinite(vals)
            if np.any(finite):
                idx = np.flatnonzero(in_span)[finite]
                delta[idx] += vals[finite]
                active[idx] |= np.abs(vals[finite]) > 0.5
        elif curve.mode == 'sampled':
            in_span = (positions >= xs[0]) & (positions <= xs[-1])
            if not np.any(in_span):
                continue
            finite_src = np.isfinite(ys)
            if not np.any(finite_src):
                continue
            nearest = np.clip(np.rint(positions[in_span] - xs[0]).astype(np.int64), 0, ys.size - 1)
            vals = ys[nearest]
            finite = np.isfinite(vals)
            if np.any(finite):
                idx = np.flatnonzero(in_span)[finite]
                delta[idx] += vals[finite]
                active[idx] |= np.abs(vals[finite]) > 0.5
        elif curve.mode == 'held':
            owners = np.searchsorted(xs, positions, side='right')
            vals = np.full(n, curve.baseline, dtype=float)
            known = owners > 0
            vals[known] = ys[owners[known] - 1]
            finite = np.isfinite(vals)
            if np.any(finite):
                delta[finite] += vals[finite]
                active[finite] |= np.abs(vals[finite]) > 0.5
        elif curve.mode == 'ustx':
            from vwa.formats.ustx_adapter import _native_samples
            vals = np.asarray(_native_samples(np.rint(positions).astype(np.int64), xs, ys), dtype=float)
            finite = np.isfinite(vals)
            if np.any(finite):
                delta[finite] += vals[finite]
                active[finite] |= np.abs(vals[finite]) > 0.5
    base = np.where(np.isfinite(abs_override), abs_override, float(key) * 100.0)
    abs_cents = base + delta
    valid = active & np.isfinite(abs_cents) & (abs_cents >= 0.0) & (abs_cents <= 12700.0)
    return abs_cents, valid


def tone_pitch_sampler(data, native, parts):
    """Sample only flagged notes in part-local coordinates, once per onset.

    Parts maps score or editor note identities to their native placements.
    VSQX callers supply the projected sequence used by the pitch layer.
    """
    cache = {}

    def sample(note):
        part = parts.get(note['id'])
        if part is None:
            return None
        if part.path not in cache:
            cache[part.path] = _collect(data, native.format, at_path(data, part.path))
        curves = cache[part.path]
        if not curves:
            return None
        place, clock = part.placement, native.clock
        key = note['pitch'] - (place.ref.get('pitchOffset', 0) if native.format == 'svp' else 0)
        start, end = note['start'], note['end']
        span = end - start
        margin = min(.015, span * .08)
        onset_end = start + max(margin, min(.12, span * .4))
        times = [start + margin + (onset_end - start - margin) * i / 8 for i in range(9)]
        times.extend((start + span * .55, start + span * .92))
        positions = [(clock.to_position(t) - place.offset) / clock.step for t in times]
        absolute, valid = sample_conversion_pitch(curves, positions, key)
        cents = np.where(valid, absolute - key * 100., 0.)
        return dict(onset_start_cents=float(cents[0]), onset_min_cents=float(min(cents[:-2])),
                    onset_max_cents=float(max(cents[:-2])), body_cents=float(cents[-2]), tail_cents=float(cents[-1]))

    return sample


def snapshot_tone_sampler(snapshot, track_index):
    layout = snapshot.score.geometry[1]
    parts = {f'{track_index}:{place.key}:{note.index}': layout.native.parts[track_index, place.key]
             for place in layout.tracks[track_index].placements for note in place.notes}
    data = layout.sequence if snapshot.format == 'vsqx' else snapshot.data
    return tone_pitch_sampler(data, layout.native, parts)


def editor_tone_sampler(project):
    snap = getattr(project, 'snapshot', None)
    editor = getattr(project, 'score_editor', None)
    if snap is None or editor is None:
        return None
    layout = snap.score.geometry[1]
    by_path = {part.path: part for part in layout.native.parts.values()}
    parts = {nid: by_path[target.path] for nid, target in editor.targets.items() if target.path in by_path}
    if not parts:
        return None
    data = layout.sequence if snap.format == 'vsqx' else (getattr(project, 'native_preview', None) or snap.data)
    return tone_pitch_sampler(data, layout.native, parts)


def _reduce(xs, ys):
    """Retain boundary values, gaps and both extrema within a visual bucket."""
    if len(xs) <= POINT_BUDGET:
        return xs, ys
    keep = []
    # Bin by time, since multiple samples can occupy the exact same instant.
    span = xs[-1] - xs[0]
    if not span:
        return xs[:POINT_BUDGET], ys[:POINT_BUDGET]
    boundaries = np.searchsorted(xs, np.linspace(xs[0], xs[-1], POINT_BUDGET // 6 + 1))
    boundaries[-1] = len(xs)
    for a, b in zip(boundaries, boundaries[1:]):
        if a == b:
            continue
        chunk = ys[a:b]
        valid = np.flatnonzero(np.isfinite(chunk))
        indices = {a, b - 1}
        if valid.size:
            indices.update((a + int(valid[np.argmin(chunk[valid])]), a + int(valid[np.argmax(chunk[valid])])))
        missing = np.flatnonzero(~np.isfinite(chunk))
        if missing.size:
            indices.update((a + int(missing[0]), a + int(missing[-1])))
        keep.extend(sorted(indices))
    return xs[keep], ys[keep]


def _viewport(curve, first, last, key):
    xs, ys = curve.positions, curve.values
    if curve.mode == 'sampled':
        first, last = max(first, xs[0]), min(last, xs[-1])
    if first > last:
        return (), ()
    a, b = np.searchsorted(xs, [first, last])
    if curve.mode in ('absolute', 'held'):
        # Search the last point at a tick and keep both sides of each jump.
        visible = np.unique(xs[np.searchsorted(xs, first, side='right'):np.searchsorted(xs, last, side='right')])
        owners = np.searchsorted(xs, visible, side='right')
        first_value = np.searchsorted(xs, first, side='right')
        grid = np.r_[first, np.repeat(visible, 2), last]
        indices = np.r_[first_value, np.column_stack((np.searchsorted(xs, visible), owners)).ravel(),
                        owners[-1] if owners.size else first_value]
        values = np.full(indices.shape, curve.baseline)
        known = indices > 0
        values[known] = ys[indices[known] - 1]
        if curve.mode == 'absolute':
            values -= key * 100.
    elif curve.mode in ('anchors', 'absolute_anchors', 'sampled'):
        hi = np.searchsorted(xs, last, side='right')
        values = ys[a:hi]
        if curve.mode == 'absolute_anchors':
            values = values - key * 100.
        return _reduce(xs[a:hi], values)
    else:
        grid = np.unique(np.r_[np.linspace(first, last, POINT_BUDGET), xs[a:b]])
        if curve.mode == 'ustx':
            from vwa.formats.ustx_adapter import _native_samples
            grid = np.unique(np.rint(grid).astype(np.int64))
            grid = grid[(grid >= first) & (grid <= last)]
            values = _native_samples(grid, xs, ys)
        else:
            values = np.interp(grid, xs, ys)
    return _reduce(grid, values)


def _note_controls(format, raw, start, end, clock, patch):
    """Read note-local control geometry. Authored controls remain separate layers."""
    if format in ('svp', 'ustx'):
        detune = patch.get('fine_tune', raw.get('detune' if format == 'svp' else 'tuning', 0))
        if _number(detune) and detune:
            yield _curve('constant', (start, end), (detune, detune)), float
    if format in ('vpr', 'vprx'):
        items = raw.get('directPitches')
        if isinstance(items, list):
            rows = [(item.get('pos'), item.get('value')) for item in items if isinstance(item, dict)]
            if curve := _anchors(rows):
                origin = clock.to_position(start)
                yield curve, lambda local: clock.to_seconds(origin + local * clock.step)
        return
    if format != 'ustx':
        return
    pitch = raw.get('pitch')
    if isinstance(pitch, dict) and isinstance(pitch.get('data'), list):
        rows = [(node.get('x'), node.get('y')) for node in pitch['data'] if isinstance(node, dict)]
        if curve := _anchors(rows, 10.):
            yield curve, lambda ms: start + ms / 1000.
    vib = raw.get('vibrato')
    if not isinstance(vib, dict):
        return
    if patch.keys() & VIBRATO_PATHS.keys():
        vib = {**vib, **{key: patch[field] for field, (_, key) in VIBRATO_PATHS.items() if field in patch}}
    length, period, depth, fade_in, fade_out, shift, drift = (
        vib.get(name, 0) for name in ('length', 'period', 'depth', 'in', 'out', 'shift', 'drift'))
    if (not all(_number(x) for x in (length, period, depth, fade_in, fade_out, shift, drift))
            or not 0 < length <= 100 or not 1 <= period <= 2000 or not 0 < depth <= 1200
            or not 0 <= fade_in <= 100 or not 0 <= fade_out <= 100):
        return
    left, right = clock.to_position(start), clock.to_position(end)
    if right <= left:
        return
    fraction = length / 100.
    x = np.linspace(1. - fraction, 1., POINT_BUDGET)
    local_period = period / ((end - start) * 1000.)
    values = depth * (np.sin(2 * np.pi * ((x - (1. - fraction)) / local_period + shift / 100.)) + drift / 100.)
    if fade_in:
        values *= np.clip((x - (1. - fraction)) / (fraction * fade_in / 100.), 0., 1.)
    if fade_out:
        values *= np.clip((1. - x) / (fraction * fade_out / 100.), 0., 1.)
    yield _curve('vibrato', x, values), lambda fraction: clock.to_seconds(left + (right - left) * fraction)


class NativePitch:
    def __init__(self, native, rows, data, score=None):
        self.native = native
        self.clock = native.clock
        self.parts = {identity: (part, row['note_index']) for identity, row in rows.items()
                      if (part := native.parts.get((row['track_index'], row.get('group_placement', 'main')))) is not None}
        self._data = data
        self._original = None
        self._score = score
        self._followed = None

    @property
    def original(self):
        if self._original is None:
            self._original = self.curves(self._data, {part.path for part, _ in self.parts.values()})
        return self._original

    def curves(self, data, paths, *, cancel=lambda: None):
        result = {}
        for path in sorted(paths):
            cancel()
            if curves := _collect(data, self.native.format, at_path(data, path)):
                result[path] = curves
        return result

    def plot(self, notes, start, end, styled, patches=None, edits=None):
        output = {'original': [], 'style': []}
        patches = patches or {}
        original = self.original
        if self._score and self._score.allow_curve_edits and edits:
            key = tuple(edits)
            if self._followed is None or self._followed[0] != key:
                data, _ = self._score.materialize(self._data, list(edits))
                self._followed = key, self.curves(data, {part.path for part, _ in self.parts.values()})
            original = self._followed[1]
        for note in notes:
            identity = note['id']
            item = self.parts.get(identity)
            if item is None and self._score and (target := self._score.targets.get(identity)):
                item = next(((part, target.path[-1]) for part, _ in self.parts.values()
                             if part.path == target.path[:-2]), None)
            if item is None:
                continue
            part, index = item
            left, right = max(start, note['start']), min(end, note['end'])
            if right <= left:
                continue
            offset, step = part.placement.offset, self.clock.step
            first, last = ((self.clock.to_position(t) - offset) / step for t in (left, right))
            for name, source in (('original', original), ('style', styled)):
                for curve in source.get(part.path, ()):
                    key = note['pitch']
                    if not _number(key):
                        continue
                    # Only SVP group references transpose the note relative to its anchors.
                    if self.native.format == 'svp' and curve.mode == 'absolute_anchors':
                        key -= part.placement.ref.get('pitchOffset', 0)
                    xs, ys = _viewport(curve, first, last, key)
                    points = [[self.clock.to_seconds(offset + step * float(x)), float(y)] if math.isfinite(y) else None
                              for x, y in zip(xs, ys)]
                    if points:
                        output[name].append({'noteId': identity, 'points': points,
                                             'anchors': curve.mode in ('anchors', 'absolute_anchors')})
            if self.native.format == 'vsqx':
                continue
            for curve, to_seconds in _note_controls(self.native.format, part.notes[index],
                                                    note['start'], note['end'], self.clock, patches.get(identity, {})):
                xs, ys = (([left, right], curve.values) if curve.mode == 'constant'
                          else _reduce(curve.positions, curve.values))
                points = []
                for x, y in zip(xs, ys):
                    time = to_seconds(float(x))
                    if start <= time <= end:
                        points.append([time, float(y)])
                if points:
                    output['original'].append({'noteId': identity, 'points': points,
                                               'anchors': curve.mode == 'anchors'})
        return output
