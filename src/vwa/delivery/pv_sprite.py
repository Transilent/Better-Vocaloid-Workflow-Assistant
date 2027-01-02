"""Build the score-to-sprite adapter on VWA's offline clock, independent of live avatar hosts."""
from dataclasses import dataclass
import math
from pathlib import Path
import random

import numpy as np

from vwa.delivery.choreography import SongChoreographyIR, note_onsets
from vwa.delivery.timebase import output_frame

SPRITE_PRESETS = ('singing', 'hajimi_bounce', 'full_expression')
SPRITE_STATES = ('closed', 'open', 'high', 'blink', 'open_blink')


@dataclass(frozen=True)
class SpriteEvent:
    frame: int
    state: str
    flip_x: bool
    scale: float
    offset_y: float


@dataclass(frozen=True)
class SpriteConfig:
    preset: str = 'hajimi_bounce'
    closed_path: str = ''
    open_path: str = ''
    high_path: str = ''
    blink_path: str = ''
    flip_on_note: bool = True
    bounce_enabled: bool = True
    bounce_strength: float = .12
    bounce_decay_ms: int = 130
    rms_open_db: float = -34.
    rms_close_db: float = -40.
    min_open_ms: int = 70
    min_close_ms: int = 60
    high_pitch_midi: int = 72
    blink_interval_s: float = 3.8
    blink_duration_ms: int = 140
    blink_seed: int = 2027
    scale_ratio: float = .62
    anchor_y: float = .86

    def images(self):
        count = dict(singing=2, hajimi_bounce=3, full_expression=4)[self.preset]
        return {state: Path(path) for state in SPRITE_STATES[:count]
                if (path := getattr(self, state + '_path'))}


def _rms_activity(path, config, fps, count, offset, clock):
    import subprocess
    import soundfile as sf

    active = np.zeros(count, dtype=bool)
    opened, hold_until = False, 0
    try:
        with sf.SoundFile(str(path)) as stream:
            rate = stream.samplerate
            start = round(offset * rate / clock.sample_rate)
            end = start + round(clock.duration_frames * rate / clock.sample_rate)
            stream.seek(min(start, len(stream)))
            for f in range(count):
                right = min(end, start + (f + 1) * rate // fps)
                samples = stream.read(max(0, right - stream.tell()), dtype='float32')
                if f >= hold_until:
                    power = float(np.mean(samples ** 2)) if samples.size else 0.
                    threshold = config.rms_close_db if opened else config.rms_open_db
                    if (power >= 10 ** (threshold / 10)) != opened:
                        opened = not opened
                        hold = config.min_open_ms if opened else config.min_close_ms
                        hold_until = f + math.ceil(hold * fps / 1000)
                active[f] = opened
        return active
    except (OSError, RuntimeError):
        from vwa.app.common import load_config
        ffmpeg = str(load_config().get('ffmpeg') or '')
        if not ffmpeg or not Path(ffmpeg).is_file():
            raise
        rate = clock.sample_rate
        start_sec = offset / rate
        dur_sec = clock.duration_frames / rate
        raw = subprocess.check_output(
            [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
             '-ss', f'{start_sec:.6f}', '-t', f'{dur_sec:.6f}', '-i', str(path),
             '-vn', '-ac', '1', '-ar', str(rate), '-f', 'f32le', 'pipe:1'],
            timeout=120, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        pcm = np.frombuffer(raw[:len(raw) - (len(raw) % 4)], dtype='<f4')
        for f in range(count):
            lo = f * rate // fps
            hi = min(len(pcm), (f + 1) * rate // fps)
            samples = pcm[lo:hi]
            if f >= hold_until:
                power = float(np.mean(samples ** 2)) if samples.size else 0.
                threshold = config.rms_close_db if opened else config.rms_open_db
                if (power >= 10 ** (threshold / 10)) != opened:
                    opened = not opened
                    hold = config.min_open_ms if opened else config.min_close_ms
                    hold_until = f + math.ceil(hold * fps / 1000)
            active[f] = opened
        return active


def build_sprite_plan(clip: SongChoreographyIR, config: SpriteConfig, *, fps: int = 30,
                      vocal_audio_path=None, mix_audio_path=None, start_frame: int = 0,
                      end_frame: int | None = None, audio_offset_samples: int = 0) -> list[SpriteEvent]:
    """Return a half-open video frame window, retaining state from earlier frames in the clip."""
    if config.preset not in SPRITE_PRESETS or fps <= 0 or config.rms_close_db >= config.rms_open_db:
        raise ValueError('Invalid sprite settings')
    rate = clip.clock.sample_rate
    total = (clip.clock.duration_frames * fps + rate - 1) // rate
    count = total if end_frame is None else min(total, end_frame)
    if not 0 <= start_frame <= count:
        raise ValueError('Invalid sprite frame window')
    images = config.images()
    active = np.zeros(count, dtype=bool)
    high = np.zeros_like(active)
    onsets = {frame for _, frame, *_ in note_onsets(clip, fps)}
    for row in clip.notes or clip.vocal_activity:
        left = output_frame(row.start, rate, fps)
        right = max(left + 1, output_frame(row.end, rate, fps))
        active[left:right] = True
        if clip.notes and row.pitch >= config.high_pitch_midi:
            high[left:right] = True
    triggers = onsets
    if not clip.notes:
        if not clip.vocal_activity:
            for path in (vocal_audio_path, mix_audio_path):
                if path and Path(path).is_file():
                    try:
                        active = _rms_activity(path, config, fps, count, audio_offset_samples, clip.clock)
                        break
                    except (OSError, RuntimeError):
                        if path == mix_audio_path:
                            raise
        triggers = {output_frame(b.frame, rate, fps) for b in clip.beats}
        if not triggers:
            triggers = set(np.flatnonzero(np.diff(active.astype(int), prepend=0) > 0))

    blinking = np.zeros_like(active)
    if 'blink' in images and config.blink_interval_s > 0:
        rng = random.Random(config.blink_seed)
        pos = 0
        while pos < count:
            pos += max(1, round(config.blink_interval_s * fps * rng.uniform(.85, 1.15)))
            blinking[pos:pos + math.ceil(config.blink_duration_ms * fps / 1000)] = True

    events = []
    flip, last = False, None
    for f in range(count):
        if f in onsets and config.flip_on_note:
            flip = not flip
        if f in triggers and config.bounce_enabled:
            last = f
        if f < start_frame:
            continue
        state = 'open' if active[f] and 'open' in images else 'closed'
        if high[f] and 'high' in images:
            state = 'high'
        if blinking[f]:
            state = 'open_blink' if state != 'closed' else 'blink'
        age = (f - last) * 1000 / fps if last is not None else math.inf
        decay = max(0., 1 - age / max(1, config.bounce_decay_ms)) ** 2
        amount = config.bounce_strength * decay
        events.append(SpriteEvent(f, state, flip, 1 + amount, -360 * amount))
    return events


def sprite_events_summary(events):
    opened = sum(e.state in ('open', 'high', 'open_blink') for e in events)
    flips = sum(e.flip_x != (events[i-1].flip_x if i else False) for i, e in enumerate(events))
    return dict(open_ratio=opened / max(1, len(events)), flip_count=flips,
                peak_scale=max((e.scale for e in events), default=1.))
