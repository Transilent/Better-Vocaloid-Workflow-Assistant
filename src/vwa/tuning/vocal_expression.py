"""Reference-relative dynamics for generated SVP files; no synthesis model needed."""
import bisect
import copy
import json
import math
import numbers
from pathlib import Path
from vwa.app.vwa_io import atomic_write_bytes
from vwa.formats.host_capabilities import inspect_project_capabilities, negotiate_expression
from vwa.tuning.expression_proposal import (
    ExpressionProposal, build_track_expression_proposal, resolve_loudness_compensation,
)
from vwa.tuning.tuning_expression_helpers import (
    STYLE_CONTROL_NAMES, SVP_PHONEME_ATTRIBUTES, control_labels, control_limits, singing_lyric,
)
from vwa.analysis.vocal_analyzer import energy_frames as energy_frames
from vwa.analysis.vocal_analyzer import expression_boundaries, perceptual_loudness_frames
from vwa.analysis.transcription_quality import load_job_phonemes as load_job_phonemes
from vwa.analysis.transcription_quality import phoneme_purification, phoneme_spans
from vwa.tuning.tuning_clock import SV_QUARTER as SV_QUARTER, TempoMap
from vwa.tuning.tuning_pitch_math import simplify

ALGORITHM_VERSION = 8
CONTROL_NAMES = {**control_labels(), 'mouthOpening': 'mouthOpening'}
_CONTROL_LIMITS = control_limits((*STYLE_CONTROL_NAMES, 'mouthOpening'))
SKIP_REASONS = {'no_notes_or_zero_strength': '没有有效音符或强度为零',
                'insufficient_voiced_signal': '有效有声片段不足',
                'insufficient_sustained_variation': '有效变化的持续时间不足',
                'constant_or_unreliable': '未检测到可靠变化',
                'below_output_resolution': '变化小于输出精度'}


def settings(options):
    enabled = options.get('reference_dynamics', False)
    strength = options.get('dynamics_strength', .6)
    if type(enabled) is not bool or type(strength) not in (int, float) or not math.isfinite(strength) or not 0 <= strength <= 1:
        raise ValueError('参考演唱力度的强度应为 0–100%。')
    return enabled, float(strength)


def expression_settings(options):
    from vwa.tuning.vocal_timbre import settings as timbre_settings
    dynamics, strength = settings(options)
    return dynamics, strength, timbre_settings(options)


# TempoMap re-exported from tuning_clock above.


# simplify re-exported from tuning_pitch_math above.


def analyze(path, intervals, strength=.6, cancel=lambda: None, *, preserve_samples=False, phonemes=None):
    """Follow measured dynamics inside note regions, resetting in phrase gaps."""
    _, strength = settings({'reference_dynamics': True, 'dynamics_strength': strength})
    import numpy as np
    intervals = sorted((max(0., float(a)), float(b)) for a, b in intervals
                       if math.isfinite(a) and math.isfinite(b) and b > max(0, a))
    report = {'algorithm_version': ALGORITHM_VERSION, 'strength': strength,
              'status': 'skipped', 'reason': 'no_notes', 'points': [],
              'phoneme_purification': {'applied': False, 'unvoiced_seconds': 0., 'consonant_count': 0}}
    if not intervals or strength == 0:
        if strength == 0:
            report['reason'] = 'zero_strength'
        return report
    times, db, metadata = perceptual_loudness_frames(path, cancel)
    report.update(metadata)
    hop = metadata['hop_seconds']
    consonants, report['phoneme_purification'] = phoneme_purification(times, phonemes, hop)
    note_mask = np.zeros(len(times), dtype=bool)
    for start, end in intervals:
        # Interior samples reduce onset/release bias in the reference baseline.
        margin = min(.03, (end - start) / 4)
        left, right = np.searchsorted(times, [start + margin, end - margin])
        note_mask[left:right] = True
    if not note_mask.any():
        report['reason'] = 'notes_outside_audio'
        return report
    note_mask &= ~consonants
    if not note_mask.any():
        report['reason'] = 'insufficient_signal'
        return report
    gate = max(-85., float(np.percentile(db[note_mask], 90)) - 35)
    reliable = note_mask & (db > gate)
    report.update(gate_db=round(gate, 3), reliable_seconds=round(float(reliable.sum()) * metadata['hop_seconds'], 3),
                  reliable_fraction=round(float(reliable.sum() / note_mask.sum()), 4))
    if reliable.sum() < 6 or report['reliable_fraction'] < .25:
        report['reason'] = 'insufficient_signal'
        return report
    baseline = float(np.median(db[reliable]))
    report['baseline_db'] = round(baseline, 3)
    bounded = [(start, min(end, metadata['duration_seconds'])) for start, end in intervals
               if start < metadata['duration_seconds']]
    accepted = []
    for start, end in bounded:
        cancel()
        left, right = np.searchsorted(times, [start, end])
        if reliable[left:right].sum() >= min(3, max(1, right - left)):
            accepted.append((start, end))
    levels = np.where(consonants, -np.inf, db)
    inside, weight, boundaries = expression_boundaries(times, levels, bounded, gate, hop, accepted=accepted)
    gains = np.clip(levels - baseline, -12, 6) * strength * weight
    # Reconstruct brief vowel-to-vowel holes. A boundary or longer consonant
    # gets neutral gain, with a short fade on its measured shoulders.
    runs = np.flatnonzero(np.diff(np.r_[False, consonants, False])).reshape(-1, 2)
    for left, right in runs:
        if (0 < left < right < len(times) and (right - left) * hop <= .080001
                and db[left - 1] > gate and db[right] > gate
                and any(start <= times[left - 1] < times[right] < end for start, end in accepted)):
            gains[left:right] = np.interp(times[left:right], times[[left - 1, right]], gains[[left - 1, right]])
        else:
            weight[left:right] = gains[left:right] = 0.
            shoulder = max(1, round(.03 / hop))
            for indices in (np.arange(left - 1, max(-1, left - shoulder - 1), -1),
                            np.arange(right, min(len(times), right + shoulder))):
                phase = np.arange(1, len(indices) + 1) / (shoulder + 1)
                gains[indices] *= .5 - .5 * np.cos(np.pi * phase)
    active = weight > 0
    active_values = gains[active]
    if not len(active_values) or np.ptp(active_values) < .4 or np.max(abs(active_values)) < .2:
        report['reason'] = 'constant_level'
        return report
    edges = np.pad(active, 1)
    keep = active | edges[:-2] | edges[2:]
    raw = dict(zip(times[keep].round(6).tolist(), gains[keep].tolist()))
    raw.update((float(round(edge, 6)), 0.) for edge in boundaries)
    if active[-1]:
        raw[float(round(metadata['duration_seconds'], 6))] = 0.
    samples = sorted(raw.items())
    points = samples if preserve_samples else simplify(samples)
    phrases = 0
    previous_end = -1.
    for start, end in accepted:
        phrases += start - previous_end > .18
        previous_end = max(end, previous_end)
    report.update(status='applied', reason=None, phrase_count=phrases,
                  boundary_extension_seconds=round(float(np.count_nonzero(active & ~inside)) * hop, 3),
                  gain_min_db=round(min(active_values), 3), gain_max_db=round(max(active_values), 3),
                  point_count=len(points), frames_analyzed=len(times), samples_preserved=preserve_samples,
                  points=[[float(round(t, 6)), float(round(value, 3))] for t, value in points])
    return report


def estimate_phoneme_timing(notes, aligned_phonemes, *, strength=.6):
    """Propose onset and nucleus ratios plus relative velc points in audio seconds.

    Notes use (start, end) or (start, end, pitch) tuples on the alignment clock.
    The caller must opt in and match the target voicebank pronunciation before writing.
    """
    _, strength = settings({'dynamics_strength': strength})
    result = {'notes': [], 'velc': []}
    if not strength:
        return result
    phones = sorted(phoneme_spans(aligned_phonemes), key=lambda row: row['start'])
    anchors = [phone['start'] for phone in phones]
    candidates = []
    for note_index, note in enumerate(notes):
        start, end = note[:2]
        if not (0 <= start < end < math.inf):
            continue
        left, right = bisect.bisect_left(anchors, start - .12), bisect.bisect_left(anchors, end - .02)
        vowels = [index for index in range(left, right)
                  if phones[index]['kind'] == 'vowel' and min(end, phones[index]['end'])
                  - max(start, phones[index]['start']) >= .035]
        if len(vowels) == 1:
            candidates.append((note_index, start, vowels[0]))
    counts = {}
    for _, _, index in candidates:
        counts[index] = counts.get(index, 0) + 1
    unvoiced_references = dict.fromkeys(('s', 'sh', 'x', 'f', 'h', 'th', 'hh'), .085)
    valid = []
    for note_index, start, index in candidates:
        if not index or counts[index] != 1:
            continue
        consonant, vowel = phones[index - 1:index + 1]
        onset, release = consonant['start'], consonant['end']
        duration = release - onset
        if (consonant['kind'] == 'vowel' or not .018 <= duration <= .25
                or not -.008 <= vowel['start'] - release <= .025
                or min(abs(start - onset), abs(start - vowel['start'])) > .033):
            continue
        if index >= 2:
            prior = phones[index - 2]
            if prior['kind'] != 'vowel' and prior['end'] >= onset - .015:
                continue
        base_ref = (.055 if consonant['kind'] == 'voiced_consonant'
                    else unvoiced_references.get(consonant['phone'], .065))
        group = ('fricative' if consonant['kind'] != 'voiced_consonant'
                 and consonant['phone'] in unvoiced_references else consonant['kind'])
        valid.append((note_index, vowel, onset, release, duration, base_ref, group))
    # Anchor consonant references to a bounded song median when enough CV onsets exist,
    # preserving relative articulation contrast on slower ballads instead of saturating clamps.
    anchored = {}
    if len(valid) >= 6:
        by_group = {}
        for _, _, _, _, duration, _, group in valid:
            by_group.setdefault(group, []).append(duration)
        all_sorted = sorted(row[4] for row in valid)
        overall_median = all_sorted[len(all_sorted) // 2]
        for group, values in by_group.items():
            ordered = sorted(values)
            anchored[group] = ordered[len(ordered) // 2] if len(ordered) >= 3 else overall_median
    velc = {}
    for note_index, vowel, onset, release, duration, base_ref, group in valid:
        reference = (min(base_ref * 2.4, max(base_ref * .75, anchored[group]))
                     if group in anchored else base_ref)
        deviation = strength * (duration / reference - 1.)
        length = min(1.45, max(.65, 1. + deviation))
        emphasis = min(1.30, max(.70, 1. + .55 * deviation))
        # Higher OpenUtau velocity shortens the preutterance of the onset.
        velocity = round(min(50., max(-50., -100. * deviation)))
        result['notes'].append({'note_index': note_index, 'phonemeDuration': [round(length, 4), 1.],
                                'phonemeStrength': [round(emphasis, 4), 1.]})
        if velocity:
            for time, value in ((onset, 0), ((onset + release) / 2, velocity), (vowel['start'], 0)):
                velc[round(time, 6)] = value
    result['velc'] = [[time, value] for time, value in sorted(velc.items())]
    return result


def _breath_in_gap(segment, rate, times, start, blocked, window, hop_samples, phrase_db):
    """Choose one sustained, aperiodic swell bounded by local valleys in a phrase gap."""
    import numpy as np
    from scipy.ndimage import gaussian_filter1d, median_filter
    from scipy.signal import find_peaks

    # Combine power, not waveforms. A wide or phase-inverted stem can still contain a clean breath.
    width = len(window)
    frequency = np.fft.rfftfreq(width, 1. / rate)
    frames = np.lib.stride_tricks.sliding_window_view(segment, width, axis=0)[::hop_samples]
    power = (abs(np.fft.rfft(frames * window, axis=2)) ** 2).mean(axis=1)
    audible = power[:, frequency >= 100.]
    total = np.maximum(audible.sum(axis=1), 1e-20)
    tonal = audible.max(axis=1) / total
    ratio = power[:, (frequency >= 1200.) & (frequency <= 7500.)].sum(axis=1) / total
    # Inhalation spectra retain mid-band resonances. Reject high-only sibilants.
    mid = power[:, (frequency >= 900.) & (frequency <= 3100.)].sum(axis=1) / total
    level = 10. * np.log10(np.maximum(np.mean(frames ** 2, axis=(1, 2)), 1e-12))
    level = gaussian_filter1d(level, .012 * rate / hop_samples, mode='nearest')
    clean = ~blocked & median_filter((tonal < .30) & (ratio > .35), size=3)
    # A release as loud as the next phrase is rarely an inhalation. Quiet stems
    # can use a lower floor, but ignore leakage far below the singer.
    limits = (max(-62., phrase_db - 38.), phrase_db - 6.) if phrase_db > -55. else (-62., None)
    peaks, props = find_peaks(level, height=limits, prominence=2.5)
    candidates = []
    for peak, lo, hi in zip(peaks, props['left_bases'], props['right_bases']):
        if not clean[peak]:
            continue
        peak_db = float(level[peak])
        contrast = peak_db - min(level[lo], level[hi])
        if contrast < 8. or peak_db - np.percentile(level[lo:hi + 1], 10) < 5.:
            continue
        # Stop at the nearest valley, voiced frame or spectral transition. A louder
        # consonant or the previous vowel's release cannot extend the selected span.
        active = clean & (level >= peak_db - 16.)
        first = last = peak
        while first > lo and active[first - 1]:
            first -= 1
        while last < hi and active[last + 1]:
            last += 1
        if peak - first < 2 or last - peak < 2:
            continue
        a = times[first]
        b = times[last] + width / rate
        center = times[peak] + width / (2 * rate)
        if b - a < .15 or start - b > .32 or start - center < .15:
            continue
        if b - a > .45:
            a = max(a, min(center - .22, b - .44))
            b = a + .44
        span = slice(first, last + 1)
        dominant = float(np.median(ratio[span]))
        if dominant < .50 or np.percentile(tonal[span], 80) > .26 or np.median(mid[span]) < .10:
            continue
        confidence = min(1., .55 + .7 * (dominant - .50) + .01 * min(20., contrast - 8.))
        candidates.append({'start': round(float(a), 6), 'end': round(float(b), 6),
                           'confidence': round(float(confidence), 3), 'peak_db': round(peak_db, 2)})
    return max(candidates, key=lambda row: (row['confidence'], row['end'] - row['start']), default=None)


def detect_breaths(audio_path, intervals, *, rmvpe_pitch=None, side_mid_db=None, phonemes=None):
    """Detect unvoiced inhalations before phrases, including a possible first pickup."""
    import numpy as np
    import soundfile as sf
    from vwa.app.common import native_path

    if side_mid_db is not None and not math.isfinite(side_mid_db):
        return []
    notes = sorted((a, b) for a, b in intervals if 0 <= a < b < math.inf)
    if not notes:
        return []
    audio, rate = sf.read(native_path(audio_path), dtype='float64', always_2d=True)
    if rate < 12000 or not len(audio) or not np.isfinite(audio).all():
        return []
    if rmvpe_pitch is not None:
        pitch = np.asarray(rmvpe_pitch.midi_pitch)
        voiced = np.asarray(rmvpe_pitch.voiced_mask, dtype=bool) if rmvpe_pitch.voiced_mask is not None else (
            np.isfinite(pitch) & (pitch > 0))
        step = rmvpe_pitch.time_step_seconds
        if pitch.ndim != 1 or voiced.shape != pitch.shape or not math.isfinite(step) or step <= 0.:
            return []
        voiced_times = np.flatnonzero(voiced) * step
    width, hop_samples = round(.025 * rate), round(.01 * rate)
    window = np.hanning(width)
    phones = sorted((row['start'], row['end']) for row in phoneme_spans(phonemes))
    events = []
    previous_end = 0.
    for start, end in notes:
        left = math.ceil(max(previous_end + .01, start - .80) * rate)
        right = min(len(audio), math.floor((start - .055) * rate))
        previous_end = max(previous_end, end)
        if right - left < round(.17 * rate) or start > len(audio) / rate:
            continue
        times = (left + np.arange(0, right - left - width + 1, hop_samples)) / rate
        blocked = np.zeros(len(times), dtype=bool)
        if rmvpe_pitch is not None:
            blocked |= np.searchsorted(voiced_times, times) != np.searchsorted(voiced_times, times + width / rate)
        for a, b in phones:
            if a >= start:
                break
            if b > times[0]:
                blocked |= (times < b) & (times + width / rate > a)
        if blocked.all():
            continue
        # Median frame power prevents a single plosive from setting the phrase level.
        phrase = audio[round(start * rate):round((start + .35) * rate)]
        count = len(phrase) // width
        phrase_db = -120.
        if count:
            blocks = phrase[:count * width].reshape(count, -1)
            phrase_db = 10. * math.log10(max(1e-12, np.median(np.mean(blocks ** 2, axis=1))))
        event = _breath_in_gap(audio[left:right], rate, times, start, blocked, window, hop_samples, phrase_db)
        if event and (not events or event['start'] - events[-1]['end'] >= 1.):
            events.append(event)
    return events


def insert_svp_breath_notes(notes, breaths, clock, *, offset=0):
    """Return SVP notes with opt-in br events in unoccupied group-local time."""
    result = copy.deepcopy(list(notes))
    occupied = sorted((note['onset'], note['onset'] + note['duration'], note['pitch']) for note in result)
    breath_onsets = {note['onset'] for note in result if note.get('lyrics') == 'br'}
    for event in sorted(breaths, key=lambda row: row['start']):
        start, end = event['start'], event['end']
        if not (0 <= start < end < math.inf and .15 - 1e-6 <= end - start <= .45 + 1e-6):
            continue
        a, b = clock.to_position(start) - offset, clock.to_position(end) - offset
        if a < 0 or b <= a or any(a < stop and b > begin for begin, stop, _ in occupied):
            continue
        index = bisect.bisect_left(occupied, (b,))
        if index == len(occupied) or occupied[index][0] in breath_onsets or (
                index and occupied[index - 1][0] in breath_onsets):
            continue
        following = occupied[index][2]
        result.append({'onset': a, 'duration': b - a, 'pitch': following, 'lyrics': 'br'})
        bisect.insort(occupied, (a, b, following))
        breath_onsets.add(a)
    return sorted(result, key=lambda note: note['onset'])


def _write_breaths(vocals, proposals, reports, clock):
    """Avoid doubling a much quieter copy of the same inhale in a separated backing stem."""
    lead = []
    rows = zip(vocals, proposals, reports, strict=True)
    for track, proposal, report in sorted(rows, key=lambda row: row[2]['voice'] != 'lead'):
        group = track['mainGroup']
        offset = track.get('mainRef', {}).get('blickOffset', 0)
        events = proposal.events['auto_breath']
        if report['voice'] == 'backing':
            events = [event for event in events if not any(
                abs(event['start'] - other['start']) < .06 and abs(event['end'] - other['end']) < .06
                and event['peak_db'] <= other['peak_db'] - 12. for other in lead)]
            report['breath_diagnostics']['suppressed_lead_copies'] = len(proposal.events['auto_breath']) - len(events)
            proposal.events['auto_breath'] = events
        combined = insert_svp_breath_notes(group['notes'], events, clock, offset=offset)
        original_onsets = {note['onset'] for note in group['notes']}
        inserted = [note for note in combined if note['onset'] not in original_onsets]
        if inserted:
            group['notes'] = combined
            if report['voice'] == 'lead':
                onsets = {note['onset'] + offset for note in inserted}
                lead.extend(event for event in events if clock.to_position(event['start']) in onsets)
        report['inserted_breath_notes'] = inserted


def _compensate_loudness(result, strength):
    """Apply bounded compensation to generated loudness and update its receipt."""
    import numpy as np

    timbre = result.get('timbre', {}).get('parameters', {})
    points = np.asarray(result['points'])
    times, gains = points.T
    correction = np.zeros(len(times))
    for name, limit, scale in (('tension', -1.5, .35), ('breathiness', 1., .30)):
        control = timbre.get(name, {})
        if control.get('status') == 'applied':
            grid, values = np.asarray(control['points']).T
            amount = np.interp(times, grid, values, left=0., right=0.)
            correction += limit * np.clip(amount / scale, 0., strength)
    low, high, _ = _CONTROL_LIMITS['loudness']
    adjusted = np.clip(gains + correction, max(low, -12 * strength), min(high, 6 * strength)).round(3)
    actual = adjusted - gains
    result['coupling_compensation'] = {
        'applied': bool(np.any(abs(actual) >= .001 - 1e-9)),
        'sample_count': int(np.count_nonzero(abs(actual) >= .001 - 1e-9)),
        'min_db': round(float(actual.min(initial=0.)), 3),
        'max_db': round(float(actual.max(initial=0.)), 3),
    }
    # Keep a valid measured loudness curve if both contributions cancel it.
    if np.ptp(adjusted) <= 1e-6:
        result['coupling_compensation'].update(applied=False, sample_count=0, min_db=0., max_db=0.)
        return
    result.update(points=np.column_stack((times, adjusted)).tolist(),
                  gain_min_db=float(adjusted.min()), gain_max_db=float(adjusted.max()))


def _automation_anchors(points):
    """Validate measured anchors without allowing order or duplicate ambiguity."""
    if not isinstance(points,(list,tuple)):
        raise ValueError('参数自动化样本必须是时间/数值点对。')
    anchors=[]
    previous=None
    for index,point in enumerate(points):
        if not isinstance(point,(list,tuple)) or len(point)!=2:
            raise ValueError(f'参数自动化样本格式无效（样本={index}）。')
        seconds,value=point
        # numpy scalars (np.float32/np.float64) are numbers.Real but were rejected by the old
        # exact-type check, crashing legacy reference-expression exports; normalize to float.
        if (isinstance(seconds,bool) or not isinstance(seconds,numbers.Real)
                or isinstance(value,bool) or not isinstance(value,numbers.Real)):
            raise ValueError(f'参数自动化样本不是有限数值（样本={index}，秒={seconds!r}，数值={value!r}）。')
        seconds,value=float(seconds),float(value)
        if not math.isfinite(seconds) or not math.isfinite(value):
            raise ValueError(f'参数自动化样本不是有限数值（样本={index}，秒={seconds!r}，数值={value!r}）。')
        if previous is not None:
            if seconds==previous:
                raise ValueError(f'参数自动化时间重复（相邻样本={index-1}/{index}，秒={seconds!r}）。')
            if seconds<previous:
                raise ValueError(f'参数自动化时间乱序（相邻样本={index-1}/{index}，秒={previous!r}>{seconds!r}）。')
        anchors.append({'seconds':seconds,'value':value,'sample_index':index})
        previous=seconds
    return anchors


def _equivalent_automation_value(first,second):
    if first==second:
        return True
    return math.isclose(float(first),float(second),rel_tol=1e-12,abs_tol=1e-12)


def automation(points, clock, offset, *, mode='linear'):
    """Store audio-time curves in group-local blicks, including tempo anchors.

    Blick quantization may collapse distinct raw seconds. Equivalent values are
    merged with an explicit receipt; non-equivalent values fail before output.
    """
    if type(offset) is not int:
        raise ValueError('参数自动化的轨道时间偏移无效。')
    anchors=_automation_anchors(points)
    positions=[anchor['seconds'] for anchor in anchors]
    for seconds in clock.seconds[1:]:
        index=bisect.bisect_right(positions,seconds)
        if 0<index<len(positions):
            left,right=anchors[index-1:index+1]
            if seconds in (left['seconds'],right['seconds']):
                continue
            value=left['value']+(seconds-left['seconds'])/(right['seconds']-left['seconds'])*(right['value']-left['value'])
            anchors.append({'seconds':seconds,'value':value,'sample_index':None})
    buckets={};merges=[]
    for anchor in anchors:
        absolute=clock.to_position(anchor['seconds'])
        blick=absolute-offset
        previous=buckets.get(blick)
        if previous is None:
            buckets[blick]=anchor;continue
        if not _equivalent_automation_value(previous['value'],anchor['value']):
            raise ValueError('参数自动化取整碰撞：秒 '
                f"{previous['seconds']!r}/{anchor['seconds']!r} 均映射到 blick {blick}"
                f"（绝对 blick {absolute}），数值 {previous['value']!r}/{anchor['value']!r} 不等价，"
                '拒绝静默覆盖。')
        merges.append({'blick':blick,'absolute_blick':absolute,
                       'seconds':[previous['seconds'],anchor['seconds']],
                       'values':[previous['value'],anchor['value']]})
    curve={'mode': mode, 'points': [item for blick in sorted(buckets)
            for item in (blick,buckets[blick]['value'])]}
    if merges:
        curve.update(rounding_collision_policy='merge_equivalent_reject_distinct',
                     rounding_collision_merges=merges)
    return curve


def curve_statistics(parameters, name, *, require_variation=False):
    """Audit serialized automation, keeping absent controls distinct from flat ones."""
    curve = parameters.get(name, {})
    points = curve.get('points', []) if isinstance(curve, dict) else None
    failure = f'SVP 的{CONTROL_NAMES[name]}曲线无效，请查看导出日志。'
    if not isinstance(points, list) or len(points) % 2:
        raise ValueError(failure)
    if any(isinstance(value, bool) or not isinstance(value, numbers.Real) or not math.isfinite(float(value))
           for value in points):
        raise ValueError(failure)
    points = [float(value) for value in points]
    positions, values = points[::2], points[1::2]
    if any(a >= b for a, b in zip(positions, positions[1:])):
        raise ValueError(failure)
    low, high, _ = _CONTROL_LIMITS[name]
    if any(not low <= value <= high for value in values):
        raise ValueError(failure)
    changing = bool(values and max(values) - min(values) > 1e-6)
    if require_variation and not changing:
        raise ValueError(f'SVP 的{CONTROL_NAMES[name]}未写入有效变化，请重新导出并查看日志。')
    return {'point_count': len(values), 'has_variation': changing,
            'value_min': min(values, default=None), 'value_max': max(values, default=None)}


def _parameter_statuses(output, reports, requested):
    """Audit serialized-shape curve objects without performing serialization."""
    saved_vocals = [track for track in output['tracks'] if not track.get('mainRef', {}).get('isInstrumental')]
    for track, report in zip(saved_vocals, reports):
        status = {}
        for name in CONTROL_NAMES:
            if name == 'mouthOpening' and name not in requested:
                continue
            measured = report if name == 'loudness' else report.get('timbre', {}).get('parameters', {}).get(name, {})
            enabled = name in requested
            generated = enabled and measured.get('status') == 'applied'
            stats = curve_statistics(track['mainGroup'].get('parameters', {}), name, require_variation=generated)
            if generated:
                measured['written_points'] = stats['point_count']
            status[name] = {'requested': enabled,
                            'status': 'applied' if generated else ('skipped' if enabled else 'disabled'),
                            'reason': None if generated else measured.get('reason', 'disabled' if not enabled else 'no_result'),
                            **stats}
        report['parameter_status'] = status
    return reports


def breath_pitch_sidecar(path, voice):
    """Only associate a job's cached F0 with its corresponding stem."""
    audio = Path(path)
    if voice not in ('vocals', 'lead', 'backing') or audio.parent.name != 'audio' or audio.stem != voice:
        return None
    folder = audio.parent.parent / 'midi' / ('' if voice == 'vocals' else voice)
    sidecar = folder / (voice + '.pitch.npz')
    return sidecar if sidecar.is_file() else None


def _resolve_breath_pitch(source, binding):
    """Reuse an already-measured RMVPE pitch object for voiced-breath exclusion without re-running inference."""
    if binding is not None:
        measure = binding[0] if isinstance(binding, (tuple, list)) and binding else binding
        if hasattr(measure, 'midi_pitch') and hasattr(measure, 'time_step_seconds'):
            return measure, 'pitch_binding'
    direct = source.get('rmvpe_pitch') if isinstance(source, dict) else None
    if direct is not None and hasattr(direct, 'midi_pitch') and hasattr(direct, 'time_step_seconds'):
        return direct, 'source_rmvpe'
    candidates = []
    if isinstance(source, dict) and source.get('pitch_path'):
        candidates.append(Path(source['pitch_path']))
    if isinstance(source, dict) and source.get('path'):
        if sidecar := breath_pitch_sidecar(source['path'], source.get('voice')):
            candidates.append(sidecar)
    for sidecar in candidates:
        if sidecar.is_file():
            try:
                from vwa.analysis.pitch_accuracy import load_pitch
                loaded = load_pitch(sidecar)
                if hasattr(loaded, 'midi_pitch') and hasattr(loaded, 'time_step_seconds'):
                    return loaded, 'cached_sidecar'
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return None, 'unavailable'


def apply_project(data, sources, strength=.6, cancel=lambda: None, *, dynamics=True, timbre=(), feature_cache=None,
                  density_mode='editable', finalize=True, phoneme_timing=False, auto_breath=False,
                  pitch_bindings=None, loudness_compensation='auto', calibration_applied=False,
                  sv2_native=None, requested_features=None):
    """Apply to a copy. Set calibration_applied if a voicebank response was already applied."""
    if not isinstance(data, dict):
        raise ValueError('SVP 工程数据格式无效。')
    if type(finalize) is not bool:
        raise ValueError('SVP 参数后处理开关必须为布尔值。')
    output = copy.deepcopy(data)
    sources = list(sources)
    clock = TempoMap(output['time']['tempo'])
    vocals = [track for track in output['tracks'] if not track.get('mainRef', {}).get('isInstrumental')]
    if len(vocals) != len(sources):
        raise ValueError('参考力度的声部与 SVP 轨道数量不一致。')
    requested = (['loudness'] if dynamics else []) + list(timbre)
    if any(name not in CONTROL_NAMES for name in requested):
        raise ValueError('参考演唱参数名称无效。')
    print('本次启用 SVP 参数：' + ('、'.join(CONTROL_NAMES[name] for name in requested) or '无'), flush=True)
    reports = []
    expression = ExpressionProposal(str(sources[0]['path']) if len(sources) == 1 else '', strength)
    capabilities = inspect_project_capabilities(data, 'svp', sv2_native=sv2_native)
    vocal_indices = [i for i, track in enumerate(output['tracks']) if not track.get('mainRef', {}).get('isInstrumental')]
    for index, (track, source) in enumerate(zip(vocals, sources)):
        cancel()
        title = {'lead': '主唱', 'backing': '和声', 'vocals': '人声'}.get(source['voice'], source['voice'])
        print(f'正在分析{title}参考演唱……', flush=True)
        group = track['mainGroup']
        offset = track.get('mainRef', {}).get('blickOffset', 0)
        intervals = [(clock.to_seconds(note['onset'] + offset),
                      clock.to_seconds(note['onset'] + note['duration'] + offset)) for note in group['notes']]
        phonemes = None
        if requested or phoneme_timing or auto_breath:
            phonemes = load_job_phonemes(source['path'], source['voice'], report_path=source.get('phoneme_report'))
        result = (analyze(source['path'], intervals, strength, cancel, preserve_samples=True, phonemes=phonemes) if dynamics else
                  {'status': 'skipped', 'reason': 'disabled', 'points': []})
        result.update(voice=source['voice'], track_name=track['name'])
        reports.append(result)
        binding = pitch_bindings[index] if pitch_bindings and index < len(pitch_bindings) else None
        if timbre:
            from vwa.tuning.vocal_timbre import analyze as analyze_timbre, phonetic_context
            notes = [(a, b, note['pitch']) for (a, b), note in zip(intervals, group['notes'])]
            database = track.get('mainRef', {}).get('database', {})
            language = database.get('languageOverride') or database.get('language')
            nuclei = None
            if 'tension' in timbre or 'mouthOpening' in timbre:
                try:
                    nuclei = phonetic_context(group['notes'], language)
                except (FileNotFoundError, ImportError):
                    if not binding and 'tension' in timbre:
                        raise
                    result['phonetic_context'] = 'dictionary_unavailable'
            if feature_cache is not None and source['voice'] not in ('lead', 'backing', 'vocals'):
                raise ValueError('参考演唱的声部名称无效。')
            cache_key=source.get('cache_key',source['voice'])
            if not isinstance(cache_key,str) or not cache_key or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in cache_key):
                raise ValueError('参考演唱缓存标识无效。')
            cache = Path(feature_cache)/(cache_key+'.timbre.npz') if feature_cache is not None else None
            result['timbre'] = analyze_timbre(source['path'], notes, strength, timbre, cancel,
                cache=cache, nuclei=nuclei, preserve_samples=True, phonemes=phonemes,
                **({'editable_mouth': True} if density_mode == 'editable' and 'mouthOpening' in timbre else {}),
                falsetto_synergy=(requested_features or {}).get('falsetto', True),
                **({'pitch_binding': binding} if binding else {}))
            if result['timbre'].get('cache_hit'):
                print(f'{title}音色分析已复用，正在应用参数设置。', flush=True)
        decision = resolve_loudness_compensation(
            loudness_compensation, calibration_applied=calibration_applied,
            has_tension='tension' in timbre, has_breathiness='breathiness' in timbre)
        if result['status'] != 'applied' and decision['apply']:
            decision.update(apply=False, reason='no_loudness')
        acoustic = result.get('timbre', {})
        measurements = {'loudness': result, **acoustic.get('parameters', {})}
        if 'falsetto' in acoustic:
            measurements['falsetto'] = acoustic['falsetto']
        proposed = build_track_expression_proposal(
            source.get('track_index', vocal_indices[index]), track['name'], source['path'], strength, measurements,
            metadata={'loudness_compensation': decision, 'voice': source['voice']})
        expression.tracks.append(proposed)
        if timbre:
            for name, measured in result['timbre']['parameters'].items():
                if measured['status'] == 'applied':
                    curve = automation(proposed.curves[name].points(), clock, offset,
                                       mode='cubic' if name == 'mouthOpening' and density_mode != 'editable' else 'linear')
                    group.setdefault('parameters', {})[name] = curve
                    measured['written_points'] = len(curve['points']) // 2
                    print(f"{title}{CONTROL_NAMES[name]}：已生成 {measured['written_points']} 个关键点。", flush=True)
                else:
                    reason = SKIP_REASONS.get(measured.get('reason'), '缺少可靠的分析结果')
                    print(f'{title}{CONTROL_NAMES[name]}：{reason}，未生成新曲线，保留已有设置。', flush=True)
        if result['status'] == 'applied':
            if decision['apply']:
                _compensate_loudness(result, strength)
            curve = automation(result['points'], clock, offset)
            group.setdefault('parameters', {})['loudness'] = curve
            result['written_points'] = len(curve['points']) // 2
            print(f"{title}参考力度：{result['written_points']} 个关键点，变化范围 {result['gain_min_db']:+.1f} 至 {result['gain_max_db']:+.1f} dB。", flush=True)
        elif dynamics:
            print(f'{title}参考力度：有效信号或力度变化不足，未添加曲线。', flush=True)
        if phoneme_timing:
            changed = []
            proposed.events['phoneme_timing'] = estimate_phoneme_timing(intervals, phonemes, strength=strength)['notes']
            for event in proposed.events['phoneme_timing']:
                proposal = event.copy()
                note_index = proposal.pop('note_index')
                note = group['notes'][note_index]
                if not singing_lyric(note['lyrics']):
                    continue
                attributes = note.get('attributes', {})
                native = {field: proposal[name] for name, field in SVP_PHONEME_ATTRIBUTES.items()}
                if attributes.keys() & (proposal.keys() | native.keys() | {'phonemes'}):
                    continue
                note['attributes'] = {**attributes, **proposal, **native}
                changed.append(note_index)
            result['phoneme_timing_notes'] = changed
        if auto_breath:
            cancel()
            breath_pitch, breath_pitch_source = _resolve_breath_pitch(source, binding)
            breaths = detect_breaths(source['path'], intervals, rmvpe_pitch=breath_pitch, phonemes=phonemes)
            proposed.events['auto_breath'] = breaths
            result['breath_diagnostics'] = {
                'voiced_exclusion_used': breath_pitch is not None,
                'pitch_source': breath_pitch_source,
            }
    if auto_breath:
        _write_breaths(vocals, expression.tracks, reports, clock)
    if finalize:
        from vwa.tuning.tuning_expression_helpers import finalize_expression
        density = finalize_expression(output, mode=density_mode, cancel=cancel,
                                      generated_channels=requested)
        deferred = []
    else:
        density = {'status': 'deferred', 'deferred': True, 'mode': density_mode}
        deferred = ['expression_density']
    cancel()
    _parameter_statuses(output, reports, requested)
    wanted = {**dict.fromkeys(requested, True), 'auto_breath': auto_breath, 'phoneme_timing': phoneme_timing,
              'falsetto': bool({'tension', 'breathiness'} & set(timbre)), **(requested_features or {})}
    written = {key for row in reports for key, state in row['parameter_status'].items() if state['status'] == 'applied'}
    for row in reports:
        if row.get('phoneme_timing_notes'):
            written.add('phoneme_timing')
        if row.get('inserted_breath_notes'):
            written.add('auto_breath')
        if row.get('timbre', {}).get('falsetto_synergy_applied'):
            written.add('falsetto')
    result = {'enabled': True, 'strength': strength, 'algorithm_version': ALGORITHM_VERSION,
              'expression_proposal': expression.summary(),
              'capability_negotiation': negotiate_expression(expression, capabilities, requested=wanted, written=written),
              'expression_density': density, 'deferred': deferred,
              'scope': 'svp_expression' if timbre or auto_breath or phoneme_timing else 'svp_loudness', 'parameters':
              requested, 'tracks': reports}
    return output, result


def apply_svp(path, sources, strength=.6, cancel=lambda: None, *, dynamics=True, timbre=(), feature_cache=None,
              density_mode='editable', finalize=True, loudness_compensation='auto', calibration_applied=False):
    """Enrich only generated main vocal groups, keeping notes/pitch/accompaniment intact."""
    path = Path(path)
    raw = path.read_bytes()
    data = json.loads(raw.removesuffix(b'\x00').decode('utf-8-sig'))
    output, report = apply_project(data, sources, strength, cancel, dynamics=dynamics, timbre=timbre,
        feature_cache=feature_cache, density_mode=density_mode, finalize=finalize,
        loudness_compensation=loudness_compensation, calibration_applied=calibration_applied)
    serialized = json.dumps(output, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    saved = json.loads(serialized)
    _parameter_statuses(saved, report['tracks'], report['parameters'])
    atomic_write_bytes(path, serialized + (b'\x00' if raw.endswith(b'\x00') else b''))
    return report
