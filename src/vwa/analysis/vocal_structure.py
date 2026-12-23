"""Shared note segmentation, pitch statistics and score-relative music theory."""
from dataclasses import dataclass, replace
import math

import numpy as np

FRAME = .01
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


DIATONIC_SCALES = tuple(
    (root, frozenset((root + degree) % 12 for degree in (0, 2, 4, 5, 7, 9, 11)))
    for root in range(12)
)


def note_body_span(midi, step, note):
    """Measure pitch spread inside the trimmed musical body of a note (ignoring onset/release scoops)."""
    summary = note_body_median_pitch(midi, step, note.start, note.end)
    return summary['spread'] if summary['count'] >= 3 else note.high_midi - note.low_midi


def estimate_ensemble_scale(notes_by_track, *, guide_id=''):
    """Estimate a high-confidence diatonic pitch-class set from guide/chorus vocal notes."""
    def _histogram(track_ids):
        hist = np.zeros(12, dtype=np.float64)
        count = 0
        for tid in track_ids:
            for note in notes_by_track.get(tid, ()):
                dur = note.end - note.start
                if dur < .075 or note.high_midi - note.low_midi > 2.4:
                    continue
                hist[round(note.center_midi) % 12] += dur
                count += 1
        return hist, count

    def _pick_scale(hist, count):
        total = float(hist.sum())
        if count < 12 or total < 4.0:
            return None
        scores = sorted(
            ((float(sum(hist[pc] for pc in scale)) / total,
              float(hist[root] + hist[(root + 7) % 12]) / total,
              scale) for root, scale in DIATONIC_SCALES),
            key=lambda item: (item[0], item[1]),
            reverse=True,
        )
        best_cov, best_td, best_scale = scores[0]
        second_cov, second_td, second_scale = scores[1] if len(scores) > 1 else (0., 0., frozenset())
        if best_cov >= .78 and best_cov - second_cov >= .03:
            return best_scale
        # Tie-break two fifth-related scales both >=82% by tonic+dominant weight
        # (e.g. Eb+Bb=47% picks 7-note Eb major over Ab major).
        if best_cov >= .82 and second_cov >= .82 and len(best_scale | second_scale) == 8:
            if abs(best_td - second_td) >= .04:
                return best_scale if best_td > second_td else second_scale
            return best_scale | second_scale
        return None

    if guide_id and guide_id in notes_by_track:
        guide_scale = _pick_scale(*_histogram((guide_id,)))
        if guide_scale is not None:
            return guide_scale
    return _pick_scale(*_histogram(tuple(notes_by_track.keys())))


def scale_aware_target(center_midi, dur, scale):
    """Snap to nearest semitone, steering out-of-key singing back into the detected diatonic scale."""
    nearest = round(center_midi)
    if scale is None or (nearest % 12) in scale:
        return nearest
    # Keep long, dead-center chromatic accidentals untouched.
    if dur >= .45 and abs(center_midi - nearest) <= .12:
        return nearest
    candidates = [
        int(np.floor(center_midi)) + delta
        for delta in range(-2, 3)
        if (int(np.floor(center_midi)) + delta) % 12 in scale
    ]
    return min(candidates, key=lambda pitch: abs(pitch - center_midi)) if candidates else nearest


def score_scale_set(score_notes):
    """Infer the diatonic pitch-class scale from a MIDI score lane for harmony protection."""
    if not score_notes:
        return None
    hist = np.zeros(12, dtype=np.float64)
    for n in score_notes:
        hist[int(n.pitch) % 12] += max(.05, float(n.end - n.start))
    total = float(hist.sum())
    if total <= 1e-6:
        return None
    scores = sorted(
        ((float(sum(hist[pc] for pc in scale)) / total,
          float(hist[root] + hist[(root + 7) % 12]) / total,
          scale) for root, scale in DIATONIC_SCALES),
        key=lambda item: (item[0], item[1]),
        reverse=True,
    )
    return scores[0][2] if scores[0][0] >= .78 else None


def local_score_scale(score_notes, t_start, t_end, *, window=16.0, fallback=None):
    """Infer local diatonic scale around `[t_start, t_end]` so key modulations never pollute earlier verses."""
    if not score_notes:
        return fallback
    lo, hi = t_start - window, t_end + window
    local = [n for n in score_notes if n.end >= lo and n.start <= hi]
    if len(local) < 10:
        return fallback or score_scale_set(score_notes)
    return score_scale_set(local) or fallback or score_scale_set(score_notes)


def diatonic_step_shift(pitch: int, steps: int, scale_pcs: frozenset[int]) -> int:
    """Move `steps` diatonic scale degrees (negative = down, positive = up) from `pitch`."""
    if not scale_pcs or steps == 0:
        return int(pitch)
    p = int(pitch)
    direction = 1 if steps > 0 else -1
    remaining = abs(steps)
    while remaining > 0:
        p += direction
        if (p % 12) in scale_pcs:
            remaining -= 1
    return max(0, min(127, p))



def note_body_median_pitch(midi, step, start, end, *, voiced_mask=None):
    """Summarize finite, voiced samples away from note transitions."""
    dur = end - start
    trim = min(.035, dur * .15) if dur >= .14 else 0.
    a = max(0, round((start + trim) / step))
    b = max(a, round((end - trim) / step))
    values = np.asarray(midi[a:b])
    mask = np.isfinite(values)
    if voiced_mask is not None:
        mask &= np.asarray(voiced_mask[a:b], dtype=bool)
    body = values[mask]
    if not len(body):
        return dict(median=None, mad=None, spread=None, fraction=0., count=0)
    median = float(np.median(body))
    return dict(median=median, mad=float(np.median(abs(body - median))),
                spread=float(np.ptp(np.percentile(body, (10, 90)))), fraction=float(mask.mean()), count=len(body))


def split_long_activity_spans(bounds, energy=None, frame_sec=.01, *, offset=0., max_seconds=12.,
                              min_window=6., max_window=10.5):
    """Split long runs at a local minimum, using a central cut without energy evidence."""
    if not (frame_sec > 0 and 0 < min_window <= max_window <= max_seconds):
        raise ValueError('Invalid activity window')
    result = []
    for a, b in bounds:
        while b - a > max_seconds:
            cut = a + (min_window + max_window) / 2
            if energy is not None:
                left = max(0, round((a + min_window - offset) / frame_sec))
                right = min(len(energy), round((a + max_window - offset) / frame_sec))
                if right > left:
                    cut = offset + (left + int(np.argmin(energy[left:right]))) * frame_sec
            if not a < cut < b:
                break
            result.append((a, cut))
            a = cut
        result.append((a, b))
    return result
