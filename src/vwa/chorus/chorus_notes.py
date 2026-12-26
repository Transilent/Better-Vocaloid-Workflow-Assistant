"""Source-recording vocal note segmentation, splits, merges and pitch-center edits."""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
import numpy as np

from vwa.chorus.chorus_project import Edit, NoteEdit

from vwa.analysis.vocal_structure import (
    MIN_NOTE_DURATION as MIN_NOTE_DURATION,
    MIN_SPLIT_MARGIN,
    BRIDGE_GAP_SECONDS as BRIDGE_GAP_SECONDS,
    BRIDGE_MAX_SEMITONES as BRIDGE_MAX_SEMITONES,
    HYSTERESIS_SEMITONES as HYSTERESIS_SEMITONES,
    HYSTERESIS_HOLD_SECONDS as HYSTERESIS_HOLD_SECONDS,
    VocalNote,
    _voiced_runs as _voiced_runs,
    _note_stats as _note_stats,
    _acoustic_reattack as _acoustic_reattack,
    _bridge_islands as _bridge_islands,
    _segment_island as _segment_island,
    _refresh_links as _refresh_links,
    _find_connected_reattacks as _find_connected_reattacks,
    segment_vocal_notes,
    FRAME,
)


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
