"""Plan backing vocals in musical time, independent of host serialization."""
from dataclasses import dataclass
from math import isfinite

from vwa.analysis.diatonic import DIATONIC_SCALES, estimated_key

MODES = dict(upper_3rd=2, lower_3rd=-2, upper_6th=5, lower_6th=-5,
             octave_up=7, octave_down=-7, chorus_double=0)
AUTO_HARMONY_MODES = ('none', 'upper_3rd', 'lower_3rd', 'dual_3rd', 'octave_up', 'octave_down')
NAMES = 'C C# D D# E F F# G G# A A# B'.split()


@dataclass(frozen=True)
class HarmonyNote:
    source: object
    pitch: int
    start: int
    end: int


def pitch_name(pitch):
    return f'{NAMES[pitch % 12]}{pitch // 12 - 1}'


def _scale(key, notes):
    if key == 'auto':
        guess = estimated_key(notes)
        key = f"{guess['tonic']} {guess['mode']}" if guess['tonic'] else 'C major'
    tonic, quality = key.split()
    if quality not in ('major', 'minor'):
        raise ValueError('Expected a major or minor key')
    root = NAMES.index(tonic)
    return key, DIATONIC_SCALES[(root + (3 if quality == 'minor' else 0)) % 12][1]


def _target(pitch, degrees, scale, low, high, previous):
    if degrees % 7:
        tones = [p for p in range(pitch - 13, pitch + 14) if p % 12 in scale]
        target = tones[min(range(len(tones)), key=lambda i: abs(tones[i] - pitch)) + degrees]
    else:
        target = pitch + degrees // 7 * 12
    folded = list(range(low + (target - low) % 12, high + 1, 12))
    legal = [p for p in range(low, high + 1) if p % 12 in scale]
    best = min(folded or legal or [low], key=lambda p: abs(p - target))
    if previous is not None and degrees % 7 and abs(previous - best) >= 6:
        # Prefer an inversion or adjacent consonance over a large legato leap.
        choices = [p for p in legal if abs(p - previous) < 6
                   and (p - pitch) % 12 in (3, 4, 5, 7, 8, 9)]
        if choices:
            return min(choices, key=lambda p: (abs(p - best), abs(p - previous)))
    return best


def plan_harmony(score, *, track_index=0, mode='upper_3rd', key='auto', min_pitch=48, max_pitch=79,
                 min_note_ms=90., onset_shift_ms=12., release_trim_ms=20., pitch_damp=.65,
                 loudness_db=-4., soften_backing=True, scope='all', phrase_indices=None, phrases=None):
    if mode not in MODES or scope not in ('all', 'phrases'):
        raise ValueError('Unknown harmony mode or scope')
    # Qt Quick numeric values arrive as doubles, including whole MIDI numbers.
    if isinstance(min_pitch, float) and min_pitch.is_integer():
        min_pitch = int(min_pitch)
    if isinstance(max_pitch, float) and max_pitch.is_integer():
        max_pitch = int(max_pitch)
    if not (type(track_index) is int and 0 <= track_index < len(score.tracks)
            and type(min_pitch) is int and type(max_pitch) is int and 0 <= min_pitch <= max_pitch <= 127):
        raise ValueError('Invalid track index or MIDI range')
    if not (0 <= pitch_damp <= 1 and -24 <= loudness_db <= 0 and type(soften_backing) is bool
            and all(isfinite(x) and x >= 0 for x in (min_note_ms, onset_shift_ms, release_trim_ms))):
        raise ValueError('Invalid harmony expression or timing')
    notes = sorted((n for n in score.tracks[track_index].notes if n.pitch is not None),
                   key=lambda n: n.start_tick)
    clock = score.geometry[1].clock
    if phrases is None:
        from vwa.analysis.phrase_segmenter import segment_vocal_phrases
        phrases = segment_vocal_phrases(
            [dict(id=n.id, start=n.start_sec, end=n.end_sec, pitch=n.pitch, lyric=n.lyric or '',
                  trackId=str(track_index)) for n in notes], track_id=str(track_index), bpm=clock.bpms[0])
        phrases = [p.note_ids for p in phrases]
    indices = range(len(phrases)) if scope == 'all' else phrase_indices
    if scope == 'phrases' and (not indices or any(type(i) is not int or not 0 <= i < len(phrases) for i in indices)):
        raise ValueError('Select valid phrase indices')
    by_note = {identity: i for i in indices for identity in phrases[i]}
    if scope == 'phrases':
        notes = [n for n in notes if n.id in by_note]
    kept = [n for n in notes if (n.end_sec - n.start_sec) * 1000 + 1e-7 >= min_note_ms]
    key, scale = _scale(key, kept)
    conflicts = 0
    result = []
    step = clock.step
    for i, note in enumerate(kept):
        limit = min(note.end_tick, kept[i+1].start_tick) if i+1 < len(kept) else note.end_tick
        latest = clock.to_position(clock.to_seconds(limit) - .020) // step * step
        start = min(latest, round(clock.to_position(note.start_sec + onset_shift_ms / 1000) / step) * step)
        if start < note.start_tick:
            if i+1 < len(kept) and kept[i+1].start_sec - note.start_sec < .020:
                conflicts += 1
                continue
            start = note.start_tick
        minimum = clock.to_position(clock.to_seconds(start) + .020)
        end = max((minimum + step - 1) // step * step,
                  min(limit, round(clock.to_position(note.end_sec - release_trim_ms / 1000) / step) * step))
        # Rounding to native ticks may undershoot the duration floor by one blick.
        if clock.to_seconds(end) - clock.to_seconds(start) < .020 - 1e-12:
            end += step
        if i+1 < len(kept) and end > kept[i+1].start_tick:
            conflicts += 1
            continue
        previous = result[-1] if result else None
        connected = previous and note.start_sec - previous.source.end_sec < .12
        pitch = _target(round(note.pitch), MODES[mode], scale, min_pitch, max_pitch,
                        previous.pitch if connected else None)
        result.append(HarmonyNote(note, pitch, start, end))
    pitches = [n.pitch for n in result]
    summary = dict(note_count=len(result), skipped_conflicts=conflicts, skipped_ornaments=len(notes)-len(kept), estimated_key=key,
                   lowest_pitch=pitch_name(min(pitches)) if pitches else '',
                   highest_pitch=pitch_name(max(pitches)) if pitches else '',
                   affected_phrase_count=len({by_note[n.source.id] for n in result if n.source.id in by_note}),
                   track_name=f'Harmony - {mode}', track_index=len(score.tracks))
    return result, summary


def preview_harmony(score, **options):
    return plan_harmony(score, **options)[1]
