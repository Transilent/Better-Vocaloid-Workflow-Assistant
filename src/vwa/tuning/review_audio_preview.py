"""Bounded, asynchronous audition of the audio behind transcription findings."""

import math
import os
from pathlib import Path
import tempfile
from threading import Lock, Timer


def midi_frequency_hz(midi: int, *, a4_hz: float = 440.0) -> float:
    note = max(0, min(127, int(midi)))
    return float(a4_hz) * (2.0 ** ((note - 69) / 12.0))


def piano_samples(midi, n, rate, *, soft=True):
    import numpy as np

    freq = midi_frequency_hz(midi)
    t = np.arange(n, dtype=np.float64) / rate

    # Warm electric-piano harmonic blend with gentle high-note rolloff to avoid harshness.
    nyquist = rate * 0.45
    wave = np.sin(2.0 * np.pi * freq * t)
    for harmonic, amp, decay in ((2, 0.34, 4.5), (3, 0.14, 7.0), (4, 0.05, 10.0)):
        if freq * harmonic < nyquist:
            wave += (amp * np.exp(-decay * t)) * np.sin(2.0 * np.pi * freq * harmonic * t)

    # Smooth 6ms raised-cosine attack + natural exponential decay + 20ms click-free release tail.
    attack_n = min(n, max(1, int(rate * 0.006)))
    env = np.exp((-7.5 if soft else -4.6) * t)
    env[:attack_n] *= 0.5 * (1.0 - np.cos(np.pi * np.arange(attack_n, dtype=np.float64) / attack_n))
    tail_n = min(n, max(1, int(rate * 0.020)))
    env[-tail_n:] *= 0.5 * (1.0 + np.cos(np.pi * np.arange(tail_n, dtype=np.float64) / tail_n))

    wave *= env
    peak = float(np.max(np.abs(wave))) or 1.0
    gain = 0.20 if soft else 0.32
    return np.clip(wave / peak * gain, -0.98, 0.98)
def resolve_review_audio_sources(job_path, voice='lead'):
    if not job_path:
        return dict(dry=None, mix=None)
    audio = Path(job_path) / 'audio'
    stem = {'lead': 'lead.wav', 'backing': 'backing.wav', 'vocals': 'vocals.wav'}.get(voice, 'vocals.wav')
    dry = next((path for path in (audio / stem, audio / 'vocals.wav') if path.is_file()), None)
    mix = audio / 'source.wav'
    return dict(dry=dry, mix=mix if mix.is_file() else None)


def extract_audition_slice_wav(audio_path, start_sec, end_sec, *, pad_sec=1.5, out_dir=None,
                               mode='vocal', notes=(), balance=.25, gain_db=0.0):
    import numpy as np
    import soundfile as sf

    if (not all(math.isfinite(value) for value in (start_sec, end_sec, pad_sec))
            or end_sec <= start_sec or pad_sec < 0):
        raise ValueError('Invalid audition interval')
    if mode not in ('piano', 'both', 'vocal') or not 0 <= balance <= 1:
        raise ValueError('Invalid audition settings')
    if mode == 'piano':
        rate = 44100
        first = round(max(0., start_sec - pad_sec) * rate)
        frames = round((end_sec + pad_sec) * rate) - first
        if not 0 < frames <= 600 * rate:
            raise ValueError('Invalid piano interval')
        samples = np.zeros((frames, 1), dtype=np.float32)
    else:
        with sf.SoundFile(audio_path) as source:
            rate = source.samplerate
            first = math.ceil(max(0., start_sec - pad_sec) * rate)
            last = math.ceil(min(source.frames / rate, end_sec + pad_sec) * rate)
            last = min(source.frames, last)
            if last <= first:
                raise ValueError('Audition interval is outside the audio')
            source.seek(first)
            samples = source.read(last - first, dtype='float32', always_2d=True)
    if mode != 'vocal':
        gain = balance if mode == 'both' else 1.
        for note in notes:
            a = max(0, round(note['start'] * rate) - first)
            b = min(len(samples), round(note['end'] * rate) - first)
            if b > a:
                samples[a:b] += gain * piano_samples(note['pitch'], b - a, rate)[:, None]
    if gain_db and math.isfinite(gain_db):
        samples = samples * float(10.0 ** (max(-18.0, min(18.0, float(gain_db))) / 20.0))
    if not len(samples) or not np.isfinite(samples).all():
        raise ValueError('Invalid audition audio')
    np.clip(samples, -.98, .98, out=samples)
    fade_frames = min(max(1, round(rate * .010)), len(samples) // 2)
    if fade_frames:
        fade = np.linspace(0., 1., fade_frames, dtype=np.float32)[:, None]
        samples[:fade_frames] *= fade
        samples[-fade_frames:] *= fade[::-1]
    else:
        samples.fill(0.)
    with tempfile.NamedTemporaryFile(suffix='.wav', prefix='vwa-audition-', dir=out_dir, delete=False) as output:
        path = Path(output.name)
    try:
        sf.write(path, samples, rate, subtype='PCM_16')
    except (OSError, RuntimeError, ValueError):
        path.unlink(missing_ok=True)
        raise
    return path, len(samples) / rate


def _unlink_later(path: Path | None, retries: int = 4) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        if retries > 1:
            timer = Timer(0.15, _unlink_later, args=(path, retries - 1))
            timer.daemon = True
            timer.start()
    except OSError:
        pass


class ReviewAudioPreview:
    def __init__(self, *, hardware_playback=True):
        self._lock = Lock()
        self._hardware_playback = hardware_playback
        self._generation = 0
        self._timer = None
        self._player = None
        self._path = None
        self.playing = False
        self.active_key = ''
        self.last_slice_info = None

    def play(self, audio_path, start_sec, end_sec, *, key='', pad_sec=1.5, out_dir=None,
             cancelled=lambda: False, loop=False, **mix):
        with self._lock:
            old_player, old_path = self._stop_locked()
            generation = self._generation
        self._release_resources(old_player, old_path)
        if cancelled():
            return False
        path, duration = extract_audition_slice_wav(audio_path, start_sec, end_sec, pad_sec=pad_sec, out_dir=out_dir, **mix)
        discard = False
        try:
            with self._lock:
                if generation != self._generation or cancelled():
                    discard = True
                    return False
                if (self._hardware_playback and os.name == 'nt' and os.environ.get('BVWA_TESTING') != '1'
                        and os.environ.get('QT_QPA_PLATFORM', '').split(':')[0].lower() not in ('offscreen', 'minimal', 'headless')):
                    import winsound

                    winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
                                       | (winsound.SND_LOOP if loop else 0))
                    self._player = winsound
                self._path = path
                self.last_slice_info = {'path': path, 'duration': duration, 'source': Path(audio_path) if audio_path else None}
                self.playing, self.active_key = True, key or (str(audio_path), start_sec, end_sec)
                if loop:
                    return True
                self._timer = Timer(duration, self._expire, args=(generation,))
                self._timer.daemon = True
                self._timer.start()
                return True
        except BaseException:
            discard = True
            raise
        finally:
            if discard:
                _unlink_later(path)

    def _expire(self, generation):
        player = old_path = None
        with self._lock:
            if generation == self._generation:
                player, old_path = self._stop_locked()
        self._release_resources(player, old_path)

    def _stop_locked(self):
        self._generation += 1
        self.playing, self.active_key = False, ''
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        player, self._player = self._player, None
        old_path, self._path = self._path, None
        return player, old_path

    @staticmethod
    def _release_resources(player, old_path):
        try:
            if player is not None:
                player.PlaySound(None, 0)
        finally:
            _unlink_later(old_path)

    def stop(self):
        with self._lock:
            player, old_path = self._stop_locked()
        self._release_resources(player, old_path)

    def cleanup(self):
        self.stop()
