"""Export receipt reading, caching, signing, and commit helpers shared by project and context exports."""
from __future__ import annotations

import json
from typing import Any, overload

from vwa.preparation.artifact_cache import fingerprint
from vwa.preparation.workflow import expression_options
from vwa.app.common import atomic_json, file_hash
from vwa.formats.project_io import voices_for
from vwa.tuning.tuning_expression_helpers import (
    REFERENCE_DETAIL_FLAGS, density_settings, reference_detail_options, retained_signature,
)

from vwa import APP_ROOT as ROOT

PREPARATION_NATIVE_REFERENCE_FORMATS = frozenset(('ustx', 'acep', 'vpr', 'vprx', 'vsqx'))
EXPORT_RECEIPT_SCHEMA_VERSION = 6  # Bump when export receipt cache-key structure or exporter adapters change.
PROJECT_EXPORTS_VERSION = 2
VPRX_ADAPTER_VERSION = 1
SVIP_COMPAT_VERSION = 1
CCS_COMPAT_VERSION = 1
VOCALOID_PITCH_VERSION = 1
VOCALOID_ENGLISH_VERSION = 1
STYLE_ADAPTER_VERSIONS = {'svp': 1, 'ustx': 1, 'acep': 1, 'vpr': 1, 'vsqx': 1, 'vprx': 1}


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
            'retained_expression': None, 'expression_density': 'original', 'auto_harmony_mode': 'none'}


def project_input(job, request):
    request = project_expression_request(request)
    from vwa.analysis.pitch_accuracy import ALGORITHM_VERSION as pitch_algorithm_version

    instrumental = job / 'audio/instrumental.wav'
    pitch = bool(request.get('export_pitch', False))
    folders = {v: job / 'midi' / ('' if v == 'vocals' else v) for v in voices_for(request)}
    return fingerprint({
        'schema': EXPORT_RECEIPT_SCHEMA_VERSION, 'language': request['language'], 'pitch': pitch,
        **({'stabilize_pitch_intonation': request['stabilize_pitch_intonation']} if pitch else {}),
        'native': {v: file_hash(folder / (v + '.ustx')) for v, folder in folders.items()},
        'absolute_pitch': {v: file_hash(folder / (v + '.pitch.npz')) for v, folder in folders.items()
                           if pitch and (folder / (v + '.pitch.npz')).is_file()},
        'pitch_receipts': {v: file_hash(folder / 'report.json') for v, folder in folders.items()
                           if pitch and (folder / 'report.json').is_file()},
        'pitch_adapter': pitch_algorithm_version if pitch else None,
        'instrumental': file_hash(instrumental) if request.get('include_instrumental', True) and instrumental.is_file() else None,
        'converter': PROJECT_EXPORTS_VERSION,
    })


def project_signatures(job, request):
    """Fingerprint each expression export independently of MIDI inference."""
    request = project_expression_request(request)
    from vwa.tuning.vocal_expression import ALGORITHM_VERSION as expression_algorithm_version, expression_settings
    enabled, strength, timbre = expression_settings(request)
    density_mode = density_settings(request)
    base = project_input(job, request)
    signatures = {fmt: fingerprint([base, fmt]) for fmt in request.get('project_formats', [])}
    for fmt in ('vpr', 'vprx'):
        if fmt in signatures:
            signatures[fmt] = fingerprint([signatures[fmt], VPRX_ADAPTER_VERSION])
    if 'ccs' in signatures:
        signatures['ccs'] = fingerprint([signatures['ccs'], CCS_COMPAT_VERSION])
    if 'svip' in signatures:
        signatures['svip'] = fingerprint([signatures['svip'], SVIP_COMPAT_VERSION])
    if 'vsqx' in signatures and request.get('export_pitch'):
        signatures['vsqx'] = fingerprint([signatures['vsqx'], VOCALOID_PITCH_VERSION])
    if 'vsqx' in signatures and request['language'] == 'en':
        from vwa.formats.vocaloid_english import DICTIONARY_PATH, resolve_dictionary_path
        signatures['vsqx'] = fingerprint([signatures['vsqx'], VOCALOID_ENGLISH_VERSION,
                                          file_hash(resolve_dictionary_path() or (ROOT / DICTIONARY_PATH))])
    detail_selected = any(request[key] for key in REFERENCE_DETAIL_FLAGS)
    reference_formats = {'svp'} if enabled or timbre or detail_selected else set()
    if request.get('expression_tier') == 'full_reference':
        reference_formats.update(PREPARATION_NATIVE_REFERENCE_FORMATS)
    for fmt in signatures.keys() & reference_formats if strength > 0 else ():
        from vwa.analysis.expression_component import LOADER_VERSION, SPEC
        from vwa.analysis.transcription_quality import load_job_phonemes
        from vwa.analysis.vocal_analyzer import FORMAT_VERSION as analyzer_format_version
        from vwa.tuning.vocal_timbre import ALGORITHM_VERSION as timbre_algorithm_version

        details = reference_detail_options(request)
        # Unsupported requests also change the negotiation receipt.
        details['reference_vocal_modes'] = bool(request.get('reference_vocal_modes'))
        signatures[fmt] = fingerprint([
            signatures[fmt], strength, details,
            EXPORT_RECEIPT_SCHEMA_VERSION,
            STYLE_ADAPTER_VERSIONS.get(fmt, 1),
            expression_algorithm_version,
            analyzer_format_version,
            enabled, timbre, bool(request.get('reference_falsetto', False)),
            [timbre_algorithm_version, LOADER_VERSION, SPEC['sha256']] if timbre or request['reference_mouth_opening'] else [],
            {voice: file_hash(job / 'audio' / (voice + '.wav')) for voice in voices_for(request)},
            {voice: load_job_phonemes(job, voice) for voice in voices_for(request)},
        ])
    if request.get('retained_expression') and 'svp' in signatures:
        signatures['svp'] = fingerprint([signatures['svp'], retained_signature(job, request)])
    if 'svp' in signatures:
        from vwa.tuning.tuning_plan_core import VERSION as tuning_plan_version
        if request['reference_auto_breath'] and strength > 0 and not request.get('export_pitch'):
            from vwa.tuning.vocal_expression import breath_pitch_sidecar
            signatures['svp'] = fingerprint([signatures['svp'], {
                voice: file_hash(sidecar) for voice in voices_for(request)
                if (sidecar := breath_pitch_sidecar(job / 'audio' / (voice + '.wav'), voice))
            }])
        svp_version = request.get('svp_version', 'sv1_compat')
        signatures['svp'] = fingerprint([
            signatures['svp'], svp_version, density_mode,
            [EXPORT_RECEIPT_SCHEMA_VERSION, tuning_plan_version, expression_algorithm_version],
        ])
    mode = request.get('auto_harmony_mode', 'none')
    if mode != 'none':
        from vwa.tuning.harmony_native import HOSTS
        for fmt in signatures.keys() & set(HOSTS):
            signatures[fmt] = fingerprint([signatures[fmt], 'auto_harmony', mode])
    return signatures


def audio_signature(source_hash, fmt, gain, wav_bit_depth='float32'):
    if fmt != 'wav':
        return fingerprint([2, source_hash, fmt, gain])
    if wav_bit_depth == 'float32':
        return fingerprint([1, source_hash, fmt])
    return fingerprint([2, source_hash, fmt, gain, wav_bit_depth])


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


@overload
def _compact_receipt_value(value: dict[str, Any], *, strip_points: bool = False) -> dict[str, Any]: ...


@overload
def _compact_receipt_value(value: Any, *, strip_points: bool = False) -> Any: ...


def _compact_receipt_value(value: Any, *, strip_points: bool = False) -> Any:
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
