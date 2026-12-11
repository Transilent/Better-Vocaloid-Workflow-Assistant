"""Pure note-owned curve transforms, shared by native writes and live previews.

Ownership is half open: a point at a touching boundary belongs to the next
note. All slices are read from the immutable input before any are written.
"""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass


@dataclass(frozen=True)
class Interval:
    old_start: float
    old_end: float
    new_start: float
    new_end: float
    pitch_delta: float = 0
    deleted: bool = False
    time_shift: float | None = None

    @property
    def shift(self):
        # Edge resizing clips/extends in place; a body move translates time.
        return self.time_shift if self.time_shift is not None else (self.new_start - self.old_start
                if abs((self.new_end - self.new_start) - (self.old_end - self.old_start)) < 1e-7 else 0)


def follow_points(points, mappings, *, default=0, held=False, absolute_scale=0, quantum=1):
    """Move/clip owned slices and add neutral guards, preserving outside data."""
    mappings = tuple(m for m in mappings if m.deleted or m.old_start != m.new_start
                     or m.old_end != m.new_end or m.time_shift or absolute_scale and m.pitch_delta)
    points = sorted((tuple(p) for p in points), key=lambda p: p[0])
    if not points or not mappings:
        return points
    def sample(x):
        i = bisect_right(points, x, key=lambda p: p[0]) - 1
        if i < 0:
            return default
        a, y = points[i]
        if held or i + 1 == len(points) or a == x:
            return y
        b, z = points[i + 1]
        return y + (z - y) * (x - a) / (b - a) if y is not None and z is not None else default

    def inside(x):
        return any(m.old_start <= x < m.old_end or
                   (not m.deleted and m.new_start <= x < m.new_end) for m in mappings)

    writes = {}
    # Preserve interpolation just outside each vacated/destination interval.
    for m in mappings:
        for a, b in ((m.old_start, m.old_end), (m.new_start, m.new_end)):
            for x in (a - quantum, b):
                if x >= 0 and not inside(x):
                    writes.setdefault(x, sample(x))
        writes.setdefault(m.old_start, default)
        writes.setdefault(max(m.old_start, m.old_end - quantum), default)
    for m in mappings:
        if m.deleted:
            continue
        a, b = m.new_start, m.new_end
        if b <= a:
            continue
        shift = m.shift
        left, right = max(m.old_start, a - shift), min(m.old_end, b - shift)
        writes[a] = default
        writes[max(a, b - quantum)] = default
        if right <= left:
            continue
        first = bisect_left(points, left, key=lambda p: p[0])
        last = bisect_left(points, right, key=lambda p: p[0])
        owned = dict(points[first:last])
        owned.setdefault(left, sample(left))
        owned.setdefault(max(left, right - quantum), sample(max(left, right - quantum)))
        for x, y in owned.items():
            writes[x + shift] = y + m.pitch_delta * absolute_scale if y is not None else default
        if left + shift > a:
            writes[max(a, left + shift - quantum)] = default
        if right + shift < b:
            writes[right + shift] = default
    # Replace only affected spans. Long, untouched song tails retain their point
    # objects; dragging one note does not walk every point for every mapping.
    windows = []
    for a, b in sorted((a - quantum, b) for m in mappings
                       for a, b in ((m.old_start, m.old_end), (m.new_start, m.new_end))):
        if windows and a <= windows[-1][1]:
            windows[-1] = windows[-1][0], max(windows[-1][1], b)
        else:
            windows.append((a, b))
    changes = sorted(writes.items())
    output = points.copy()
    for a, b in reversed(windows):
        first = bisect_left(output, a, key=lambda p: p[0])
        last = bisect_right(output, b, key=lambda p: p[0])
        local = {x: y for x, y in output[first:last] if not inside(x)}
        lo = bisect_left(changes, a, key=lambda p: p[0])
        hi = bisect_right(changes, b, key=lambda p: p[0])
        local.update(changes[lo:hi])
        output[first:last] = sorted(local.items())
    return output


def follow_native_group(group, format, mappings):
    """Transform supported parameter lanes on an already copied native group."""
    mappings = tuple(mappings)
    if not mappings:
        return
    if format == 'svp':
        for channel, curve in (group.get('parameters') or {}).items():
            if not isinstance(curve, dict) or not curve.get('points'):
                continue
            values = curve['points']
            default = curve.get('default', 1 if channel == 'vibratoEnv' else 0)
            pairs = follow_points(zip(values[::2], values[1::2]), mappings, default=default)
            curve['points'] = [v for pair in pairs for v in pair]
        controls = group.get('pitchControls')
        if isinstance(controls, list):
            points, others = [], []
            for control in controls:
                if control.get('type') == 'point':
                    points.append((control['pos'], control['pitch']))
                elif control.get('type') == 'curve':
                    values = control.get('points', [])
                    points.extend((control['pos'] + x, control['pitch'] + y)
                                  for x, y in zip(values[::2], values[1::2]))
                else:
                    others.append(control)
            # PitchControls are absolute MIDI keys, rather than cents.
            mapped = follow_points(points, mappings, default=None, absolute_scale=1)
            group['pitchControls'] = others + [
                {'type': 'point', 'pos': x, 'pitch': y} for x, y in mapped if y is not None]
    elif format == 'ustx':
        for curve in group.get('curves', ()):
            default = curve.get('default', 100 if curve.get('abbr') in ('voic', 'velc') else 0)
            pairs = follow_points(zip(curve.get('xs', ()), curve.get('ys', ())), mappings, default=default)
            curve['xs'], curve['ys'] = [round(x) for x, _ in pairs], [round(y) for _, y in pairs]
    elif format in ('vpr', 'vprx', 'vsqx'):
        from vwa.formats.vpr_adapter import CONTROLLERS
        for curve in group.get('controllers', ()):
            if curve.get('name') not in CONTROLLERS:
                continue
            default = CONTROLLERS[curve['name']][0]
            pairs = follow_points(((p['pos'], p['value']) for p in curve.get('events', ())),
                                  mappings, default=default, held=True)
            curve['events'] = [{'pos': round(x), 'value': round(y)} for x, y in pairs]
    elif format == 'acep':
        for channel, segments in (group.get('parameters') or {}).items():
            if not isinstance(segments, list) or not segments:
                continue
            points = []
            for segment in segments:
                if segment.get('type') == 'anchor':
                    values = segment.get('points', ())
                    points.extend(zip(values[::2], values[1::2]))
                elif 'offset' in segment and 'values' in segment:
                    points.extend((segment['offset'] + i, y) for i, y in enumerate(segment['values']))
            if not points:
                continue
            default = 0 if channel in ('pitchDelta', 'falsetto', 'gender') else 1
            pairs = follow_points(points, mappings, default=default)
            if all(s.get('type') == 'anchor' for s in segments):
                group['parameters'][channel] = [{**segments[0], 'points': [v for pair in pairs for v in pair]}]
            else:
                # Preserve sparse gaps; do not allocate a song-sized sample array.
                output, chunk, previous = [], None, None
                template = next(s for s in segments if 'values' in s)
                for x, y in pairs:
                    x = round(x)
                    if previous is None or x != previous + 1:
                        chunk = {**template, 'offset': x, 'values': []}
                        output.append(chunk)
                    chunk['values'].append(y)
                    previous = x
                group['parameters'][channel] = output
    elif format == 'ufdata' and (curve := group.get('pitch')):
        pairs = follow_points(zip(curve['ticks'], curve['values']), mappings,
                              default=None if curve.get('isAbsolute') else 0,
                              held=True, absolute_scale=1 if curve.get('isAbsolute') else 0)
        curve['ticks'], curve['values'] = [round(x) for x, _ in pairs], [y for _, y in pairs]


def note_transforms(before, after):
    """Return seconds-based mappings for the notes changed in a UI projection."""
    result = {}
    for identity, old in before.items():
        new = after.get(identity)
        if new is None:
            result[identity] = Interval(old['start'], old['end'], old['start'], old['end'], deleted=True)
        elif any(old[k] != new[k] for k in ('start', 'end', 'pitch')):
            result[identity] = Interval(old['start'], old['end'], new['start'], new['end'],
                                        new['pitch'] - old['pitch'])
    return result


def follow_plot(plot, transforms, *, absolute=False):
    """Transform note-indexed preview rows without touching the input cache."""
    output = {}
    for key, rows in plot.items():
        output[key] = []
        for row in rows:
            m = transforms.get(row.get('noteId'))
            if m is None:
                output[key].append(row)
            elif not m.deleted:
                points = row.get('points') or []
                # Keep breaks in the renderer. Never bridge a discontinuity.
                result, chunk = [], []
                for point in [*points, None]:
                    if point is not None:
                        chunk.append(point)
                    elif chunk:
                        moved = follow_points(chunk, [m], quantum=1e-7, absolute_scale=1 if absolute else 0)
                        result.extend([[x, y] for x, y in moved if m.new_start <= x <= m.new_end])
                        result.append(None)
                        chunk = []
                output[key].append({**row, 'points': result[:-1]})
    return output


def follow_expression(expression, transforms):
    """Transform one active track's continuous expression preview."""
    result = {}
    for channel, segments in expression.items():
        points = [p for segment in segments for p in segment if p is not None]
        result[channel] = [follow_points(points, transforms.values(), quantum=1e-7)] if points else []
    return result
