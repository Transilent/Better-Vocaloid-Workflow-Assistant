"""Prepared-reference handoff, clean-base restoration, project discovery, media relocation, and backup helpers."""
from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from vwa.app.common import file_hash, native_path
from vwa.formats.project_io import (
    TUNING_SUFFIXES,
    copy_project_data,
    inspect_project,
    read_project,
    read_source,
    score_layout,
    style_adapter,
)
from vwa.formats.svp_adapter import encode as encode_svp
from vwa.tuning.tuning_engine import rebuild_prepared_svp_pitch
from vwa.tuning.tuning_expression_helpers import (
    REFERENCE_DETAIL_DEFAULTS,
    SVP_PHONEME_ATTRIBUTES,
    reference_detail_options,
)
from vwa.tuning.tuning_sources import (
    RETAINED_CHANNELS,
    restore_prepared_curves,
    restore_prepared_pitch,
    restore_vsqx_sequence,
)

PREPARED_REFERENCE_CONTROLS = (
    'loudness', 'tension', 'breathiness', 'voicing', 'mouthOpening',
    'phoneme_timing', 'auto_breath',
)
PREPARED_BASE_UNAVAILABLE = '无法核验准备时的纯音符底稿。请保留已写入的唱腔，或重新导出准备工程。'

_GEOMETRY_EDIT_FIELDS = frozenset(('pitch', 'onset', 'duration'))
_GEOMETRY_EDIT_OPS = frozenset(('insert', 'delete', 'split'))
_BACKUP_STAMP_RE = re.compile(r'^\d{8}-\d{6}(?:-\d+)?(?:-\d+)?$')


def canonical_kind(value):
    return 'vwa.' + value[5:] if isinstance(value, str) and value.startswith('bvwa.') else value


def _read(path):
    return json.loads(Path(native_path(path)).read_text(encoding='utf-8-sig'))


def _exists(path):
    return Path(native_path(path)).exists()


def _isfile(path):
    return Path(native_path(path)).is_file()


def _object(path):
    try:
        value = _read(path)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _candidate_payload(output, original, raw, format='svp', *, raw_matches_source=True):
    if raw_matches_source and raw and output == original:
        return raw
    base_raw = raw if raw_matches_source else b''
    if (adapter := style_adapter(format)) and hasattr(adapter, 'encode'):
        return adapter.encode(output, base_raw)
    return encode_svp(output, base_raw)


def _verify_roundtrip_structure(path, format, expected_output, *, error_message='导出的工程无法完整读回。'):
    """Lightweight structural round-trip check tolerant of benign float normalization."""
    try:
        parsed = read_project(path, format)
        if format == 'acep' and parsed.get('container') != expected_output.get('container'):
            raise ValueError('ACEP container mismatch')
        _, expected_layout = score_layout(expected_output, format)
        _, parsed_layout = score_layout(parsed, format)
        if len(parsed_layout.tracks) != len(expected_layout.tracks):
            raise ValueError('track count mismatch')
        for a, b in zip(expected_layout.tracks, parsed_layout.tracks):
            if a.instrumental != b.instrumental or a.note_count != b.note_count:
                raise ValueError('track structure mismatch')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(error_message) from exc
    return parsed


def _relocate_media(data, source, format='svp'):
    """Keep referenced accompaniment identity when output lives elsewhere."""
    if format == 'vsqx':
        return style_adapter(format).relocate_media(data, source)
    changes = []
    if format in ('vpr', 'vprx', 'ufdata'):
        return changes
    source_directory = source.parent
    if format == 'acep':
        project_doc = data.get('project') if isinstance(data.get('project'), dict) else data
        for index, track in enumerate(project_doc.get('tracks', [])):
            if not isinstance(track, dict) or track.get('type') != 'audio':
                continue
            for p_idx, pattern in enumerate(track.get('patterns', [])):
                if not isinstance(pattern, dict):
                    continue
                filename = pattern.get('path')
                if isinstance(filename, str) and filename and not Path(filename).is_absolute():
                    resolved = os.path.abspath(source_directory / filename)
                    pattern['path'] = resolved
                    changes.append({'track_index': index, 'pattern_index': p_idx,
                                    'original_reference': filename, 'output_reference': resolved,
                                    'audio_modified': False})
        return changes
    if format == 'ustx':
        for index, part in enumerate(data.get('wave_parts', [])):
            filename = part.get('relative_path')
            if isinstance(filename, str) and filename and not Path(filename).is_absolute():
                # Preserve the original base directory without probing media
                # or opening a path supplied by the project.
                resolved = os.path.abspath(source_directory / filename)
                part['relative_path'] = resolved
                changes.append({'track_index': part['track_no'], 'wave_part_index': index,
                                'original_reference': filename, 'output_reference': resolved, 'audio_modified': False})
        return changes
    for index, track in enumerate(data['tracks']):
        audio = track.get('mainRef', {}).get('audio', {})
        filename = audio.get('filename') if isinstance(audio, dict) else None
        if isinstance(filename, str) and filename and not Path(filename).is_absolute():
            resolved = (source_directory / filename).resolve()
            audio['filename'] = str(resolved)
            changes.append({'track_index': index, 'original_reference': filename, 'output_reference': str(resolved),
                            'exists': _isfile(resolved), 'audio_modified': False})
    return changes


def job_projects(job):
    job = Path(job).resolve()
    if not _isfile(job / 'request.json'):
        raise ValueError('请选择已有准备任务目录。')
    receipt_path = job / 'exports/receipts.json'
    receipts = _read(receipt_path) if _isfile(receipt_path) else {}
    results = []
    seen = set()

    def add(path, label, kind, expected=None, *, verified_only=False):
        path = Path(path).resolve()
        if path in seen or path.suffix.casefold() not in TUNING_SUFFIXES or not _isfile(path):
            return
        if verified_only and not expected:
            return
        try:
            info = inspect_project(path)
        except (OSError, ValueError):
            if verified_only:
                return
            raise
        verified = expected is not None and expected == info['sha256']
        if verified_only and not verified:
            return
        seen.add(path)
        results.append({'path': str(path), 'label': label, 'kind': kind, 'sha256': info['sha256'],
                        'verified': verified})

    add(job / 'exports/voices.svp', '原导出工程', 'baseline', receipts.get('exports/voices.svp', {}).get('sha256'))
    add(job / 'exports/voices.ustx', 'OpenUtau 导出工程', 'baseline', receipts.get('exports/voices.ustx', {}).get('sha256'))
    add(job / 'exports/voices.vpr', 'VOCALOID 导出工程', 'baseline', receipts.get('exports/voices.vpr', {}).get('sha256'))
    add(job / 'exports/voices.vprx', 'VOCALOID 7 工程', 'baseline', receipts.get('exports/voices.vprx', {}).get('sha256'))
    vsqx = 'exports/voices.vsqx'
    receipt = receipts.get(vsqx)
    if isinstance(receipt, dict) and receipt.get('active', True):
        add(job / vsqx, 'VOCALOID VSQX 导出工程', 'baseline', receipt.get('sha256'), verified_only=True)
    if not results and _isfile(job / 'midi/voices.ustx'):
        midi_report = _read(job / 'midi/report.json') if _isfile(job / 'midi/report.json') else {}
        add(job / 'midi/voices.ustx', '多轨校对底稿', 'baseline', midi_report.get('merged_ustx_sha256'))
    from vwa.state.task_contract import selected
    try:
        manual = selected(job, 'project', verify=True)
        if manual:
            add(manual, '已登记的调音工程（独立导入）', 'registered', file_hash(manual))
    except ValueError:
        pass
    for name, row in receipts.items():
        if isinstance(row, dict) and row.get('active', True) and canonical_kind(row.get('kind')) == 'style_candidate':
            candidate = (job / name).resolve()
            if candidate.is_relative_to(job):
                add(candidate, '已有风格候选（独立导入）', 'style_candidate', row.get('sha256'))
    return results


def prepared_reference_handoff(job, source, indices=()):
    """Read a prepared editor project's reference bindings using job-owned paths."""
    from vwa.analysis.transcription_quality import job_phoneme_reports

    if not job:
        return {}
    job, source = Path(job).resolve(), Path(source).resolve()
    clean_source = source.parent == job / 'exports/base' or source == (job / 'midi/voices.ustx').resolve()
    if (source.parent not in (job / 'exports', job / 'exports/base', job / 'midi')
            or source.stem != 'voices' or source.suffix not in TUNING_SUFFIXES):
        return {}
    report = _object(job / 'exports/report.json') or {}
    metadata = report.get('reference_handoff')
    metadata = metadata if isinstance(metadata, dict) else {}
    receipts = _object(job / 'exports/receipts.json') or {}
    receipt = receipts.get(source.relative_to(job).as_posix(), {})
    receipt = receipt if isinstance(receipt, dict) else {}
    base_outputs = metadata.get('base_outputs', {})
    name = base_outputs.get(source.suffix[1:]) if isinstance(base_outputs, dict) else None
    base = None
    if isinstance(name, str) and name == receipt.get('base_output'):
        candidate = (job / name).resolve()
        base_receipt = receipts.get(name)
        if (candidate.parent == job / 'exports/base' and candidate.suffix == source.suffix
                and isinstance(base_receipt, dict) and base_receipt.get('kind') == 'clean_base'
                and _isfile(candidate) and isinstance(base_receipt.get('sha256'), str)):
            base = (candidate, base_receipt['sha256'])

    fmt = source.suffix[1:]
    by_format = metadata.get('tracks_by_format')
    tracks = by_format.get(fmt, metadata.get('tracks')) if isinstance(by_format, dict) else metadata.get('tracks')
    if not isinstance(tracks, list):
        tracks = []
    sources, applied, note_details = {}, {}, {}
    controls_for_format = PREPARED_REFERENCE_CONTROLS if fmt == 'svp' else RETAINED_CHANNELS.get(fmt, ())
    from vwa.analysis.voice_roles import EXTRA_VOICE_RE
    for row in tracks:
        if not isinstance(row, dict) or type(row.get('track_index')) is not int or row['track_index'] < 0:
            continue
        index, voice = row['track_index'], row.get('voice')
        if not isinstance(voice, str) or (voice not in ('lead', 'backing', 'vocals') and not EXTRA_VOICE_RE.fullmatch(voice)):
            continue
        controls = row.get('applied_controls', [])
        if isinstance(controls, list):
            applied[index] = tuple(name for name in controls_for_format if name in controls)
        path = job / 'audio' / (voice + '.wav')
        if row.get('audio_path') == path.relative_to(job).as_posix() and path.resolve() == path and _isfile(path):
            sources[index] = {'track_index': index, 'voice': voice, 'path': str(path)}
            report_path = row.get('phoneme_report')
            for candidate in job_phoneme_reports(job, voice):
                if (report_path == candidate.relative_to(job).as_posix()
                        and candidate.resolve() == candidate and _isfile(candidate)):
                    sources[index]['phoneme_report'] = str(candidate)
                    break

    rows = receipt.get('native_reference_changes')
    native_changes = [row for row in rows if isinstance(row, dict)
                      and type(row.get('track_index')) is int
                      and isinstance(row.get('group_placement'), str)
                      and row.get('parameter') in controls_for_format] if isinstance(rows, list) else []
    if fmt == 'svp':
        # Prefer the per-output receipt when it records the actual curve writes.
        transaction = receipt.get('tuning_transaction')
        primary = receipt.get('reference_dynamics')
        if isinstance(transaction, dict) and isinstance(primary, dict):
            for index, row in zip(transaction.get('track_indices', ()), primary.get('tracks', ())):
                states = row.get('parameter_status', {})
                applied[index] = tuple(name for name in PREPARED_REFERENCE_CONTROLS
                                       if states.get(name, {}).get('status') == 'applied')
                timing, breaths = row.get('phoneme_timing_notes', []), row.get('inserted_breath_notes', [])
                note_details[index] = {'timing': timing, 'breaths': breaths}
                if timing:
                    applied[index] += ('phoneme_timing',)
                if breaths:
                    applied[index] += ('auto_breath',)
    else:
        # Older reports only listed SVP controls in the shared track bindings.
        # Use the native output's receipt to identify exactly what was written.
        applied = {}
        for row in native_changes:
            applied.setdefault(row['track_index'], set()).add(row['parameter'])
        applied = {index: tuple(sorted(names)) for index, names in applied.items()}

    vocals = job / 'audio/vocals.wav'
    if len(indices) == 1 and _isfile(vocals):
        voices = ('vocals',)
    else:
        request = _object(job / 'request.json') or {}
        if isinstance(request, dict) and request.get('imported_stems'):
            from vwa.formats.project_io import voices_for
            voices = tuple(voices_for(request))
        else:
            voices = ('lead', 'backing', *(f'vocal_{i}' for i in range(3, len(indices) + 1)))
    for index, voice in zip(indices, voices):
        path = job / 'audio' / (voice + '.wav')
        if index not in sources and path.resolve() == path and _isfile(path):
            sources[index] = {'track_index': index, 'voice': voice, 'path': str(path)}

    cache = (job / 'temp/reference-features').resolve()
    strength = metadata.get('dynamics_strength', .6)
    if type(strength) not in (int, float) or not 0 <= strength <= 1:
        strength = .6
    details = reference_detail_options({key: metadata[key] for key in REFERENCE_DETAIL_DEFAULTS
                                        if type(metadata.get(key)) is bool})
    pitch = {}
    project_tracks = (report.get('projects') or {}).get('tracks', [])
    if not clean_source and base and len(tracks) == len(project_tracks):
        for binding, track in zip(tracks, project_tracks):
            index = binding.get('track_index')
            measured = (track.get('pitch_source') or {}).get('source_sha256')
            if index in sources and isinstance(measured, str):
                pitch[index] = measured
    source_sha = file_hash(source) if _isfile(source) else None
    receipt_sha = receipt.get('sha256')
    external_modified = bool(
        not clean_source and isinstance(receipt_sha, str) and source_sha and source_sha != receipt_sha
    )
    base_verified = bool(
        base and isinstance(receipt_sha, str) and source_sha == receipt_sha
        and _isfile(base[0]) and file_hash(base[0]) == base[1]
    )
    return {'sources': sources, 'cache': cache if cache.is_relative_to(job) else None,
            'strength': strength, 'tier': 'notes_only' if clean_source else metadata.get('expression_tier'),
            'base': base, 'applied': applied if not clean_source else {}, 'note_details': note_details,
            'options': details, 'measured_pitch': pitch, 'job': job,
            'native_changes': native_changes,
            'source_sha256': receipt_sha,
            'base_verified': base_verified,
            'external_modified': external_modified}


def _reference_base(handoff, options, sha256):
    if not handoff or options.get('expression_mode') != 'reference':
        return None, {}
    indices = options.get('track_indices')
    if indices is None:
        indices = [row['track_index'] for row in options.get('reference_sources', ())]
    applied = {index: handoff['applied'][index] for index in indices if handoff['applied'].get(index)}
    if not applied:
        return None, {}
    base = handoff['base']
    if not base or handoff['source_sha256'] != sha256 or not _isfile(base[0]) or file_hash(base[0]) != base[1]:
        return None, {}
    return base, applied


def _prepared_pitch_inputs(handoff, options):
    base = handoff.get('base') if handoff else None
    if (not base or not handoff.get('base_verified') or base[0].suffix != '.svp'
            or options.get('expression_mode') != 'reference' or options.get('note_edits')):
        return {}
    if options.get('stabilize_pitch_intonation', True) == handoff.get('options', {}).get('stabilize_pitch_intonation', True):
        return {}
    selected = options.get('track_indices') or [row['track_index'] for row in options.get('reference_sources', ())]
    return {index: (handoff['sources'][index]['voice'], sha)
            for index, sha in handoff.get('measured_pitch', {}).items() if index in selected}


def _is_geometry_edit(row):
    if not isinstance(row, dict):
        return False
    if row.get('op') in _GEOMETRY_EDIT_OPS:
        return True
    return any(field in row for field in _GEOMETRY_EDIT_FIELDS)


def _geometry_edits(edits):
    return [row for row in (edits or ()) if _is_geometry_edit(row)]


def _prepared_edited_pitch(handoff, options, *, for_score_edits=False, snapshot=None):
    geo_edits = _geometry_edits(options.get('note_edits'))
    if not handoff or not (for_score_edits or geo_edits):
        return set()
    measured = handoff.get('measured_pitch', {})
    mode = options.get('expression_mode', 'preserve')
    if mode == 'reference':
        selected = options.get('track_indices') or [row['track_index'] for row in options.get('reference_sources', ())]
        return set(selected) & measured.keys()
    if mode != 'preserve' or not handoff.get('base'):
        return set()
    selected = {index for index in (options.get('track_indices') or measured)
                if index in measured and not handoff.get('applied', {}).get(index)}
    if not selected or snapshot is None:
        return selected
    identities = {row['note_id'] for row in geo_edits if 'note_id' in row}
    changed = {row['track_index'] for row in geo_edits if row.get('op') == 'insert'}
    from vwa.formats.project_io import context_for_snapshot

    if identities:
        changed.update(row['track_index'] for row in context_for_snapshot(snapshot)['notes'] if row['note_id'] in identities)
    return selected & changed


def reference_inputs(
    snapshot,
    options,
    handoff,
    for_score_edits,
    *,
    reference_base_fn=_reference_base,
    read_source_fn=read_source,
):
    base, applied = reference_base_fn(handoff, options, snapshot.sha256)
    pitch = {} if for_score_edits else _prepared_pitch_inputs(handoff, options)
    edited_pitch = _prepared_edited_pitch(handoff, options, for_score_edits=for_score_edits, snapshot=snapshot)
    if not base and not pitch and not edited_pitch:
        return None, applied, pitch, edited_pitch
    baseline = base or handoff.get('base')
    if not baseline or snapshot.sha256 != handoff.get('source_sha256'):
        return None, {}, {}, set()
    try:
        clean = read_source_fn(baseline[0])
    except (OSError, ValueError):
        return None, {}, {}, set()
    if clean.sha256 != baseline[1]:
        return None, {}, {}, set()
    return clean, applied, pitch, edited_pitch


_reference_inputs = reference_inputs


def _requested_native_reference_channels(format, options):
    channels = set()
    if format == 'ustx':
        if options.get('reference_dynamics'):
            channels.update(('dyn', 'ene'))
        if options.get('reference_tension'):
            channels.add('tenc')
        if options.get('reference_breathiness'):
            channels.add('brec')
        if options.get('reference_voicing'):
            channels.add('voic')
        if options.get('reference_phoneme_timing'):
            channels.add('velc')
    elif format in ('vpr', 'vprx'):
        if options.get('reference_dynamics'):
            channels.update(('DYN', 'dynamics'))
        if options.get('reference_breathiness'):
            channels.update(('BRE', 'breathiness'))
    elif format == 'vsqx':
        if options.get('reference_dynamics'):
            channels.add('dynamics')
        if options.get('reference_breathiness'):
            channels.add('breathiness')
    elif format == 'acep':
        if options.get('reference_dynamics'):
            channels.add('energy')
        if options.get('reference_tension'):
            channels.add('tension')
        if options.get('reference_breathiness'):
            channels.add('breathiness')
        if options.get('reference_falsetto'):
            channels.add('falsetto')
    return channels


def _clear_requested_native_channels(snapshot, options):
    """Clear only the requested reference channels so additive native writers overwrite cleanly."""
    if options.get('expression_mode') != 'reference' or options.get('dynamics_strength', .6) <= 0:
        return snapshot
    fmt = snapshot.format
    if fmt not in ('ustx', 'vpr', 'vprx', 'vsqx', 'acep'):
        return snapshot
    requested = _requested_native_reference_channels(fmt, options)
    if not requested:
        return snapshot
    indices = options.get('track_indices')
    if indices is None:
        indices = [row['track_index'] for row in options.get('reference_sources', ())]
    selected = set(indices)
    if not selected:
        return snapshot
    if fmt == 'vsqx':
        from vwa.formats.vsqx_adapter import merge_sequence, verify_sequence
        _, layout = score_layout(snapshot.data, fmt)
        original = layout.sequence
        updated = copy.deepcopy(original)
        changed = False
        for index in sorted(selected):
            if not 0 <= index < len(updated.get('tracks', [])):
                continue
            for part in updated['tracks'][index].get('parts', ()):
                controllers = part.get('controllers') or []
                kept = [row for row in controllers if row.get('name') not in requested]
                if len(kept) != len(controllers):
                    part['controllers'] = kept
                    changed = True
        if not changed:
            return snapshot
        output = merge_sequence(snapshot.data, original, updated, remove_missing_controls=True)
        verify_sequence(output, updated)
        return replace(snapshot, data=output)
    output = copy.deepcopy(snapshot.data) if fmt == 'ustx' else copy_project_data(snapshot.data)
    changed = False
    if fmt == 'ustx':
        for part in output.get('voice_parts', ()):
            if part.get('track_no') not in selected:
                continue
            curves = part.get('curves')
            if isinstance(curves, list):
                kept = [row for row in curves if not (isinstance(row, dict) and row.get('abbr') in requested)]
                if len(kept) != len(curves):
                    part['curves'] = kept
                    changed = True
    elif fmt in ('vpr', 'vprx'):
        for index in sorted(selected):
            if not 0 <= index < len(output.get('tracks', [])):
                continue
            for part in output['tracks'][index].get('parts', ()):
                controllers = part.get('controllers')
                if isinstance(controllers, list):
                    kept = [row for row in controllers if not (isinstance(row, dict) and row.get('name') in requested)]
                    if len(kept) != len(controllers):
                        part['controllers'] = kept
                        changed = True
    elif fmt == 'acep':
        for index in sorted(selected):
            if not 0 <= index < len(output.get('tracks', [])):
                continue
            for part in output['tracks'][index].get('patterns', ()):
                params = part.get('parameters')
                if isinstance(params, dict):
                    for name in list(requested):
                        if name in params:
                            params.pop(name, None)
                            changed = True
    return replace(snapshot, data=output) if changed else snapshot


def reference_score_geometry(
    snapshot,
    options,
    handoff,
    *,
    reference_base_fn=_reference_base,
    read_source_fn=read_source,
):
    """Project VSQX edit protections without generating a replacement XML file."""
    clean, applied, _, edited_pitch = _reference_inputs(
        snapshot,
        options,
        handoff,
        True,
        reference_base_fn=reference_base_fn,
        read_source_fn=read_source_fn,
    )
    if clean is None:
        return None
    score, original = snapshot.score.geometry
    layout = copy.copy(original)
    layout.sequence = restore_vsqx_sequence(original, clean.score.geometry[1], applied,
                                           handoff['native_changes'], edited_pitch)
    return score, layout


def reference_snapshot(
    snapshot,
    options,
    handoff,
    *,
    for_score_edits=False,
    reference_base_fn=_reference_base,
    read_source_fn=read_source,
):
    """Restore the generated expression channels while preserving measured pitch and score identity."""
    clean, applied, pitch, edited_pitch = _reference_inputs(
        snapshot,
        options,
        handoff,
        for_score_edits,
        reference_base_fn=reference_base_fn,
        read_source_fn=read_source_fn,
    )
    if clean is None:
        if not for_score_edits and handoff and handoff.get('applied'):
            return _clear_requested_native_channels(snapshot, options or {})
        return snapshot
    if snapshot.format == 'vsqx':
        from vwa.formats.vsqx_adapter import merge_sequence, verify_sequence

        original = snapshot.score.geometry[1]
        updated = restore_vsqx_sequence(original, clean.score.geometry[1], applied,
                                       handoff['native_changes'], edited_pitch)
        output = merge_sequence(snapshot.data, original.sequence, updated, remove_missing_controls=True)
        verify_sequence(output, updated)
        return replace(snapshot, data=output)
    if snapshot.format != 'svp':
        output = restore_prepared_curves(snapshot.data, clean.data, snapshot.format, applied, handoff['native_changes'])
        if edited_pitch:
            output = restore_prepared_pitch(output, clean.data, snapshot.format, edited_pitch)
        return replace(snapshot, data=output)
    data = copy_project_data(snapshot.data)
    for index, names in applied.items():
        group = data['tracks'][index]['mainGroup']
        base_group = clean.data['tracks'][index]['mainGroup']
        parameters = group.setdefault('parameters', {})
        original = base_group.get('parameters', {})
        for name in names:
            if name in ('phoneme_timing', 'auto_breath'):
                continue
            if name in original:
                parameters[name] = copy.deepcopy(original[name])
            else:
                parameters.pop(name, None)
        detail = handoff['note_details'].get(index, {})
        if detail.get('breaths'):
            group['notes'] = [note for note in group['notes'] if note not in detail['breaths']]
        for slot in detail.get('timing', []):
            note = group['notes'][slot]
            original_note = base_group['notes'][slot]
            attributes = note['attributes']
            for name in (*SVP_PHONEME_ATTRIBUTES, *SVP_PHONEME_ATTRIBUTES.values()):
                if name in original_note.get('attributes', {}):
                    attributes[name] = copy.deepcopy(original_note['attributes'][name])
                else:
                    attributes.pop(name, None)
            if not attributes and 'attributes' not in original_note:
                note.pop('attributes', None)
    if edited_pitch:
        data = restore_prepared_pitch(data, clean.data, snapshot.format, edited_pitch)
    elif pitch:
        rebuild_prepared_svp_pitch(data, handoff['job'], pitch, options.get('stabilize_pitch_intonation', True))
    return replace(snapshot, data=data)


def _backup_project_inplace(source, max_backups=10):
    """Create a rolling backup under `.vwa-backups/` before an in-place overwrite."""
    from vwa.app.vwa_io import replace_file

    source = Path(source).resolve()
    if not _isfile(source):
        return None
    backup_dir = source.parent / '.vwa-backups'
    Path(native_path(backup_dir)).mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup = backup_dir / f'{source.stem}-{stamp}{source.suffix}'
    counter = 1
    while _exists(backup):
        backup = backup_dir / f'{source.stem}-{stamp}-{counter}{source.suffix}'
        counter += 1
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=native_path(backup_dir), prefix='.vwa-bak-',
                                          suffix='.pending', delete=False) as stream:
            pending = Path(stream.name)
            with Path(native_path(source)).open('rb') as reader:
                shutil.copyfileobj(reader, stream, length=1024**2)
            stream.flush()
            os.fsync(stream.fileno())
        replace_file(pending, backup)
        pending = None
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
    if max_backups is not None and max_backups >= 1:
        prefix = f'{source.stem}-'
        suffix = source.suffix
        matching = []
        try:
            for candidate in Path(native_path(backup_dir)).iterdir():
                name = candidate.name
                if not candidate.is_file() or not name.startswith(prefix) or not name.endswith(suffix):
                    continue
                middle = name[len(prefix):len(name) - len(suffix) if suffix else len(name)]
                if _BACKUP_STAMP_RE.fullmatch(middle):
                    try:
                        mtime_ns = candidate.stat().st_mtime_ns
                    except OSError:
                        mtime_ns = 0
                    matching.append((mtime_ns, name, candidate))
        except OSError:
            matching = []
        matching.sort(key=lambda row: (row[0], row[1]), reverse=True)
        for _, _, stale in matching[max_backups:]:
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
    return str(backup)
