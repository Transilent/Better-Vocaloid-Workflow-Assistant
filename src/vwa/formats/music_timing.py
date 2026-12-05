"""Constant export tempo; recognition and audio remain on a seconds timeline."""
import math

DEFAULT_BPM = 120.
MIN_BPM, MAX_BPM = 20., 400.


def validate_bpm(value):
    """None retains the legacy time reference, without claiming tempo detection."""
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or not MIN_BPM <= value <= MAX_BPM:
        raise ValueError('BPM 请填写 20–400 之间的数值，或关闭手动指定。')
    return float(value)


def resolve_tempo(request, *, estimated=None):
    """Resolve a tempo grid without changing the seconds-based audio timeline."""
    manual = validate_bpm(request.get('bpm'))
    analysis = estimated if estimated is not None else request.get('tempo_analysis')
    if analysis is None:
        analysis = request.get('auto_bpm')
    if isinstance(analysis, (int, float)) and not isinstance(analysis, bool):
        analysis = {'estimated_bpm': analysis, 'tempo_source': 'auto_estimated'}
    if not isinstance(analysis, dict):
        analysis = {}
    candidate = analysis.get('estimated_bpm')
    if candidate is None and analysis.get('tempo_source') == 'auto_estimated':
        candidate = analysis.get('effective_bpm')
    try:
        candidate = validate_bpm(candidate)
    except ValueError:
        candidate = None
    source = 'manual' if manual is not None else 'auto_estimated' if candidate is not None else 'fallback_default'
    return {'effective_bpm': manual if manual is not None else candidate if candidate is not None else DEFAULT_BPM,
            'tempo_source': source, 'estimated_bpm': candidate,
            'confidence': analysis.get('confidence'), 'snapped_integer': bool(analysis.get('snapped_integer', False)),
            'reason': analysis.get('reason')}


def effective_bpm(request):
    return resolve_tempo(request)['effective_bpm']


def install_midi_tempo(bpm):
    """Keep fractional BPM through the upstream integer-only MIDI call site."""
    from inference.pipeline import auto_lyric_hybrid
    from inference.io.note_io import _save_midi
    value = effective_bpm({'bpm': bpm})

    def save(notes, path, tempo=DEFAULT_BPM):
        return _save_midi(notes, path, value)

    auto_lyric_hybrid._save_midi = save
