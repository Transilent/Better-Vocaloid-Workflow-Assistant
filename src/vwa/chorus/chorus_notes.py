"""Source-recording vocal note segmentation, splits, merges and pitch-center edits."""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
import numpy as np

from vwa.chorus.chorus_project import Edit, NoteEdit


MIN_NOTE_DURATION = .070
MIN_SPLIT_MARGIN = .030
BRIDGE_GAP_SECONDS = .040
BRIDGE_MAX_SEMITONES = 2.5
HYSTERESIS_SEMITONES = .72
HYSTERESIS_HOLD_SECONDS = .065


@dataclass(frozen=True)
class VocalNote:
    start: float
    end: float
    center_midi: float
    low_midi: float
    high_midi: float
    linked_prev: bool = False
    linked_next: bool = False
    rearticulated: bool = False

    @property
    def duration(self):
        return self.end - self.start


def _voiced_runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def _note_stats(midi, step, start, end):
    a = max(0, min(len(midi), round(start / step)))
    b = max(a + 1, min(len(midi), round(end / step)))
    segment = midi[a:b]
    valid = segment[np.isfinite(segment)]
    if not len(valid):
        return None
    # Trim brief onset scoop and release falloff on longer notes when computing
    # the musical pitch center, while keeping full P10/P90 for display & checks.
    dur = end - start
    body = valid
    if dur >= .14:
        trim = min(.035, dur * .15)
        ba = max(a, round((start + trim) / step))
        bb = min(b, round((end - trim) / step))
        if bb > ba:
            inner = midi[ba:bb]
            inner_valid = inner[np.isfinite(inner)]
            if len(inner_valid) >= 3:
                body = inner_valid
    center = float(np.median(body))
    low, high = (float(x) for x in np.percentile(valid, (10, 90)))
    return center, low, high


def _acoustic_reattack(energy, gap_start, gap_end):
    """Require a measured energy valley flanked by two substantial voiced bodies."""
    if energy is None or gap_end - gap_start < .014:
        return False
    center = (gap_start + gap_end) / 2.
    index = round(center / FRAME)
    guard = max(2, round(.021 / FRAME))
    reach = max(guard + 2, round(.075 / FRAME))
    if index < reach or index + reach >= len(energy):
        return False
    left = float(np.median(energy[index - reach:index - guard]))
    right = float(np.median(energy[index + guard + 1:index + reach + 1]))
    valley = float(np.min(energy[index - 1:index + 2]))
    shoulder = min(left, right)
    return shoulder >= .001 and valley <= .46 * shoulder


def _bridge_islands(midi, step, energy):
    """Bridge only very short F0 dropouts within one continuous voiced utterance."""
    raw_runs = _voiced_runs(np.isfinite(midi))
    if not raw_runs:
        return []
    merged = [(*raw_runs[0], False)]
    max_gap = max(1, round(BRIDGE_GAP_SECONDS / step))
    for a, b in raw_runs[1:]:
        prev_a, prev_b, rearticulated = merged[-1]
        restart = False
        if a - prev_b <= max_gap:
            left_pitch = float(np.nanmedian(midi[max(prev_a, prev_b - 3):prev_b]))
            right_pitch = float(np.nanmedian(midi[a:min(b, a + 3)]))
            if math.isfinite(left_pitch) and math.isfinite(right_pitch) and abs(right_pitch - left_pitch) <= BRIDGE_MAX_SEMITONES:
                restart = (abs(right_pitch - left_pitch) <= .85
                           and min(prev_b - prev_a, b - a) * step >= MIN_NOTE_DURATION
                           and _acoustic_reattack(energy, prev_b * step, a * step))
                if not restart:
                    merged[-1] = (prev_a, b, rearticulated)
                    continue
        merged.append((a, b, restart))
    return merged


def _segment_island(midi, step, island_start, island_end, min_duration):
    length = island_end - island_start
    if length * step < min_duration:
        return []
    raw = midi[island_start:island_end].astype(np.float64, copy=True)
    # Fill tiny bridged dropouts linearly purely for boundary smoothing.
    finite = np.isfinite(raw)
    if not np.all(finite):
        idx = np.arange(length)
        raw = np.interp(idx, idx[finite], raw[finite])

    # Median smooth (~110 ms) suppresses 5-7 Hz vibrato and isolated pitch spikes
    # without erasing genuine melodic note transitions.
    win = max(3, round(.110 / step) | 1)
    if win > length:
        win = length if length % 2 == 1 else max(1, length - 1)
    padded = np.pad(raw, win // 2, mode='edge')
    smooth = np.median(np.lib.stride_tricks.sliding_window_view(padded, win), axis=1)

    hold_frames = max(2, round(HYSTERESIS_HOLD_SECONDS / step))
    min_frames = max(2, round(min_duration / step))
    cuts = [0]
    seg_start = 0
    cursor = min_frames
    while cursor + hold_frames <= length:
        anchor = float(np.median(smooth[seg_start:cursor]))
        ahead = smooth[cursor:cursor + hold_frames]
        if (np.all(ahead - anchor >= HYSTERESIS_SEMITONES)
                or np.all(anchor - ahead >= HYSTERESIS_SEMITONES)):
            # Place the cut at the steepest slope between steady regions.
            search_left = max(seg_start + min_frames, cursor - max(2, round(.040 / step)))
            search_right = min(length - min_frames, cursor + max(2, round(.025 / step)))
            if search_right > search_left:
                diffs = np.abs(np.diff(smooth[search_left - 1:search_right + 1]))
                best = search_left + int(np.argmax(diffs))
            else:
                best = cursor
            if best - seg_start >= min_frames and length - best >= min_frames:
                cuts.append(best)
                seg_start = best
                cursor = seg_start + min_frames
                continue
        cursor += 1
    cuts.append(length)

    notes = []
    for idx, (a, b) in enumerate(zip(cuts, cuts[1:])):
        start = (island_start + a) * step
        end = (island_start + b) * step
        if end - start < min_duration:
            continue
        stats = _note_stats(midi, step, start, end)
        if stats is None:
            continue
        notes.append(VocalNote(
            start=start, end=end,
            center_midi=stats[0], low_midi=stats[1], high_midi=stats[2],
            linked_prev=(idx > 0), linked_next=(idx + 1 < len(cuts) - 1),
        ))
    if notes:
        notes[0] = replace(notes[0], linked_prev=False)
        notes[-1] = replace(notes[-1], linked_next=False)
    return notes


def _refresh_links(notes):
    if not notes:
        return ()
    out = list(notes)
    for i in range(len(out)):
        lp = i > 0 and out[i].linked_prev and abs(out[i].start - out[i - 1].end) <= BRIDGE_GAP_SECONDS + 1e-4
        ln = i + 1 < len(out) and out[i].linked_next and abs(out[i + 1].start - out[i].end) <= BRIDGE_GAP_SECONDS + 1e-4
        out[i] = replace(out[i], linked_prev=lp, linked_next=ln)
    return tuple(out)


def _find_connected_reattacks(midi, step, notes, energy, min_duration):
    """Find strong short reattacks that the F0 tracker still marked as voiced."""
    energy = np.asarray(energy)
    if len(energy) < 16:
        return notes
    valleys = np.flatnonzero((energy[1:-1] <= energy[:-2]) & (energy[1:-1] < energy[2:])) + 1
    result = []
    for note in notes:
        guard = max(.085, min_duration)
        lo, hi = np.searchsorted(valleys, ((note.start + guard) / FRAME, (note.end - guard) / FRAME))
        first = note.start
        for index in valleys[lo:hi]:
            time = index * FRAME
            if time - first < guard or index < 8 or index + 8 >= len(energy):
                continue
            shoulders = min(np.median(energy[index - 8:index - 3]), np.median(energy[index + 4:index + 9]))
            if shoulders < .001 or energy[index] > .40 * shoulders:
                continue
            floor = energy[index - 3:index + 4]
            if floor[0] < .50 * shoulders or floor[-1] < .50 * shoulders:
                continue
            a, b, c, d = (max(0, round((time + delta) / step)) for delta in (-.080, -.025, .025, .080))
            left, right = midi[a:b], midi[c:d]
            if min(len(left), len(right)) < 3 or not (np.isfinite(left).all() and np.isfinite(right).all()):
                continue
            if max(np.ptp(left), np.ptp(right), abs(np.median(left) - np.median(right))) > .55:
                continue
            left_stats = _note_stats(midi, step, first, time)
            if left_stats is None:
                continue
            result.append(VocalNote(first, time, *left_stats, linked_prev=note.linked_prev if first == note.start else False,
                                    rearticulated=note.rearticulated if first == note.start else True))
            first = time
        if first == note.start:
            result.append(note)
        else:
            center, low, high = _note_stats(midi, step, first, note.end) or (note.center_midi, note.low_midi, note.high_midi)
            result.append(VocalNote(first, note.end, center, low, high, linked_next=note.linked_next, rearticulated=True))
    return result


def segment_vocal_notes(midi, step, *, note_edits=(), min_duration=MIN_NOTE_DURATION, energy=None):
    """Segment a vocal F0 curve into editable notes and apply persisted splits/merges."""
    midi = np.asarray(midi, dtype=np.float32)
    notes = []
    for island_start, island_end, rearticulated in _bridge_islands(midi, step, energy):
        group = _segment_island(midi, step, island_start, island_end, min_duration)
        if group and rearticulated:
            group[0] = replace(group[0], rearticulated=True)
        notes.extend(group)
    if energy is not None:
        notes = _find_connected_reattacks(midi, step, notes, energy, min_duration)

    for op in note_edits:
        if op.kind == 'split':
            at = op.start
            updated = []
            for note in notes:
                if note.start + MIN_SPLIT_MARGIN <= at <= note.end - MIN_SPLIT_MARGIN:
                    left_stats = _note_stats(midi, step, note.start, at) or (note.center_midi, note.low_midi, note.high_midi)
                    right_stats = _note_stats(midi, step, at, note.end) or (note.center_midi, note.low_midi, note.high_midi)
                    updated.append(VocalNote(
                        note.start, at, left_stats[0], left_stats[1], left_stats[2],
                        linked_prev=note.linked_prev, linked_next=True, rearticulated=note.rearticulated,
                    ))
                    updated.append(VocalNote(
                        at, note.end, right_stats[0], right_stats[1], right_stats[2],
                        linked_prev=True, linked_next=note.linked_next,
                    ))
                else:
                    updated.append(note)
            notes = updated
        elif op.kind == 'merge':
            covered = [i for i, n in enumerate(notes) if n.end > op.start + 1e-4 and n.start < op.end - 1e-4]
            if len(covered) >= 2:
                first_i, last_i = covered[0], covered[-1]
                start, end = notes[first_i].start, notes[last_i].end
                stats = _note_stats(midi, step, start, end)
                if stats is None:
                    center = float(np.median([n.center_midi for n in notes[first_i:last_i + 1]]))
                    low = min(n.low_midi for n in notes[first_i:last_i + 1])
                    high = max(n.high_midi for n in notes[first_i:last_i + 1])
                else:
                    center, low, high = stats
                merged_note = VocalNote(
                    start, end, center, low, high,
                    linked_prev=notes[first_i].linked_prev,
                    linked_next=notes[last_i].linked_next,
                    rearticulated=notes[first_i].rearticulated,
                )
                notes = notes[:first_i] + [merged_note] + notes[last_i + 1:]
    return _refresh_links(notes)


def voiced_pitch_fraction(midi, step, note):
    a = max(0, round(note.start / step))
    b = max(a + 1, round(note.end / step))
    return float(np.count_nonzero(np.isfinite(midi[a:b])) / (b - a))


def note_slow_pitch(midi, step, note):
    if note.duration < .22:
        return None
    a = max(0, min(len(midi) - 1, round(note.start / step)))
    b = max(a + 1, min(len(midi), round(note.end / step)))
    raw = midi[a:b].astype(np.float64, copy=True)
    finite = np.isfinite(raw)
    if len(raw) < 12 or np.count_nonzero(finite) < max(8, int(.65 * len(raw))):
        return None
    idx = np.arange(len(raw))
    if not np.all(finite):
        raw = np.interp(idx, idx[finite], raw[finite])
    sigma = max(1.5, .105 / step)
    radius = max(2, round(2.5 * sigma))
    kernel = np.exp(-.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    slow = np.convolve(np.pad(raw, radius, mode='edge'), kernel / kernel.sum(), mode='valid')
    trim = min(max(2, round(.040 / step)), len(slow) // 4)
    return (a + idx) * step, slow, slow[trim:-trim]


def describe_note_pitch(midi, step, note):
    from vwa.tuning.style_measurement import measure_vibrato

    profile = note_slow_pitch(midi, step, note)
    result = {'driftCents': round(float(np.ptp(profile[2])) * 100) if profile is not None else None,
              'vibrato': {}}
    if note.duration < .44:
        return result
    window = min(note.duration, 2.4)
    starts = (note.start,) if note.duration <= window else (note.start, note.end - window)
    grid = np.arange(0., window, .0125)
    for start in starts:
        frames = np.clip(np.rint((start + grid) / step).astype(int), 0, len(midi) - 1)
        if fit := measure_vibrato(grid, midi[frames] * 100., window):
            result['vibrato'] = {'rate': round(fit.rate, 1), 'depth': round(fit.depth),
                                 'onsetMs': round(1000. * (start - note.start + fit.onset))}
            break
    return result


def effective_note_offset(note, pitch_edits):
    """Measure the effective pitch offset (cents) and manual/lock status on one note."""
    overlapping = [e for e in pitch_edits if e.end > note.start + 1e-5 and e.start < note.end - 1e-5]
    if not overlapping:
        return 0., False, False, False
    dur = note.end - note.start
    sample_count = max(5, min(41, round(dur / .008) + 1))
    # Focus on the stable body when sampling offset so edge ramps don't bias the readout.
    trim = min(.020, dur * .12) if dur >= .08 else 0.
    grid = np.linspace(note.start + trim, note.end - trim, sample_count)
    values = np.zeros(sample_count, dtype=np.float64)
    manual = False
    has_curve = False
    locked_all = True
    for edit in overlapping:
        mask = (grid >= edit.start - 1e-6) & (grid <= edit.end + 1e-6)
        if not np.any(mask):
            continue
        if edit.manual:
            manual = True
        if edit.points:
            has_curve = True
            x, y = zip(*edit.points)
            vals = np.interp(grid[mask], x, y)
            values[mask] = vals
            if np.any(np.abs(vals) > 1e-4):
                locked_all = False
        else:
            values[mask] = edit.value
            if abs(edit.value) > 1e-4:
                locked_all = False
        if not edit.manual:
            locked_all = False
    offset_cents = float(np.median(values))
    locked = manual and locked_all and abs(offset_cents) <= 1e-4
    return offset_cents, manual, locked, has_curve


def split_vocal_note(project, track_id, note_start, note_end, split_time):
    """Split one vocal note at take time `split_time`, keeping audio sample-exact."""
    if not (note_start + MIN_SPLIT_MARGIN <= split_time <= note_end - MIN_SPLIT_MARGIN):
        raise ValueError('请在音符内部留出足够长度的位置拆分。')
    # Split any pitch edit straddling `split_time` into two touching clips with
    # identical values/curves so compiled continuous rendering is bit-for-bit identical.
    next_edits = []
    for edit in project.edits:
        if edit.track == track_id and edit.kind == 'pitch' and edit.start < split_time < edit.end:
            next_edits.append(edit.clip(edit.start, split_time))
            next_edits.append(edit.clip(split_time, edit.end))
        else:
            next_edits.append(edit)
    # Remove duplicate split at nearly the same position before appending.
    kept_ops = [op for op in project.note_edits
                if not (op.track == track_id and op.kind == 'split' and abs(op.start - split_time) < .005)]
    kept_ops.append(NoteEdit(track_id, 'split', split_time, split_time))
    return replace(project, edits=tuple(sorted(next_edits, key=lambda e: (e.track, e.kind, e.start))),
                   note_edits=tuple(kept_ops))


def merge_vocal_notes(project, track_id, spans, *, all_notes=None):
    """Merge two or more adjacent vocal notes into one editable note."""
    ordered = sorted((float(a), float(b)) for a, b in spans if b > a)
    if len(ordered) < 2:
        raise ValueError('请选择至少两个相邻音符再合并。')
    if all_notes is not None:
        indices = []
        for a, b in ordered:
            idx = next((i for i, n in enumerate(all_notes)
                        if abs(n.start - a) < .015 and abs(n.end - b) < .015), None)
            if idx is not None:
                indices.append(idx)
        if len(indices) == len(ordered):
            indices.sort()
            if any(b - a != 1 for a, b in zip(indices, indices[1:])):
                raise ValueError('只能合并相邻的音符，请不要跨音符合并。')
    for (_, prev_end), (next_start, _) in zip(ordered, ordered[1:]):
        if next_start - prev_end > .35:
            raise ValueError('所选音符之间存在明显休止或气口，无法合并。')
    start, end = ordered[0][0], ordered[-1][1]
    existing = [e for e in project.edits_for(track_id, 'pitch') if e.end > start + 1e-5 and e.start < end - 1e-5]
    # Weight across the FULL merged duration so merging an edited note with an
    # unedited note does not spread 100% of the edit to the untouched note.
    weighted_sum = 0.
    full_dur = max(1e-6, end - start)
    has_active = False
    for edit in existing:
        ov_a, ov_b = max(start, edit.start), min(end, edit.end)
        dur = ov_b - ov_a
        if dur <= 1e-6:
            continue
        if edit.points:
            x, y = zip(*edit.points)
            grid = np.linspace(ov_a, ov_b, max(3, round(dur / .01) + 1))
            val = float(np.mean(np.interp(grid, x, y)))
        else:
            val = float(edit.value)
        if abs(val) > 1e-4:
            has_active = True
        weighted_sum += val * dur

    replacement = ()
    if has_active:
        avg_cents = max(-1200., min(1200., weighted_sum / full_dur))
        replacement = (Edit(track_id, 'pitch', start, end, avg_cents, manual=True, basis='音符合并'),)

    updated = project.replace_region(track_id, 'pitch', start, end, replacement)
    kept_ops = [op for op in updated.note_edits
                if not (op.track == track_id and op.kind == 'split' and start < op.start < end)]
    kept_ops.append(NoteEdit(track_id, 'merge', start, end))
    return replace(updated, note_edits=tuple(kept_ops))


def shift_vocal_notes(project, track_id, spans, delta_cents):
    """Shift one or more vocal notes vertically by `delta_cents`, preserving vibrato & curves."""
    delta = float(delta_cents)
    if not math.isfinite(delta):
        raise ValueError('音高偏移量无效。')
    if abs(delta) < 1e-5:
        return project
    ordered = sorted((float(a), float(b)) for a, b in spans if b > a)
    if not ordered:
        return project

    updated = project
    for start, end in ordered:
        overlapping = [e for e in updated.edits_for(track_id, 'pitch')
                       if e.end > start + 1e-5 and e.start < end - 1e-5]
        # Preserve internal hand-drawn curve shape when shifting vertically.
        if len(overlapping) == 1 and overlapping[0].points and overlapping[0].start <= start + 1e-5 and overlapping[0].end >= end - 1e-5:
            clipped = overlapping[0].clip(start, end)
            shifted_points = tuple((x, max(-1200., min(1200., y + delta))) for x, y in clipped.points)
            new_edit = Edit(track_id, 'pitch', start, end, 0., shifted_points, manual=True, basis='音符拖动')
        elif any(e.points for e in overlapping):
            count = max(3, min(120, round((end - start) / .010) + 1))
            grid = np.linspace(start, end, count)
            vals = np.zeros(count, dtype=np.float64)
            for e in overlapping:
                m = (grid >= e.start - 1e-6) & (grid <= e.end + 1e-6)
                if not np.any(m):
                    continue
                if e.points:
                    x, y = zip(*e.points)
                    vals[m] = np.interp(grid[m], x, y)
                else:
                    vals[m] = e.value
            vals = np.clip(vals + delta, -1200., 1200.)
            pts = tuple((float(t), float(v)) for t, v in zip(grid, vals))
            new_edit = Edit(track_id, 'pitch', start, end, 0., pts, manual=True, basis='音符拖动')
        else:
            # Constant-offset note: preserve exact center + delta (vibrato/glides come from raw F0).
            dummy = VocalNote(start, end, 60., 60., 60.)
            base_cents, _, _, _ = effective_note_offset(dummy, overlapping)
            target = max(-1200., min(1200., base_cents + delta))
            if abs(target) < .25:
                target = 0.
            new_edit = Edit(track_id, 'pitch', start, end, target, manual=True, basis='音符拖动')
        updated = updated.replace_region(track_id, 'pitch', start, end, (new_edit,))
    return updated


def reset_vocal_notes(project, track_id, spans, *, lock_original=False):
    """Restore selected vocal notes to raw vocal pitch (optionally locking original)."""
    ordered = sorted((float(a), float(b)) for a, b in spans if b > a)
    updated = project
    for start, end in ordered:
        replacement = (Edit(track_id, 'pitch', start, end, 0., manual=True, basis='原音保留'),) if lock_original else ()
        updated = updated.replace_region(track_id, 'pitch', start, end, replacement)
    return updated


FRAME = .01


@dataclass(frozen=True)
class Suggestion:
    track: str
    kind: str
    start: float
    end: float
    value: float | None
    detail: str
    review: bool = False
    from_score: bool = False
    points: tuple = ()
    anchors: tuple = ()
    route: str = ''
    timing_residual_ms: int | None = None
    restore_timing: bool = False
    category: str = ''
    severity: str = ''
    action_hint: str = ''
    target_octave: int | None = None

    @property
    def can_apply(self):
        return (self.restore_timing or bool(self.points) or self.target_octave is not None
                or (self.value is not None and abs(self.value) > 1e-6))


def _runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return zip(edges[::2], edges[1::2])


def _project_slice(values, offset, indices):
    local = indices - round(offset / FRAME)
    valid = (local >= 0) & (local < len(values))
    output = values[np.clip(local, 0, len(values) - 1)].copy()
    output[~valid] = 0
    return output


def quiet_timing(track, features):
    """Return a predicate for guarded cuts on this track's project clock."""
    def quiet(first, last):
        grid = np.arange(round(first / FRAME), round(last / FRAME))
        return not _project_slice(features.active, track.offset, grid).any()

    return quiet


def valley_timing(track, features):
    """Return a snapper that nudges local timing knots toward low-energy valleys."""
    energy = features.energy

    def snap(position, radius):
        grid = np.arange(round((position - radius) / FRAME), round((position + radius) / FRAME) + 1)
        if not len(grid):
            return position
        values = _project_slice(energy, track.offset, grid)
        # Prefer quiet gaps / note boundaries while breaking ties toward the nominal spot.
        dist = np.abs(grid * FRAME - position) / max(radius, FRAME)
        scale = float(np.max(values)) if len(values) else 0.
        if scale <= 1e-8:
            return position
        score = values / scale + .08 * dist
        return float(grid[int(np.argmin(score))] * FRAME)

    return snap


def timing_suggestion(track, span, fit, route, source, review_reason=''):
    from vwa.app.i18n import tr

    if fit.movement is None:
        method = tr('唱段边界过近，可扩展选区后再试')
    elif fit.local:
        method = tr('局部拉伸 · 基准 {0} ms', f'{fit.movement * 1000:+.0f}')
    elif fit.movement:
        method = tr('整句平移 {0} ms', f'{fit.movement * 1000:+.0f}')
    else:
        method = tr('原录音时序已接近参照' if fit.residual_ms <= 25 else '该力度下时序调整很小')
    detail = f'{tr(route)} · {source} · {method}'
    if fit.anchors:
        detail += ' · ' + tr('{0} 个边界 · 中位余差 {1} ms', len(fit.anchors), fit.residual_ms)
    if review_reason:
        detail += ' · ' + tr(review_reason)
    elif fit.review and fit.movement is not None:
        detail += ' · ' + tr('边界意见不一致，建议试听')
    is_review = fit.review or bool(review_reason)
    cat = 'timing_large' if (is_review and abs(fit.movement or 0.) > .16) else ('timing_review' if is_review else '')
    sev = 'high' if (is_review and abs(fit.movement or 0.) > .22) else ('medium' if is_review else '')
    hint = ('建议点击跳转试听节奏后再决定是否接受，或在唱段对齐中手动微调菱形锚点'
            if is_review else '')
    return Suggestion(track, 'timing', *span, fit.movement, detail, is_review,
                      points=fit.points, anchors=fit.anchors, route=route,
                      timing_residual_ms=fit.residual_ms if fit.anchors else None,
                      category=cat, severity=sev, action_hint=hint)


def _pitch_runs(midi, step, *, note_edits=(), energy=None):
    for note in segment_vocal_notes(midi, step, note_edits=note_edits, energy=energy):
        yield note.start, note.end, note.center_midi
