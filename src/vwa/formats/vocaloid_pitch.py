"""Encode protected measured F0 as part-local VOCALOID pitch controllers."""

from itertools import groupby
import math
from fractions import Fraction
import xml.etree.ElementTree as ET

PIT_SPEC = (0, -8192, 8191)
PBS_SPEC = (2, 1, 24)
REPLAY_TOLERANCE_CENTS = 2.0
NATIVE_PITCH_POLICY = 'vocaloid-guarded-pit-pbs-v1'
VSQX_OVERLAP_POLICY = 'clip_micro'
DEFAULT_MAX_MICRO_OVERLAP_TICKS = 2
DEFAULT_MIN_NOTE_DURATION_TICKS = 1
DEFAULT_MAX_CLIP_RATIO = 0.5
DEFAULT_MAX_CLIP_SECONDS = 0.015


def _tick_span_seconds(tempos, start_tick, end_tick):
    if not tempos or end_tick <= start_tick:
        return 0.0
    ordered = sorted((int(t.position), float(t.bpm)) for t in tempos if float(t.bpm) > 0)
    if not ordered or ordered[0][0] > 0:
        ordered.insert(0, (0, 120.0))
    elapsed = 0.0
    cursor = int(start_tick)
    for index, (pos, bpm) in enumerate(ordered):
        seg_end = ordered[index + 1][0] if index + 1 < len(ordered) else end_tick
        if seg_end <= cursor:
            continue
        seg_start = max(cursor, pos)
        clipped_end = min(end_tick, seg_end)
        if clipped_end > seg_start:
            elapsed += (clipped_end - seg_start) * 60.0 / (480.0 * bpm)
            cursor = clipped_end
        if cursor >= end_tick:
            break
    return elapsed


def prepare_vsqx_notes(
    project,
    *,
    policy=VSQX_OVERLAP_POLICY,
    max_overlap_ticks=DEFAULT_MAX_MICRO_OVERLAP_TICKS,
    min_duration_ticks=DEFAULT_MIN_NOTE_DURATION_TICKS,
    max_clip_ratio=DEFAULT_MAX_CLIP_RATIO,
    max_clip_seconds=DEFAULT_MAX_CLIP_SECONDS,
    cancel=lambda: None,
):
    """Clip only small single-track micro-overlaps on a VSQX-only project copy.

    Preserves note count, onsets, pitches, lyrics, and non-VSQX targets.
    Same-onset chords/collisions and large/nested overlaps are never silently
    deleted or truncated; they are reported explicitly in the returned receipt.
    """
    if policy not in ('clip_micro', 'audit_only'):
        raise ValueError(f'Unsupported VSQX overlap policy: {policy}')
    max_overlap_ticks = max(0, int(max_overlap_ticks))
    min_duration_ticks = max(1, int(min_duration_ticks))

    def _scan(tracks, tempos, mutate):
        adjustments = []
        conflicts = []
        for vocal_index, track in enumerate(tracks):
            cancel()
            notes = list(getattr(track, 'note_list', ()) or ())
            if len(notes) < 2:
                continue
            ordered = sorted(enumerate(notes), key=lambda pair: (int(pair[1].start_pos), pair[0]))
            active_idx, active_note = ordered[0]
            for next_idx, right in ordered[1:]:
                cancel()
                left_idx, left = active_idx, active_note
                left_start = int(left.start_pos)
                left_len = int(left.length)
                left_end = left_start + left_len
                right_start = int(right.start_pos)
                right_len = int(right.length)
                right_end = right_start + right_len
                overlap = left_end - right_start
                if overlap <= 0:
                    active_idx, active_note = next_idx, right
                    continue
                gap = right_start - left_start
                if gap == 0:
                    reason = (
                        'polyphonic_same_onset'
                        if int(left.key_number) != int(right.key_number)
                        else 'same_onset_collision'
                    )
                    conflicts.append({
                        'track_index': vocal_index,
                        'note_index': left_idx,
                        'next_note_index': next_idx,
                        'start_tick': left_start,
                        'next_start_tick': right_start,
                        'overlap_ticks': overlap,
                        'reason': reason,
                    })
                    if right_end >= left_end:
                        active_idx, active_note = next_idx, right
                    continue
                clipped_sec = _tick_span_seconds(tempos, right_start, left_end)
                nested = left_end >= right_end and overlap > max_overlap_ticks
                can_clip = (
                    policy == 'clip_micro'
                    and gap >= min_duration_ticks
                    and overlap <= max_overlap_ticks
                    and left_len > 0
                    and (overlap / left_len) <= max_clip_ratio + 1e-9
                    and clipped_sec <= max_clip_seconds + 1e-9
                )
                if can_clip:
                    if mutate:
                        left.length = gap
                    adjustments.append({
                        'track_index': vocal_index,
                        'note_index': left_idx,
                        'start_tick': left_start,
                        'old_length': left_len,
                        'new_length': gap,
                        'overlap_ticks': overlap,
                        'clipped_seconds': round(clipped_sec, 6),
                        'reason': 'micro_overlap',
                    })
                    active_idx, active_note = next_idx, right
                else:
                    if nested:
                        reason = 'nested_overlap'
                    elif gap < min_duration_ticks or (overlap <= max_overlap_ticks):
                        reason = 'short_note_protected'
                    else:
                        reason = 'large_overlap'
                    conflicts.append({
                        'track_index': vocal_index,
                        'note_index': left_idx,
                        'next_note_index': next_idx,
                        'start_tick': left_start,
                        'next_start_tick': right_start,
                        'overlap_ticks': overlap,
                        'reason': reason,
                    })
                    if right_end >= left_end:
                        active_idx, active_note = next_idx, right
        return adjustments, conflicts

    singing = [track for track in getattr(project, 'track_list', ()) if hasattr(track, 'note_list')]
    tempos = list(getattr(project, 'song_tempo_list', ()) or ())
    probe_adjustments, probe_conflicts = _scan(singing, tempos, mutate=False)
    if not probe_adjustments:
        return project, {
            'policy': policy,
            'max_overlap_ticks': max_overlap_ticks,
            'adjusted_count': 0,
            'conflict_count': len(probe_conflicts),
            'adjustments': [],
            'conflicts': probe_conflicts[:128],
        }
    normalized = project.model_copy(deep=True)
    normalized_singing = [track for track in normalized.track_list if hasattr(track, 'note_list')]
    adjustments, conflicts = _scan(normalized_singing, list(normalized.song_tempo_list or ()), mutate=True)
    return normalized, {
        'policy': policy,
        'max_overlap_ticks': max_overlap_ticks,
        'adjusted_count': len(adjustments),
        'conflict_count': len(conflicts),
        'adjustments': adjustments[:128],
        'conflicts': conflicts[:128],
    }


def pre_measure_ticks(signatures, resolution, count):
    """Measure lengths up to the musical zero, without using later meters."""
    tick, measure = Fraction(0), 0
    length = Fraction(4 * resolution)
    previous = -1
    for bar, numerator, denominator in sorted(signatures):
        if bar <= previous or numerator <= 0 or denominator <= 0:
            raise ValueError('VSQX 拍号位置重复或拍号无效。')
        previous = bar
        if bar < count:
            tick += (bar - measure) * length
            measure = bar
            length = Fraction(4 * resolution * numerator, denominator)
    return round(tick + (count - measure) * length)


def step_values(grid, events, default):
    """VOCALOID holds a controller value until its next event."""
    import numpy as np

    values = np.asarray([default] + [event['value'] for event in events], dtype=np.int64)
    index = np.searchsorted([event['pos'] for event in events], grid, side='right')
    return values[index]


def _independent_notes(notes):
    """Keep whole overlapping notes out of a shared pitch controller."""
    safe, cluster = [], []
    end, skipped = -1, 0
    for note in sorted(notes, key=lambda note: note.start_pos):
        if note.start_pos >= end:
            if len(cluster) == 1:
                safe.extend(cluster)
            elif cluster:
                skipped += len(cluster)
            cluster = []
        cluster.append(note)
        end = max(end, note.end_pos)
    if len(cluster) == 1:
        safe.extend(cluster)
    else:
        skipped += len(cluster)
    return safe, skipped


def _bend_runs(track, project, measure, cancel):
    import numpy as np
    from libresvip.core.time_sync import TimeSynchronizer
    from libresvip.model.pitch_simulator import PitchSimulator
    from libresvip.model.portamento import PortamentoPitch
    from vwa.analysis.pitch_accuracy import ABSOLUTE_F0_PITCH_AXIS_OFFSET_TICKS

    safe, overlap_notes = _independent_notes(track.note_list)
    if not safe:
        return [], overlap_notes, 0, 0
    clock = TimeSynchronizer(project.song_tempo_list)
    base = PitchSimulator(clock, PortamentoPitch.vocaloid_portamento(), safe, project.time_signature_list)
    starts = np.array([note.start_pos for note in safe])
    ends = np.array([note.end_pos for note in safe])
    axis = ABSOLUTE_F0_PITCH_AXIS_OFFSET_TICKS
    # The shared F0 curve adds short extrapolated guards around each run.
    # Taper only those extra ticks; preserve the first and last measured frames.
    measured = np.empty(0, dtype=np.int64)
    if measure is not None:
        frames = np.flatnonzero(measure.voiced_mask) * measure.time_step_seconds
        measured = np.fromiter((round(clock.get_actual_ticks_from_secs(time)) for time in frames),
                               dtype=np.int64, count=len(frames))
    runs, rejected, rejected_notes = [], 0, set()
    for voiced, points in groupby(track.edited_params.pitch.points.root, key=lambda point: point.y != -100):
        if not voiced:
            continue
        cancel()
        knots = {point.x - axis: point.y for point in points if point.x >= axis}
        if not knots:
            continue
        xs = sorted(knots)
        ticks = np.arange(xs[0], xs[-1] + 1, dtype=np.int64)
        owners = np.searchsorted(starts, ticks, side='right') - 1
        selected = (owners >= 0) & (ticks < ends[owners])
        delta = np.zeros(ticks.size)
        if selected.any():
            inside = ticks[selected]
            target = np.interp(inside, xs, [knots[x] for x in xs])
            baseline = np.asarray(base.pitch_at_ticks_batch(inside.tolist()), dtype=float)
            raw = target - baseline
            representable = np.isfinite(raw) & (np.abs(raw) <= PBS_SPEC[2] * 100)
            rejected += int((~representable).sum())
            rejected_notes.update(owners[selected][~representable].tolist())
            delta[selected] = np.where(representable, raw, 0)
        lo, hi = np.searchsorted(measured, [xs[0], xs[-1] + 1])
        if lo < hi:
            head, tail = measured[lo], measured[hi - 1]
            before, after = ticks < head, ticks > tail
            delta[before] *= (ticks[before] - xs[0] + 1) / (head - xs[0] + 1)
            delta[after] *= (xs[-1] - ticks[after] + 1) / (xs[-1] - tail + 1)
        runs.append((int(ticks[0]), delta, owners))
    if rejected_notes:
        # Clipping, or repeatedly jumping between full bend and neutral,
        # would generate a new glitch on a note the format cannot reproduce.
        blocked = sorted(rejected_notes)
        for _, delta, owners in runs:
            delta[np.isin(owners, blocked)] = 0
    return [(start, delta) for start, delta, _ in runs], overlap_notes, rejected, len(rejected_notes)


def _encode_bends(runs, end, cancel):
    """Use one sensitivity per part, and reset PIT at every unsupported span."""
    import numpy as np

    maximum = max((float(abs(delta).max()) for _, delta in runs), default=0)
    sensitivity = max(PBS_SPEC[0], math.ceil(maximum / 100))
    _, low, high = PIT_SPEC
    scale = 100 * sensitivity
    threshold = int(REPLAY_TOLERANCE_CENTS * high / scale)
    events = {}
    for start, delta in runs:
        cancel()
        # The signed range has one more negative value than positive.
        desired = (delta * np.where(delta < 0, -low, high) / scale).round().astype(int)
        last = 0
        for tick, value in enumerate(desired.tolist(), start):
            if tick >= end:
                break
            if abs(value - last) > threshold or (value == 0 and last != 0):
                events[tick] = value
                last = value
        stop = start + len(delta)
        if last and stop < end:
            events[stop] = 0
    if events:
        events.setdefault(0, 0)
    return sensitivity, events


def _verify_bends(runs, end, bends, sensitivity):
    """Evaluate the decoded step values inside runs and at the start of gaps."""
    import numpy as np

    ticks, targets, gap_starts = [], [], []
    after = 0
    for start, delta in runs:
        stop = min(start + len(delta), end)
        if start >= stop:
            break
        if after < start:
            gap_starts.append(after)
        ticks.append(np.arange(start, stop))
        targets.append(delta[:stop - start])
        after = stop
    if after < end:
        gap_starts.append(after)
    if gap_starts:
        ticks.append(np.asarray(gap_starts))
        targets.append(np.zeros(len(gap_starts)))
    if not ticks:
        return 0.0
    expected = np.concatenate(targets)
    values = step_values(np.concatenate(ticks), bends, PIT_SPEC[0])
    _, low, high = PIT_SPEC
    cents = values / np.where(values < 0, -low, high) * (sensitivity * 100)
    error = float(np.max(np.abs(cents - expected), initial=0.))
    if np.any(values[expected == 0] != 0) or error > REPLAY_TOLERANCE_CENTS + sensitivity * 50 / high + 1e-6:
        raise ValueError('VSQX 音高回读未达到休止归零或控制精度要求，未交付候选工程。')
    return round(error, 4)


def write_vsqx_pitch(path, project, generated_tracks, *, cancel):
    """Install only generated PIT/PBS, then verify the serialized native events."""
    from libresvip.plugins.vsqx.models.vsqx4 import VSQ4_NS, ParameterNames

    tree = ET.parse(path)
    root = tree.getroot()
    tag = '{' + VSQ4_NS + '}'
    if root.tag != tag + 'vsq4':
        raise ValueError('音高保护需要 VWA 生成的 VSQX4 工程。')
    ET.register_namespace('', VSQ4_NS)
    pit_id, pbs_id = ParameterNames.PIT.value, ParameterNames.PBS.value
    tracks = [track for track in project.track_list if hasattr(track, 'note_list')]
    parts = root.findall(tag + 'vsTrack')
    if len(tracks) != len(parts):
        raise ValueError('VSQX 音高保护无法匹配声部。')
    prefix = round(project.time_signature_list[0].bar_length())
    receipts, plans = [], {}

    def controller_rows(part):
        rows = []
        for control in part.findall(tag + 'cc'):
            value = control.find(tag + 'v')
            if value is not None and value.get('id') in (pit_id, pbs_id):
                rows.append((int(control.findtext(tag + 't')), value.get('id'), int(value.text)))
        return rows

    for index, measure in generated_tracks.items():
        cancel()
        track = tracks[index]
        voice_parts = parts[index].findall(tag + 'vsPart')
        if not track.note_list and not voice_parts:
            receipts.append({'vocal_track_index': index, 'status': 'no_notes'})
            continue
        if len(voice_parts) != 1:
            raise ValueError('VSQX 音高保护需要每个生成声部只有一个片段。')
        part = voice_parts[0]
        native_notes = [tuple(int(note.findtext(tag + key)) for key in ('t', 'dur', 'n'))
                        for note in part.findall(tag + 'note')]
        if int(part.findtext(tag + 't')) != prefix or native_notes != [
                (note.start_pos, note.length, note.key_number) for note in track.note_list]:
            raise ValueError('VSQX 音高保护的片段时间或音符与来源不一致。')
        end = int(part.findtext(tag + 'playTime'))
        runs, overlaps, rejected, rejected_notes = _bend_runs(track, project, measure, cancel)
        sensitivity, bends = _encode_bends(runs, end, cancel)
        # The converter must not write another pitch layer on this track.
        if controller_rows(part):
            raise ValueError('VSQX 转换器为受保护声部重复写入了音高。')
        rows = [(0, pbs_id, sensitivity)] if bends and sensitivity != PBS_SPEC[0] else []
        rows.extend((tick, pit_id, value) for tick, value in sorted(bends.items()))
        controls = []
        for tick, name, value in rows:
            control = ET.Element(tag + 'cc')
            ET.SubElement(control, tag + 't').text = str(tick)
            ET.SubElement(control, tag + 'v', {'id': name}).text = str(value)
            controls.append(control)
        existing = part.findall(tag + 'cc')
        for control in existing:
            part.remove(control)
        controls.extend(existing)
        controls.sort(key=lambda control: int(control.findtext(tag + 't')))
        insertion = list(part).index(part.find(tag + 'note'))
        part[insertion:insertion] = controls
        receipt = {'vocal_track_index': index,
                   'source': 'absolute_rmvpe' if measure is not None else 'generated_ustx',
                   'status': 'partial' if overlaps or rejected else 'protected' if bends else 'neutral',
                   'pit_events': len(bends), 'pbs': sensitivity,
                   'protected_overlapping_notes': overlaps, 'unrepresentable_ticks': rejected,
                   'protected_unrepresentable_notes': rejected_notes}
        plans[index] = rows, runs, end, receipt
        receipts.append(receipt)

    tree.write(path, encoding='utf-8', xml_declaration=True)
    readback = ET.parse(path).getroot().findall(tag + 'vsTrack')
    for index, (rows, runs, end, receipt) in plans.items():
        cancel()
        part = readback[index].find(tag + 'vsPart')
        actual = controller_rows(part)
        if actual != rows:
            raise ValueError('VSQX 音高控制事件回读不一致，未交付候选工程。')
        receipt['max_readback_error_cents'] = _verify_bends(runs, end,
            [{'pos': pos, 'value': value} for pos, name, value in actual if name == pit_id],
            next((value for _, name, value in actual if name == pbs_id), PBS_SPEC[0]))
    return {'policy': NATIVE_PITCH_POLICY, 'readback_verified': True, 'tracks': receipts}


def read_generated_pitch(path, project, *, sample_limit):
    """Evaluate the emitted VSQX4 held controllers, including default zero bends."""
    import numpy as np
    from libresvip.core.time_sync import TimeSynchronizer
    from libresvip.model.pitch_simulator import PitchSimulator
    from libresvip.model.point import Point
    from libresvip.model.portamento import PortamentoPitch
    from libresvip.plugins.vsqx.models.vsqx4 import VSQ4_NS, ParameterNames
    from vwa.analysis.pitch_accuracy import ABSOLUTE_F0_PITCH_AXIS_OFFSET_TICKS

    root = ET.parse(path).getroot()
    tag = '{' + VSQ4_NS + '}'
    xml_tracks = root.findall(tag + 'vsTrack')
    tracks = [track for track in project.track_list if hasattr(track, 'note_list')]
    if root.tag != tag + 'vsq4' or len(xml_tracks) != len(tracks):
        raise ValueError('VSQX 音高回读无法匹配声部。')
    if sum(note.length for track in tracks for note in track.note_list) > sample_limit:
        raise ValueError('VSQX 原生音高回读超出受管采样上限。')
    prefix = round(project.time_signature_list[0].bar_length())
    clock = TimeSynchronizer(project.song_tempo_list)
    axis = ABSOLUTE_F0_PITCH_AXIS_OFFSET_TICKS
    pit_id, pbs_id = ParameterNames.PIT.value, ParameterNames.PBS.value
    for xml_track, track in zip(xml_tracks, tracks):
        if not track.note_list:
            continue
        parts = xml_track.findall(tag + 'vsPart')
        if len(parts) != 1 or int(parts[0].findtext(tag + 't')) != prefix:
            raise ValueError('VSQX 音高回读无法匹配片段时间。')
        streams = {pit_id: [], pbs_id: []}
        for control in parts[0].findall(tag + 'cc'):
            value = control.find(tag + 'v')
            if value is not None and value.get('id') in streams:
                streams[value.get('id')].append({'pos': int(control.findtext(tag + 't')), 'value': int(value.text)})
        simulated = PitchSimulator(clock, PortamentoPitch.vocaloid_portamento(), track.note_list,
                                   project.time_signature_list)
        points = [Point.start_point()]
        for note in track.note_list:
            ticks = np.arange(note.start_pos, note.end_pos)
            bends = step_values(ticks, streams[pit_id], PIT_SPEC[0])
            span = 100 * step_values(ticks, streams[pbs_id], PBS_SPEC[0])
            baseline = np.asarray(simulated.pitch_at_ticks_batch(ticks.tolist()))
            values = np.rint(baseline + span * bends / np.where(bends < 0, -PIT_SPEC[1], PIT_SPEC[2]))
            points.extend(Point(tick + axis, int(value)) for tick, value in zip(ticks.tolist(), values))
            points.append(Point(note.end_pos + axis, -100))
        points.append(Point.end_point())
        track.edited_params.pitch.points.root = points
    return project
