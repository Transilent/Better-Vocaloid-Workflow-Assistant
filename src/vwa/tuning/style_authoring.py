"""Turn reference performances into portable note-relative style recipes."""

import argparse
from copy import deepcopy
from dataclasses import dataclass
import math
from pathlib import Path
import sys
import uuid

import numpy as np

from vwa.analysis import vocal_analyzer
from vwa.app.common import file_hash, native_path
from vwa.tuning.tuning_expression_helpers import STYLE_CONTROL_NAMES
from vwa.tuning.preset_documents import (CONTRACTS, STYLE_PITCH_CAPABILITY, STYLE_PITCH_CONTRACT, STYLE_PITCH_MAX_CENTS,
                              STYLE_ACTION_BOUNDS, STYLE_NOTE_FIELDS, STYLE_PHRASE_FIELDS, STYLE_STRUCTURE_CAPABILITY,
                              STYLE_STRUCTURE_CONTRACT, active_style_action, encode_document,
                              read_regular_bytes, validate_document)
from vwa.tuning.style_catalog import VISIBLE_STYLES, style_color, style_description, style_label, technique_color
from vwa.tuning.style_pitch import (CONNECTION_FRACTION, CONNECTION_GAP, CONNECTION_PEAK, EXTERNAL_EDGE_SECONDS,
                         EXTERNAL_MIN_NOTE_SECONDS, EXTERNAL_PEAKS, connection_position, pitch_structure_seed)
from vwa.tuning.preset_documents import freeze_recipe
from vwa.tuning.style_patch import RECIPE_CAPABILITY, recipe_has_pitch
from vwa.tuning.style_measurement import ALIGNMENT_RADIUS, ReferenceTiming, align_reference_pitch, measure_vibrato
from vwa.tuning.style_presets import (DETAIL_DEFAULTS, LONG_NOTE_SECONDS, PHRASE_GAP, PRESETS,
                           _curve, _note_weights, _phrase_weights,
                           structure_definition, time_range_settings)


PHASES = np.linspace(0, 1, 9)
EDGE_FRACTION = .35
MAX_REFERENCE_SECONDS = 120.
MAX_REFERENCE_NOTES = 128
MIN_DYNAMICS_SECONDS = .12
MIN_PAIRED_PITCH_COVERAGE = .40
PAIRED_PITCH_TOLERANCE = 1.8  # semitones
TIMBRE_CHANNELS = tuple(name for name in STYLE_CONTROL_NAMES if name != 'loudness')
TIMBRE_BOUNDS = {'tension': (-.35, .35), 'breathiness': (-.30, .30), 'voicing': (-.18, 0.)}
TIMBRE_RESOLUTION = {'tension': .008, 'breathiness': .008, 'voicing': .003}
TIMBRE_PHASES = np.clip(PHASES, .05, .95)
REFERENCE_POSITIONS = ('onset', 'release', 'repeated', 'rising', 'falling', 'sustain')
REFERENCE_CONNECTION_SECONDS = .10
_DYNAMICS = {'vpr': 'dynamics', 'vprx': 'dynamics', 'vsqx': 'dynamics', 'ustx': 'dyn', 'acep': 'energy'}
_UNAUTHORED = object()


@dataclass(frozen=True)
class ReferenceNote:
    part: object
    source_index: int
    start: float
    end: float
    key: int
    lyric: str

    @property
    def duration(self):
        return self.end - self.start

    @property
    def identity(self):
        return self.start, self.end, self.key, self.lyric


def _score(path, track_index=None, *, snapshot=None, allow_empty=False):
    from vwa.tuning.tuning_workflow import read_source, score_layout

    if snapshot is None:
        snapshot = read_source(path)
    elif snapshot.path != Path(path).resolve():
        raise ValueError('参考工程已变化，请重新载入。')
    score, layout = score_layout(snapshot.data, snapshot.format)
    tracks = [track for track in layout.tracks if track.instrumental is False and (track.note_count or allow_empty)]
    if not tracks:
        raise ValueError('参考工程中没有可读取的演唱轨。')
    index = tracks[0].index if track_index is None else track_index
    if type(index) is not int or not any(track.index == index for track in tracks):
        raise ValueError('请选择参考工程的演唱轨。')
    return snapshot, score, layout, tracks, index


def _notes(layout, index, *, ordered=True):
    from vwa.tuning.tuning_pitch_layer import _singing_lyric

    notes = []
    for placement in layout.tracks[index].placements:
        part = layout.native.parts[index, placement.key]
        for note in placement.notes:
            key = note.pitch
            if type(key) not in (int, float) or not 0 <= key <= 127 or key != int(key):
                continue
            lyric = note.data.get('lyrics', '')
            attr = note.data.get('attributes')
            singing = (isinstance(lyric, str) and _singing_lyric(lyric)
                       and str(note.data.get('musicalType', '')).casefold() != 'rap'
                       and note.data.get('muted') is not True
                       and not (isinstance(attr, dict) and attr.get('muted') is True))
            start, end = (layout.clock.to_seconds(tick) for tick in (note.start, note.end))
            if start < end:
                notes.append((ReferenceNote(part, note.index, start, end, int(key), lyric), singing))
    return _ordered_rows(notes) if ordered else notes


def _ordered_rows(rows):
    return sorted(rows, key=lambda pair: (pair[0].start, pair[0].end))


def inspect_reference(path):
    snapshot, score, layout, tracks, _ = _score(path)
    choices = []
    for track in tracks:
        notes = [note for note, singing in _notes(layout, track.index) if singing]
        if not notes:
            continue
        first = notes[0].start
        # Start with a short phrase and let the author choose a wider range.
        end = max((note.end for note in notes if note.end <= first + 12), default=notes[0].end)
        choices.append({'index': track.index, 'name': score['tracks'][track.index].get('name') or str(track.index + 1),
                        'start': first, 'end': end, 'last': max(n.end for n in notes)})
    if not choices:
        raise ValueError('参考工程中没有可分析的演唱音符。')
    return {'path': str(snapshot.path), 'sha256': snapshot.sha256, 'format': snapshot.format, 'tracks': choices}


def _eligible_notes(rows, span=None):
    overlaps = set()
    farthest = -1
    for i, (note, _) in enumerate(rows):
        if farthest >= 0 and note.start < rows[farthest][0].end - 1e-7:
            overlaps.update((i, farthest))
        if farthest < 0 or note.end > rows[farthest][0].end:
            farthest = i
    notes, excluded = [], {'overlap': 0, 'short': 0, 'non_vocal': 0, 'cut': 0}
    for i, (note, singing) in enumerate(rows):
        if span is not None:
            start, end = span
            if note.end <= start + 1e-7 or note.start >= end - 1e-7:
                continue
            if note.start < start - .00051 or note.end > end + .00051:
                excluded['cut'] += 1
                continue
        if not singing:
            excluded['non_vocal'] += 1
        elif i in overlaps:
            excluded['overlap'] += 1
        elif note.duration < MIN_DYNAMICS_SECONDS - 1e-9:
            excluded['short'] += 1
        else:
            notes.append(note)
    return notes, excluded


def project_card_span(snapshot, track_index):
    """Select the most complete eligible note evidence within the reference budget."""
    _, _, layout, _, index = _score(snapshot.path, track_index, snapshot=snapshot)
    notes, _ = _eligible_notes(_notes(layout, index))
    if not notes:
        return None
    windows = _core_windows(_phrases(notes), (0., MAX_REFERENCE_SECONDS))
    best = max(windows, key=lambda row: row[1] - row[0], default=None)
    return (notes[best[0]].start, notes[best[1] - 1].end) if best else None


def _selection(rows, span):
    if not rows:
        raise ValueError('参考轨道没有可分析的音符。')
    start, end = time_range_settings(span or (rows[0][0].start, max(note.end for note, _ in rows)))
    if end - start > MAX_REFERENCE_SECONDS:
        raise ValueError('请选择不超过 120 秒的参考唱段。')
    notes, excluded = _eligible_notes(rows, (start, end))
    if not notes:
        raise ValueError('请选中至少一个完整、非重叠的演唱音符。')
    if len(notes) > MAX_REFERENCE_NOTES:
        raise ValueError('参考唱段最多分析 128 个音符，请缩小范围。')
    return notes, excluded


def _phrases(notes):
    phrases = []
    for note in notes:
        if not phrases or note.start - phrases[-1][-1].end > PHRASE_GAP + 1e-9:
            phrases.append([])
        phrases[-1].append(note)
    return phrases


def _reference_loudness(path, cancel):
    times, db, metadata = vocal_analyzer.perceptual_loudness_frames(path, cancel)
    # Very short inputs can return fewer frames than the style analysis can use.
    # Keep their finite frames so the usual note-coverage check can reject them.
    valid = np.isfinite(times) & np.isfinite(db)
    return times[valid], db[valid], metadata


def _pitch_track(path, window, cancel, progress, pitch_result=None):
    if pitch_result is None:
        step, midi = _dry_pitch(path, window, cancel, progress)
        return window[0] + np.arange(len(midi)) * step, midi
    midi = np.asarray(pitch_result.midi_pitch, dtype=float)
    voiced = np.asarray(pitch_result.voiced_mask, dtype=bool)
    return np.arange(len(midi)) * pitch_result.time_step_seconds, np.where(voiced, midi, np.nan)


def _reference_timbre(path, notes, offset, cache, cancel):
    from vwa.tuning.vocal_timbre import cached_features

    # Preparation keys WORLD features on the complete score in project order.
    # Score filtering and span selection happen after the cache lookup.
    geometry = [(note.start - offset, note.end - offset, note.key) for note in notes]
    try:
        return cached_features(path, geometry, cache, cancel)
    except InterruptedError:
        raise
    except (ImportError, OSError, RuntimeError, ValueError):
        return None, {}


def _robust_range(values):
    if len(values) < 4:
        return 0.
    low, high = np.percentile(values, (10, 90), axis=0)
    return high - low


def _span_metrics(notes, offset, loudness, pitch_track, timbre, cancel):
    times, db, _ = loudness
    grid, midi = pitch_track
    active, agreement, richness = [], [], []
    intervals = [(note.start - offset, note.end - offset) for note in notes]
    levels = [db[a:b] for a, b in np.searchsorted(times, intervals)]
    note_levels = np.concatenate(levels)
    gate = max(-85., float(np.percentile(note_levels, 90)) - 30.) if len(note_levels) else -85.
    for note, interval, level in zip(notes, intervals, levels):
        cancel()
        a, b = np.searchsorted(grid, interval)
        values = midi[a:b] - note.key
        matched = np.isfinite(values) & (abs(values) <= PAIRED_PITCH_TOLERANCE)
        active.append(float(np.mean(level > gate)) if len(level) else 0.)
        agreement.append(float(np.mean(matched)) if len(values) else 0.)
        dynamics = _robust_range(level[level > gate]) / 8.
        inflection = _robust_range(values[matched]) / .6
        excursions = [dynamics, inflection]
        if timbre is not None:
            a, b = np.searchsorted(timbre[:, 0], interval)
            frames = timbre[a:b]
            variation = _robust_range(frames[frames[:, 6] > 0, 1:4])
            excursions.append(float(np.mean(np.clip(np.divide(variation, [8., 12., .22]), 0., 1.))))
        richness.append(float(np.mean(np.clip(excursions, 0., 1.))))
    return np.column_stack((active, agreement, richness))


def _core_windows(phrases, target):
    """Yield complete phrase windows, then note windows for oversized phrases."""
    notes = [note for phrase in phrases for note in phrase]
    ends = np.cumsum([0, *(len(phrase) for phrase in phrases)])
    minimum, maximum = target
    complete = False
    for i, left in enumerate(ends[:-1]):
        for right in ends[i + 1:]:
            seconds = notes[right - 1].end - notes[left].start
            if right - left > MAX_REFERENCE_NOTES or seconds > MAX_REFERENCE_SECONDS:
                break
            if minimum <= seconds <= maximum:
                complete = True
            yield left, right, False
            if seconds >= maximum:
                break
    if complete:
        return
    for first, last in zip(ends, ends[1:]):
        if last - first <= MAX_REFERENCE_NOTES and notes[last - 1].end - notes[first].start <= maximum:
            continue
        for left in range(first, last):
            right = left + 1
            while right <= min(last, left + MAX_REFERENCE_NOTES):
                seconds = notes[right - 1].end - notes[left].start
                if seconds > min(maximum, MAX_REFERENCE_SECONDS):
                    break
                yield left, right, left != first or right != last
                right += 1


def _core_span(notes, *, offset, target, loudness, pitch_track, timbre, cancel):
    _, _, metadata = loudness
    wetness = float(metadata['side_mid_db'])
    result = {'span': None, 'method': 'auto_core_span', 'note_count': 0, 'phrase_count': 0,
              'quality_tier': 'low', 'source_purity': 'unverified', 'wetness_db': wetness,
              'dereverb_bypass_applied': bool(metadata.get('dereverb_bypass_applied')),
              'warnings': ['wet_vocal'] if wetness > -14. else []}
    notes = [n for n in notes if n.start - offset >= -.001
             and n.end - offset <= metadata['duration_seconds'] + .001 and n.duration <= MAX_REFERENCE_SECONDS]
    if not notes:
        result['warnings'].append('no_eligible_notes')
        return result

    phrases = _phrases(notes)
    metrics = _span_metrics(notes, offset, loudness, pitch_track, timbre, cancel)
    lengths = np.asarray([note.duration for note in notes])
    prefix = np.vstack((np.zeros(4), np.cumsum(np.column_stack((lengths, metrics * lengths[:, None])), axis=0)))
    minimum, maximum = target
    full = len(notes) <= MAX_REFERENCE_NOTES and notes[-1].end - notes[0].start <= maximum
    windows = [(0, len(notes), False)] if full else _core_windows(phrases, target)
    best = None
    for left, right, split in windows:
        cancel()
        start, end = notes[left].start, notes[right - 1].end
        seconds = end - start
        total, activity, match, richness = prefix[right] - prefix[left]
        continuity = min(1., activity / seconds)
        pitch_agreement, richness = match / total, richness / total
        score = .30 * continuity + .35 * pitch_agreement + .35 * richness
        # Prefer the requested duration and intact phrases. Scale the fallback
        # score by how closely the window meets the duration target.
        in_range = minimum <= seconds <= maximum
        duration_factor = min(1., seconds / minimum, maximum / seconds)
        rank = (in_range, not split, score * duration_factor, seconds, -start)
        if best is None or rank > best:
            best = rank
            quality = 'high' if pitch_agreement >= .75 and continuity >= .55 and right - left >= 4 else (
                'medium' if pitch_agreement >= .45 and continuity >= .25 else 'low')
            result.update(span=[start, end], note_count=int(right - left),
                          phrase_count=len(_phrases(notes[left:right])), quality_tier=quality,
                          score=round(float(score), 3), continuity=round(float(continuity), 3),
                          pitch_agreement=round(float(pitch_agreement), 3), richness=round(float(richness), 3))
    if full:
        result['method'] = 'full_short_clip'
    if best is None:
        result['warnings'].append('no_eligible_notes')
    else:
        if not best[1]:
            result['warnings'].append('phrase_split')
        if result['pitch_agreement'] < .55:
            result['warnings'].append('low_pitch_agreement')
    return result


def select_core_span(rows, audio_path, *, offset=0.0, pitch_result=None, target_seconds=(30.0, 60.0),
                     cancel=lambda: None, progress=lambda _s: None):
    """Choose a representative span from (ReferenceNote, singing) score rows."""
    if not math.isfinite(offset):
        raise ValueError('The audio offset must be finite.')
    minimum, maximum = time_range_settings(target_seconds)
    if not 0 < minimum <= min(maximum, MAX_REFERENCE_SECONDS):
        raise ValueError('Invalid core span duration.')
    rows = _ordered_rows(rows)
    notes, _ = _eligible_notes(rows)
    progress('正在核对干声的音符覆盖…')
    loudness = _reference_loudness(audio_path, cancel)
    duration = loudness[2]['duration_seconds']
    pitch = _pitch_track(audio_path, (0., duration), cancel, progress, pitch_result) if notes else ([], [])
    needs_ranking = notes and (len(notes) > MAX_REFERENCE_NOTES or notes[-1].end - notes[0].start > maximum)
    timbre, _ = (_reference_timbre(audio_path, [note for note, _ in rows], offset, None, cancel)
                 if needs_ranking else (None, {}))
    return _core_span(notes, offset=offset, target=(minimum, min(maximum, MAX_REFERENCE_SECONDS)),
                      loudness=loudness, pitch_track=pitch, timbre=timbre, cancel=cancel)


def _note_positions(rows, notes):
    """Classify selected notes with their real neighbors, even outside the selection."""
    positions = {note.identity: {} for note in notes}
    for i, (note, singing) in enumerate(rows):
        if not singing or note.identity not in positions:
            continue
        kinds = positions[note.identity]
        if note.duration + 1e-9 >= LONG_NOTE_SECONDS:
            kinds['sustain'] = None
        if note.duration < EXTERNAL_MIN_NOTE_SECONDS:
            continue
        previous = rows[i - 1][0] if i and rows[i - 1][1] else None
        following = rows[i + 1][0] if i + 1 < len(rows) and rows[i + 1][1] else None
        if previous is None or note.start - previous.end > PHRASE_GAP + 1e-9:
            kinds['onset'] = None
        elif (note.start - previous.end <= CONNECTION_GAP + 1e-9
              and previous.identity in positions and previous.duration >= EXTERNAL_MIN_NOTE_SECONDS):
            kinds[connection_position(note.key - previous.key)] = previous.identity
        if following is None or following.start - note.end > PHRASE_GAP + 1e-9:
            kinds['release'] = None
    return positions


def _native_gain(snapshot, layout, note, times, cache):
    from vwa.tuning.tuning_sources import _curve as native_curve

    fmt, part = snapshot.format, note.part.placement
    if fmt not in _DYNAMICS and fmt != 'svp':
        return None
    if note.part.path not in cache:
        if fmt == 'svp':
            params = note.part.raw.get('parameters', {})
            try:
                cache[note.part.path] = _curve(params.get('loudness'), channel='loudness') if isinstance(params, dict) else None
            except ValueError:
                cache[note.part.path] = None
        else:
            data = layout.sequence if fmt == 'vsqx' else snapshot.data
            cache[note.part.path] = native_curve(data, fmt, part, _DYNAMICS[fmt])[1]
    source = cache[note.part.path]
    if source is None:
        return None
    local = np.asarray([(layout.clock.to_position(float(t)) - part.offset) / layout.clock.step for t in times])
    if fmt == 'svp':
        xs, ys = source
        return np.interp(local, xs, ys) if xs else _UNAUTHORED
    if fmt in ('vpr', 'vprx', 'vsqx'):
        from vwa.formats.vocaloid_pitch import step_values
        from vwa.formats.vpr_adapter import CONTROLLERS, DYN

        if not source['events']:
            return _UNAUTHORED
        default = CONTROLLERS[DYN][0]
        values = step_values(local, source['events'], default)
        return (values - default) / 4. if np.all(values) else None
    if fmt == 'ustx':
        from vwa.formats.ustx_adapter import CHANNELS, _native_samples

        if not source['xs']:
            return _UNAUTHORED
        values = _native_samples(np.rint(local).astype(int), source['xs'], source['ys'])
        return values / CHANNELS['dyn'][1] if np.all(values > CHANNELS['dyn'][2]) else None
    # ACE's VWA energy adapter uses a relative linear gain with neutral 1.
    gain = np.ones(len(local))
    authored = np.zeros(len(local), dtype=bool)
    for segment in source:
        indices = np.rint(local).astype(int) - segment['offset']
        active = (indices >= 0) & (indices < len(segment['values']))
        gain[active] = np.asarray(segment['values'], dtype=float)[indices[active]]
        authored |= active
    if not authored.any():
        return _UNAUTHORED
    return 20. * np.log10(gain) if np.all(np.isfinite(gain) & (gain > 0)) else None


def _pitch_samples(snapshot, layout, note, times, cache, *, include_default=False):
    from vwa.tuning.tuning_native_pitch import _collect, sample_authored_pitch

    part = note.part.placement
    if snapshot.format == 'svp' and part.ref.get('systemPitchDelta'):
        return None
    if snapshot.format in ('vpr', 'vprx') and note.part.notes[note.source_index].get('directPitches'):
        return None
    if note.part.path not in cache:
        data = layout.sequence if snapshot.format == 'vsqx' else snapshot.data
        if snapshot.format == 'vsqx':
            from vwa.tuning.tuning_native import at_path
            raw = at_path(data, note.part.path)
            raw = dict(raw, controllers=layout.analysis_controllers(part.track_index, part.index))
        else:
            raw = note.part.raw
        cache[note.part.path] = _collect(data, snapshot.format, raw)
    curves = cache[note.part.path]
    if not curves and include_default and snapshot.format == 'svp':
        params = note.part.raw.get('parameters', {})
        if (isinstance(params, dict) and not note.part.raw.get('pitchControls')
                and 'pitchDelta' not in params):
            return np.zeros(len(times))
    coords = np.asarray([(layout.clock.to_position(float(t)) - part.offset) / layout.clock.step for t in times])
    return sample_authored_pitch(curves, coords, note.key)


def _edge_times(note):
    width = min(EXTERNAL_EDGE_SECONDS, EDGE_FRACTION * note.duration)
    return np.asarray([note.start + EXTERNAL_PEAKS['onset'] * width,
                       note.end - (1 - EXTERNAL_PEAKS['release']) * width])


def _relative_pitch(note, sample, times):
    if note.duration < EXTERNAL_MIN_NOTE_SECONDS:
        return None
    core = note.start + note.duration * np.linspace(.42, .58, 5)
    values = sample(np.r_[times, core])
    if values is None or not np.isfinite(values).all() or np.ptp(values[-5:]) > 75:
        return None
    relative = values[:-5] - np.median(values[-5:])
    if np.any(abs(relative) > 250):
        return None
    return relative


PITCH_PHASES = np.linspace(0., 1., 21)


def _measure_pitch(note, sample, kinds, edges, localized, *, pitch_contours=None, vibrato_samples=None,
                   vibrato_source=None):
    identity = note.identity
    edge = _relative_pitch(note, sample, _edge_times(note))
    if edge is not None:
        edges[identity] = edge
    if pitch_contours is not None and note.duration >= EXTERNAL_MIN_NOTE_SECONDS:
        contour = _relative_pitch(note, sample, note.start + PITCH_PHASES * note.duration)
        if contour is not None and np.isfinite(contour).all():
            pitch_contours[identity] = contour
    if vibrato_samples is not None:
        begin, end, oscillator = vibrato_source or (note.start, note.end, sample)
        duration = end - begin
        # Bound the fit cost while letting very long notes contain late vibrato.
        for section in np.arange(0., max(0., duration - .42), 1.8):
            length = min(2.4, duration - section)
            grid = np.arange(0., length, .0125)
            values = oscillator(begin + section + grid)
            if values is not None and (fit := measure_vibrato(grid, values, length)):
                vibrato_samples.append((fit.depth, fit.rate, float(section + fit.onset), float(section + fit.end)))
                break
    for kind in kinds:
        if kind == 'sustain':
            continue
        if kind in EXTERNAL_PEAKS:
            width = min(EXTERNAL_EDGE_SECONDS, EDGE_FRACTION * note.duration)
            peak = EXTERNAL_PEAKS[kind]
            instant = note.start + peak * width if kind == 'onset' else note.end - (1 - peak) * width
            relative = edge[0 if kind == 'onset' else 1] if edge is not None else None
        else:
            width = min(REFERENCE_CONNECTION_SECONDS, CONNECTION_FRACTION * note.duration)
            instant = note.start + CONNECTION_PEAK * width
            relative = None
        if relative is None:
            values = _relative_pitch(note, sample, [instant])
            if values is None:
                continue
            relative = values[0]
        localized.setdefault(identity, {})[kind] = (float(relative), width)


def _vibrato_summary(samples):
    if not samples:
        return None, None
    depth, rate, onset, end = np.median(samples, axis=0)
    measured = {'notes': len(samples), 'depth_peak_cents': round(float(depth), 1), 'rate_hz': round(float(rate), 2),
                'start_seconds': round(float(onset), 3), 'end_seconds': round(float(end), 3)}
    # The executable v3 recipe uses the existing engine limits. Keep the raw measurement separately.
    action = {'depth': min(60., measured['depth_peak_cents']), 'rate': min(8., max(4., measured['rate_hz'])),
              'delay': min(.80, max(.10, measured['start_seconds']))}
    return action, measured


def _sustain_amount(note, values):
    # Fit only the long-note arc, with a free level and slope over its middle half.
    phases = PHASES[2:7]
    timing = {'onset': .14, 'release': .22, 'sustain_arc': {'loudness': 1.}}
    basis = _note_weights(phases * note.duration, [(0., note.duration)], (), (0., 0., 0.),
                          timing, {}, DETAIL_DEFAULTS, 'loudness')
    model = np.column_stack((np.ones(len(phases)), phases, basis))
    return float(np.linalg.lstsq(model, values[2:7], rcond=None)[0][-1])


def _position_summary(positions, notes, loudness, localized):
    counts = {kind: 0 for kind in REFERENCE_POSITIONS}
    samples_by_position = {kind: [] for kind in REFERENCE_POSITIONS}
    for note in notes:
        identity = note.identity
        for kind in positions[identity]:
            counts[kind] += 1
            if kind == 'sustain' and identity in loudness:
                samples_by_position[kind].append((_sustain_amount(note, loudness[identity]), note.duration))
            elif kind in localized.get(identity, {}):
                samples_by_position[kind].append(localized[identity][kind])
    rows = []
    for kind, count in counts.items():
        samples = samples_by_position[kind]
        result = {'id': kind, 'count': count, 'observed': len(samples), 'adoptable': False}
        if samples:
            amounts, widths = np.asarray(samples).T
            median = float(np.median(amounts))
            threshold = .30 if kind == 'sustain' else 4.
            agreement = int(np.count_nonzero(amounts * np.sign(median) >= threshold))
            result.update(median=round(median, 2), minimum=round(float(amounts.min()), 2),
                          maximum=round(float(amounts.max()), 2), seconds=float(np.median(widths)),
                          adoptable=abs(median) >= threshold and 3 * agreement >= 2 * len(samples))
        rows.append(result)
    return rows


class _ReferenceCoverageError(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def _dry_measurements(path, notes, offset, pitch, positions, localized, *, automatic=False, review_only=False, cancel, progress,
                      pitch_contours=None, vibrato_samples=None, loudness_frames=None, pitch_track=None):
    import soundfile as sf

    if type(offset) not in (int, float) or not math.isfinite(offset):
        raise ValueError('请输入干声 0 秒对应的工程时间。')
    info = sf.info(str(path))
    if info.samplerate <= 0 or info.frames <= 0 or info.format not in ('WAV', 'WAVEX', 'RF64'):
        raise ValueError('请选择可读取且包含有效采样的 WAV 干声。')
    duration = info.frames / info.samplerate
    start, end = min(n.start for n in notes) - offset, max(n.end for n in notes) - offset
    refine = automatic and pitch and not review_only
    timing = ReferenceTiming(offset, 'global_rms' if automatic else 'fixed')
    padding = .12 + ALIGNMENT_RADIUS if refine else .12
    window = max(0., start - padding), min(duration, end + padding)
    times, db, metadata = loudness_frames if loudness_frames is not None else _reference_loudness(path, cancel)
    active_window = (times >= window[0]) & (times < window[1])
    times, db = times[active_window], db[active_window]
    if window[0] < window[1]:
        progress('正在核对干声的音符覆盖…')
        if refine:
            grid, midi = pitch_track if pitch_track is not None else _pitch_track(path, window, cancel, progress)
            timing = align_reference_pitch(notes, grid, midi, offset, cancel)
    bounds = [tuple(map(float, timing.audio_time(np.array([note.start, note.end])))) for note in notes]
    inside = np.zeros(len(times), dtype=bool)
    for a, b in bounds:
        inside |= (times >= a) & (times < b)
    gate = max(-85., float(np.percentile(db[inside], 90)) - 30.) if inside.any() else -85.
    usable = db > gate
    loudness, checked = {}, []
    for note, (a, b) in zip(notes, bounds):
        cancel()
        lo, hi = np.searchsorted(times, (a, b))
        fraction = float(np.mean(usable[lo:hi])) if hi > lo else 0.
        entry = {'start': note.start, 'end': note.end, 'lyric': note.lyric,
                 'audio_start': a, 'audio_end': b,
                 'active_fraction': round(fraction, 3), 'state': 'covered'}
        checked.append(entry)
        # Permit a rounding error at the file end, while requiring the note's whole time span.
        if a < -.001 or b > duration + .001:
            entry['state'] = 'outside_audio'
            continue
        if hi - lo < 4 or fraction < .55:
            entry['state'] = 'low_activity'
            continue
        core_start, core_end = timing.audio_time(np.array([note.start + note.duration * .18, note.end - note.duration * .18]))
        core = (times[lo:hi] >= core_start) & (times[lo:hi] <= core_end)
        supported = db[lo:hi][core & usable[lo:hi]]
        if not len(supported):
            entry['state'] = 'low_activity'
            continue
        center = np.median(supported)
        # Use in-note edges instead of sampling adjacent notes or quiet gaps.
        curve = np.interp(timing.audio_time(note.start + PHASES * note.duration), times[lo:hi], db[lo:hi])
        loudness[note.identity] = curve - center
    adequate = len(loudness) >= math.ceil(len(notes) * .6)
    coverage = float(np.mean(usable[inside])) if inside.any() else 0.
    evidence = {'mode': 'manual_audio_zero', **timing.report(), 'coarse_audio_zero_project_seconds': offset,
                'audio_duration_seconds': duration, 'samplerate': info.samplerate, 'channels': info.channels,
                'side_mid_db': metadata['side_mid_db'], 'dereverb_bypass_applied': metadata['dereverb_bypass_applied'],
                'accepted_notes': len(loudness), 'excluded_notes': len(notes) - len(loudness),
                'in_note_signal_fraction': round(coverage, 3), 'adequate': adequate, 'notes': checked}
    if np.count_nonzero(~inside) >= 10:
        evidence['rest_signal_fraction'] = round(float(np.mean(usable[~inside])), 3)
    if review_only:
        return loudness, {}, evidence
    if not adequate:
        raise _ReferenceCoverageError('insufficient_audio_coverage', '干声与所选音符的有效重合不足，请调整对齐偏移或重选唱段。')
    if not pitch:
        return loudness, {}, evidence

    if not refine:
        grid, midi = pitch_track if pitch_track is not None else _pitch_track(path, window, cancel, progress)
    matched = []
    for note, entry in zip(notes, checked):
        cancel()
        if note.identity not in loudness:
            continue
        center = timing.audio_time(np.array([note.start + .2 * note.duration, note.end - .2 * note.duration]))
        lo, hi = np.searchsorted(grid, center)
        core = midi[lo:hi]
        same_pitch = np.isfinite(core) & (abs(core - note.key) <= PAIRED_PITCH_TOLERANCE)
        if len(core) >= 3 and np.mean(same_pitch) >= .55:
            matched.append((note, entry['audio_start'], entry['audio_end']))
            entry['state'] = 'pitch_matched'
        else:
            entry['state'] = 'pitch_unconfirmed'
    evidence['pitch_matched_notes'] = len(matched)
    required = max(min(2, len(notes)), math.ceil(MIN_PAIRED_PITCH_COVERAGE * len(notes)))
    if len(matched) < required:
        raise _ReferenceCoverageError('insufficient_pitch_agreement', '参考音频与所选音符的音高匹配不足，请检查是否为同段人声干声。')

    # Activity alone may come from accompaniment. Measure dynamics only on confirmed notes.
    loudness = {note.identity: loudness[note.identity] for note, _, _ in matched}
    edges = {}
    for note, a, b in matched:
        cancel()

        def raw_pitch(query):
            return np.interp(query, grid, midi, left=np.nan, right=np.nan) * 100.

        def sample(query):
            values = raw_pitch(timing.audio_time(query))
            if abs(np.median(values[-5:]) - note.key * 100.) > PAIRED_PITCH_TOLERANCE * 100.:
                return None
            return values
        kinds = (kind for kind, predecessor in positions[note.identity].items()
                 if predecessor is None or predecessor in loudness)
        _measure_pitch(note, sample, kinds, edges, localized,
                       pitch_contours=pitch_contours, vibrato_samples=vibrato_samples,
                       vibrato_source=(a, b, raw_pitch))
    return loudness, edges, evidence


def _comparison_notes(layout, index, prior_layout, prior_index, span):
    start, end = span
    left, right = layout.clock, prior_layout.clock
    boundaries = {start, end, *(t for clock in (left, right) for t in clock.seconds if start < t < end)}
    if any(abs(left.to_position(t) - right.to_position(t)) > 1 for t in boundaries):
        raise ValueError('两份工程在选区内的速度或播放时间轴不同。')

    def signature(geometry, track):
        return sorted((note.start, note.end, note.key, str(note.lyric), singing)
                      for note, singing in _notes(geometry, track) if note.start < end and note.end > start)

    first, second = signature(layout, index), signature(prior_layout, prior_index)
    if first != second:
        raise ValueError('两份工程在选区内的音符时间、音高、歌词或演唱状态不同。')
    return len(first)


def _align_audio(path, notes, cancel, *, loudness_frames=None):
    from scipy.signal import correlate, correlation_lags

    times, db, _ = loudness_frames if loudness_frames is not None else _reference_loudness(path, cancel)
    if len(times) < 4:
        return 0.
    step = float(np.median(np.diff(times)))
    first = min(note.start for note in notes)
    count = int(np.ceil((max(note.end for note in notes) - first) / step)) + 1
    score = np.zeros(count)
    for note in notes:
        score[round((note.start - first) / step):round((note.end - first) / step)] = 1.
    if not score.any() or score.all():
        return 0.
    power = np.clip((db - np.percentile(db, 35)) / 24, 0, 1)
    values = correlate(power, score - score.mean(), mode='full', method='fft')
    lags = correlation_lags(len(power), len(score), mode='full')
    offsets = first - (times[0] + lags * step)
    valid = (lags >= 0) & (lags + len(score) <= len(power))
    if not valid.any():
        return 0.
    values[~valid] = -np.inf
    # Break ties in favour of recordings that already share the score's origin.
    maximum = float(values[valid].max())
    tied = np.flatnonzero(valid & (values >= maximum - max(.02, abs(maximum) * .01)))
    return float(offsets[tied[np.argmin(abs(offsets[tied]))]])


def _measure_timbre(notes, alignment, frames, cancel):
    from vwa.tuning.vocal_timbre import map_features

    bounds = {note.identity: (entry['audio_start'], entry['audio_end'])
              for note, entry in zip(notes, alignment['notes'])
              if entry['state'] in ('covered', 'pitch_matched')}
    if not bounds:
        return {}
    eligible = [note for note in notes if note.identity in bounds]
    start, end = np.searchsorted(frames[:, 0], (min(a for a, _ in bounds.values()) - .12,
                                               max(b for _, b in bounds.values()) + .12))
    if start == end:
        return {}
    controls = map_features(frames[start:end], list(bounds.values()), 1., TIMBRE_CHANNELS,
                            pitches=[note.key for note in eligible], preserve_samples=True)
    result = {}
    for channel, control in controls.items():
        cancel()
        if control['status'] != 'applied':
            continue
        times, values = np.asarray(control['points']).T
        samples, cores = [], {}
        for note in eligible:
            a, b = bounds[note.identity]
            left, right = np.searchsorted(times, (a, b))
            inside = times[left:right]
            if len(inside) < 4:
                continue
            phases = (inside - a) / (b - a)
            data = values[left:right]
            core = data[(phases >= .30) & (phases <= .70)]
            if len(core) < 2:
                continue
            baseline = float(np.percentile(core, 75)) if channel == 'voicing' else float(np.median(core))
            cores[note.identity] = baseline
            curve = []
            for phase in TIMBRE_PHASES:
                nearby = data[abs(phases - phase) <= .045]
                curve.append(float(np.median(nearby) if len(nearby) else np.interp(phase, phases, data)) - baseline)
            samples.append((note.duration, np.clip(curve, *TIMBRE_BOUNDS[channel]).tolist()))
        if samples:
            median = np.median([values for _, values in samples], axis=0)
            result[channel] = {'points': _phase_points(median, PHASES, 1., 4),
                               'samples': samples, 'phrase': _timbre_phrase(eligible, cores, channel)}
    return result


def _timbre_phrase(notes, cores, channel):
    phrases = _phrases(notes)
    buckets = {name: [] for name in STYLE_PHRASE_FIELDS}
    if len(phrases) >= 2:
        center = float(np.percentile(list(cores.values()), 75)) if channel == 'voicing' else float(np.median(list(cores.values())))
        for phrase in phrases:
            start, end = phrase[0].start, phrase[-1].end
            sections = {name: [] for name in STYLE_PHRASE_FIELDS}
            for note in phrase:
                if note.identity in cores:
                    phase = (.5 * (note.start + note.end) - start) / (end - start)
                    sections[STYLE_PHRASE_FIELDS[min(2, int(phase * 3))]].append(cores[note.identity] - center)
            for field, values in sections.items():
                if values:
                    buckets[field].append(float(np.median(values)))
    low, high = TIMBRE_BOUNDS[channel]
    return {field: round(float(np.clip(np.median(values), low * .25, high * .25)), 4) if len(values) >= 2 else 0.
            for field, values in buckets.items()}


def _phase_points(values, phases, limit, digits):
    return [[round(float(x), 4), round(float(y), digits)] for x, y in zip(phases, np.clip(values, -limit, limit))]


def analyze_reference(path, track_index=None, span=None, *, audio=None, audio_zero=0., pitch=False, snapshot=None,
                      before=None, before_track=None, expected_sha256=None, expected_before_sha256=None,
                      expected_audio_sha256=None, review_only=False, timbre=False, feature_cache=None,
                      voice='lead', auto_core=False, cancel=lambda: None, progress=lambda _s: None):
    """Read authored automation or measure a dry vocal against its aligned score."""
    cancel()
    progress('正在读取参考工程和演唱音符…')
    snapshot, _, layout, _, index = _score(path, track_index, snapshot=snapshot, allow_empty=auto_core)
    if expected_sha256 is not None and snapshot.sha256 != expected_sha256:
        raise ValueError('参考工程已变化，请重新载入。')
    raw_rows = _notes(layout, index, ordered=False)
    rows = _ordered_rows(raw_rows)
    if auto_core and (not audio or span is not None or audio_zero is None):
        raise ValueError('Core span selection requires audio on the project timeline and no manual span.')
    notes, excluded = _eligible_notes(rows) if auto_core else _selection(rows, span)
    localized, timbre_controls, timbre_metadata = {}, {}, {}
    core_span = None
    sources = {snapshot.path: snapshot.sha256}
    compared = None
    if audio and before:
        raise ValueError('请在对齐干声和原参数工程差值中选择一种。')
    if audio:
        audio = Path(audio).resolve()
        digest = file_hash(audio, check=cancel)
        if expected_audio_sha256 is not None and digest != expected_audio_sha256:
            raise ValueError('参考干声已变化，请重新选择并核对。')
        sources[audio] = digest
        automatic = audio_zero is None
        loudness_frames = _reference_loudness(audio, cancel)
        offset = _align_audio(audio, notes, cancel, loudness_frames=loudness_frames) if automatic else audio_zero
        if type(offset) not in (float, int) or not math.isfinite(offset):
            raise ValueError('请输入干声 0 秒对应的工程时间。')
        pitch_track = None
        if auto_core and notes:
            pitch_track = _pitch_track(audio, (0., loudness_frames[2]['duration_seconds']), cancel, progress)
        frames, cache = None, None
        measure_timbre = timbre and bool(notes) and not review_only
        if measure_timbre:
            if voice not in ('lead', 'backing', 'vocals'):
                raise ValueError('Invalid reference voice.')
            cache = Path(feature_cache) / (voice + '.timbre.npz') if feature_cache is not None else None
        geometry = [note for note, _ in raw_rows]
        if auto_core:
            if measure_timbre:
                frames, timbre_metadata = _reference_timbre(audio, geometry, offset, cache, cancel)
            core_span = _core_span(notes, offset=offset, target=(30., 60.), loudness=loudness_frames,
                                   pitch_track=pitch_track, timbre=frames, cancel=cancel)
            if core_span['span'] is None:
                return {'report': {'core_span': core_span, 'reason': 'no_eligible_notes'}}
            if measure_timbre and frames is None:
                core_span['warnings'].append('timbre_unavailable')
            eligible_rows = [(note, True) for note in notes]
            notes, excluded = _selection(rows, core_span['span'])
        positions = _note_positions(eligible_rows if auto_core else rows, notes)
        pitch_contours, vibrato_samples = {}, []
        try:
            loudness, edges, align = _dry_measurements(
                audio, notes, offset, pitch, positions, localized, automatic=automatic, review_only=review_only,
                cancel=cancel, progress=progress, pitch_contours=pitch_contours, vibrato_samples=vibrato_samples,
                loudness_frames=loudness_frames, pitch_track=pitch_track)
        except _ReferenceCoverageError as error:
            if not auto_core:
                raise
            return {'report': {'core_span': core_span, 'reason': error.reason,
                               'timbre_cache_hit': bool(timbre_metadata.get('cache_hit'))}}
        if measure_timbre and not auto_core:
            frames, timbre_metadata = _reference_timbre(audio, geometry, offset, cache, cancel)
        if frames is not None:
            timbre_controls = _measure_timbre(notes, align, frames, cancel)
        if automatic:
            align['mode'] = 'automatic_audio_alignment'
        mode = 'aligned_dry_vocal'
    else:
        positions = _note_positions(rows, notes)
        prior, prior_layout, previous = None, None, {}
        pitch_contours, vibrato_samples = {}, []
        if before:
            prior, _, prior_layout, _, prior_index = _score(before, before_track)
            if expected_before_sha256 is not None and prior.sha256 != expected_before_sha256:
                raise ValueError('对照底稿已变化，请重新载入。')
            if prior.format != snapshot.format:
                raise ValueError('参考与对照底稿需要使用相同的工程格式。')
            compared = _comparison_notes(layout, index, prior_layout, prior_index,
                                         span or (notes[0].start, max(note.end for note in notes)))
            prior_notes, _ = _selection(_notes(prior_layout, prior_index), span)
            if [n.identity for n in notes] != [n.identity for n in prior_notes]:
                raise ValueError('两份工程的可提取音符范围不同。')
            previous = {note.identity: old for note, old in zip(notes, prior_notes)}
            sources[prior.path] = prior.sha256
        loudness, edges, align = {}, {}, None
        gain_cache, before_cache, pitch_cache, prior_pitch_cache = {}, {}, {}, {}
        for note in notes:
            cancel()
            times = note.start + PHASES * note.duration
            gain = _native_gain(snapshot, layout, note, times, gain_cache)
            old = previous.get(note.identity)
            baseline = _native_gain(prior, prior_layout, old, times, before_cache) if old else _UNAUTHORED
            if gain is not None and baseline is not None and (gain is not _UNAUTHORED or baseline is not _UNAUTHORED):
                loudness[note.identity] = ((0. if gain is _UNAUTHORED else gain)
                                           - (0. if baseline is _UNAUTHORED else baseline))
            if pitch:
                def sample(query):
                    values = _pitch_samples(snapshot, layout, note, query, pitch_cache, include_default=old is not None)
                    if values is None or old is None:
                        return values
                    base = _pitch_samples(prior, prior_layout, old, query, prior_pitch_cache, include_default=True)
                    return None if base is None else values - base
                _measure_pitch(note, sample, positions[note.identity], edges, localized,
                               pitch_contours=pitch_contours, vibrato_samples=vibrato_samples)
        mode = 'native_difference' if before else 'authored_project'
    for source, sha in sources.items():
        if file_hash(source, check=cancel) != sha:
            raise ValueError('分析期间参考素材已改变，请重新提取。')
    points = []
    if loudness:
        values = np.median(list(loudness.values()), axis=0)
        points = _phase_points(values, PHASES, 12., 3)
    pitch_curve = []
    if pitch_contours:
        pvals = np.median(list(pitch_contours.values()), axis=0)
        pitch_curve = _phase_points(pvals, PITCH_PHASES, 240., 2)
    vibrato, vibrato_measurement = _vibrato_summary(vibrato_samples)
    gestures = []
    if edges:
        values = np.clip(np.median(list(edges.values()), axis=0), -STYLE_PITCH_MAX_CENTS, STYLE_PITCH_MAX_CENTS)
        gestures = [{'kind': kind, 'cents': round(float(value), 2), 'fraction': EDGE_FRACTION}
                    for kind, value in zip(('onset', 'release'), values) if abs(value) >= 4]
    position_rows = [] if review_only else _position_summary(positions, notes, loudness, localized)
    conn_samples = [
        (abs(float(r['median'])), float(r.get('seconds', 0.1)))
        for r in position_rows
        if r['id'] in ('rising', 'falling') and r.get('observed', 0) > 0 and 'median' in r and abs(float(r['median'])) >= 4.0
    ]
    connection = None
    if conn_samples:
        c_med = float(np.median([x[0] for x in conn_samples]))
        c_sec = float(np.median([x[1] for x in conn_samples]))
        connection = {
            'cents_per_semitone': round(min(25.0, max(1.0, c_med / 3.0)), 1),
            'seconds': round(max(0.025, min(0.24, c_sec)), 3),
        }
    pitch_count = len(edges.keys() | localized.keys() | pitch_contours.keys())
    return {'points': points, 'gestures': gestures, 'positions': position_rows, 'timbre': timbre_controls,
            'pitch_curve': pitch_curve, 'vibrato': vibrato, 'connection': connection,
            'audio_sha256': sources[audio] if audio else '',
            'report': {
        'source': mode, 'format': snapshot.format, 'track_index': index, 'notes': len(notes),
        'range_seconds': [notes[0].start, max(note.end for note in notes)],
        'typical_note_seconds': float(np.median([note.duration for note in notes])),
        'excluded': excluded, 'loudness_notes': len(loudness), 'pitch_requested': pitch,
        'pitch_notes': pitch_count, 'alignment': align, 'comparison_notes': compared,
        'core_span': core_span, 'side_mid_db': align['side_mid_db'] if align else None,
        'dereverb_bypass_applied': bool(align and align['dereverb_bypass_applied']),
        'timbre_cache_hit': bool(timbre_metadata.get('cache_hit')), 'timbre_f0_source': timbre_metadata.get('f0_source'),
        'vibrato_measurement': vibrato_measurement,
        'usable': align['adequate'] if align else bool(points or pitch_count)}}


DRY_VOCAL_SUFFIXES = frozenset(('.wav', '.mp3', '.flac', '.m4a', '.ogg', '.aac'))


def dry_reference_span(span):
    if span is None:
        return None
    if (not isinstance(span, (tuple, list)) or len(span) != 2
            or any(type(value) not in (int, float) or not math.isfinite(value) for value in span)
            or span[0] < 0 or not .24 <= span[1] - span[0] <= MAX_REFERENCE_SECONDS):
        raise ValueError('请选择 0.24 至 120 秒的有效干声区间。')
    return tuple(span)


def _ensure_dry_wav(audio_path, tmp_dir, span=None, cancel=lambda: None):
    """Return a readable WAV path for dry vocal analysis, decoding via ffmpeg when needed."""
    import soundfile as sf

    path = Path(audio_path).resolve()
    out_wav = Path(tmp_dir) / 'dry_decoded.wav'
    first, last = span or (0., MAX_REFERENCE_SECONDS)
    if path.suffix.casefold() == '.wav':
        try:
            info = sf.info(str(path))
            if info.samplerate > 0 and info.frames > 0 and info.format in ('WAV', 'WAVEX', 'RF64'):
                if span is None:
                    return path, info.frames / info.samplerate
                start = min(info.frames, round(first * info.samplerate))
                remaining = min(info.frames, round(last * info.samplerate)) - start
                if remaining < round(.24 * info.samplerate):
                    raise ValueError('所选干声区间过短或超出音频范围。')
                duration = remaining / info.samplerate
                with sf.SoundFile(str(path)) as source, sf.SoundFile(str(out_wav), 'w', info.samplerate,
                                                                     info.channels, subtype='FLOAT') as file:
                    source.seek(start)
                    while remaining > 0:
                        cancel()
                        frames = source.read(min(remaining, 65536), dtype='float32')
                        if not len(frames):
                            raise ValueError('分析期间参考素材已改变，请重新提取。')
                        file.write(frames)
                        remaining -= len(frames)
                return out_wav, duration
        except InterruptedError:
            raise
        except (OSError, RuntimeError):
            pass
    import subprocess
    from vwa.app.common import load_config, resolve_tools

    ffmpeg = resolve_tools(load_config(resolve_paths=False)).get('ffmpeg')
    if not ffmpeg or not Path(ffmpeg).is_file():
        raise ValueError('需要 FFmpeg 才能解码非 WAV 干声音频。')
    cmd = [
        str(ffmpeg), '-y', '-hide_banner', '-loglevel', 'error',
        '-ss', str(first), '-i', str(path), '-ac', '1', '-ar', '44100', '-t', str(last - first),
        '-c:a', 'pcm_s16le', str(out_wav),
    ]
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, creationflags=creationflags)
    if proc.returncode != 0 or not out_wav.is_file():
        raise ValueError(f'无法解码参考干声音频：{path.name}')
    info = sf.info(str(out_wav))
    if info.samplerate <= 0 or info.frames <= 0:
        raise ValueError(f'参考干声音频为空：{path.name}')
    return out_wav, info.frames / info.samplerate


def _segment_dry_notes(grid, midi, voiced, step):
    """Segment continuous voiced F0 into stable singing pseudo-notes for style measurement."""
    n = len(midi)
    if n < 12:
        return []
    valid = voiced & np.isfinite(midi) & (midi >= 28.0) & (midi <= 96.0)
    if not np.any(valid):
        return []
    # 3-frame median smoothing for segmentation stability (raw midi is kept for measurements).
    smooth = np.copy(midi)
    for i in range(1, n - 1):
        if valid[i - 1] and valid[i] and valid[i + 1]:
            smooth[i] = float(np.median(midi[i - 1:i + 2]))
    gap_frames = max(2, int(round(0.04 / max(step, 1e-4))))
    hold_frames = max(3, int(round(0.05 / max(step, 1e-4))))
    min_frames = max(6, int(round(MIN_DYNAMICS_SECONDS / max(step, 1e-4))))
    max_frames = int(round(6.0 / max(step, 1e-4)))

    # Collect contiguous voiced runs (bridging tiny 1-3 frame micro-dropouts).
    runs = []
    idx = 0
    while idx < n:
        if not valid[idx]:
            idx += 1
            continue
        start = idx
        gap = 0
        last_valid = idx
        idx += 1
        while idx < n:
            if valid[idx]:
                last_valid = idx
                gap = 0
            else:
                gap += 1
                if gap >= gap_frames:
                    break
            idx += 1
        if last_valid - start + 1 >= min_frames:
            runs.append((start, last_valid + 1))

    notes = []
    for run_start, run_end in runs:
        seg_start = run_start
        seg_vals = [float(smooth[run_start])]
        cursor = run_start + 1
        while cursor < run_end:
            if not valid[cursor]:
                cursor += 1
                continue
            cur_med = float(np.median(seg_vals[-12:]))
            if abs(float(smooth[cursor]) - cur_med) >= 0.75:
                # Confirm the pitch jump persists for at least hold_frames.
                ahead_end = min(run_end, cursor + hold_frames)
                ahead = [float(smooth[j]) for j in range(cursor, ahead_end) if valid[j]]
                if len(ahead) >= max(2, hold_frames - 1) and abs(float(np.median(ahead)) - cur_med) >= 0.75:
                    if cursor - seg_start >= min_frames:
                        raw_seg = midi[seg_start:cursor][valid[seg_start:cursor]]
                        if len(raw_seg) >= 4:
                            key = int(round(float(np.median(raw_seg))))
                            notes.append(ReferenceNote(
                                None, len(notes), float(grid[seg_start]),
                                float(grid[min(cursor, n - 1)]), key, 'a',
                            ))
                    seg_start = cursor
                    seg_vals = [float(smooth[cursor])]
                    cursor += 1
                    continue
            seg_vals.append(float(smooth[cursor]))
            if cursor - seg_start >= max_frames:
                raw_seg = midi[seg_start:cursor][valid[seg_start:cursor]]
                if len(raw_seg) >= 4:
                    key = int(round(float(np.median(raw_seg))))
                    notes.append(ReferenceNote(
                        None, len(notes), float(grid[seg_start]),
                        float(grid[min(cursor, n - 1)]), key, 'a',
                    ))
                seg_start = cursor
                seg_vals = [float(smooth[cursor])]
            cursor += 1
        if run_end - seg_start >= min_frames:
            raw_seg = midi[seg_start:run_end][valid[seg_start:run_end]]
            if len(raw_seg) >= 4:
                key = int(round(float(np.median(raw_seg))))
                notes.append(ReferenceNote(
                    None, len(notes), float(grid[seg_start]),
                    float(grid[min(run_end - 1, n - 1)] + step), key, 'a',
                ))
    if len(notes) > 96:
        notes = notes[:96]
    return notes


def _yin_fallback_pitch(wav_path, window):
    """Lightweight pure-NumPy YIN F0 tracker when RMVPE model is absent."""
    import soundfile as sf

    data, sr = sf.read(str(wav_path), dtype='float32', always_2d=True)
    mono = np.mean(data, axis=1)
    lo = max(0, int(round(window[0] * sr)))
    hi = min(len(mono), int(round(window[1] * sr)))
    mono = mono[lo:hi]
    step = 0.01
    hop = max(1, int(round(step * sr)))
    win = max(512, int(round(0.04 * sr)))
    tau_min = max(2, int(sr / 1100.0))
    tau_max = min(win // 2, int(sr / 65.0))
    n_frames = max(0, (len(mono) - win) // hop + 1)
    midi = np.zeros(n_frames, dtype=float)
    voiced = np.zeros(n_frames, dtype=bool)
    if n_frames == 0 or tau_max <= tau_min + 2:
        return step, midi, voiced
    rms_all = np.sqrt(np.mean(mono * mono) + 1e-12)
    gate = max(1e-4, rms_all * 0.08)
    for i in range(n_frames):
        frame = mono[i * hop:i * hop + win]
        if float(np.sqrt(np.mean(frame * frame))) < gate:
            continue
        frame = frame - float(np.mean(frame))
        # Fast difference function via FFT autocorrelation
        nfft = 1 << int(math.ceil(math.log2(2 * win)))
        spec = np.fft.rfft(frame, n=nfft)
        ac = np.fft.irfft(spec * np.conj(spec), n=nfft)[:tau_max + 1]
        sq = np.cumsum(frame * frame)
        e0 = sq[win - 1]
        taus = np.arange(1, tau_max + 1)
        e_start = np.empty(tau_max, dtype=float)
        e_start[0] = sq[win - 2]
        e_start[1:] = sq[win - 1 - taus[1:]]
        e_shift = e0 - np.concatenate(([0.0], sq[:tau_max - 1]))
        diff = np.maximum(0.0, e_start + e_shift - 2.0 * ac[1:tau_max + 1])
        cmnd = np.ones(tau_max + 1, dtype=float)
        csum = np.cumsum(diff)
        nonzero = csum > 1e-12
        cmnd[1:][nonzero] = diff[nonzero] * taus[nonzero] / csum[nonzero]
        sub = cmnd[tau_min:tau_max]
        below = np.flatnonzero(sub < 0.18)
        if len(below):
            k = int(below[0])
            while k + 1 < len(sub) and sub[k + 1] < sub[k]:
                k += 1
            tau = tau_min + k
        else:
            best = int(np.argmin(sub))
            if sub[best] > 0.30:
                continue
            tau = tau_min + best
        if 1 <= tau < tau_max:
            a, b, c = cmnd[tau - 1], cmnd[tau], cmnd[tau + 1]
            denom = a - 2.0 * b + c
            tau_f = tau + (0.5 * (a - c) / denom if abs(denom) > 1e-12 else 0.0)
        else:
            tau_f = float(tau)
        f0 = sr / max(tau_f, 1e-6)
        if 65.0 <= f0 <= 1100.0:
            midi[i] = 69.0 + 12.0 * math.log2(f0 / 440.0)
            voiced[i] = True
    return step, midi, voiced


def _cached_pitch_slice(pitch, window):
    step = pitch.time_step_seconds
    midi = np.where(pitch.voiced_mask, pitch.midi_pitch, np.nan)
    query = window[0] + np.arange(max(0, math.ceil((window[1] - window[0]) / step))) * step
    return step, np.interp(query, np.arange(len(midi)) * step, midi, left=np.nan, right=np.nan)


def _dry_pitch(path, window, cancel, progress):
    cached = vocal_analyzer.cached_rmvpe_pitch(path, cancel)
    if cached is not None:
        return _cached_pitch_slice(cached, window)
    try:
        if vocal_analyzer.reference_directory() is not None:
            return _cached_pitch_slice(vocal_analyzer.reference_pitch(path, cancel, progress), window)
        result = vocal_analyzer.infer_pitch(path, cancel, progress, window=window)
        step = float(result.time_step_seconds)
        midi = np.asarray(result.midi_pitch, dtype=float)
        mask = getattr(result, 'voiced_mask', None)
        voiced = np.isfinite(midi) if mask is None else np.asarray(mask, dtype=bool)
    except InterruptedError:
        raise
    except (OSError, RuntimeError, ValueError):
        cancel()
        step, midi, voiced = _yin_fallback_pitch(path, window)
    cancel()
    return step, vocal_analyzer.supported_pitch(vocal_analyzer.PitchResult(step, midi, voiced & (midi > 0.))).midi_pitch


def phrase_recording(path, track, audio, spans, job, cancel):
    """Locate the score once, then share a single recording window across phrases."""
    from contextlib import contextmanager
    from vwa.app.vwa_io import resilient_tempdir
    import soundfile as sf

    @contextmanager
    def _ctx():
        with vocal_analyzer.reference_analysis(job):
            if not audio or not spans or Path(audio).suffix.lower() != '.wav':
                yield audio, None, 0.
                return
            _, _, layout, _, index = _score(path, track)
            notes, _ = _eligible_notes(_ordered_rows(_notes(layout, index)))
            if not notes:
                yield audio, None, 0.
                return
            frames = _reference_loudness(audio, cancel)
            offset = _align_audio(audio, notes, cancel, loudness_frames=frames)
            if abs(offset) < .01:
                offset = 0.
            duration = frames[2]['duration_seconds']
            start, end = min(a for a, _ in spans) - offset, max(b for _, b in spans) - offset
            if (start < -.5 or end > duration + .5 or end - start >= duration * .6 or duration < 10
                    or vocal_analyzer.cached_rmvpe_pitch(audio, cancel) is not None):
                yield audio, offset, 0.
                return
            with resilient_tempdir(prefix='vwa-phrases-') as folder:
                cropped = folder / 'window.wav'
                with sf.SoundFile(str(audio)) as stream:
                    rate = stream.samplerate
                    first = max(0, round((start - .5) * rate))
                    last = min(stream.frames, round((end + .5) * rate))
                    stream.seek(first)
                    sf.write(str(cropped), stream.read(last - first, dtype='float32'), rate, subtype='FLOAT')
                cancel()
                yield cropped, offset + first / rate, first / rate

    return _ctx()


def analyze_dry_vocal(audio_path, *, span=None, cancel=lambda: None, progress=lambda _s: None):
    """Extract note-relative pitch & loudness style features directly from a standalone dry vocal audio."""
    import tempfile

    cancel()
    source = Path(audio_path).resolve()
    if not source.is_file():
        raise ValueError(f'找不到参考干声文件：{source.name}')
    span = dry_reference_span(span)
    origin = span[0] if span is not None else 0.
    sha = file_hash(source, check=cancel)
    progress('正在读取并分析参考干声音高与响度…')
    with tempfile.TemporaryDirectory(prefix='vwa-dry-style-', ignore_cleanup_errors=True) as tmp:
        wav_path, duration = _ensure_dry_wav(source, tmp, span, cancel)
        win_end = min(float(duration), MAX_REFERENCE_SECONDS)
        window = (0.0, win_end)
        times, db, metadata = _reference_loudness(wav_path, cancel)
        cancel()
        cached = vocal_analyzer.cached_rmvpe_pitch(source, cancel) if source != wav_path else None
        if cached is not None:
            step, midi = _cached_pitch_slice(cached, (origin, origin + win_end))
        else:
            step, midi = _dry_pitch(wav_path, window, cancel, progress)
        grid = np.arange(len(midi), dtype=float) * step

    notes = _segment_dry_notes(grid, midi, np.isfinite(midi), step)
    if len(notes) < 2:
        raise ValueError('音频中未检测到足够清晰的人声唱段，请确认导入的是人声干声。')

    rows = [(note, True) for note in notes]
    positions = _note_positions(rows, notes)
    loudness, edges, localized = {}, {}, {}
    pitch_contours, vibrato_samples = {}, []

    for note in notes:
        cancel()
        lo, hi = np.searchsorted(times, (note.start, note.end))
        if hi - lo >= 4:
            core = (times[lo:hi] >= note.start + note.duration * .18) & (times[lo:hi] <= note.end - note.duration * .18)
            supported = db[lo:hi][core] if np.any(core) else db[lo:hi]
            if len(supported):
                center_db = float(np.median(supported))
                curve = np.interp(note.start + PHASES * note.duration, times[lo:hi], db[lo:hi])
                loudness[note.identity] = curve - center_db

        def sample(query):
            values = np.interp(query, grid, midi, left=np.nan, right=np.nan)
            return values * 100.

        _measure_pitch(
            note, sample, positions[note.identity], edges, localized,
            pitch_contours=pitch_contours, vibrato_samples=vibrato_samples,
        )

    points = []
    if loudness:
        values = np.median(list(loudness.values()), axis=0)
        points = [[float(x), round(float(y), 3)] for x, y in zip(PHASES, np.clip(values, -12, 12))]
    pitch_curve = []
    if pitch_contours:
        pvals = np.median(list(pitch_contours.values()), axis=0)
        pitch_curve = [[round(float(x), 4), round(float(y), 2)] for x, y in zip(PITCH_PHASES, np.clip(pvals, -240, 240))]
    vibrato, vibrato_measurement = _vibrato_summary(vibrato_samples)
    gestures = []
    if edges:
        values = np.clip(np.median(list(edges.values()), axis=0), -STYLE_PITCH_MAX_CENTS, STYLE_PITCH_MAX_CENTS)
        gestures = [{'kind': kind, 'cents': round(float(value), 2), 'fraction': EDGE_FRACTION}
                    for kind, value in zip(('onset', 'release'), values) if abs(value) >= 4]
    position_rows = _position_summary(positions, notes, loudness, localized)
    conn_samples = [
        (abs(float(r['median'])), float(r.get('seconds', 0.1)))
        for r in position_rows
        if r['id'] in ('rising', 'falling') and r.get('observed', 0) > 0 and 'median' in r and abs(float(r['median'])) >= 4.0
    ]
    connection = None
    if conn_samples:
        c_med = float(np.median([x[0] for x in conn_samples]))
        c_sec = float(np.median([x[1] for x in conn_samples]))
        connection = {
            'cents_per_semitone': round(min(25.0, max(1.0, c_med / 3.0)), 1),
            'seconds': round(max(0.025, min(0.24, c_sec)), 3),
        }
    pitch_count = len(edges.keys() | localized.keys() | pitch_contours.keys())
    if file_hash(source, check=cancel) != sha:
        raise ValueError('分析期间参考素材已改变，请重新提取。')
    return {
        'points': points, 'gestures': gestures, 'positions': position_rows,
        'pitch_curve': pitch_curve, 'vibrato': vibrato, 'connection': connection,
        'audio_sha256': sha,
        'report': {
            'source': 'standalone_dry_vocal', 'format': source.suffix.lstrip('.').lower(),
            'track_index': 0, 'notes': len(notes),
            'range_seconds': [origin + notes[0].start, origin + max(note.end for note in notes)],
            'typical_note_seconds': float(np.median([note.duration for note in notes])),
            'excluded': {}, 'loudness_notes': len(loudness), 'pitch_requested': True,
            'pitch_notes': pitch_count, 'alignment': None, 'comparison_notes': None,
            'side_mid_db': metadata['side_mid_db'], 'dereverb_bypass_applied': metadata['dereverb_bypass_applied'],
            'vibrato_measurement': vibrato_measurement,
            'vocal_unverified': True,
            'usable': bool(points or pitch_count),
        },
    }


def make_recipe(name, points, gestures=(), *, strength=.6, identifier=None):
    """Save just transferable parameters, with no local source material."""
    controls = [{'channel': 'loudness', 'operation': 'add', 'points': points}] if points else []
    actions = list(gestures)
    has_pitch = bool(actions)
    return validate_document({
        'format': 'vwa.preset', 'format_version': 1, 'id': identifier or 'user.' + uuid.uuid4().hex,
        'type': 'style_recipe', 'version': '1.0.0', 'metadata': {'name': name.strip()},
        'requires': {'preset_api': 1,
                     'engine_contract': STYLE_PITCH_CONTRACT if has_pitch else CONTRACTS['style_recipe'],
                     'capabilities': [RECIPE_CAPABILITY, *([STYLE_PITCH_CAPABILITY] if has_pitch else [])]},
        'binding_slots': [],
        'payload': {'role': 'style', 'coordinate_system': 'normalized_note_phase', 'default_strength': strength,
                    'controls': controls, 'pitch': {'enabled': has_pitch, 'gestures': actions,
                                                    **({'unit': 'cents'} if has_pitch else {})}},
    })


def structure_templates():
    return [{'id': name, 'label': style_label(name, card=True), 'description': style_description(name, card=True),
             'color': style_color(name) or technique_color(name)} for name in (*VISIBLE_STYLES, 'chinese_opera') if name != 'none']


_EMPTY_ACTIONS = {
    'onset': {'cents': 0., 'seconds': .12, 'peak': .22},
    'release': {'cents': 0., 'seconds': .20, 'peak': .72},
    'connection': {'cents_per_semitone': 0., 'limit': 32., 'seconds': .10,
                   'direction': 'settle', 'repeat_cents': 0., 'anticipate_descent': False},
    'repeated': {'cents': 0., 'seconds': REFERENCE_CONNECTION_SECONDS},
    'rising': {'cents': 0., 'seconds': REFERENCE_CONNECTION_SECONDS},
    'falling': {'cents': 0., 'seconds': REFERENCE_CONNECTION_SECONDS},
    'vibrato': {'depth': 0., 'rate': 5.3, 'delay': .30, 'minimum_note': .85},
}


def structure_draft(template='none', document=None):
    """Start from the actual built-in recipe or detach a library copy for editing."""
    source = PRESETS[template]
    envelope = source.get('note_envelope', {'onset': .14, 'release': .22, 'sustain_arc': {}})
    controls = {}
    for channel in STYLE_CONTROL_NAMES:
        onset, sustain, release = source['controls'].get(channel, (0., 0., 0.))
        controls[channel] = {
            'note': dict(zip(STYLE_NOTE_FIELDS, (onset, sustain, release, envelope['sustain_arc'].get(channel, 0.)))),
            'phrase': {key: source.get('phrase_envelope', {}).get(channel, {}).get(key, 0.)
                       for key in STYLE_PHRASE_FIELDS},
        }
    result = {'timing': {key: envelope[key] for key in ('onset', 'release')}, 'controls': controls,
              'pitch': {**deepcopy(_EMPTY_ACTIONS), **pitch_structure_seed(template)}, 'strength': .6,
              'color': style_color(template) or technique_color(template)}
    if document is not None:
        payload = document['payload']
        result.update(timing=dict(payload['timing']), strength=payload['default_strength'],
                      color=document['metadata'].get('color'))
        for row in payload['controls']:
            controls[row['channel']] = {'note': dict(row['note']), 'phrase': dict(row['phrase'])}
        result['pitch'].update({key: dict(value) for key, value in payload['pitch'].items() if key != 'enabled'})
    return result


def structure_contents(draft):
    controls = [{'channel': channel, **row} for channel, row in draft['controls'].items()
                if any((*row['note'].values(), *row['phrase'].values()))]
    actions = {kind: action for kind, action in draft['pitch'].items() if active_style_action(kind, action)}
    return controls, actions


def make_structure_recipe(name, draft, *, identifier=None):
    controls, actions = structure_contents(draft)
    metadata = {'name': name.strip()}
    if draft['color']:
        metadata['color'] = draft['color']
    return validate_document({
        'format': 'vwa.preset', 'format_version': 1, 'id': identifier or 'user.' + uuid.uuid4().hex,
        'type': 'style_recipe', 'version': '1.0.0', 'metadata': metadata,
        'requires': {'preset_api': 1, 'engine_contract': STYLE_STRUCTURE_CONTRACT,
                     'capabilities': [STYLE_STRUCTURE_CAPABILITY]},
        'binding_slots': [],
        'payload': {'role': 'style', 'coordinate_system': 'note_and_phrase',
                    'timing': draft['timing'], 'controls': controls, 'default_strength': draft['strength'],
                    'pitch': {'enabled': bool(actions), **actions}},
    })


def structure_preview(draft, channel):
    """Illustrate the executable envelopes on independent note and phrase axes."""
    row = {'channel': channel, **draft['controls'][channel]}
    definition = structure_definition(draft['timing'], [row])
    steps = np.linspace(0., 1., 81)
    guide = draft.get('loudness_guide') if channel == 'loudness' else None
    duration = guide['seconds'] if guide else 1.2
    note = _note_weights(steps * duration, [(0., duration)], (), definition['controls'][channel],
                         definition['note_envelope'], {}, DETAIL_DEFAULTS, channel)
    phrase = _phrase_weights(steps * 3., (0., 3.), channel, definition['phrase_envelope'], DETAIL_DEFAULTS)
    strength = draft['strength']
    result = {'note': (note * strength).tolist(), 'phrase': (phrase * strength).tolist(),
              'note_seconds': duration}
    if guide:
        phases, values = np.asarray(guide['points']).T
        result['guide'] = (np.interp(steps, phases, values) * strength).tolist()
        estimate = _note_weights(phases * duration, [(0., duration)], (), definition['controls'][channel],
                                 definition['note_envelope'], {}, DETAIL_DEFAULTS, channel)
        result['guide_rmse'] = float(np.sqrt(np.mean((estimate - values)**2)))
    return result


def _fit_reference_note(timing, channel, phases, samples, bounds):
    definitions = [structure_definition(timing, [{
        'channel': channel, 'note': {key: float(key == active) for key in STYLE_NOTE_FIELDS}, 'phrase': {},
    }]) for active in STYLE_NOTE_FIELDS]
    matrices, observations = [], []
    for duration, values in samples:
        bases = [_note_weights(phases * duration, [(0., duration)], (), definition['controls'][channel],
                               definition['note_envelope'], {}, DETAIL_DEFAULTS, channel)
                 for definition in definitions]
        matrices.append(np.column_stack(bases))
        observations.extend(values)
    # Regularize poorly observed attack, release and long-note arc coefficients.
    size = len(STYLE_NOTE_FIELDS)
    model = np.vstack((*matrices, .18 * np.sqrt(len(matrices)) * np.eye(size)))
    estimate = np.linalg.lstsq(model, np.append(observations, np.zeros(size)), rcond=None)[0]
    return dict(zip(STYLE_NOTE_FIELDS, np.clip(estimate, *bounds).tolist()))


def _adopt_timbre(draft, channel, measurement):
    floor = TIMBRE_RESOLUTION[channel]
    evidence = np.asarray(measurement['points'])[:, 1]
    phrase = measurement['phrase']
    if max(np.max(abs(evidence)), max(map(abs, phrase.values()))) < floor:
        return False
    bounds = TIMBRE_BOUNDS[channel]
    note = _fit_reference_note(draft['timing'], channel, TIMBRE_PHASES, measurement['samples'], bounds)
    if max(map(abs, (*note.values(), *phrase.values()))) < floor:
        return False
    # The sustain arc and phrase offsets add to the note coefficients at apply time.
    magnitude = max(map(abs, (note['onset'], note['sustain'], note['release']))) + abs(note['arc'])
    headroom = max(map(abs, bounds)) - max(map(abs, phrase.values()))
    scale = min(1., headroom / magnitude) if magnitude else 1.
    draft['controls'][channel] = {'note': {key: round(value * scale, 4) for key, value in note.items()},
                                  'phrase': dict(phrase)}
    return True


def adopt_reference_part(draft, measured, part):
    """Take one measured layer into a fresh recipe, preserving the other design choices."""
    duration = max(EXTERNAL_MIN_NOTE_SECONDS, measured['report']['typical_note_seconds'])
    if part == 'loudness' and measured['points']:
        points = measured['points']
        phases, values = np.asarray(points).T
        note = _fit_reference_note(draft['timing'], 'loudness', phases, [(duration, values)], (-12., 12.))
        draft['controls']['loudness']['note'] = {key: round(value, 3) for key, value in note.items()}
        draft['loudness_guide'] = {'points': deepcopy(points), 'seconds': duration}
        return
    if part == 'pitch':
        gestures = measured.get('gestures', ())
        positions = [row['id'] for row in measured.get('positions', ())
                     if row['id'] != 'sustain' and row['adoptable']]
        for gesture in gestures:
            kind = gesture['kind']
            draft['pitch'][kind].update(cents=gesture['cents'], peak=EXTERNAL_PEAKS[kind],
                                       seconds=max(.025, min(EXTERNAL_EDGE_SECONDS, duration * gesture['fraction'])))
        for position in positions:
            adopt_reference_position(draft, measured, position)
        connection, vibrato = measured.get('connection'), measured.get('vibrato')
        if connection:
            draft['pitch']['connection'].update(connection)
        if vibrato:
            draft['pitch']['vibrato'].update(vibrato)
        if gestures or positions or connection or vibrato:
            return
    if part in (*TIMBRE_CHANNELS, 'timbre'):
        selected = TIMBRE_CHANNELS if part == 'timbre' else (part,)
        measurements = measured.get('timbre', {})
        adopted = [_adopt_timbre(draft, channel, measurements[channel])
                   for channel in selected if channel in measurements]
        if any(adopted):
            return
    raise ValueError('请先取得这一项可用的参考数据。')


def adopt_reference_position(draft, measured, position):
    row = next((item for item in measured['positions'] if item['id'] == position and item['adoptable']), None)
    if row is None:
        raise ValueError('请先取得这一项可用的参考数据。')
    if position == 'sustain':
        draft['controls']['loudness']['note']['arc'] = float(np.clip(row['median'], -12., 12.))
        return
    bounds = STYLE_ACTION_BOUNDS[position]
    action = draft['pitch'][position]
    action.update(cents=float(np.clip(row['median'], *bounds['cents'])),
                  seconds=float(np.clip(row['seconds'], *bounds['seconds'])))
    if position in EXTERNAL_PEAKS:
        action['peak'] = EXTERNAL_PEAKS[position]


def extract_prepared_style(project_path, audio_path, *, track_index=0, voice='lead', voice_mode='dual', name='',
                           feature_cache=None, cancel=lambda: None, progress=lambda _s: None):
    """Extract a transferable style profile from a prepared score and vocal stem."""
    audio = Path(audio_path).resolve()
    if voice not in ('lead', 'backing', 'vocals'):
        raise ValueError('Invalid reference voice.')
    if feature_cache is None and audio.parent.name == 'audio':
        existing = audio.parent.parent / 'temp/reference-features'
        if (existing / (voice + '.timbre.npz')).is_file():
            feature_cache = existing
    measured = analyze_reference(project_path, track_index, audio=audio, pitch=True, timbre=True,
                                 feature_cache=feature_cache, voice=voice, auto_core=True,
                                 cancel=cancel, progress=progress)
    report = measured['report']
    core = report['core_span']
    purity = 'independent_lead' if voice == 'lead' and voice_mode != 'single' else 'mixed_vocal'
    warnings = list(core['warnings'])
    if purity == 'mixed_vocal':
        warnings.append('mixed_vocal')
    suggested_name = name.strip() or (Path(project_path).stem[:68] + ' Style')
    summary = {'side_mid_db': core['wetness_db'], 'dereverb_bypass_applied': core['dereverb_bypass_applied']}
    profile = {'schema_version': 1, 'status': 'skipped', 'reason': report.get('reason'),
               'suggested_name': suggested_name, 'span': core['span'], 'method': core['method'],
               'note_count': core['note_count'], 'phrase_count': core['phrase_count'],
               'quality_tier': core['quality_tier'], 'source_purity': purity,
               'wetness_db': core['wetness_db'], 'warnings': warnings, 'channels': [], 'summary': summary,
               'evidence': {}, 'recipe': None, 'timbre_cache_hit': report.get('timbre_cache_hit', False)}
    if profile['reason']:
        return profile

    draft = structure_draft()
    if measured['points']:
        adopt_reference_part(draft, measured, 'loudness')
    if (measured['gestures'] or measured['connection'] or measured['vibrato']
            or any(row['adoptable'] and row['id'] != 'sustain' for row in measured['positions'])):
        adopt_reference_part(draft, measured, 'pitch')
    for channel, measurement in measured['timbre'].items():
        _adopt_timbre(draft, channel, measurement)
    controls, actions = structure_contents(draft)
    if not (controls or actions):
        profile['reason'] = 'no_transferable_variation'
        return profile
    evidence = {'pitch': measured['pitch_curve'], 'loudness': measured['points'],
                **{key: value['points'] for key, value in measured['timbre'].items()}}
    channels = (['pitch'] if actions else []) + [row['channel'] for row in controls]
    summary.update(pitch_notes=report['pitch_notes'], loudness_notes=report['loudness_notes'],
                   pitch_actions=list(actions), vibrato=report['vibrato_measurement'],
                   timbre_f0_source=report['timbre_f0_source'])
    for channel, points in evidence.items():
        if points:
            values = [value for _, value in points]
            summary[channel] = {'minimum': min(values), 'maximum': max(values)}
    profile.update(status='ready', channels=channels, summary=summary,
                   evidence={key: points for key, points in evidence.items() if points},
                   recipe=make_structure_recipe(suggested_name, draft))
    return profile


def brush_for_recipe(recipe, strength=None):
    if strength is None:
        strength = recipe['document']['payload']['default_strength']
    return {'preset': 'none', 'strength': strength, 'pitch': recipe_has_pitch(recipe), 'style_recipe': recipe}


def main():
    import json
    from vwa.tuning.tuning_timeline import ProjectNotes
    from vwa.tuning.tuning_workflow import apply_snapshot, read_source

    parser = argparse.ArgumentParser(prog='vwa-devtools')
    commands = parser.add_subparsers(dest='command', required=True)
    extract = commands.add_parser('extract')
    extract.add_argument('project', type=Path)
    extract.add_argument('output', type=Path)
    extract.add_argument('--track', type=int)
    extract.add_argument('--range', type=float, nargs=2, metavar=('START', 'END'))
    extract.add_argument('--name', required=True)
    extract.add_argument('--audio', type=Path)
    extract.add_argument('--audio-zero', type=float, default=0.)
    extract.add_argument('--before', type=Path)
    extract.add_argument('--before-track', type=int)
    extract.add_argument('--pitch', action='store_true')
    extract.add_argument('--position', choices=REFERENCE_POSITIONS, action='append',
                         help='Adopt the specified reference position into a structural recipe; may be repeated.')
    preview = commands.add_parser('preview')
    preview.add_argument('project', type=Path)
    preview.add_argument('recipe', type=Path)
    preview.add_argument('--track', type=int, required=True)
    preview.add_argument('--range', type=float, nargs=2, metavar=('START', 'END'), required=True)
    preview.add_argument('--strength', type=float)
    args = parser.parse_args()
    try:
        if args.command == 'extract':
            value = analyze_reference(args.project, args.track, args.range, audio=args.audio,
                                      audio_zero=args.audio_zero, pitch=args.pitch, before=args.before,
                                      before_track=args.before_track, progress=lambda s: print(s, file=sys.stderr, flush=True))
            if args.position:
                draft = structure_draft()
                for position in args.position:
                    adopt_reference_position(draft, value, position)
                document = make_structure_recipe(args.name, draft)
            elif value['points'] or value['gestures']:
                document = make_recipe(args.name, value['points'], value['gestures'])
            else:
                raise ValueError('整体包络暂无可用变化。可用 --position 选取按位置提取的结果。')
            with open(native_path(args.output), 'xb') as stream:
                stream.write(encode_document(document, style_patch=True))
            payload = {**value['report'], 'positions': value['positions']}
        else:
            recipe = freeze_recipe(read_regular_bytes(args.recipe))
            project = ProjectNotes.load(args.project)
            track = next((key for key in project.editable if project.tracks[key]['index'] == args.track), '')
            region = project.region(track, *args.range, brush_for_recipe(recipe, args.strength))
            if region is None:
                raise ValueError('目标选区没有可试套的音符。')
            snapshot = read_source(args.project)
            if snapshot.sha256 != project.sha256:
                raise ValueError('目标工程已变化，请重新载入。')
            _, payload = apply_snapshot(snapshot, {'track_indices': [args.track], 'style_regions': [region['recipe']],
                                                  'expression_density': 'original'},
                                        cancel=lambda: None, progress=lambda _s: None)
        print(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
