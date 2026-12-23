"""Low-latency in-memory A4=440Hz standard-pitch reference tone for piano rolls.

Shared between Tuning and Chorus piano-roll gutters (click/glissando) and
optional soft semitone audition during note dragging. Uses Windows built-in
WinMM with a retained buffer for asynchronous playback.
"""
from __future__ import annotations

from functools import lru_cache
import os
import struct
import sys

from vwa.tuning.review_audio_preview import midi_frequency_hz as midi_frequency_hz, piano_samples

SAMPLE_RATE = 44100
_playing_buffer = None


@lru_cache(maxsize=256)
def synthesize_piano_wav(midi: int, *, soft: bool = False) -> bytes:
    """Synthesize a clean, warm equal-temperament reference tone as in-memory PCM WAV bytes."""
    n = int(SAMPLE_RATE * (.22 if soft else .50))
    pcm = piano_samples(midi, n, SAMPLE_RATE, soft=soft)
    samples = (pcm * 32767.0).astype('<i2').tobytes()

    data_size = len(samples)
    header = struct.pack(
        '<4sI4s4sIHHIIHH4sI',
        b'RIFF',
        36 + data_size,
        b'WAVE',
        b'fmt ',
        16,
        1,              # PCM
        1,              # mono
        SAMPLE_RATE,
        SAMPLE_RATE * 2,
        2,
        16,
        b'data',
        data_size,
    )
    return header + samples


class PianoTonePreview:
    """Shared lightweight standard-pitch player with safe headless/offscreen gating."""

    def __init__(self, *, hardware_playback: bool | None = None):
        if hardware_playback is None:
            headless = os.environ.get('VWA_TESTING') == '1' or os.environ.get('QT_QPA_PLATFORM') in (
                'offscreen', 'minimal', 'headless',
            )
            hardware_playback = (sys.platform == 'win32') and not headless
        self._hardware = bool(hardware_playback)
        self._muted = False
        self._active_wav: bytes | None = None
        self.last_midi: int | None = None
        self.last_soft: bool = False

    @property
    def muted(self) -> bool:
        return self._muted

    @muted.setter
    def muted(self, value: bool):
        self._muted = bool(value)

    def play(self, midi: int, *, soft: bool = False) -> bool:
        note = int(midi)
        if self._muted or not 0 <= note <= 127:
            return False
        wav = synthesize_piano_wav(note, soft=bool(soft))
        self.last_midi = note
        self.last_soft = bool(soft)
        if not self._hardware:
            self._active_wav = wav
            return True
        global _playing_buffer
        try:
            import ctypes
            import winsound

            # Python winsound disallows async memory playback. WinMM needs a
            # live buffer until the next call replaces the process-wide sound.
            buffer = ctypes.create_string_buffer(wav)
            if not ctypes.windll.winmm.PlaySoundW(buffer, None, winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT):
                return False
            _playing_buffer = buffer
            self._active_wav = wav
            return True
        except (OSError, RuntimeError, ImportError):
            self._active_wav = None
            return False

    def stop(self) -> None:
        try:
            if not self._hardware:
                return
            try:
                import winsound

                winsound.PlaySound(None, 0)
            except (OSError, RuntimeError, ImportError):
                pass
        finally:
            self._active_wav = None
