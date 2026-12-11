"""Bounded, asynchronous audition of the audio behind transcription findings."""

import math
import os
from pathlib import Path
import tempfile
from threading import Lock, Timer


def resolve_review_audio_sources(job_path, voice='lead'):
    if not job_path:
        return dict(dry=None, mix=None)
    audio = Path(job_path) / 'audio'
    stem = {'lead': 'lead.wav', 'backing': 'backing.wav', 'vocals': 'vocals.wav'}.get(voice, 'vocals.wav')
    dry = next((path for path in (audio / stem, audio / 'vocals.wav') if path.is_file()), None)
    mix = audio / 'source.wav'
    return dict(dry=dry, mix=mix if mix.is_file() else None)


def extract_audition_slice_wav(audio_path, start_sec, end_sec, *, pad_sec=1.5, out_dir=None):
    import numpy as np
    import soundfile as sf

    if (not all(math.isfinite(value) for value in (start_sec, end_sec, pad_sec))
            or end_sec <= start_sec or pad_sec < 0):
        raise ValueError('Invalid audition interval')
    with sf.SoundFile(audio_path) as source:
        rate = source.samplerate
        first = math.ceil(max(0., start_sec - pad_sec) * rate)
        last = math.ceil(min(source.frames / rate, end_sec + pad_sec) * rate)
        last = min(source.frames, last)
        if last <= first:
            raise ValueError('Audition interval is outside the audio')
        source.seek(first)
        samples = source.read(last - first, dtype='float32', always_2d=True)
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
             cancelled=lambda: False):
        with self._lock:
            old_player, old_path = self._stop_locked()
            generation = self._generation
        self._release_resources(old_player, old_path)
        if cancelled():
            return False
        path, duration = extract_audition_slice_wav(audio_path, start_sec, end_sec, pad_sec=pad_sec, out_dir=out_dir)
        discard = False
        try:
            with self._lock:
                if generation != self._generation or cancelled():
                    discard = True
                    return False
                if (self._hardware_playback and os.name == 'nt' and os.environ.get('BVWA_TESTING') != '1'
                        and os.environ.get('QT_QPA_PLATFORM', '').split(':')[0].lower() not in ('offscreen', 'minimal', 'headless')):
                    import winsound

                    winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                    self._player = winsound
                self._path = path
                self.last_slice_info = {'path': path, 'duration': duration, 'source': Path(audio_path)}
                self.playing, self.active_key = True, key or (str(audio_path), start_sec, end_sec)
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
