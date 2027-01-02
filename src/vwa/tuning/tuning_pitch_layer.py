"""A note-anchored manual pitch layer over the original native performance."""
from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import dataclass, replace
from itertools import groupby
import json
import math
import re
from types import SimpleNamespace

import numpy as np

from vwa.tuning.tuning_expression_helpers import _curve_points
from vwa.tuning.tuning_clock import SV_QUARTER
from vwa.tuning.tuning_expression_helpers import singing_lyric as _singing_lyric
from vwa.tuning.tuning_native import at_path as _get
from vwa.tuning.tuning_native_pitch import NativePitch
from vwa.tuning.tuning_score_edits import DIRECT_FORMATS, FORMATS, VOCALOID_FORMATS, native_group_path


LEGACY_MAX_CENTS = 200
MAX_CENTS = 1200
TICK_FORMATS = VOCALOID_FORMATS | frozenset(('acep', 'ufdata'))
MAX_POINTS = 16_384
MAX_BYTES = 224 * 1024
MIN_STROKE_SECONDS = .004
EDGE_SECONDS = .004
from vwa.tuning.tuning_pitch_math import CAPACITY, PROTECTED, mix_pitch_samples

UNSUPPORTED = '此工程格式暂不支持手绘音高。'
SHORT = '音符太短，无法留出手绘过渡。'
SPAN = '请在一个演唱音符内画出一段音高。'
BOUNDS = '手绘范围超出当前音符，请先擦除相关笔触。'


def normalize_strokes(rows):
    return _normalize_strokes(rows)[0]


def _normalize_strokes(rows, known_sizes=None):
    if not isinstance(rows, list) or len(rows) > 1024:
        raise ValueError('手绘音高笔触无效或过多。')
    result, sizes, count = [], {}, 0
    known_sizes = known_sizes or {}
    byte_count = 2 + max(0, len(rows) - 1)  # Array brackets and separators.
    for row in rows:
        known = known_sizes.get(id(row))
        if known is not None and known[0] is row:
            result.append(row)
            sizes[id(row)] = known
            count += len(row['points'])
            byte_count += known[1]
            continue
        if (not isinstance(row, dict) or set(row) - {'continuous'} != {'note_id', 'points'}
                or type(row.get('continuous', False)) is not bool
                or not isinstance(row['note_id'], str) or not re.fullmatch(r'note_[0-9a-f]{24}', row['note_id'])
                or not isinstance(row['points'], list) or len(row['points']) < 2):
            raise ValueError('手绘音高笔触无效或过多。')
        count += len(row['points'])
        if count > MAX_POINTS:
            raise ValueError(CAPACITY)
        points, previous = [], -1
        for point in row['points']:
            if (not isinstance(point, list) or len(point) != 2 or any(type(v) is not int for v in point)
                    or not previous < point[0] < 2**52 or not -MAX_CENTS <= point[1] <= MAX_CENTS):
                raise ValueError('手绘音高笔触无效或过多。')
            points.append(point.copy())
            previous = point[0]
        normalized = {'note_id': row['note_id'], 'points': points}
        if row.get('continuous'):
            normalized['continuous'] = True
        size = len(json.dumps(normalized, separators=(',', ':')))
        sizes[id(normalized)] = normalized, size
        result.append(normalized)
        byte_count += size
    result.sort(key=lambda row: (row['note_id'], row['points'][0][0]))
    if any(a['note_id'] == b['note_id'] and a['points'][-1][0] >= b['points'][0][0]
           for a, b in zip(result, result[1:])):
        raise ValueError('同一音符的手绘范围不能重叠。')
    if count > MAX_POINTS or byte_count > MAX_BYTES:
        raise ValueError(CAPACITY)
    return result, sizes


def _clip_points(points, first, last, *, rounded=True):
    if first >= last:
        return None

    def sample(x):
        i = bisect_right(points, [x, math.inf]) - 1
        a, y = points[i]
        if x == a:
            return [x, y]
        b, z = points[i + 1]
        value = y + (z - y) * (x - a) / (b - a)
        return [x, round(value) if rounded else value]

    return [sample(first), *(point for point in points if first < point[0] < last), sample(last)]


def _pointer_samples(samples, absolute_pitch=False):
    if not 1 <= len(samples) <= 2048:
        raise ValueError(SPAN)
    for sample in samples:
        if (not isinstance(sample, list) or len(sample) != 2
                or not all(type(value) in (int, float) and -1e7 <= value <= 1e7 for value in sample)):
            raise ValueError(SPAN)
        seconds, cents = sample
        yield [seconds, cents if absolute_pitch else max(-MAX_CENTS, min(MAX_CENTS, round(cents)))]


def _simplify(points, tolerance):
    """Keep the endpoints and accents within the given cents error."""
    keep = {0, len(points) - 1}
    intervals = [(0, len(points) - 1)]
    while intervals:
        first, last = intervals.pop()
        if last - first < 2:
            continue
        a, b = points[first], points[last]
        inside = points[first + 1:last]
        expected = a[1] + (inside[:, 0] - a[0]) * ((b[1] - a[1]) / (b[0] - a[0]))
        error = np.abs(inside[:, 1] - expected)
        index = int(np.argmax(error))
        if error[index] > tolerance:
            pivot = first + 1 + index
            keep.add(pivot)
            intervals.extend(((first, pivot), (pivot, last)))
    return points[sorted(keep)]


def _pchip_values(x, y, grid):
    """Evaluate the monotone cubic Hermite interpolant on an in-range grid."""
    dx = np.diff(x).astype(float)
    slopes = np.diff(y) / dx
    derivatives = np.zeros(len(x))
    left, right = slopes[:-1], slopes[1:]
    valid = (np.sign(left) == np.sign(right)) & (left != 0)
    w1, w2 = 2 * dx[1:] + dx[:-1], dx[1:] + 2 * dx[:-1]
    derivatives[1:-1][valid] = 1 / (
        (w1[valid] / left[valid] + w2[valid] / right[valid]) / (w1[valid] + w2[valid]))

    def endpoint(h0, h1, m0, m1):
        value = ((2 * h0 + h1) * m0 - h0 * m1) / (h0 + h1)
        if np.sign(value) != np.sign(m0):
            return 0.
        if np.sign(m0) != np.sign(m1) and abs(value) > 3 * abs(m0):
            return 3 * m0
        return value

    derivatives[0] = endpoint(dx[0], dx[1], slopes[0], slopes[1])
    derivatives[-1] = endpoint(dx[-1], dx[-2], slopes[-1], slopes[-2])
    segment = np.clip(np.searchsorted(x, grid, side='right') - 1, 0, len(dx) - 1)
    h, slope = dx[segment], slopes[segment]
    d0, d1 = derivatives[segment], derivatives[segment + 1]
    t = (d0 + d1 - 2 * slope) / h
    offset = grid - x[segment]
    return ((t / h * offset + (slope - d0) / h - t) * offset + d0) * offset + y[segment]


def _brush_curve(points):
    """Bake a shape-preserving curve to the same note-relative grid as the line tool."""
    pivots = _simplify(np.asarray(points, dtype=np.int64), 1.5)
    if len(pivots) <= 2:
        return pivots.tolist()
    x, y = pivots.T
    grid = np.unique(np.r_[x, np.rint(np.linspace(x[0], x[-1], min(257, len(x) * 5))).astype(np.int64)])
    values = np.rint(_pchip_values(x, y, grid)).astype(np.int64)
    return _simplify(np.column_stack((grid, values)), 1).tolist()


def _replace_spans(rows, kind, replacements, normalize):
    changed = []
    for row in rows:
        identity, old = row['note_id'], row['points']
        points = replacements.get(identity)
        if points is None or points[-1][0] < old[0][0] or old[-1][0] < points[0][0]:
            changed.append(row)
            continue
        a, b = points[0][0], points[-1][0]
        if kind == 'draw' or b != a:
            first, last = old[0][0], old[-1][0]
            for lo, hi in ((first, min(last, a - 1)), (max(first, b + 1), last)):
                if slice_ := _clip_points(old, lo, hi):
                    changed.append({'note_id': identity, 'points': slice_})
        # An eraser click removes the complete hit span.
    if kind == 'draw':
        changed.extend({'note_id': identity, 'points': points} for identity, points in replacements.items())
    return changed if normalize is None else normalize(changed)


@dataclass(frozen=True)
class Span:
    placement: tuple
    track: int
    group: str
    points: list
    left: int
    right: int
    key: int


@dataclass(frozen=True)
class Anchor:
    placement: tuple
    group: str
    track: int
    offset: int
    step: int
    onset: int
    duration: int
    pitch: int
    lyric: str


def _curve(curve):
    if curve is None:
        return [], []
    if curve.get('mode', 'cubic') not in ('linear', 'cosine', 'cubic'):
        raise ValueError(PROTECTED)
    pairs = _curve_points(curve, track_index=None, channel='pitchDelta', source='manual')
    return [x for x, _ in pairs], [y for _, y in pairs]


def _samples(curve, xs, ys, grid):
    if not xs:
        return np.zeros(len(grid))
    from vwa.formats.edit_ir import SplineAnchor
    from vwa.formats.svp_curve_codec import evaluate_anchors
    anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(zip(xs, ys))]
    return evaluate_anchors(anchors, grid, mode=curve.get('mode', 'cubic'))


def _native_group(format, data, part, score_target):
    """Find a native group and its per-note protections once per placement."""
    if format in VOCALOID_FORMATS:
        from vwa.formats.vpr_adapter import PBS, PIT, _curve as controller
        path = native_group_path(format, part.track_index, part.index)
        raw = _get(data, path)
        if format == 'vsqx':
            from vwa.formats.vsqx_adapter import projected_curve_writable

            writable = all(projected_curve_writable(row['events'], row['name'])
                           for row in raw['controllers'] if row['name'] in (PIT, PBS))
        else:
            writable = all(controller(raw, name)[1] is not None for name in (PIT, PBS))
        return path, writable, set(part.direct_pitch_spans) | set(part.overlap_spans)
    if format in ('acep', 'ufdata'):
        # The adapters' style placements have already excluded unknown curve
        # shapes, ACEP2, shared instances, overlaps and cropped-through notes.
        path = native_group_path(format, part.track_index, part.index)
        return path, True, set(part.protected)
    path = score_target.path[:-2]
    raw = _get(data, path)
    if format == 'ustx':
        from vwa.formats.ustx_adapter import _native_curve
        return path, not _native_curve(data, raw, 'pitd')[2], set()
    try:
        _curve(raw.get('parameters', {}).get('pitchDelta'))
    except ValueError:
        return path, False, set()
    return path, True, set()


class PitchLayer:
    """Uses the same immutable identity, native note coordinates and clock as score edits."""

    def __init__(self, data, score, layout, *, preview=True):
        self.format = score.format
        self.tracks, self.notes = set(), {}
        self.native = layout.native
        if self.format not in FORMATS:
            return
        if self.format == 'vsqx':
            data = layout.sequence
        self.clock = self.native.clock
        placements = {(track.index, place.key): place for track in layout.tracks if track.writable
                      for place in track.style_placements}
        if self.format == 'svp' and score.allow_curve_edits:
            for track in layout.tracks:
                for place in track.placements:
                    if place.protection and place.protection[0] == 'track.group_shared':
                        placements.setdefault((track.index, place.key), place)
        rows_by_track = {}
        for row in score.rows.values():
            rows_by_track.setdefault(row['track_index'], []).append(row)
        overlapping = set()
        for rows in rows_by_track.values():
            last = None
            for row in sorted(rows, key=lambda n: n['start_seconds']):
                if last and row['start_seconds'] < last['end_seconds']:
                    overlapping.update((last['note_id'], row['note_id']))
                if last is None or row['end_seconds'] > last['end_seconds']:
                    last = row
        groups = {}
        for identity, row in score.rows.items():
            key = row.get('group_placement', 'main')
            part_key = row['track_index'], key
            part = placements.get(part_key)
            target = score.targets.get(identity)
            if (part is None or (row.get('read_only_reason') and identity not in score.shared_ids)
                    or identity in overlapping or not row['singing']
                    or self.format in DIRECT_FORMATS and target is None):
                continue
            if part_key not in groups:
                groups[part_key] = _native_group(self.format, data, part, target)
            path, writable, protected = groups[part_key]
            if not writable:
                continue
            if target:
                step = target.step
                onset, duration, pitch, lyric = (target.old[name] for name in ('onset', 'duration', 'pitch', 'lyric'))
            else:
                step = getattr(part, 'step', SV_QUARTER // 480)
                onset, duration = row['onset_tick'] // step, row['duration_tick'] // step
                pitch, lyric = row['pitch'], row['lyric']
            if ((onset, onset + duration) in protected or not _singing_lyric(lyric)
                    or type(pitch) is not int or not 0 <= pitch <= 127):
                continue
            if identity in score.locked_ids or 'pitch' in score.field_locks.get(identity, ()):
                continue
            self.notes[identity] = Anchor(path, key, part.track_index, part.offset, step, onset, duration, pitch, lyric)
            self.tracks.add(part.track_index)
        self.preview = NativePitch(self.native, score.rows, data, score) if preview else None

    def curve_sources(self, data, *, cancel=lambda: None):
        """Read the candidate's pitch on the same placements as the editor."""
        if self.format == 'vsqx':
            from vwa.formats.vsqx_adapter import Layout
            data = Layout(data, stop_check=cancel).sequence
        paths = {part.path for part, _ in self.preview.parts.values()}
        return self.preview.curves(data, paths, cancel=cancel)

    def bind_inserts(self, score, edits):
        """Give source-bound split children the same manual-pitch capability."""
        if not score.allow_curve_edits:
            return
        for edit in score._flatten_splits(edits):
            source = self.notes.get(edit.get('source_note_id'))
            if edit.get('op') == 'insert' and source:
                self.notes[edit['insert_id']] = replace(
                    source, onset=edit['onset'] - source.offset // source.step,
                    duration=edit['duration'], pitch=edit['pitch'])

    def plot(self, notes, start, end, styled, patches=None, edits=None):
        return self.preview.plot(notes, start, end, styled, patches, edits)

    def reason(self, identity, note):
        if identity not in self.notes or not (_singing_lyric(note['lyric']) or note['lyric'] == '-'):
            return PROTECTED
        return SHORT if note['end'] <= note['start'] else ''

    def _basis(self, identity, patch):
        if identity not in self.notes:
            raise ValueError(UNSUPPORTED if self.format not in FORMATS else PROTECTED)
        target = self.notes[identity]
        if patch.get('deleted'):
            raise ValueError(BOUNDS)
        if not _singing_lyric(patch.get('lyric', target.lyric)):
            raise ValueError(PROTECTED)
        step = target.step
        onset = patch.get('onset', target.onset)
        duration = patch['split']['onset'] - onset if 'split' in patch else patch.get('duration', target.duration)
        absolute = target.offset + onset * step
        clock = self.clock
        start, end = clock.to_seconds(absolute), clock.to_seconds(absolute + duration * step)
        edge = min(EDGE_SECONDS, (end - start) * .05)
        if duration < 2:
            raise ValueError(SHORT)
        pad = 0 if duration <= 4 else 1
        inner_a = max(pad, math.ceil((clock.to_position(start + edge) - absolute) / step))
        inner_b = min(duration - pad, math.floor((clock.to_position(end - edge) - absolute) / step))
        if inner_b <= inner_a:
            inner_a, inner_b = 0, duration
        return target, onset, absolute, duration, inner_a, inner_b

    def validate(self, strokes, patches, previous, previous_patches):
        """Check native bounds only where a span or its note patch changed."""
        bases = {}
        for row in strokes:
            identity, points = row['note_id'], row['points']
            patch = patches.get(identity, {})
            if id(row) in previous and patch == previous_patches.get(identity, {}):
                continue
            if identity not in bases:
                bases[identity] = self._basis(identity, patch)[-2:]
            lower, upper = bases[identity]
            if points[0][0] < lower or points[-1][0] > upper:
                raise ValueError(BOUNDS)

    def resolve(self, strokes, patches):
        """Resolve normalized spans to the native curve grid and cap their fades to the note."""
        rows = []
        for row in strokes:
            identity, points = row['note_id'], row['points']
            patch = patches.get(identity, {})
            target, onset, absolute, duration, lower, upper = self._basis(identity, patch)
            clock = self.clock
            a, b = points[0][0], points[-1][0]
            if a < lower or b > upper:
                raise ValueError(BOUNDS)
            step = target.step
            start, end = clock.to_seconds(absolute + a * step), clock.to_seconds(absolute + b * step)
            edge = min(EDGE_SECONDS, (clock.to_seconds(absolute + duration * step) - clock.to_seconds(absolute)) * .05)
            guard_a = max(0, min(a - 1 if a > 0 else 0, round((clock.to_position(start - edge) - absolute) / step)))
            guard_b = min(duration, max(b + 1 if b < duration else duration,
                                        round((clock.to_position(end + edge) - absolute) / step)))
            rows.append(Span(target.placement, target.track, target.group,
                             [[x + onset, y] for x, y in points], guard_a + onset, guard_b + onset,
                             patch.get('pitch', target.pitch)))
        # Join contiguous note interiors only for an explicitly continuous
        # gesture. Gaps, other placements and ordinary draft strokes stay local.
        if not any(row.get("continuous") for row in strokes):
            return rows
        joined = []
        previous = None
        for row, span in sorted(zip(strokes, rows), key=lambda pair: (pair[1].placement, pair[1].left)):
            identity = row['note_id']
            if row.get('continuous') and self.format in ('svp', 'ustx'):
                _, onset, _, duration, lower, upper = self._basis(identity, patches.get(identity, {}))
                if previous == (span.placement, onset) and row['points'][0][0] == lower:
                    head = joined.pop()
                    span = replace(head, points=head.points + span.points, right=span.right)
                previous = (span.placement, onset + duration) if row['points'][-1][0] == upper else None
            else:
                previous = None
            joined.append(span)
        return joined

    def gesture(self, rows, patches, identity, kind, samples, *, normalize=normalize_strokes):
        if kind not in ('draw', 'erase'):
            raise ValueError(SPAN)
        basis = self._basis(identity, patches.get(identity, {}))
        points = self._local_points(basis, _pointer_samples(samples))
        if kind == 'draw' and not self._drawable(basis, points):
            raise ValueError(SPAN)
        return _replace_spans(rows, kind, {identity: points}, normalize)

    def _local_points(self, basis, samples):
        target, _, absolute, _, lower, upper = basis
        if upper <= lower:
            raise ValueError(SHORT)
        points = {}
        for seconds, cents in samples:
            offset = round((self.clock.to_position(seconds) - absolute) / target.step)
            points[max(lower, min(upper, offset))] = cents
        return [[x, points[x]] for x in sorted(points)]

    def _drawable(self, basis, points):
        target, _, absolute, _, _, _ = basis
        start, end = (self.clock.to_seconds(absolute + points[i][0] * target.step) for i in (0, -1))
        duration = self.clock.to_seconds(absolute + basis[3] * target.step) - self.clock.to_seconds(absolute)
        return end - start >= min(MIN_STROKE_SECONDS, duration * .2)

    def brush(self, rows, patches, visible, kind, samples, *, normalize=normalize_strokes, absolute_pitch=False):
        """Intersect a gesture with writable note interiors and commit it as one edit."""
        if kind not in ('draw', 'erase'):
            raise ValueError(SPAN)
        by_time = dict(_pointer_samples(samples, absolute_pitch))
        points = [[x, by_time[x]] for x in sorted(by_time)]
        start, end = points[0][0], points[-1][0]
        replacements = {}
        for note in visible:
            if note['end'] <= start or note['start'] > end or self.reason(note['id'], note):
                continue
            identity = note['id']
            basis = self._basis(identity, patches.get(identity, {}))
            target, _, absolute, _, lower, upper = basis
            left, right = (self.clock.to_seconds(absolute + pos * target.step) for pos in (lower, upper))
            a, b = max(left, start), min(right, end)
            if b < a or upper <= lower:
                continue
            if start == end:
                part = points
            elif a < b:
                part = _clip_points(points, a, b, rounded=not absolute_pitch)
            else:
                continue
            if absolute_pitch:
                part = [[x, max(-MAX_CENTS, min(MAX_CENTS, round((y - note['pitch']) * 100)))] for x, y in part]
            local = self._local_points(basis, part)
            if kind == 'erase':
                # A continuous eraser stroke must not become a span delete after rounding.
                if a == b or len(local) > 1:
                    replacements[identity] = local
            elif self._drawable(basis, local):
                replacements[identity] = _brush_curve(local)
        if not replacements and kind == 'draw':
            raise ValueError('请划过可编辑音符的内部，留出一小段曲线。')
        return _replace_spans(rows, kind, replacements, normalize)

    def brush_continuous(self, rows, patches, visible, kind, samples, *, normalize=normalize_strokes, absolute_pitch=False):
        def mark(items):
            return normalize([dict(item, continuous=True) if kind == 'draw' and item not in rows else item
                              for item in items])

        return self.brush(rows, patches, visible, kind, samples, normalize=mark, absolute_pitch=absolute_pitch)

    def edit_node(self, rows, patches, identity, first_tick, index, seconds, cents, *, normalize=normalize_strokes):
        """Move a real saved node, or insert one within an existing stroke."""
        target, _, absolute, _, lower, upper = self._basis(identity, patches.get(identity, {}))
        if not all(type(v) in (int, float) and math.isfinite(v) for v in (first_tick, seconds, cents)):
            raise ValueError(SPAN)
        for i, row in enumerate(rows):
            points = row['points']
            if row['note_id'] != identity or points[0][0] != first_tick:
                continue
            points = [point.copy() for point in points]
            offset = round((self.clock.to_position(seconds) - absolute) / target.step)
            value = max(-MAX_CENTS, min(MAX_CENTS, round(cents)))
            if index == -1 and points[0][0] < offset < points[-1][0]:
                j = bisect_right(points, [offset, MAX_CENTS + 1])
                if points[j - 1][0] == offset:
                    points[j - 1][1] = value
                else:
                    points.insert(j, [offset, value])
            elif 0 <= index < len(points):
                lo = lower if index == 0 else points[index - 1][0] + 1
                hi = upper if index == len(points) - 1 else points[index + 1][0] - 1
                points[index] = [max(lo, min(hi, offset)), value]
            else:
                raise ValueError('请在现有的手绘线段内添加节点。')
            a, b = (self.clock.to_seconds(absolute + points[k][0] * target.step) for k in (0, -1))
            if b - a < MIN_STROKE_SECONDS:
                raise ValueError('节点靠得太近，请保留一小段手绘范围。')
            updated = [*rows[:i], {'note_id': identity, 'points': points}, *rows[i + 1:]]
            return updated if normalize is None else normalize(updated)
        raise ValueError('手绘线段已变化，请重新选择节点。')

    def remove_node(self, rows, identity, first_tick, index, *, normalize=normalize_strokes):
        for i, row in enumerate(rows):
            points = row['points']
            if row['note_id'] == identity and points[0][0] == first_tick and 0 <= index < len(points):
                remaining = points[:index] + points[index + 1:]
                replacement = [{'note_id': identity, 'points': remaining}] if len(remaining) >= 2 else []
                updated = [*rows[:i], *replacement, *rows[i + 1:]]
                return updated if normalize is None else normalize(updated)
        raise ValueError('手绘线段已变化，请重新选择节点。')

    def display(self, strokes, patches, visible):
        result = []
        for row in strokes:
            identity = row['note_id']
            if identity not in visible:
                continue
            patch = patches.get(identity, {})
            target, _, start, _, _, _ = self._basis(identity, patch)
            pitch = patch.get('pitch', target.pitch)
            offsets = [[self.clock.to_seconds(start + x * target.step), y] for x, y in row['points']]
            result.append({'noteId': identity, 'spanStart': row['points'][0][0],
                           'offsets': offsets, 'points': [[x, pitch + y / 100.] for x, y in offsets]})
        return result


# mix_pitch_samples and pitch_tick_grid re-exported from tuning_pitch_math above.


def apply_layer(base, output, format, spans, *, cancel):
    """Write only the supported pitch channel on each owning native placement."""
    if format != 'vsqx':
        return _apply_native_layer(base, output, format, spans, cancel=cancel)
    from vwa.formats.vsqx_adapter import Layout, merge_sequence, verify_sequence

    original, styled = Layout(base).sequence, Layout(output).sequence
    edited = deepcopy(styled)
    changes = _apply_native_layer(original, edited, format, spans, cancel=cancel)
    if changes:
        candidate = merge_sequence(output, styled, edited)
        verify_sequence(candidate, edited)
        output.update(candidate)
    return changes


def _reference_segments(part, step, clock, measure, index, stabilize, cancel):
    from vwa.analysis.pitch_accuracy import absolute_note_curve
    from vwa.tuning.tuning_sources import _voiced_notes

    notes = [SimpleNamespace(start_pos=round(clock.to_position(start) / step),
                             end_pos=round(clock.to_position(end) / step), key_number=pitch,
                             lyric=raw['lyrics'])
             for start, end, pitch, raw in _voiced_notes(part, clock)]
    if not notes:
        return []
    for a, b in zip(notes, notes[1:]):
        if a.end_pos > b.start_pos:
            a.end_pos = b.start_pos
    notes = [note for note in notes if note.end_pos > note.start_pos]
    if not notes:
        return []
    curve = absolute_note_curve(
        notes, measure, lambda seconds: clock.to_position(seconds) / step,
        lambda tick: clock.to_seconds(tick * step), vocal_track_index=index,
        stabilize_intonation=stabilize, target_mode='absolute_controls', axis_offset_ticks=0, guard_before_ticks=0,
        guard_after_ticks=0, cancel=cancel)
    points = curve['points']
    ticks = [tick for tick, _ in points]
    offset = part.offset // step
    segments = []
    for note in notes:
        cancel()
        left, right = (bisect_left(ticks, tick) for tick in (note.start_pos, note.end_pos))
        for active, run in groupby(points[left:right], key=lambda point: point[1] != -100):
            if active:
                segments.append([(tick - offset, cents - note.key_number * 100) for tick, cents in run])
    return segments


def _reference_native_pitch(data, format, part, raw, segments):
    """Write absolute-derived offsets only where a native pitch lane is available."""
    guards = {position: 0 for run in segments for position in (max(0, run[0][0] - 1), run[-1][0] + 1)}
    guards.update(point for run in segments for point in run)
    points = sorted(guards.items())
    if format == 'svp':
        raw.setdefault('parameters', {})
        if raw.get('pitchControls'):
            raise ValueError(PROTECTED)
        if points:
            from vwa.formats.svp_curve_codec import encode_pitch_patch
            encode_pitch_patch(raw, points, mode='linear')
        return 'pitchDelta'
    if format == 'ustx':
        from vwa.formats.ustx_adapter import MAX_SAMPLES, _native_curve

        slot, original, _ = _native_curve(data, raw, 'pitd')
        if original is None:
            raise ValueError(PROTECTED)
        if len(points) > MAX_SAMPLES:
            raise ValueError(CAPACITY)
        if points:
            xs, ys = zip(*points)
            curve = {**original, 'xs': list(xs), 'ys': [int(np.clip(value, -1200, 1200)) for value in ys]}
            if slot is None:
                raw.setdefault('curves', []).append(curve)
            else:
                raw['curves'][slot] = curve
        return 'pitd'
    if format == 'acep':
        from vwa.formats.acep_adapter import CURVE_LIMIT, _ace_curve

        original = _ace_curve(raw)
        if original is None:
            raise ValueError(PROTECTED)
        if len(segments) > CURVE_LIMIT or sum(run[-1][0] - run[0][0] + 1 for run in segments) > 2_000_000:
            raise ValueError(CAPACITY)
        curves = [row for row in original if row.get('type', 'data') != 'data']
        for run in segments:
            xs, values = zip(*run)
            cents = np.interp(np.arange(xs[0], xs[-1] + 1), xs, values)
            curves.append({'type': 'data', 'offset': xs[0], 'values': np.round(cents / 100., 6).tolist()})
        if curves:
            raw.setdefault('parameters', {})['pitchDelta'] = curves
        return 'pitchDelta'

    from vwa.formats.vocaloid_pitch import step_values
    from vwa.formats.vpr_adapter import MAX_EDIT_TICKS, PBS, PBS_SPEC, PIT, PIT_SPEC, _curve as controller

    slot, original = controller(raw, PIT)
    pbs_slot, sensitivity = controller(raw, PBS)
    if original is None or sensitivity is None or part.direct_pitch_spans:
        raise ValueError(PROTECTED)
    if not points:
        return PIT
    if len(points) > MAX_EDIT_TICKS:
        raise ValueError(CAPACITY)
    xs, values = zip(*points)
    pbs = step_values(np.asarray(xs), sensitivity['events'], PBS_SPEC[0])
    cents = np.asarray(values, dtype=float)
    if np.any(np.abs(cents) > pbs * 100):
        # Auto-raise PBS (up to VOCALOID's ±24-semitone ceiling) so existing default PBS=2
        # events never hard-fail reference pitch export; clamp only extreme F0 outliers.
        existing_max = max((int(ev['value']) for ev in sensitivity['events']), default=PBS_SPEC[0])
        raised_pbs = min(PBS_SPEC[2], max(PBS_SPEC[0], existing_max, int(math.ceil(max(abs(cents)) / 100.))))
        pbs = np.full(cents.shape, float(raised_pbs), dtype=float)
        if np.any(np.abs(cents) > pbs * 100):
            cents = np.clip(cents, -pbs * 100.0, pbs * 100.0)
        if raw.get('controllers') is None:
            raw['controllers'] = []
        anchor = min(
            ([int(ev['pos']) for ev in sensitivity['events']] or [int(xs[0])]) + [int(xs[0])]
        )
        pbs_curve = {'name': PBS, 'events': [{'pos': max(0, anchor), 'value': raised_pbs}]}
        if pbs_slot is None:
            raw['controllers'].append(pbs_curve)
        else:
            raw['controllers'][pbs_slot] = pbs_curve
    encoded = np.clip(np.rint(cents * 8192 / (pbs * 100.)), PIT_SPEC[1], PIT_SPEC[2]).astype(int)
    curve = {**original, 'events': [{'pos': tick, 'value': int(value)} for tick, value in zip(xs, encoded)]}
    if slot is None:
        if raw.get('controllers') is None:
            raw['controllers'] = []
        raw['controllers'].append(curve)
    else:
        raw['controllers'][slot] = curve
    return PIT


def rebind_reference_pitch(data, format, layout, measurements, stabilize, *, cancel):
    """Recompute a format's relative pitch lane from measured F0 and edited notes."""
    original = layout.sequence if format == 'vsqx' else data
    output = deepcopy(original)
    changes = []
    for index, measure in measurements.items():
        for part in layout.tracks[index].style_placements:
            step = getattr(part, 'step', layout.clock.step)
            if format == 'svp' and part.library_index is not None:
                path = ('library', part.library_index)
            else:
                path = native_group_path(format, index, getattr(part, 'index', None))
            raw = _get(output, path)
            segments = _reference_segments(part, step, layout.clock, measure, index, stabilize, cancel)
            if not segments:
                continue
            parameter = _reference_native_pitch(output, format, part, raw, segments)
            changes.append({'track_index': index, 'group_placement': part.key, 'parameter': parameter})
    if format == 'vsqx':
        from vwa.formats.vsqx_adapter import merge_sequence, verify_sequence

        candidate = merge_sequence(data, original, output)
        verify_sequence(candidate, output)
        output = candidate
    return output, changes


def _apply_native_layer(base, output, format, spans, *, cancel):
    import numpy as np

    from collections import defaultdict
    by_group = defaultdict(list)
    for span in spans:
        by_group[span.placement].append(span)
    changes = []
    for path, batch in by_group.items():
        cancel()
        if format == 'svp' and path[:1] == ('library',) and batch:
            sample = batch[0]
            group_key = sample.key
            track = output['tracks'][sample.track]
            ref = track['mainRef'] if group_key == 'main' else track['groups'][int(group_key.split(':')[1])]
            gid = ref.get('groupID')
            if gid:
                slot = next((i for i, g in enumerate(output.get('library', ())) if g.get('uuid') == gid), None)
                if slot is not None:
                    path = ('library', slot)
        original, dest = _get(base, path), _get(output, path)
        batch.sort(key=lambda span: span.points[0][0])
        if format in TICK_FORMATS:
            if format in VOCALOID_FORMATS:
                from vwa.formats.vpr_adapter import apply_manual_pitch
            else:
                from vwa.formats.acep_adapter import apply_manual_pitch
            changed, parameter = apply_manual_pitch(original, dest, format, batch, cancel=cancel)
            if not changed:
                continue
        elif format == 'ustx':
            from vwa.formats.ustx_adapter import MAX_SAMPLES, _native_curve, _native_samples, encode_native_curve
            idx, styled, _ = _native_curve(output, dest, 'pitd')
            _, native, _ = _native_curve(base, original, 'pitd')
            if styled is None or native is None:
                raise ValueError(PROTECTED)
            bounds = [batch[0].left, batch[-1].right, *styled['xs'], *native['xs']]
            lo, hi = min(bounds) - 1, max(bounds) + 1
            if hi - lo + 1 > MAX_SAMPLES:
                raise ValueError(CAPACITY)
            grid = np.arange(lo, hi + 1, dtype=np.int64)
            values = _native_samples(grid, styled['xs'], styled['ys']).astype(float)
            baseline = _native_samples(grid, native['xs'], native['ys'])
            target = np.rint(mix_pitch_samples(grid, baseline, values, batch, -1200, 1200, cancel=cancel)).astype(np.int64)
            changed = target != values
            if not changed.any():
                continue
            replacement, error = encode_native_curve(styled, grid, target, changed)
            if error:
                raise ValueError(CAPACITY)
            if idx is None:
                dest.setdefault('curves', []).append(replacement)
            else:
                dest['curves'][idx] = replacement
            parameter = 'pitd'
        elif format == 'svp':
            parameter = 'pitchDelta'
            styled = dest.get('parameters', {}).get(parameter)
            old_x, old_y = _curve(original.get('parameters', {}).get(parameter))
            xs, ys = _curve(styled)
            # Include both transition margins, all original/style knots and
            # any midpoint where two adjoining fades meet.
            ends = [point for span in batch for point in (span.left, span.right, *(x for x, _ in span.points))]
            for a, b in zip(batch, batch[1:]):
                mid = (a.points[-1][0] + b.points[0][0]) // 2
                if a.left <= mid <= a.right or b.left <= mid <= b.right:
                    ends.append(mid)
            if len(xs) + len(old_x) + len(ends) > 2_000_000:
                raise ValueError(CAPACITY)
            grid = np.unique(np.asarray(xs + old_x + ends, dtype=np.float64))
            values = _samples(styled, xs, ys, grid)
            baseline = _samples(original.get('parameters', {}).get(parameter), old_x, old_y, grid)
            target = mix_pitch_samples(grid, baseline, values, batch, -1200, 1200, cancel=cancel)
            from dataclasses import asdict
            from vwa.tuning.curve_edit_engine import CurveEditEngine

            curve = deepcopy(styled or {'mode': 'linear', 'points': []})
            if styled:
                curve.setdefault('mode', 'cubic')
            windows = []
            for left, right in sorted((s.left, s.right) for s in batch):
                if windows and left <= windows[-1][1]:
                    windows[-1] = (windows[-1][0], max(windows[-1][1], right))
                else:
                    windows.append((left, right))
            for left, right in windows:
                mask = (grid >= left) & (grid <= right)
                samples = [(int(x) if x.is_integer() else x, y)
                           for x, y in zip(grid[mask].tolist(), target[mask].tolist())]
                # Preserve all pre-existing knots and user stroke endpoints.
                protected = set(xs) | set(old_x) | {left, right} | {x for s in batch for x, _ in s.points}
                pins = [pair for pair in samples if pair[0] in protected]
                if np.array_equal(values[mask], target[mask]):
                    samples, pins = [], []
                receipt = CurveEditEngine.patch_region(curve, left, right+1, channel=parameter,
                                                       samples=samples, anchors=pins, pinned=True)
                if (samples and curve['mode'] in ('cubic', 'cosine')
                        and receipt.reason == 'outside_interpolation_changed'):
                    # A cubic knot affects its two neighbouring polynomial
                    # pieces. Pin every existing support knot and verify the
                    # full affected interval, including those neighbours.
                    raw = curve['points']
                    knots = raw[::2]
                    lo = max(0, bisect_left(knots, left) - 2)
                    hi = min(len(knots), bisect_right(knots, right) + 2)
                    support = dict(zip(knots[lo:hi], raw[2*lo+1:2*hi:2]))
                    support.update(samples)
                    start, stop = min(support), max(support) + 1
                    receipt = CurveEditEngine.patch_region(curve, start, stop, channel=parameter,
                                                           anchors=sorted(support.items()), pinned=True)
                    receipt.detail['support_interval'] = [start, stop]
                if not samples:
                    receipt.reason = 'unchanged'
                if receipt.status == 'applied':
                    dest.setdefault('parameters', {})[parameter] = curve
                changes.append({'track_index': batch[0].track, 'group_placement': batch[0].group,
                                'parameter': parameter, 'patch': asdict(receipt)})
            continue
        else:
            raise ValueError(UNSUPPORTED)
        changes.append({'track_index': batch[0].track, 'group_placement': batch[0].group, 'parameter': parameter})
    return changes
