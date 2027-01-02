"""Constant export tempo; recognition and audio remain on a seconds timeline."""
import math

DEFAULT_BPM = 120.
MIN_BPM, MAX_BPM = 20., 400.
MIDI_QUANTIZE_GRIDS = ('off', '1/4', '1/8', '1/16', '1/32', '1/64')
MIDI_QUANTIZE_MODES = ('smart', 'simple')
DEFAULT_MIDI_QUANTIZE_MODE = 'smart'
DEFAULT_MIDI_QUANTIZE_SIMPLICITY = 2.5
MIN_MIDI_QUANTIZE_SIMPLICITY, MAX_MIDI_QUANTIZE_SIMPLICITY = 0.0, 6.0
MIDI_QUANTIZE_SIMPLICITY_PRESETS = {
    'natural': 1.5,
    'standard': 2.5,
    'clean': 4.0,
}
_LEGACY_MIDI_QUANTIZE_MODE_ALIASES = {
    'bayes': 'smart',
    'dp': 'smart',
}
MIDI_QUANTIZE_STEP_TICKS = {
    'off': 0,
    '1/4': 480,
    '1/8': 240,
    '1/16': 120,
    '1/32': 60,
    '1/64': 30,
}


def normalize_midi_quantize_mode(value, *, default=DEFAULT_MIDI_QUANTIZE_MODE, allow_legacy=True):
    """Normalize quantization mode, mapping legacy 'bayes'/'dp' safely to 'smart'."""
    if value is None:
        return default
    mode = str(value).strip().lower()
    if not mode:
        return default
    if allow_legacy and mode in _LEGACY_MIDI_QUANTIZE_MODE_ALIASES:
        return _LEGACY_MIDI_QUANTIZE_MODE_ALIASES[mode]
    return mode


def validate_midi_quantize_simplicity(value):
    """Validate smart-quantization simplicity strength in [0.0, 6.0] (or preset name)."""
    if value is None:
        return DEFAULT_MIDI_QUANTIZE_SIMPLICITY
    if isinstance(value, str):
        key = value.strip().lower()
        if key in MIDI_QUANTIZE_SIMPLICITY_PRESETS:
            return MIDI_QUANTIZE_SIMPLICITY_PRESETS[key]
        raise ValueError('MIDI 量化简洁度应为 0–6 之间的有限数值。')
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not MIN_MIDI_QUANTIZE_SIMPLICITY <= float(value) <= MAX_MIDI_QUANTIZE_SIMPLICITY):
        raise ValueError('MIDI 量化简洁度应为 0–6 之间的有限数值。')
    return float(value)


def resolve_midi_quantization(request):
    """Return (step_ticks, mode, grid, simplicity) safe to pass to vocal2midi2 PipelineConfig.

    When grid is 'off', always forces step=0, mode='simple', simplicity=0.0.
    Legacy modes ('bayes', 'dp') map safely to 'smart' rather than falling back to 'simple'.
    """
    req = request or {}
    grid = str(req.get('midi_quantize_grid') or 'off').strip()
    if grid not in MIDI_QUANTIZE_STEP_TICKS or grid == 'off':
        return 0, 'simple', 'off', 0.0
    mode = normalize_midi_quantize_mode(req.get('midi_quantize_mode'), default=DEFAULT_MIDI_QUANTIZE_MODE, allow_legacy=True)
    if mode not in MIDI_QUANTIZE_MODES:
        mode = DEFAULT_MIDI_QUANTIZE_MODE
    if mode == 'smart':
        try:
            simplicity = validate_midi_quantize_simplicity(req.get('midi_quantize_simplicity'))
        except ValueError:
            simplicity = DEFAULT_MIDI_QUANTIZE_SIMPLICITY
    else:
        simplicity = 0.0
    return MIDI_QUANTIZE_STEP_TICKS[grid], mode, grid, simplicity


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
