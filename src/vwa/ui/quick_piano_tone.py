"""Low-latency in-memory A4=440Hz standard-pitch reference tone for piano rolls.

Shared between Tuning and Chorus piano-roll gutters (click/glissando) and
optional soft semitone audition during note dragging. Uses Windows built-in
winsound SND_MEMORY|SND_ASYNC so playback has <10 ms latency, writes zero
temporary files, requires zero extra packages, and mixes concurrently with
Chorus/Mixdown WASAPI audio without device contention.
"""
from __future__ import annotations

from functools import lru_cache
import os
import struct
import sys

SAMPLE_RATE = 44100


def midi_frequency_hz(midi: int, *, a4_hz: float = 440.0) -> float:
    note = max(0, min(127, int(midi)))
    return float(a4_hz) * (2.0 ** ((note - 69) / 12.0))


@lru_cache(maxsize=256)
def synthesize_piano_wav(midi: int, *, soft: bool = False) -> bytes:
    """Synthesize a clean, warm equal-temperament reference tone as in-memory PCM WAV bytes."""
    import numpy as np

    note = max(0, min(127, int(midi)))
    freq = midi_frequency_hz(note)
    duration = 0.22 if soft else 0.50
    n = max(1, int(SAMPLE_RATE * duration))
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE

    # Warm electric-piano harmonic blend with gentle high-note rolloff to avoid harshness.
    nyquist = SAMPLE_RATE * 0.45
    wave = np.sin(2.0 * np.pi * freq * t)
    for harmonic, amp, decay in ((2, 0.34, 4.5), (3, 0.14, 7.0), (4, 0.05, 10.0)):
        if freq * harmonic < nyquist:
            wave += (amp * np.exp(-decay * t)) * np.sin(2.0 * np.pi * freq * harmonic * t)

    # Smooth 6ms raised-cosine attack + natural exponential decay + 20ms click-free release tail.
    attack_n = min(n, max(1, int(SAMPLE_RATE * 0.006)))
    env = np.exp((-7.5 if soft else -4.6) * t)
    env[:attack_n] *= 0.5 * (1.0 - np.cos(np.pi * np.arange(attack_n, dtype=np.float64) / attack_n))
    tail_n = min(n, max(1, int(SAMPLE_RATE * 0.020)))
    env[-tail_n:] *= 0.5 * (1.0 + np.cos(np.pi * np.arange(tail_n, dtype=np.float64) / tail_n))

    wave *= env
    peak = float(np.max(np.abs(wave))) or 1.0
    gain = 0.20 if soft else 0.32
    pcm = np.clip(wave / peak * gain, -0.98, 0.98)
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
        self._active_wav = wav
        try:
            import winsound

            winsound.PlaySound(wav, winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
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

                winsound.PlaySound(None, winsound.SND_PURGE)
            except (OSError, RuntimeError, ImportError):
                pass
        finally:
            self._active_wav = None
