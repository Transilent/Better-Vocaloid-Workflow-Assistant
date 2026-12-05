"""Export receipt reading, caching, signing, and commit helpers shared by project and context exports."""
from __future__ import annotations

import json
from pathlib import Path

from vwa.preparation.artifact_cache import fingerprint
from vwa.preparation.workflow import expression_options
from vwa.app.common import atomic_json, file_hash
from vwa.formats.project_io import voices_for
from vwa.tuning.tuning_expression_helpers import density_settings, reference_detail_options, retained_signature

from vwa import APP_ROOT as ROOT

PREPARATION_NATIVE_REFERENCE_FORMATS = frozenset(('ustx', 'acep', 'vpr', 'vsqx'))

def read_receipts(job):
    try:
        data = json.loads((job / 'exports/receipts.json').read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def project_expression_request(request):
    if 'expression_tier' not in request:
        return {**request, **reference_detail_options(request)}
    result = {**request, **expression_options(request)}
    if result.get('prepare_only'):
        result.pop('retained_expression', None)
    return result


def clean_base_request(request):
    return {**request, **expression_options({'expression_tier': 'notes_only'}),
            'retained_expression': None, 'expression_density': 'original'}


def project_input(job, request):
    request = project_expression_request(request)
    instrumental = job / 'audio/instrumental.wav'
    pitch = bool(request.get('export_pitch', False))
    folders = {v: job / 'midi' / ('' if v == 'vocals' else v) for v in voices_for(request)}
    return fingerprint({
        'schema': 4, 'language': request['language'], 'pitch': pitch,
        **({'stabilize_pitch_intonation': request['stabilize_pitch_intonation']} if pitch else {}),
        'native': {v: file_hash(folder / (v + '.ustx')) for v, folder in folders.items()},
        'absolute_pitch': {v: file_hash(folder / (v + '.pitch.npz')) for v, folder in folders.items()
                           if pitch and (folder / (v + '.pitch.npz')).is_file()},
        'pitch_receipts': {v: file_hash(folder / 'report.json') for v, folder in folders.items()
                           if pitch and (folder / 'report.json').is_file()},
        'pitch_adapter': file_hash(ROOT / 'src/vwa/analysis/pitch_accuracy.py') if pitch else None,
        'instrumental': file_hash(instrumental) if request.get('include_instrumental', True) and instrumental.is_file() else None,
        'converter': file_hash(ROOT / 'src/vwa/formats/project_exports.py'),
    })


def project_signatures(job, request):
    """Fingerprint each expression export independently of MIDI inference."""
    request = project_expression_request(request)
    from vwa.tuning.vocal_expression import expression_settings
    enabled, strength, timbre = expression_settings(request)
    density_mode = density_settings(request)
    base = project_input(job, request)
    signatures = {fmt: fingerprint([base, fmt]) for fmt in request.get('project_formats', [])}
    for fmt in ('vpr', 'vprx'):
        if fmt in signatures:
            signatures[fmt] = fingerprint([signatures[fmt], file_hash(ROOT / 'src/vwa/formats/vprx_adapter.py')])
    if 'vsqx' in signatures and request.get('export_pitch'):
        signatures['vsqx'] = fingerprint([signatures['vsqx'], file_hash(ROOT / 'src/vwa/formats/vocaloid_pitch.py')])
    if 'vsqx' in signatures and request['language'] == 'en':
        from vwa.formats.vocaloid_english import DICTIONARY_PATH, resolve_dictionary_path
        signatures['vsqx'] = fingerprint([signatures['vsqx'], file_hash(ROOT / 'src/vwa/formats/vocaloid_english.py'),
                                          file_hash(resolve_dictionary_path() or (ROOT / DICTIONARY_PATH))])
    reference_formats = {'svp'} if enabled or timbre else set()
    if request.get('expression_tier') == 'full_reference':
        reference_formats.update(PREPARATION_NATIVE_REFERENCE_FORMATS)
    for fmt in signatures.keys() & reference_formats if strength > 0 else ():
        from vwa.analysis.transcription_quality import load_job_phonemes
        from vwa.formats.project_io import STYLE_ADAPTERS

        details = reference_detail_options(request)
        if fmt != 'svp':
            details.pop('reference_mouth_opening')
            details.pop('reference_auto_breath')
        if fmt not in ('svp', 'ustx'):
            details.pop('reference_phoneme_timing')
        adapter_path = STYLE_ADAPTERS[fmt].split(':')[0].replace('.', '/') + '.py' if fmt != 'svp' else None
        signatures[fmt] = fingerprint([
            signatures[fmt], strength, details,
            file_hash(ROOT / 'src/vwa/tuning/tuning_sources.py'),
            file_hash(ROOT / ('src/' + adapter_path)) if adapter_path else None,
            file_hash(ROOT / 'src/vwa/formats/ustx_adapter.py') if fmt == 'ustx' else None,
            file_hash(ROOT / 'src/vwa/tuning/vocal_expression.py'),
            file_hash(ROOT / 'src/vwa/analysis/vocal_analyzer.py'),
            enabled, timbre,
            [file_hash(ROOT / name) for name in ('src/vwa/tuning/vocal_timbre.py', 'src/vwa/analysis/expression_component.py')] if timbre else [],
            {voice: file_hash(job / 'audio' / (voice + '.wav')) for voice in voices_for(request)},
            {voice: load_job_phonemes(job, voice) for voice in voices_for(request)},
        ])
    if request.get('retained_expression') and 'svp' in signatures:
        signatures['svp'] = fingerprint([signatures['svp'], retained_signature(job, request)])
    if 'svp' in signatures:
        signatures['svp'] = fingerprint([
            signatures['svp'], density_mode,
            [file_hash(ROOT / name) for name in
             ('src/vwa/tuning/tuning_engine.py', 'src/vwa/tuning/tuning_expression_helpers.py', 'src/vwa/tuning/vocal_expression.py')],
        ])
    return signatures


def cached_output(job, path, signature, receipts):
    item = receipts.get(path.relative_to(job).as_posix(), {})
    if item.get('active') is False:
        return None
    try:
        return (item if item.get('input_signature') == signature
                and path.stat().st_size == item['bytes']
                and file_hash(path) == item['sha256'] else None)
    except (OSError, KeyError):
        return None


def _compact_receipt_value(value, *, strip_points=False):
    if isinstance(value, dict):
        return {
            key: _compact_receipt_value(
                val,
                strip_points=strip_points or key in ('reference_dynamics', 'tuning_transaction'),
            )
            for key, val in value.items()
            if not (strip_points and key == 'points' and isinstance(val, list))
        }
    if isinstance(value, list):
        return [_compact_receipt_value(entry, strip_points=strip_points) for entry in value]
    return value


def commit_receipt(job, path, signature, receipts, **details):
    compact = _compact_receipt_value(details)
    item = {'file': path.relative_to(job).as_posix(), 'bytes': path.stat().st_size,
            'sha256': file_hash(path), 'input_signature': signature, **compact}
    receipts[item['file']] = item
    atomic_json(job / 'exports/receipts.json', receipts)
    from vwa.state.task_contract import index_export
    index_export(job, item, replace=True)
    return item
