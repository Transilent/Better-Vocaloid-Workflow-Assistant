"""Pitch-interval vocal role classification and N-stem voice identity helpers.

Design inspired by community contributor @茉茶旷世奇才 (multi-stem role assignment
and peak-ratio instrumental fallback), adapted cleanly into VWA's Qt-free analysis layer.
"""
from __future__ import annotations

import math
from pathlib import Path
import re
import statistics
from typing import Any

EXTRA_VOICE_RE = re.compile(r'^vocal_[1-9][0-9]*$')
BUILTIN_VOICES = ('vocals', 'lead', 'backing')
BUILTIN_VOICE_TITLES = {
    'lead': 'Lead Vocal',
    'backing': 'Backing Vocal',
    'vocals': 'Vocals',
}

ROLE_LABELS = {
    'lead': '主唱',
    'harmony_up': '和声 · 上声部',
    'harmony_low': '和声 · 下声部',
    'octave': '对唱 · 八度',
    'double': '叠唱 · Double',
    'instrument': '器乐 · 无歌词',
}

_DECOR_LYRICS = frozenset({
    '', '-', '+', '+~', '+*', '~', 'ー', '－', 'ap', 'sp', 'br', 'bre', 'sil', 'pau', 'ep',
})
_UNISON_TOL_ST = 1.6
_OCTAVE_TOL_ST = 2.0
_PAIR_WINDOW_SEC = 0.30


def is_valid_voice_id(voice: str) -> bool:
    """Return True for built-in voice IDs or safe extra imported vocal IDs (vocal_1..N)."""
    return isinstance(voice, str) and (voice in BUILTIN_VOICES or bool(EXTRA_VOICE_RE.fullmatch(voice)))


def _extra_sort_key(key: str) -> tuple[int, str]:
    match = re.search(r'(\d+)$', key)
    return (int(match.group(1)) if match else 999999, key)


def imported_vocal_keys(imported_stems: dict[str, Any] | None) -> tuple[str, ...]:
    """Return ordered vocal stem keys from imported_stems (excluding instrumental)."""
    if not isinstance(imported_stems, dict):
        return ()
    keys: list[str] = []
    if imported_stems.get('lead'):
        keys.append('lead')
    if imported_stems.get('backing'):
        keys.append('backing')
    extras = sorted(
        (k for k, v in imported_stems.items() if v and k not in ('lead', 'backing', 'instrumental') and EXTRA_VOICE_RE.fullmatch(str(k))),
        key=_extra_sort_key,
    )
    keys.extend(extras)
    return tuple(keys)


def default_voice_title(voice: str, *, labels: dict[str, str] | None = None,
                        roles: dict[str, dict[str, Any]] | None = None) -> str:
    """Resolve human-readable track title for MIDI/project export without KeyError."""
    custom = (labels or {}).get(voice, '').strip() if isinstance(labels, dict) else ''
    base = custom or BUILTIN_VOICE_TITLES.get(voice) or (
        f"Vocal {voice.split('_', 1)[1]}" if voice.startswith('vocal_') else str(voice)
    )
    role_info = (roles or {}).get(voice) if isinstance(roles, dict) else None
    if isinstance(role_info, dict):
        role = str(role_info.get('role') or '')
        role_label = str(role_info.get('role_label') or ROLE_LABELS.get(role, ''))
        # Avoid decorating built-in lead/backing names when user didn't add extra stems or custom labels.
        if role_label and (custom or voice not in BUILTIN_VOICE_TITLES) and role_label not in base:
            return f'{base} · {role_label}'
    return base


def _note_fields(note: Any) -> tuple[float, float, float, str] | None:
    if isinstance(note, dict):
        start = note.get('onset', note.get('start'))
        end = note.get('offset', note.get('end'))
        pitch = note.get('pitch')
        lyric = str(note.get('lyric') or '')
    else:
        start = getattr(note, 'onset', getattr(note, 'start', None))
        end = getattr(note, 'offset', getattr(note, 'end', None))
        pitch = getattr(note, 'pitch', None)
        lyric = str(getattr(note, 'lyric', '') or '')
    try:
        s, e, p = float(start), float(end), float(pitch)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(s) and math.isfinite(e) and math.isfinite(p) and e > s and p > 0):
        return None
    return (s, e, p, lyric.strip())


def _real_lyric_count(notes: list[tuple[float, float, float, str]]) -> int:
    return sum(1 for _, _, _, lyr in notes if lyr.lower() not in _DECOR_LYRICS)


def _interval_samples(notes: list[tuple[float, float, float, str]],
                      lead: list[tuple[float, float, float, str]]) -> list[float]:
    samples: list[float] = []
    for s, e, p, _ in notes:
        near = [
            row for row in lead
            if abs(row[0] - s) <= _PAIR_WINDOW_SEC
            and max(s, row[0]) < min(e, row[1]) + _PAIR_WINDOW_SEC
        ]
        if not near:
            continue
        base = min(near, key=lambda row: abs(row[0] - s))
        samples.append(p - base[2])
    return samples


def _classify_interval(interval: float | None, lyric_count: int, note_count: int) -> str:
    if note_count == 0:
        return 'instrument'
    if interval is None:
        return 'instrument' if lyric_count == 0 else 'double'
    dist = abs(interval)
    if abs(dist - 12.0) <= _OCTAVE_TOL_ST:
        return 'octave'
    if dist <= _UNISON_TOL_ST:
        return 'double'
    return 'harmony_up' if interval > 0 else 'harmony_low'


def classify_voice_roles(voice_notes: dict[str, list[Any]], *, lead_hint: str = 'lead') -> dict[str, Any]:
    """Classify real transcribed tracks by median pitch interval against the lead track.

    Never synthesizes or modifies notes; returns structured role metadata suitable for
    midi/report.json and exports/report.json.
    """
    normalized: dict[str, list[tuple[float, float, float, str]]] = {}
    for voice, raw_notes in (voice_notes or {}).items():
        parsed = [row for item in (raw_notes or ()) if (row := _note_fields(item)) is not None]
        parsed.sort(key=lambda row: (row[0], row[1]))
        normalized[str(voice)] = parsed

    non_empty = [v for v, ns in normalized.items() if ns]
    if not non_empty:
        return {'lead': lead_hint if lead_hint in normalized else '', 'tracks': {}, 'generated_notes': 0}

    if lead_hint in non_empty:
        lead_voice = lead_hint
    else:
        lead_voice = max(non_empty, key=lambda v: (_real_lyric_count(normalized[v]), len(normalized[v])))
    lead_notes = normalized[lead_voice]

    tracks_out: dict[str, dict[str, Any]] = {}
    for voice, notes in normalized.items():
        lyrics = _real_lyric_count(notes)
        if voice == lead_voice:
            role = 'lead'
            interval = 0.0 if notes else None
        else:
            samples = _interval_samples(notes, lead_notes)
            interval = statistics.median(samples) if samples else None
            role = _classify_interval(interval, lyrics, len(notes))
        tracks_out[voice] = {
            'role': role,
            'role_label': ROLE_LABELS.get(role, role),
            'notes': len(notes),
            'lyrics': lyrics,
            'median_interval_to_lead': None if interval is None else round(float(interval), 2),
            'pitch_range': ([int(round(min(r[2] for r in notes))), int(round(max(r[2] for r in notes)))]
                            if notes else []),
            'generated': False,
        }
    return {'lead': lead_voice, 'tracks': tracks_out, 'generated_notes': 0}


def audio_peak_ratio_check(extracted_path: str | Path, original_path: str | Path, *,
                           silence_peak: float = 0.001, min_relative: float = 0.01) -> dict[str, Any]:
    """Decide whether a vocal-cleaned stem is usable or should fall back to original audio."""
    import numpy as np
    import soundfile as sf

    def _peak(path: Path) -> float:
        if not path.is_file():
            return 0.0
        peak = 0.0
        with sf.SoundFile(str(path)) as handle:
            for block in handle.blocks(blocksize=65536, dtype='float32', always_2d=True):
                if block.size:
                    val = float(np.max(np.abs(block)))
                    if val > peak:
                        peak = val
        return peak

    ext_peak = _peak(Path(extracted_path))
    orig_peak = _peak(Path(original_path))
    ratio = (ext_peak / orig_peak) if orig_peak > 0 else 0.0
    use_extracted = ext_peak >= silence_peak and (orig_peak <= 0 or ratio >= min_relative)
    return {
        'use_extracted': bool(use_extracted),
        'extracted_peak': round(ext_peak, 6),
        'original_peak': round(orig_peak, 6),
        'peak_ratio': round(ratio, 6),
        'fallback_reason': '' if use_extracted else 'below_peak_or_relative_threshold',
    }
