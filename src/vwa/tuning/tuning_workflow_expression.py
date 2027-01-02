"""Studio expression curve inspection, blending, gesture compaction, and native curve painting."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
import copy
from dataclasses import asdict
import logging
import math

from vwa.formats.project_io import score_layout

_LOG = logging.getLogger(__name__)

EXPRESSION_CHANNELS = ('loudness', 'tension', 'breathiness')
_USTX_EXPRESSION = {
    'loudness': ('dyn', -240, 120), 'tension': ('tenc', -100, 100),
    'breathiness': ('brec', -100, 100), 'voicing': ('voic', 0, 100),
}
_USTX_EXPRESSION_META = {
    'loudness': ('dynamics (curve)', 'dyn', -240, 120),
    'tension': ('tension (curve)', 'tenc', -100, 100),
    'breathiness': ('breathiness (curve)', 'brec', -100, 100),
    'voicing': ('voicing (curve)', 'voic', 0, 100),
}
_VPR_EXPRESSION = {
    'loudness': (('dynamics', 'DYN'), 'dynamics', 64, 64.0, 0, 127),
    'breathiness': (('breathiness', 'BRE'), 'breathiness', 0, 127.0, 0, 127),
}
_ACEP_EXPRESSION = {
    'loudness': ('energy', 1.0, 0.0, 2.0),
    'tension': ('tension', 1.0, 0.7, 1.5),
    'breathiness': ('breathiness', 1.0, 0.2, 2.5),
}


def _interp_gesture_points(points, t):
    if t <= points[0][0]:
        return points[0][1]
    if t >= points[-1][0]:
        return points[-1][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= t <= x1:
            if x1 == x0:
                return y1
            return y0 + (y1 - y0) * (t - x0) / (x1 - x0)
    return points[-1][1]


def _simplify_gesture_points(points, tol):
    if len(points) <= 2:
        return points
    keep = {0, len(points) - 1}
    stack = [(0, len(points) - 1)]
    while stack:
        lo, hi = stack.pop()
        if hi - lo < 2:
            continue
        x0, y0 = points[lo]
        x1, y1 = points[hi]
        dx = x1 - x0
        best_idx = -1
        best_err = tol
        for i in range(lo + 1, hi):
            px, py = points[i]
            est = y0 if dx == 0 else y0 + (y1 - y0) * (px - x0) / dx
            err = abs(py - est)
            if err > best_err:
                best_err = err
                best_idx = i
        if best_idx != -1:
            keep.add(best_idx)
            stack.append((lo, best_idx))
            stack.append((best_idx, hi))
    return [points[i] for i in sorted(keep)]


def _compact_expression_gestures(rows):
    """Compact overlapping/redundant gestures per (track, channel), preserving latest painted values."""
    by_lane = {}
    lane_order = []
    for row in rows:
        key = (row['track'], row['channel'])
        if key not in by_lane:
            by_lane[key] = []
            lane_order.append(key)
        by_lane[key].append(row)

    compacted = []
    for track, channel in lane_order:
        segments = []  # list of (tool, [[t, y], ...]) sorted by start time
        for row in by_lane[(track, channel)]:
            tool = row['tool']
            dedup = {}
            for pt in row['points']:
                dedup[float(pt[0])] = float(pt[1])
            pts = [[t, y] for t, y in sorted(dedup.items())]
            lo, hi = pts[0][0], pts[-1][0]
            if tool == 'erase' and len(pts) > 2:
                pts = [[lo, 0.0], [hi, 0.0]]
            next_segments = []
            for seg_tool, seg_pts in segments:
                s_lo, s_hi = seg_pts[0][0], seg_pts[-1][0]
                if s_hi < lo or s_lo > hi:
                    next_segments.append((seg_tool, seg_pts))
                    continue
                if s_lo < lo:
                    left = [p for p in seg_pts if p[0] < lo]
                    eps = min(1e-4, (lo - (left[-1][0] if left else s_lo)) * 0.5)
                    if eps > 0:
                        left.append([lo - eps, _interp_gesture_points(seg_pts, lo)])
                    if left:
                        if seg_tool == 'erase' and len(left) > 2:
                            left = [[left[0][0], 0.0], [left[-1][0], 0.0]]
                        next_segments.append((seg_tool, left))
                if s_hi > hi:
                    right = [p for p in seg_pts if p[0] > hi]
                    eps = min(1e-4, ((right[0][0] if right else s_hi) - hi) * 0.5)
                    if eps > 0:
                        right.insert(0, [hi + eps, _interp_gesture_points(seg_pts, hi)])
                    if right:
                        if seg_tool == 'erase' and len(right) > 2:
                            right = [[right[0][0], 0.0], [right[-1][0], 0.0]]
                        next_segments.append((seg_tool, right))
            next_segments.append((tool, pts))
            next_segments.sort(key=lambda item: (item[1][0][0], item[1][-1][0]))
            segments = next_segments
        for tool, pts in segments:
            if tool == 'draw' and len(pts) > 512:
                pts = _simplify_gesture_points(pts, 0.005)
            if len(pts) <= 512:
                compacted.append({'track': track, 'channel': channel, 'tool': tool, 'points': pts})
            else:
                for start_i in range(0, len(pts), 511):
                    chunk = pts[start_i:start_i + 512]
                    if chunk:
                        compacted.append({'track': track, 'channel': channel, 'tool': tool, 'points': chunk})

    if sum(len(row['points']) for row in compacted) > 12000:
        for tol in (0.005, 0.015, 0.03):
            for row in compacted:
                if row['tool'] == 'draw' and len(row['points']) > 2:
                    row['points'] = _simplify_gesture_points(row['points'], tol)
            if sum(len(row['points']) for row in compacted) <= 12000:
                break
    return compacted


def normalize_expression_gestures(rows):
    if not isinstance(rows, list):
        raise ValueError('无法读取手绘曲线。')
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'track', 'channel', 'tool', 'points'}
                or type(row['track']) is not int or row['track'] < 0
                or row['channel'] not in EXPRESSION_CHANNELS or row['tool'] not in ('draw', 'erase')
                or not isinstance(row['points'], list) or not 1 <= len(row['points']) <= 512):
            raise ValueError('无法读取手绘曲线。')
        if any(not isinstance(point, list) or len(point) != 2
               or any(type(v) not in (int, float) or not math.isfinite(v) for v in point)
               or abs(point[0]) > 86400 or not -1 <= point[1] <= 1 for point in row['points']):
            raise ValueError('手绘曲线的位置或幅度无效。')
    if len(rows) > 256 or sum(len(row['points']) for row in rows) > 12000:
        return _compact_expression_gestures(rows)
    return copy.deepcopy(rows)


def _acep_to_norm(value, neutral, low, high):
    if value >= neutral:
        return max(-1.0, min(1.0, (value - neutral) / (high - neutral)))
    return max(-1.0, min(1.0, (value - neutral) / (neutral - low)))


def _norm_to_acep(norm, neutral, low, high):
    if norm >= 0.0:
        return round(min(high, neutral + norm * (high - neutral)), 6)
    return round(max(low, neutral + norm * (neutral - low)), 6)


def _acep_curve_from_segments(segments, neutral, low, high):
    pts = []
    for row in segments or ():
        if not isinstance(row, dict) or row.get('type', 'data') != 'data':
            continue
        offset = int(row.get('offset', 0))
        values = row.get('values') or ()
        stride = max(1, len(values) // 512)
        for i, val in enumerate(values):
            if val is None:
                continue
            if i == 0 or i == len(values) - 1 or i % stride == 0:
                pts.extend((offset + i, _acep_to_norm(float(val), neutral, low, high)))
    return {'default': 0.0, 'points': pts}


def _paint_acep_curve_segments(original_segments, gestures, channel, clock, part_pos, part_end):
    import numpy as np

    _, neutral, low, high = _ACEP_EXPRESSION[channel]
    anchors = [copy.deepcopy(row) for row in (original_segments or ())
               if isinstance(row, dict) and row.get('type', 'data') != 'data']
    orig_map = {}
    for row in original_segments or ():
        if isinstance(row, dict) and row.get('type', 'data') == 'data':
            off = int(row.get('offset', 0))
            for i, val in enumerate(row.get('values') or ()):
                if val is not None:
                    orig_map[off + i] = float(val)
    cur_map = dict(orig_map)
    for row in gestures:
        samples = sorted({
            round((clock.to_position(time) - part_pos * clock.step) / clock.step): float(value)
            for time, value in row['points']
        }.items())
        if not samples:
            continue
        left = max(0, samples[0][0])
        right = min(part_end, samples[-1][0])
        if left > right:
            continue
        if row['tool'] == 'erase':
            for tick in range(left, right + 1):
                if tick in orig_map:
                    cur_map[tick] = orig_map[tick]
                else:
                    cur_map.pop(tick, None)
        else:
            xs = np.asarray([p[0] for p in samples], dtype=float)
            ys = np.asarray([p[1] for p in samples], dtype=float)
            grid = np.arange(left, right + 1, dtype=int)
            interp = np.interp(grid, xs, ys)
            for tick, y in zip(grid.tolist(), interp.tolist()):
                cur_map[tick] = _norm_to_acep(y, neutral, low, high)
    if cur_map == orig_map:
        return None
    data_rows = []
    sorted_ticks = sorted(cur_map)
    if sorted_ticks:
        run_start = sorted_ticks[0]
        run_vals = [cur_map[run_start]]
        prev_tick = run_start
        for tick in sorted_ticks[1:]:
            if tick == prev_tick + 1:
                run_vals.append(cur_map[tick])
            else:
                data_rows.append({'type': 'data', 'offset': run_start, 'values': run_vals})
                run_start = tick
                run_vals = [cur_map[tick]]
            prev_tick = tick
        data_rows.append({'type': 'data', 'offset': run_start, 'values': run_vals})
    return anchors + data_rows


def _ustx_expression(data, part, channel, *, ensure=False):
    from vwa.formats.ustx_adapter import _native_curve

    abbr, low, high = _USTX_EXPRESSION[channel]
    expressions = data.get('expressions')
    if channel != 'loudness' and (not isinstance(expressions, dict) or abbr not in expressions):
        if not ensure:
            return None, None
        if not isinstance(expressions, dict):
            expressions = {}
            data['expressions'] = expressions
        name, _, lo, hi = _USTX_EXPRESSION_META[channel]
        expressions[abbr] = {
            'name': name, 'abbr': abbr, 'type': 'Curve',
            'min': lo, 'max': hi, 'default_value': 0, 'is_flag': False, 'flag': '',
        }
    index, curve, reason = _native_curve(data, part, abbr, limits=(low, high))
    return index, curve if not reason else None


def _vpr_controller_entry(part, channel):
    aliases, canonical, default_val, scale, low, high = _VPR_EXPRESSION[channel]
    controllers = part.get('controllers') or []
    for idx, entry in enumerate(controllers):
        if isinstance(entry, dict) and entry.get('name') in aliases:
            return idx, entry, canonical, default_val, scale, low, high
    return None, None, canonical, default_val, scale, low, high


def _vpr_curve_from_events(events, default_val, scale):
    return {
        'default': 0.0,
        'points': [
            value
            for row in (events or ())
            if isinstance(row, dict) and 'pos' in row and 'value' in row
            for value in (row['pos'], max(-1.0, min(1.0, (row['value'] - default_val) / scale)))
        ],
    }


def _expression_parts(data, format):
    layout = score_layout(data, format)[1]
    if format == 'svp':
        for track in layout.tracks:
            for part in track.placements:
                if part.protection is None:
                    yield track.index, part.offset, part.group.get('parameters') or {}, layout.clock
    elif format == 'ustx':
        for part in data.get('voice_parts', []):
            yield part['track_no'], part.get('position', 0) * layout.clock.step, {
                name: _ustx_expression(data, part, name)[1] for name in _USTX_EXPRESSION
            }, layout.clock
    elif format in ('vpr', 'vprx', 'vsqx'):
        # Native channel protection and archive media stay with the adapter.
        seq = layout.sequence if format == 'vsqx' else data
        for track_index, track in enumerate(seq.get('tracks', [])):
            for part in track.get('parts', ()):
                curves = {}
                for channel in _VPR_EXPRESSION:
                    _, entry, _, default_val, scale, _, _ = _vpr_controller_entry(part, channel)
                    events = (entry or {}).get('events') or []
                    if events:
                        curves[channel] = _vpr_curve_from_events(events, default_val, scale)
                if curves:
                    yield track_index, part.get('pos', 0) * layout.clock.step, curves, layout.clock
    elif format == 'acep':
        project_doc = data.get('project') if isinstance(data.get('project'), dict) else data
        for track_index, track in enumerate(project_doc.get('tracks', [])):
            if not isinstance(track, dict) or track.get('type') == 'audio':
                continue
            for part in track.get('patterns', ()):
                params = part.get('parameters') or {}
                curves = {}
                for channel, (ace_name, neutral, low, high) in _ACEP_EXPRESSION.items():
                    segs = params.get(ace_name)
                    if segs:
                        curve = _acep_curve_from_segments(segs, neutral, low, high)
                        if curve['points']:
                            curves[channel] = curve
                if curves:
                    yield track_index, int(part.get('pos', 0)) * layout.clock.step, curves, layout.clock


def _expression_points(curve, format, channel):
    if format == 'ustx':
        return zip(curve.get('xs', ()), (value / 100. for value in curve.get('ys', ())))
    points = curve.get('points', ())
    scale = 12. if channel == 'loudness' and format == 'svp' else 1.
    return ((x, y / scale) for x, y in zip(points[::2], points[1::2]))


def studio_expression(data, format, track_index):
    result = {name: [] for name in EXPRESSION_CHANNELS}
    for index, offset, curves, clock in _expression_parts(data, format):
        if index != track_index:
            continue
        for name, rows in result.items():
            curve = curves.get(name)
            if isinstance(curve, dict):
                rows.append([[clock.to_seconds(offset + clock.step * x), y]
                             for x, y in _expression_points(curve, format, name)])
    return result


def studio_blend_amounts(options, amounts):
    if options and options.get('expression_mode') == 'reference':
        # The reference mapper already uses the loudness slider as its strength.
        return {**amounts, 'loudness': 1.}
    return {**amounts, 'voicing': 1.}


def blend_studio_expression(original, output, format, amounts):
    """Scale only generated changes. Untouched native and shared groups remain intact."""
    if format == 'acep' and original != output:
        from vwa.formats.acep_adapter import blend_reference_expression
        return blend_reference_expression(original, output, amounts)
    if format not in ('svp', 'ustx') or original == output:
        return output
    result = copy.deepcopy(output)
    for before, after in zip(_expression_parts(original, format), _expression_parts(result, format)):
        if before[:2] != after[:2]:
            continue
        for name in (*EXPRESSION_CHANNELS, 'voicing'):
            amount = amounts.get(name, 1.)
            curve = after[2].get(name)
            base = before[2].get(name) or {}
            if amount == 1 or not isinstance(curve, dict) or curve == base:
                continue
            if format == 'ustx':
                positions, values = curve.get('xs', []), curve.get('ys', [])
                bx, by = base.get('xs', []), base.get('ys', [])
            else:
                points = curve.get('points', [])
                positions, values = points[::2], points[1::2]
                original_points = base.get('points', [])
                bx, by = original_points[::2], original_points[1::2]
            mix = []
            default = base.get('default', 100 if format == 'ustx' and name == 'voicing' else 0)
            for x, value in zip(positions, values):
                pos = bisect_right(bx, x)
                if not bx or (format == 'ustx' and (x < bx[0] or x > bx[-1])):
                    old = default
                elif pos == 0 or pos == len(bx):
                    old = by[0 if pos == 0 else -1]
                else:
                    fraction = (x - bx[pos - 1]) / (bx[pos] - bx[pos - 1])
                    old = by[pos - 1] + (by[pos] - by[pos - 1]) * fraction
                mix.append(old + (value - old) * amount)
            if format == 'ustx':
                curve['ys'] = [round(value) for value in mix]
            else:
                curve['points'] = [item for point in zip(positions, mix) for item in point]
    return result


def _curve_sample(knots, x, default, *, flat):
    i = bisect_left(knots, (x, -math.inf))
    if i < len(knots) and knots[i][0] == x:
        return knots[i][1]
    if not knots or (not flat and i in (0, len(knots))):
        return default
    if i == 0 or i == len(knots):
        return knots[0 if i == 0 else -1][1]
    left, right = knots[i - 1], knots[i]
    return left[1] + (right[1] - left[1]) * (x - left[0]) / (right[0] - left[0])


def _paint_native_curve(curve, gestures, channel, format, clock, offset, start, end, *, receipts=None):
    if format == 'svp':
        from vwa.formats.edit_ir import SplineAnchor
        from vwa.tuning.curve_edit_engine import CurveEditEngine
        from vwa.tuning.curve_evaluator import evaluate_anchors

        lane = copy.deepcopy(curve)
        raw = curve.get('points', [])
        original = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(zip(raw[::2], raw[1::2]))]
        scale = 12 if channel == 'loudness' else 1
        for row in gestures:
            samples = sorted({round((clock.to_position(time) - offset) / clock.step): y * scale
                              for time, y in row['points']}.items())
            left = max(start, samples[0][0]) if samples else start
            right = min(end, samples[-1][0]) if samples else start - 1
            if row['tool'] == 'erase':
                grid = sorted({left, right, *(a.time for a in original if left <= a.time <= right)})
                values = evaluate_anchors(original, grid, mode=curve.get('mode', 'linear'),
                                          default=curve.get('default', float(channel == 'voicing')))
                samples = list(zip(grid, values.tolist())) if lane != curve and left <= right else []
            elif left <= right:
                clip = {x: y for x, y in samples if left <= x <= right}
                for x in (left, right):
                    clip.setdefault(x, _curve_sample(samples, x, 0, flat=True))
                samples = sorted(clip.items())
            receipt = CurveEditEngine.patch_region(lane, left, right + 1, channel=channel, samples=samples)
            if receipts is not None:
                receipts.append(asdict(receipt))
            elif receipt.status != 'applied':
                _LOG.warning('SVP gesture: %s', receipt)
        return lane if lane != curve else curve
    points = sorted(_expression_points(curve, format, channel))
    original = points
    flat = format == 'svp'
    default = curve.get('default', 0) / (12 if channel == 'loudness' and flat else 1)
    for row in gestures:
        sample = sorted({round((clock.to_position(time) - offset) / clock.step): value
                         for time, value in row['points']}.items())
        left, right = max(start, sample[0][0]), min(end, sample[-1][0])
        if left > right or (row['tool'] == 'erase' and points == original):
            continue
        source = original if row['tool'] == 'erase' else sample
        clip = {x: y for x, y in source if left <= x <= right}
        for x in (left, right):
            clip.setdefault(x, _curve_sample(source, x, default, flat=flat or source is sample))
        result = {x: y for x, y in points if x < left or x > right}
        for x in (left - 1, right + 1):
            result.setdefault(x, _curve_sample(points, x, default, flat=flat))
        result.update(clip)
        points = sorted(result.items())
    if points == original:
        return curve
    if format == 'ustx':
        _, low, high = _USTX_EXPRESSION[channel]
        return {**curve, 'xs': [x for x, _ in points],
                'ys': [max(low, min(high, round(y * 100))) for _, y in points]}
    scale = 12 if channel == 'loudness' else 1
    return {**curve, 'points': [v for x, y in points for v in (x, y * scale)]}


def paint_studio_expression(data, format, gestures, *, receipts=None):
    """Overlay manual gestures on the finished curve, keeping original data outside the stroke."""
    if not gestures:
        return data
    if format not in ('svp', 'ustx', 'vpr', 'vprx', 'vsqx', 'acep'):
        raise ValueError('这种工程格式的参数曲线只能查看。')
    if format == 'acep' and data.get('container') == 'acep2':
        from vwa.formats.acep_adapter import ACE_READ_ONLY
        raise ValueError(ACE_READ_ONLY)
    result = copy.deepcopy(data)
    layout = score_layout(result, format)[1]
    by_track = {}
    for row in gestures:
        by_track.setdefault(row['track'], {}).setdefault(row['channel'], []).append(row)
    if format == 'svp':
        for index, channels in by_track.items():
            placements = layout.tracks[index].placements if 0 <= index < len(layout.tracks) else []
            for part in placements or [None]:
                for channel, rows in channels.items():
                    if not part or part.protection or not part.notes:
                        record = dict(status='skipped', reason='protected_or_missing_placement',
                                      track=index, channel=channel, gestures=len(rows))
                        if receipts is None:
                            _LOG.warning('SVP gesture: %s', record)
                        else:
                            receipts.append(record)
                        continue
                    note_max = max(note.end - part.offset for note in part.notes)
                    abs_begin = part.ref.get('blickAbsoluteBegin', 0)
                    abs_end = part.ref.get('blickAbsoluteEnd', -1)
                    local_start = max(0, abs_begin - part.offset) if abs_begin > 0 else 0
                    local_end = min(note_max, abs_end - part.offset) if abs_end != -1 else note_max
                    if local_end <= local_start:
                        record = dict(status='skipped', reason='empty_trimmed_window',
                                      track=index, channel=channel, gestures=len(rows))
                        if receipts is not None:
                            receipts.append(record)
                        continue
                    curves = part.group.get('parameters') or {}
                    curve = curves.get(channel, {'mode': 'linear', 'points': []})
                    painted = _paint_native_curve(curve, rows, channel, format, layout.clock, part.offset,
                                                  local_start, local_end, receipts=receipts)
                    if painted is not curve:
                        part.group['parameters'] = {**curves, channel: painted}
    elif format == 'ustx':
        for part in result.get('voice_parts', []):
            for channel, rows in by_track.get(part['track_no'], {}).items():
                index, curve = _ustx_expression(result, part, channel, ensure=True)
                if curve is None:
                    continue
                end = max((note['position'] + note['duration'] for note in part.get('notes', ())), default=0)
                if end <= 0:
                    continue
                painted = _paint_native_curve(curve, rows, channel, format, layout.clock,
                                              part.get('position', 0) * layout.clock.step, 0, end)
                if painted is not curve:
                    curves = part.setdefault('curves', [])
                    if index is None:
                        curves.append(painted)
                    else:
                        curves[index] = painted
    elif format == 'acep':
        from vwa.formats.acep_adapter import _ace_curve
        project_doc = result.get('project') if isinstance(result.get('project'), dict) else result
        for track_index, track in enumerate(project_doc.get('tracks', [])):
            channel_rows = by_track.get(track_index, {})
            if not channel_rows or not isinstance(track, dict) or track.get('type') == 'audio':
                continue
            for part in track.get('patterns', ()):
                notes = part.get('notes') or []
                if not notes:
                    continue
                part_pos = int(part.get('pos', 0))
                part_end = max((int(n.get('pos', 0)) + int(n.get('dur', 0)) for n in notes), default=0)
                if part_end <= 0:
                    continue
                for channel, rows in channel_rows.items():
                    if channel not in _ACEP_EXPRESSION:
                        continue
                    ace_name = _ACEP_EXPRESSION[channel][0]
                    existing = _ace_curve(part, ace_name)
                    if existing is None:
                        continue
                    updated_segs = _paint_acep_curve_segments(existing, rows, channel, layout.clock, part_pos, part_end)
                    if updated_segs is not None:
                        part.setdefault('parameters', {})[ace_name] = updated_segs
    elif format == 'vsqx':
        from vwa.formats.vsqx_adapter import merge_sequence, verify_sequence
        original_seq = layout.sequence
        updated_seq = copy.deepcopy(original_seq)
        changed = False
        for track_index, track in enumerate(updated_seq.get('tracks', [])):
            channel_rows = by_track.get(track_index, {})
            if not channel_rows:
                continue
            for part in track.get('parts', ()):
                notes = part.get('notes') or []
                if not notes:
                    continue
                part_pos = int(part.get('pos', 0))
                note_end = max((int(n.get('pos', 0)) + int(n.get('duration', 0)) for n in notes), default=0)
                part_end = min(int(part.get('duration', note_end)), note_end) if part.get('duration') else note_end
                if part_end <= 0:
                    continue
                for channel, rows in channel_rows.items():
                    if channel not in _VPR_EXPRESSION:
                        continue
                    idx, entry, canonical, default_val, scale, low, high = _vpr_controller_entry(part, channel)
                    curve = _vpr_curve_from_events((entry or {}).get('events') or [], default_val, scale)
                    painted = _paint_native_curve(curve, rows, channel, format, layout.clock,
                                                  part_pos * layout.clock.step, 0, part_end)
                    if painted is not curve:
                        pts = painted.get('points', ())
                        new_events = [
                            {'pos': int(round(x)), 'value': max(low, min(high, int(round(default_val + y * scale))))}
                            for x, y in zip(pts[::2], pts[1::2])
                        ]
                        controllers = part.setdefault('controllers', [])
                        if idx is None:
                            controllers.append({'name': canonical, 'events': new_events})
                        else:
                            controllers[idx] = {**controllers[idx], 'events': new_events}
                        changed = True
        if changed:
            merged = merge_sequence(result, original_seq, updated_seq, remove_missing_controls=True)
            verify_sequence(merged, updated_seq)
            result = merged
    else:
        for track_index, track in enumerate(result.get('tracks', [])):
            channel_rows = by_track.get(track_index, {})
            if not channel_rows:
                continue
            for part in track.get('parts', ()):
                notes = part.get('notes') or []
                if not notes:
                    continue
                part_pos = int(part.get('pos', 0))
                part_end = max((int(n.get('pos', 0)) + int(n.get('duration', 0)) for n in notes), default=0)
                if part_end <= 0:
                    continue
                for channel, rows in channel_rows.items():
                    if channel not in _VPR_EXPRESSION:
                        continue
                    idx, entry, canonical, default_val, scale, low, high = _vpr_controller_entry(part, channel)
                    curve = _vpr_curve_from_events((entry or {}).get('events') or [], default_val, scale)
                    painted = _paint_native_curve(curve, rows, channel, format, layout.clock,
                                                  part_pos * layout.clock.step, 0, part_end)
                    if painted is not curve:
                        pts = painted.get('points', ())
                        new_events = [
                            {'pos': int(round(x)), 'value': max(low, min(high, int(round(default_val + y * scale))))}
                            for x, y in zip(pts[::2], pts[1::2])
                        ]
                        controllers = part.setdefault('controllers', [])
                        if idx is None:
                            controllers.append({'name': canonical, 'events': new_events})
                        else:
                            controllers[idx] = {**controllers[idx], 'events': new_events}
    return result
