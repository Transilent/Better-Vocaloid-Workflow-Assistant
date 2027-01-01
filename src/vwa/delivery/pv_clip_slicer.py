"""Build the VWA PCM-to-cut adapter. AutoZWJ (MIT) inspired source rotation only.
Wrap the existing choreography and RMS readers so no editor host or MIDI parser is required.
"""
from dataclasses import dataclass, replace
import math
from pathlib import Path

import numpy as np

from vwa.delivery.choreography import SongChoreographyIR, note_onsets
from vwa.delivery.pv_sprite import SpriteConfig, _rms_activity
from vwa.delivery.timebase import output_frame

CLIP_MODES = ('alternate', 'pitch_map', 'sequential', 'vocal_switch')
CLIP_SUSTAINS = ('exact', 'extend_to_next', 'hold_last_frame')


@dataclass(frozen=True)
class ClipSource:
    path: str
    trim_start_seconds: float = 0.0
    duration_seconds: float | None = None
    label: str = ''


@dataclass(frozen=True)
class ClipSliceConfig:
    mode: str = 'alternate'
    sustain_policy: str = 'exact'
    flip_on_note: bool = True
    polyphony_policy: str = 'chord_single'
    vocal_rms_open_db: float = -34.0
    vocal_rms_close_db: float = -40.0
    min_open_ms: int = 70
    min_close_ms: int = 60


@dataclass(frozen=True)
class ClipEvent:
    track_index: int
    start_frame: int
    end_frame: int
    source_index: int
    source_start_seconds: float
    flip_x: bool
    hold_tail: bool
    pitch: int | None
    label: str


def clip_tracks(events):
    tracks = {}
    for event in events or ():
        tracks.setdefault(event.track_index, []).append(event)
    return sorted(tracks.items())


def _activity(clip, config, count, fps, offset, vocal, mix):
    if not clip.notes and not clip.vocal_activity:
        settings = SpriteConfig(rms_open_db=config.vocal_rms_open_db, rms_close_db=config.vocal_rms_close_db,
                                min_open_ms=config.min_open_ms, min_close_ms=config.min_close_ms)
        for path in (vocal, mix):
            if path and Path(path).is_file():
                try:
                    return _rms_activity(path, settings, fps, count, offset, clip.clock)
                except (OSError, RuntimeError):
                    if path == mix:
                        raise
    active = np.zeros(count, dtype=bool)
    for row in clip.notes or clip.vocal_activity:
        start = output_frame(row.start, clip.clock.sample_rate, fps)
        end = output_frame(row.end, clip.clock.sample_rate, fps)
        active[start:max(start + 1, end)] = True
    return active


def build_clip_plan(clip: SongChoreographyIR, sources, config: ClipSliceConfig, *, fps=30,
                    vocal_audio_path=None, mix_audio_path=None, audio_offset_samples: int = 0) -> list[ClipEvent]:
    """Return half-open frame ranges, sorted by track then start. Rests are implicit."""
    if (config.mode not in CLIP_MODES or config.sustain_policy not in CLIP_SUSTAINS or fps <= 0
            or config.polyphony_policy not in ('chord_single', 'split_tracks')
            or config.vocal_rms_close_db >= config.vocal_rms_open_db):
        raise ValueError('Invalid clip settings')
    if not sources:
        return []
    for source in sources:
        if (not math.isfinite(source.trim_start_seconds) or source.trim_start_seconds < 0 or
                (source.duration_seconds is not None and (not math.isfinite(source.duration_seconds)
                 or source.duration_seconds <= source.trim_start_seconds))):
            raise ValueError('Invalid clip trim')
    rate = clip.clock.sample_rate
    total = (clip.clock.duration_frames * fps + rate - 1) // rate
    if not total:
        return []
    tracks = {}
    for note in clip.notes:
        index = note.track_index if config.polyphony_policy == 'split_tracks' else 0
        tracks.setdefault(index, []).append(replace(note, track_index=index))
    pitches = [n.pitch for n in clip.notes]
    low, high = min(pitches, default=0), max(pitches, default=0)
    events = []
    vocal = config.mode == 'vocal_switch'
    for track, notes in sorted((tracks or {0: []}).items()):
        lane = replace(clip, notes=notes)
        triggers = {frame: (note.pitch, label) for _, frame, note, label, _ in note_onsets(lane, fps)}
        beats = {output_frame(b.frame, rate, fps) for b in clip.beats} if not notes and not vocal else set()
        if beats:
            active = np.arange(total) >= min(beats)
            triggers = {f: (None, 'Beat') for f in beats}
        else:
            active = _activity(lane, config, total, fps, audio_offset_samples, vocal_audio_path, mix_audio_path)
        edges = set(np.flatnonzero(active[1:] != active[:-1]).tolist())
        boundaries = sorted({0, total, *(i + 1 for i in edges), *(f for f in triggers if f < total)})
        if not notes and not beats:
            triggers = {f: (None, 'Voice') for f in boundaries[:-1] if active[f]}
        carried = max((n.pitch for n in notes if n.carried_over), default=None)
        flip, ordinal = False, -1
        for i, start in enumerate(boundaries[:-1]):
            opened = bool(active[start])
            if not opened and not vocal:
                continue
            end = boundaries[i + 1]
            if (not vocal and config.sustain_policy == 'extend_to_next'
                    and end < total and not active[end] and i + 2 < len(boundaries) - 1):
                end = boundaries[i + 2]
            pitch, label = triggers.get(start, (carried, 'Sustain') if opened else (None, 'Idle'))
            if start in triggers:
                ordinal += 1
                if config.flip_on_note:
                    flip = not flip
            if vocal:
                idx = int(opened and len(sources) > 1)
            elif config.mode == 'pitch_map' and pitch is not None:
                idx = round((pitch - low) * (len(sources) - 1) / max(1, high - low))
            else:
                idx = max(0, ordinal) % len(sources)
            source = sources[idx]
            hold = False
            if source.duration_seconds is not None:
                available = max(1, round((source.duration_seconds - source.trim_start_seconds) * fps))
                if end - start > available:
                    hold = config.sustain_policy == 'hold_last_frame'
                    if not hold:
                        end = start + available
            events.append(ClipEvent(track, start, end, idx, source.trim_start_seconds, flip, hold, pitch,
                                    source.label or label))
    return events


def clip_events_summary(events) -> dict:
    tracks = clip_tracks(events)
    flips = sum(e.flip_x != (rows[i - 1].flip_x if i else False)
                for _, rows in tracks for i, e in enumerate(rows))
    frames = sum(e.end_frame - e.start_frame for e in events)
    span = max((e.end_frame for e in events), default=0) * len(tracks)
    return dict(event_count=len(events), track_count=len(tracks), flip_count=flips,
                active_ratio=frames / max(1, span), hold_tail_count=sum(e.hold_tail for e in events))
