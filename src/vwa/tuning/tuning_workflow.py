"""Independent, recoverable tuning sessions over immutable project snapshots."""


if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

def canonical_kind(value):
    return 'vwa.' + value[5:] if isinstance(value, str) and value.startswith('bvwa.') else value


import argparse
from contextlib import contextmanager
import copy
from dataclasses import replace
from datetime import datetime,timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import uuid

from vwa.app.common import atomic_json,file_hash,native_path,preserve_changed_file,exclusive_sidecar,SidecarBusy
from vwa.tuning.tuning_engine import REFERENCE,settings,digest,process_project,rebuild_prepared_svp_pitch
from vwa.tuning.tuning_expression_helpers import REFERENCE_DETAIL_DEFAULTS, SVP_PHONEME_ATTRIBUTES, reference_detail_options
from vwa.tuning.tuning_sources import (
    RETAINED_CHANNELS, apply_native_source, reference_pitch_measure,
    restore_prepared_curves, restore_prepared_pitch, restore_vsqx_sequence, sources_for,
)
from vwa.formats.svp_adapter import encode as encode_svp
from vwa.formats.project_io import (
    copy_project_data,
    STYLE_ADAPTERS,
    TUNING_SUFFIXES,
    SourceSnapshot,
    _project,
    inspect_project,
    project_format,
    read_project,
    read_source,
    score_layout,
    style_adapter,
)
from vwa.tuning.tuning_execution import (EDITOR_OPTION_KEYS, check_targets, normalize_options as _normalize,dependencies as _execution_dependencies,
                              preset_context as _preset_context,preset_dependency,receipt_binding_matches,
                              project_context)

SCHEMA=1
COMMIT_SCHEMA=1
TUNING_CACHE_SCHEMA_VERSION = 2  # Bump when tuning runtime cache/receipt semantics change.
_LOCKS={};_LOCK_GUARD=threading.Lock()


def _read(path):
    return json.loads(Path(native_path(path)).read_text(encoding='utf-8-sig'))


def _raw(path):
    return Path(native_path(path)).read_bytes()


def _exists(path):
    return Path(native_path(path)).exists()


def _isfile(path):
    return Path(native_path(path)).is_file()


def _stat(path):
    return Path(native_path(path)).stat()


def receipt_path_for(path):
    return path.with_name(path.name+'.tuning.json')


def _candidate_payload(output, original, raw, format='svp', *, raw_matches_source=True):
    if raw_matches_source and raw and output == original:
        return raw
    base_raw = raw if raw_matches_source else b''
    if (adapter:=style_adapter(format)) and hasattr(adapter,'encode'):
        return adapter.encode(output,base_raw)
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


def _relocate_media(data,source,format='svp'):
    """Keep referenced accompaniment identity when output lives elsewhere."""
    if format=='vsqx':
        return style_adapter(format).relocate_media(data,source)
    changes=[]
    if format in ('vpr','vprx','ufdata'):
        return changes
    source_directory=source.parent
    if format=='acep':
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
    if format=='ustx':
        for index,part in enumerate(data.get('wave_parts',[])):
            filename=part.get('relative_path')
            if isinstance(filename,str) and filename and not Path(filename).is_absolute():
                # Preserve the original base directory without probing media
                # or opening a path supplied by the project.
                resolved=os.path.abspath(source_directory/filename)
                part['relative_path']=resolved
                changes.append({'track_index':part['track_no'],'wave_part_index':index,
                                'original_reference':filename,'output_reference':resolved,'audio_modified':False})
        return changes
    for index,track in enumerate(data['tracks']):
        audio=track.get('mainRef',{}).get('audio',{})
        filename=audio.get('filename') if isinstance(audio,dict) else None
        if isinstance(filename,str) and filename and not Path(filename).is_absolute():
            resolved=(source_directory/filename).resolve()
            audio['filename']=str(resolved)
            changes.append({'track_index':index,'original_reference':filename,'output_reference':str(resolved),
                            'exists':_isfile(resolved),'audio_modified':False})
    return changes


# inspect_project re-exported from project_io above.


def job_projects(job):
    job=Path(job).resolve()
    if not _isfile(job/'request.json'):raise ValueError('请选择已有准备任务目录。')
    receipt_path=job/'exports/receipts.json'
    receipts=_read(receipt_path) if _isfile(receipt_path) else {}
    results=[];seen=set()
    def add(path,label,kind,expected=None,*,verified_only=False):
        path=Path(path).resolve()
        if path in seen or path.suffix.casefold() not in TUNING_SUFFIXES or not _isfile(path):return
        if verified_only and not expected:return
        try:info=inspect_project(path)
        except (OSError,ValueError):
            if verified_only:return
            raise
        verified=expected is not None and expected==info['sha256']
        if verified_only and not verified:return
        seen.add(path)
        results.append({'path':str(path),'label':label,'kind':kind,'sha256':info['sha256'],
                        'verified':verified})
    add(job/'exports/voices.svp','原导出工程','baseline',receipts.get('exports/voices.svp',{}).get('sha256'))
    add(job/'exports/voices.ustx','OpenUtau 导出工程','baseline',receipts.get('exports/voices.ustx',{}).get('sha256'))
    add(job/'exports/voices.vpr','VOCALOID 导出工程','baseline',receipts.get('exports/voices.vpr',{}).get('sha256'))
    add(job/'exports/voices.vprx','VOCALOID 7 工程','baseline',receipts.get('exports/voices.vprx',{}).get('sha256'))
    vsqx='exports/voices.vsqx'
    receipt=receipts.get(vsqx)
    if isinstance(receipt,dict) and receipt.get('active',True):
        add(job/vsqx,'VOCALOID VSQX 导出工程','baseline',receipt.get('sha256'),verified_only=True)
    if not results and _isfile(job / 'midi/voices.ustx'):
        midi_report = _read(job / 'midi/report.json') if _isfile(job / 'midi/report.json') else {}
        add(job / 'midi/voices.ustx', '多轨校对底稿', 'baseline', midi_report.get('merged_ustx_sha256'))
    from vwa.state.task_contract import selected
    try:
        manual=selected(job,'project',verify=True)
        if manual:add(manual,'已登记的调音工程（独立导入）','registered',file_hash(manual))
    except ValueError:
        pass
    for name,row in receipts.items():
        if isinstance(row,dict) and row.get('active',True) and canonical_kind(row.get('kind'))=='style_candidate':
            candidate=(job/name).resolve()
            if candidate.is_relative_to(job):add(candidate,'已有风格候选（独立导入）','style_candidate',row.get('sha256'))
    return results


PREPARED_REFERENCE_CONTROLS = ('loudness', 'tension', 'breathiness', 'voicing', 'mouthOpening',
                               'phoneme_timing', 'auto_breath')
PREPARED_BASE_UNAVAILABLE = '无法核验准备时的纯音符底稿。请保留已写入的唱腔，或重新导出准备工程。'


def prepared_reference_handoff(job, source, indices=()):
    """Read a prepared editor project’s reference bindings using job-owned paths."""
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


def _reference_inputs(snapshot, options, handoff, for_score_edits):
    base, applied = _reference_base(handoff, options, snapshot.sha256)
    pitch = {} if for_score_edits else _prepared_pitch_inputs(handoff, options)
    edited_pitch = _prepared_edited_pitch(handoff, options, for_score_edits=for_score_edits, snapshot=snapshot)
    if not base and not pitch and not edited_pitch:
        return None, applied, pitch, edited_pitch
    baseline = base or handoff.get('base')
    if not baseline or snapshot.sha256 != handoff.get('source_sha256'):
        return None, {}, {}, set()
    try:
        clean = read_source(baseline[0])
    except (OSError, ValueError):
        return None, {}, {}, set()
    if clean.sha256 != baseline[1]:
        return None, {}, {}, set()
    return clean, applied, pitch, edited_pitch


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


def reference_score_geometry(snapshot, options, handoff):
    """Project VSQX edit protections without generating a replacement XML file."""
    clean, applied, _, edited_pitch = _reference_inputs(snapshot, options, handoff, True)
    if clean is None:
        return None
    score, original = snapshot.score.geometry
    layout = copy.copy(original)
    layout.sequence = restore_vsqx_sequence(original, clean.score.geometry[1], applied,
                                           handoff['native_changes'], edited_pitch)
    return score, layout


def reference_snapshot(snapshot, options, handoff, *, for_score_edits=False):
    """Restore the generated expression channels while preserving measured pitch and score identity."""
    clean, applied, pitch, edited_pitch = _reference_inputs(snapshot, options, handoff, for_score_edits)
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


_GEOMETRY_EDIT_FIELDS = frozenset(('pitch', 'onset', 'duration'))
_GEOMETRY_EDIT_OPS = frozenset(('insert', 'delete', 'split'))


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


def _owned(root,path):
    root=Path(root).resolve();path=Path(path).absolute()
    if not path.resolve().is_relative_to(root):raise ValueError('调音会话路径越界，已停止。')
    from vwa.state.task_store import checked_tree
    checked_tree(native_path(path),native_path(root))
    return path


def _commit_path(root,signature):
    return _owned(root,root/'commits'/('tuning-'+signature[:24]+'.json'))


def _object(path):
    try:
        value=_read(path)
        return value if isinstance(value,dict) else None
    except (OSError,ValueError):
        return None


def _observer_error(kind,error):
    return {'kind':kind,'error_type':type(error).__name__,'error':str(error)}


def _notify(progress,text):
    try:progress(text)
    except Exception as error:return _observer_error('progress',error)
    return None


def _status(root,data):
    try:atomic_json(root/'status.json',data)
    except Exception as error:return _observer_error('status',error)
    return None


def _verified_receipt(path,target,signature,spec,options,dependencies):
    try:
        data=_read(path);parsed=read_project(target)
        if (not isinstance(data,dict) or not isinstance(data.get('report'),dict)
                or data.get('signature')!=signature or data.get('source_sha256')!=spec['input_sha256']
                or data.get('options')!=options or data.get('dependencies')!=dependencies
                or not receipt_binding_matches(data,dependencies)
                or Path(data.get('output','')).resolve()!=target.resolve()
                or data.get('output_sha256')!=file_hash(target) or data.get('output_bytes')!=_stat(target).st_size
                or data.get('serialized_content_sha256')!=digest(parsed)):
            return None
        return data
    except (OSError,ValueError,TypeError,KeyError):
        return None


def _intent(root,path,session,spec,options,dependencies,signature,target):
    value=_object(path)
    if not isinstance(value,dict):
        return None
    try:
        relative=Path(value['output'])
        if relative.is_absolute() or _owned(root,root/relative).resolve()!=target.resolve():
            return None
        parsed=read_project(target)
        report=value['report']
        if (value.get('schema')!=COMMIT_SCHEMA or canonical_kind(value.get('kind'))!='vwa.tuning-commit'
                or value.get('session')!=str(Path(session).resolve())
                or value.get('session_id')!=spec['id'] or value.get('signature')!=signature
                or value.get('source_sha256')!=spec['input_sha256']
                or value.get('options')!=options or value.get('dependencies')!=dependencies
                or not receipt_binding_matches(value,dependencies)
                or value.get('output_sha256')!=file_hash(target)
                or value.get('output_bytes')!=_stat(target).st_size
                or value.get('serialized_content_sha256')!=digest(parsed)
                or not isinstance(report,dict) or not isinstance(report.get('status'),str)):
            return None
        return value
    except (OSError,ValueError,TypeError,KeyError):
        return None


def _intent_result(path,spec,options,dependencies,signature,target,receipt,intent):
    result={'schema':SCHEMA,'kind':'vwa.tuning-result','session':str(path),'signature':signature,
        'source_sha256':spec['input_sha256'],'output':str(target),'output_sha256':file_hash(target),
        'output_bytes':_stat(target).st_size,'options':copy.deepcopy(options),'dependencies':copy.deepcopy(dependencies),
        'report':copy.deepcopy(intent['report']),'status':intent['report']['status'],'cached':True,'receipt':str(receipt),
        'preserved_copy':intent.get('preserved_copy'),'preserved_receipt':intent.get('preserved_receipt'),
        'project_commit_count':0,'media_references':copy.deepcopy(intent.get('media_references',[])),
        'serialized_content_sha256':intent['serialized_content_sha256'],'recovered_from_intent':True,
        'commit_state':'committed','receipt_verified':False}
    if intent.get('preset_binding') is not None:result['preset_binding']=copy.deepcopy(intent['preset_binding'])
    return result


def create_session(project,destination,*,job=None):
    project=Path(project).resolve();info=inspect_project(project)
    format=info['format'];input_file='inputs/source.'+format
    if file_hash(project)!=info['sha256']:raise ValueError('导入期间工程发生变化，请重试。')
    associated=Path(job).resolve() if job else None
    if associated and not _isfile(associated/'request.json'):raise ValueError('关联准备任务不存在。')
    destination=Path(destination).absolute()
    if _exists(destination):raise FileExistsError('调音会话目录已存在，请选择新目录或继续原会话。')
    Path(native_path(destination)).mkdir(parents=True,exist_ok=False);root=destination.resolve()
    snapshot=_owned(root,root/input_file);Path(native_path(snapshot.parent)).mkdir()
    with Path(native_path(project)).open('rb') as original, Path(native_path(snapshot)).open('xb') as stream:
        shutil.copyfileobj(original,stream,length=1024**2)
    if file_hash(project)!=info['sha256'] or file_hash(snapshot)!=info['sha256']:
        raise ValueError('导入期间工程发生变化，未创建有效会话。')
    spec={'schema':SCHEMA,'kind':'vwa.tuning-session','id':uuid.uuid4().hex,
          'created_at':datetime.now(timezone.utc).isoformat(),'source':str(project),'source_sha256':info['sha256'],
          'input_file':input_file,'format':format,'input_sha256':info['sha256'],'tracks':info['tracks'],
          'job':str(associated) if associated else None,'input_origin':copy.deepcopy(info.get('candidate_origin'))}
    atomic_json(root/'session.json',spec)
    atomic_json(root/'status.json',{'state':'ready','session':spec['id']})
    return root/'session.json'


def read_session(session):
    session=Path(session).resolve()
    if Path(native_path(session)).is_dir():session=session/'session.json'
    spec=_read(session)
    if not isinstance(spec,dict) or spec.get('schema')!=SCHEMA or canonical_kind(spec.get('kind'))!='vwa.tuning-session':
        raise ValueError('调音会话格式无效。')
    if project_format(spec['input_file'])!=spec.get('format','svp') or project_format(spec['source'])!=spec.get('format','svp'):
        raise ValueError('调音会话格式与输入工程不一致。')
    snapshot=_owned(session.parent,session.parent/spec['input_file'])
    if file_hash(snapshot)!=spec.get('input_sha256'):raise ValueError('调音输入快照已改变，请重新导入工程。')
    return spec


def _check_source(root,spec):
    snapshot=_owned(root,root/spec['input_file'])
    if file_hash(snapshot)!=spec['input_sha256']:raise ValueError('调音输入快照已改变，未提交。')
    original=Path(spec['source'])
    if _exists(original) and file_hash(original)!=spec['source_sha256']:
        raise ValueError('原始工程已在外部改变；请为新版另建调音会话，原会话结果仍保留。')
    return snapshot


def _dependencies(options,format):
    from vwa.analysis.expression_component import LOADER_VERSION, SPEC
    from vwa.analysis.pitch_accuracy import ALGORITHM_VERSION as pitch_algorithm_version
    from vwa.analysis.vocal_analyzer import FORMAT_VERSION as analyzer_format_version
    from vwa.tuning.style_pitch import VERSION as style_pitch_version
    from vwa.tuning.style_presets import VERSION as style_presets_version
    from vwa.tuning.tuning_expression_helpers import RETAINED_CACHE_SCHEMA_VERSION
    from vwa.tuning.tuning_plan_core import VERSION as tuning_plan_version
    from vwa.tuning.vocal_expression import ALGORITHM_VERSION as expression_algorithm_version
    from vwa.tuning.vocal_timbre import ALGORITHM_VERSION as timbre_algorithm_version, FEATURE_EXTRACTION_VERSION

    versions = [
        ('schema', TUNING_CACHE_SCHEMA_VERSION),
        ('format', format),
        ('tuning_plan', tuning_plan_version),
        ('style_presets', style_presets_version),
        ('style_pitch', style_pitch_version),
        ('vocal_expression', expression_algorithm_version),
        ('vocal_timbre', timbre_algorithm_version),
        ('vocal_timbre_extractor', FEATURE_EXTRACTION_VERSION),
        ('vocal_analyzer', analyzer_format_version),
        ('expression_loader', LOADER_VERSION),
        ('expression_wheel', SPEC['sha256']),
        ('retained_schema', RETAINED_CACHE_SCHEMA_VERSION),
    ]
    if EDITOR_OPTION_KEYS.intersection(options):
        versions.append(('score_edits', TUNING_CACHE_SCHEMA_VERSION))
        if format in ('vpr', 'vprx', 'vsqx'):
            from vwa.formats.vocaloid_english import DICTIONARY_PATH, resolve_dictionary_path
            if (dict_path := resolve_dictionary_path()) is not None:
                versions.append((DICTIONARY_PATH.as_posix(), dict_path))
    if options.get('pitch_strokes') or (format in STYLE_ADAPTERS and options['expression_mode'] == 'reference'):
        versions.append(('pitch_layer', TUNING_CACHE_SCHEMA_VERSION))
    if options.get('note_edits'):
        versions.append(('pitch_accuracy', pitch_algorithm_version))
    if format == 'svp' and options.get('reference_auto_breath'):
        from vwa.tuning.vocal_expression import breath_pitch_sidecar
        for row in options['reference_sources']:
            if sidecar := breath_pitch_sidecar(row['path'], row['voice']):
                versions.append((f"breath_pitch_{row['track_index']}", sidecar))
    return _execution_dependencies(options, versions)


def _run_dependencies(options,binding,format='svp', *, handoff=None, input_sha256=None,
                      score_snapshot=None, cancel=lambda: None):
    result=_dependencies(options,format)
    base, applied = _reference_base(handoff, options, input_sha256)
    if base:
        result['prepared_reference_base'] = {'sha256': base[1], 'controls': [
            [index, list(names)] for index, names in sorted(applied.items())]}
    if pitch := _prepared_pitch_inputs(handoff, options):
        from vwa.analysis.pitch_accuracy import ALGORITHM_VERSION as pitch_algorithm_version
        result['prepared_reference_pitch'] = {'base': handoff['base'][1], 'scores': {}, 'code': {
            'schema': TUNING_CACHE_SCHEMA_VERSION,
            'pitch_accuracy': pitch_algorithm_version,
        }}
        for voice, _ in pitch.values():
            folder = handoff['job'] / 'midi' / ('' if voice == 'vocals' else voice)
            result['prepared_reference_pitch']['scores'][voice] = {
                name: file_hash(folder / name) for name in ('report.json', voice + '.ustx', voice + '.pitch.npz')
            }
    rebound = _prepared_edited_pitch(handoff, options, snapshot=score_snapshot)
    if _geometry_edits(options.get('note_edits')) and (options['expression_mode'] == 'reference' or rebound):
        if rebound:
            base = handoff.get('base') if handoff else None
            if (base and _isfile(base[0]) and file_hash(base[0]) == base[1]
                    and input_sha256 == handoff.get('source_sha256')):
                result['reference_pitch_base'] = base[1]
            else:
                rebound = set()
        if options['expression_mode'] == 'reference' or rebound:
            measured = {}
            sources = (options['reference_sources'] if options['expression_mode'] == 'reference'
                       else [handoff['sources'][index] for index in sorted(rebound)])
            for reference in sources:
                measure = reference_pitch_measure(reference, handoff or {}, cancel)
                sha = getattr(measure, 'source_sha256', None)
                if sha is None:
                    fingerprint = hashlib.sha256(measure.midi_pitch.tobytes())
                    fingerprint.update(measure.voiced_mask.tobytes())
                    fingerprint.update(str(measure.time_step_seconds).encode())
                    sha = fingerprint.hexdigest()
                measured[str(reference['track_index'])] = sha
            result['reference_pitch'] = measured
    if binding is not None:result['preset']=preset_dependency(binding)
    return result


def inspect_session_project(session):
    path=Path(session).resolve();path=path/'session.json' if path.is_dir() else path
    spec=read_session(path);_check_source(path.parent,spec)
    return project_context(spec)


def read_preset_binding(session):
    """Restore frozen provenance without requiring an installed library entry."""
    path=Path(session).resolve();path=path/'session.json' if path.is_dir() else path
    spec=read_session(path);root=path.parent
    binding_path=_owned(root,root/'last-preset-binding.json')
    if not _exists(binding_path):return None
    if not _isfile(binding_path) or _stat(binding_path).st_size>2*1024*1024:
        raise ValueError('调音预设绑定记录无效或过大。')
    value=_read(binding_path)
    if value is None:return None
    from vwa.tuning.tuning_execution import validate_plan
    binding=validate_plan(value,project=project_context(spec))
    if _normalize(binding['options'])!=_normalize(_read(root/'last-options.json')):
        raise ValueError('预设绑定与恢复的调音参数不一致，请重新选择预设。')
    return binding


@contextmanager
def _exclusive(root):
    with _LOCK_GUARD:lock=_LOCKS.setdefault(str(root),threading.Lock())
    if not lock.acquire(blocking=False):raise RuntimeError('此调音会话正在运行，请等待或停止当前处理。')
    try:
        with exclusive_sidecar(_owned(root, root/'run.lock')):
            yield
    except SidecarBusy:
        raise RuntimeError('此调音会话正在运行，请等待或停止当前处理。') from None
    finally:
        lock.release()


# check_targets re-exported from tuning_execution above.


def apply_project(data,options,format,*,cancel,progress,cache=None,pitch_bindings=None):
    if adapter:=style_adapter(format):
        options=settings(options)
        if options['expression_mode']=='preserve':
            return adapter.process_project(data,options,cancel=cancel,progress=progress)
        _,layout=score_layout(data,format)
        indices=check_targets(data,options,format,layout=layout)
        style_options=dict(options,expression_mode='preserve',reference_sources=[],reference_calibration=None,
                           retained_project=None,retained_sources=[],retained_match_policy='exact',
                           **{'reference_'+name:False for name in REFERENCE})
        style_options['track_indices']=indices
        primary,changes,skips,transfer=apply_native_source(data,format,layout,indices,options,
                                                          cancel=cancel,progress=progress,cache=cache,
                                                          pitch_bindings=pitch_bindings)
        output,report=adapter.process_project(primary,style_options,cancel=cancel,progress=progress)
        curves=changes+[row for row in report['curve_changes'] if row not in changes]
        changed=output!=data
        partial=bool(skips or transfer['status']=='partial' or report['status']=='partial')
        report.update(mode=options['expression_mode'],primary=transfer,curve_changes=curves,
                      native_curve_skips=skips+report['native_curve_skips'],changed=changed,
                      status='partial' if partial else 'applied' if changed else 'unchanged',
                      pitch_changed=report['pitch_changed'] or any(row['parameter']=='pitch' for row in changes),
                      source_content_sha256=digest(data),expression_source_exclusive=True)
        return output,report
    return process_project(data,options,cancel=cancel,progress=progress,cache=cache,
                           **({'pitch_bindings':pitch_bindings} if pitch_bindings else {}))


def score_edit_context(snapshot, geometry, identity_snapshot):
    from collections import defaultdict, deque
    from vwa.formats.project_io import context_for_snapshot

    context = context_for_snapshot(snapshot, geometry)
    if identity_snapshot is None or identity_snapshot.data is snapshot.data:
        return context

    def identity_key(row):
        return (row['track_index'], row.get('group_placement', 'main'), row['project_onset_tick'],
                row['duration_tick'], row['pitch'], row['lyric_raw'])

    ids = defaultdict(deque)
    for row in context_for_snapshot(identity_snapshot)['notes']:
        ids[identity_key(row)].append(row['note_id'])
    for row in context['notes']:
        if original := ids.get(identity_key(row)):
            row['note_id'] = original.popleft()
    return context


def apply_snapshot(snapshot,options,*,cancel,progress,cache=None,observe_style=None,handoff=None,
                   identity_snapshot=None, score_editor=None, observe_score=None):
    """Resolve edits against the native baseline, then apply style and manual pitch."""
    data,format=snapshot.data,snapshot.format
    edits,strokes=options.get('note_edits',[]),options.get('pitch_strokes',[])
    if not (edits or strokes):
        if observe_score is not None:
            observe_score(data)
        output,report=apply_project(data,options,format,cancel=cancel,progress=progress,cache=cache)
        if observe_style is not None and report.get('pitch_changed'):
            observe_style(output)
        return output,report
    from vwa.tuning.tuning_score_edits import ScoreEdits
    cancel()
    geometry=snapshot.score.geometry
    model=score_editor or ScoreEdits(data,format,geometry,score_edit_context(snapshot,geometry,identity_snapshot),
                                    allow_curve_edits=bool(options.get('allow_curve_edits')))
    if edits:
        progress('正在核对歌词和音符的修改…')
        edited,changes=model.materialize(data,edits)
    else:
        edited,changes=data,[]
    if observe_score is not None:
        observe_score(edited)
    if strokes:
        from vwa.tuning.tuning_pitch_layer import PitchLayer, apply_layer
        layer=PitchLayer(data,model,geometry[1],preview=False)
        layer.bind_inserts(model,edits)
        spans=layer.resolve(
            strokes,{row['note_id']:row for row in edits if 'note_id' in row})
    cancel()
    indices={row['track_index'] for row in changes}
    style_options = {key: value for key, value in options.items() if key not in EDITOR_OPTION_KEYS}
    if options.get('style_regions') and options.get('expression_mode') != 'reference':
        # Only tracks with explicit time regions participate in a style-only pass.
        style_options['track_indices'] = sorted({row['track_index'] for row in options['style_regions']})
    reference_pitch = []
    pitch_bindings = {}
    pitch_only = (_prepared_edited_pitch(handoff, options, snapshot=identity_snapshot or snapshot)
                  if options.get('expression_mode', 'preserve') == 'preserve' else set())
    if _geometry_edits(edits) and (options.get('expression_mode') == 'reference' or pitch_only):
        from vwa.tuning.tuning_pitch_layer import rebind_reference_pitch
        from vwa.tuning.tuning_sources import _voiced_notes

        normalized = settings(style_options)
        _, layout = score_layout(edited, format)
        if pitch_only:
            measurements = {index: reference_pitch_measure(handoff['sources'][index], handoff, cancel)
                            for index in sorted(pitch_only)}
        else:
            selected = check_targets(edited, normalized, format, layout=layout)
            sources_for(normalized, selected)
            measurements = {row['track_index']: reference_pitch_measure(row, handoff or {}, cancel)
                            for row in normalized['reference_sources'] if row['track_index'] in selected}
            before = geometry[1]
            for index, measure in measurements.items():
                notes = [(a, b, pitch) for part in before.tracks[index].style_placements
                         for a, b, pitch, _ in _voiced_notes(part, before.clock)]
                pitch_bindings[index] = measure, notes
        edited, reference_pitch = rebind_reference_pitch(
            edited, format, layout, measurements, normalized['stabilize_pitch_intonation'], cancel=cancel)
    has_auto_pass = bool(
        options.get('style_regions')
        or options.get('expression_mode', 'preserve') != 'preserve'
    )
    if has_auto_pass:
        output,report=apply_project(edited,style_options,format,cancel=cancel,progress=progress,cache=cache,
                                    **({'pitch_bindings':pitch_bindings} if pitch_bindings else {}))
        indices.update(report['track_indices'])
    else:
        output=copy.deepcopy(edited) if strokes else edited
        report={'mode':options.get('expression_mode','preserve'),'status':'unchanged',
                'curve_changes':[],'pitch_changed':False}
    report['curve_changes'] = reference_pitch + [row for row in report['curve_changes'] if row not in reference_pitch]
    report['pitch_changed'] |= bool(reference_pitch)
    if reference_pitch and report['status'] == 'unchanged':
        report['status'] = 'applied'
    if observe_style is not None and (report['pitch_changed'] or edits and options.get('allow_curve_edits')):
        observe_style(output)
    manual=[]
    if strokes:
        progress('正在合成风格和手绘音高…')
        attempts = apply_layer(edited,output,format,spans,cancel=cancel)
        manual = [row for row in attempts if row.get('patch', {}).get('status', 'applied') == 'applied']
        indices.update(span.track for span in spans)
        report['curve_changes'] += [row for row in manual if row not in report['curve_changes']]
        report['pitch_changed'] |= bool(manual)
        report['hand_pitch']={'spans':len(spans),'curve_changes':manual,
                              'patch_receipts':[row['patch'] for row in attempts if 'patch' in row],
                              'policy':'native_plus_manual_instead_of_style'}
        report.setdefault('stages', []).append('hand_pitch')
        report['output_content_sha256']=digest(output)
    if (changes or manual) and report['status']=='unchanged':
        report['status']='applied'
    report.update(track_indices=sorted(indices),note_changes=changes,
                  changed=bool(changes or manual or report.get('changed')),
                  notes_and_timing_unchanged=not changes and report.get('notes_and_timing_unchanged', True))
    return output,report


def run_session(session,options,*,cancel=lambda:None,progress=lambda text:None,preset_binding=None):
    path=Path(session).resolve();path=path/'session.json' if Path(native_path(path)).is_dir() else path
    root=path.parent;spec=read_session(path);options=_normalize(options);format=spec.get('format','svp')
    with _exclusive(root):
        pending=None;signature=None;committed=False
        try:
            cancel();snapshot=_check_source(root,spec)
            raw=None if format in ('vpr', 'vprx') else _raw(snapshot)
            data=_project(snapshot if raw is None else raw,format)
            original=SourceSnapshot(snapshot,format,spec['input_sha256'],_stat(snapshot).st_size,data)
            preset_binding=_preset_context(preset_binding,spec,options,data)
            handoff = prepared_reference_handoff(spec.get('job'), spec['source'])

            def dependencies():
                return _run_dependencies(options, preset_binding, format, handoff=handoff,
                                         input_sha256=spec['input_sha256'], score_snapshot=original, cancel=cancel)

            deps = dependencies()
            signature=digest({'schema':SCHEMA,'input':spec['input_sha256'],'options':options,'dependencies':deps})
            target=_owned(root,root/'outputs'/('tuned-'+signature[:16]+'.'+format))
            receipt_path=_owned(root,receipt_path_for(target))
            intent_path=_commit_path(root,signature)
            for guarded in (target,receipt_path):
                if _exists(guarded) and not _isfile(guarded):raise ValueError('调音输出路径不是文件，未覆盖。')
            old=_object(receipt_path)
            _status(root,{'state':'running','signature':signature})
            atomic_json(root/'last-options.json',options)
            atomic_json(_owned(root,root/'last-preset-binding.json'),preset_binding)
            verified_old=_verified_receipt(receipt_path,target,signature,spec,options,deps) if _isfile(target) else None
            if verified_old is not None:
                _check_source(root,spec)
                if dependencies()!=deps:raise ValueError('调音依赖发生变化，请重试。')
                cancel();result={**verified_old,'cached':True,'receipt':str(receipt_path),'output':str(target),
                    'project_commit_count':0,'commit_state':'receipted','receipt_verified':True,
                    'recovered_from_intent':False,'observer_errors':[]}
                status_error=_status(root,{'state':'done','signature':signature,'output':str(target),'cached':True})
                if status_error:result['observer_errors'].append(status_error)
                observer=_notify(progress,'已复用验证通过的独立调音结果；没有重复叠加。')
                if observer:result['observer_errors'].append(observer)
                return result
            prepared=_intent(root,intent_path,path,spec,options,deps,signature,target) if _isfile(target) else None
            if prepared is not None:
                _check_source(root,spec)
                if dependencies()!=deps:raise ValueError('调音依赖发生变化，请重试。')
                # This output crossed the commit boundary in an earlier run;
                # metadata repair must not turn it into an ordinary failure.
                cancel();committed=True
                result=_intent_result(path,spec,options,deps,signature,target,receipt_path,prepared)
                preserved_receipt=preserve_changed_file(root,receipt_path) if _isfile(receipt_path) else None
                result['preserved_receipt']=preserved_receipt
                observer=_notify(progress,'正在补全已提交调音工程的回执；不会重复叠加。')
                result['observer_errors']=[observer] if observer else []
                receipt_payload={**result,'commit_state':'receipted','receipt_verified':True}
                receipt_error=None
                try:atomic_json(receipt_path,receipt_payload)
                except Exception as error:receipt_error=error
                repaired=_verified_receipt(receipt_path,target,signature,spec,options,deps) if receipt_error is None else None
                if repaired is not None:
                    result=receipt_payload;result['receipt_verified']=True;state='done'
                else:
                    result['receipt_verified']=False;result['commit_state']='committed_unreceipted'
                    result['receipt_error']=_observer_error('receipt',receipt_error or RuntimeError('回执写入后校验失败'))
                    state='committed_unreceipted'
                status_error=_status(root,{'state':state,'signature':signature,'output':str(target),'cached':True,
                    'receipt_verified':result['receipt_verified']})
                if status_error:result['observer_errors'].append(status_error)
                return result
            progress('从固定输入快照开始处理')
            source = reference_snapshot(original, options, handoff)
            cache = handoff.get('cache') or root / 'cache/features'
            output,report=apply_snapshot(source,options,cancel=cancel,progress=progress,cache=cache,handoff=handoff,
                                         identity_snapshot=original)
            if not isinstance(report,dict) or not isinstance(report.get('status'),str):
                raise ValueError('调音引擎没有返回有效报告，未提交。')
            media=_relocate_media(output,Path(spec['source']),format)
            Path(native_path(target.parent)).mkdir(parents=True,exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=native_path(target.parent),prefix=target.name+'.',suffix='.pending',delete=False) as stream:
                pending=Path(stream.name)
                if format in ('vpr', 'vprx'):
                    report['archive']=style_adapter(format).write_candidate(snapshot,stream,output,data,cancel=cancel)
                else:
                    payload=_candidate_payload(output,data,raw,format)
                    stream.write(payload)
            _verify_roundtrip_structure(pending, format, output, error_message='调音工程序列化回读不一致，未提交。')
            payload_size=_stat(pending).st_size
            payload_sha=file_hash(pending) if format in ('vpr', 'vprx') else hashlib.sha256(payload).hexdigest()
            if format in ('vpr', 'vprx') and report['archive']['copied_archive_bytes'] and payload_sha!=spec['input_sha256']:
                raise ValueError('VPR 原样复制的文件摘要不一致，未提交。')
            if file_hash(pending)!=payload_sha:raise ValueError('调音临时文件写入校验失败。')
            _check_source(root,spec)
            if dependencies()!=deps:raise ValueError('调音期间参考音频、配置或算法发生变化，未提交，请重试。')
            cancel();expected=old.get('output_sha256') if isinstance(old,dict) else None
            before_existing=file_hash(target) if _exists(target) else None
            preserved=preserve_changed_file(root,target,expected,payload_sha)
            preserved_receipt=preserve_changed_file(root,receipt_path) if _isfile(receipt_path) else None
            _owned(root,target);_owned(root,receipt_path)
            if (file_hash(target) if _exists(target) else None)!=before_existing:
                raise ValueError('提交前现有工程发生变化，未覆盖；请重试。')
            if _exists(target) and file_hash(target) not in (expected,payload_sha) and not preserved:
                raise ValueError('现有工程发生变化，未覆盖。')
            result={'schema':SCHEMA,'kind':'vwa.tuning-result','session':str(path),'signature':signature,
                'source_sha256':spec['input_sha256'],'output':str(target),'output_sha256':payload_sha,
                'output_bytes':payload_size,'options':copy.deepcopy(options),'dependencies':copy.deepcopy(deps),
                'report':copy.deepcopy(report),'status':report['status'],'cached':False,'receipt':str(receipt_path),
                'preserved_copy':preserved,'preserved_receipt':preserved_receipt,'project_commit_count':1,
                'media_references':media,'serialized_content_sha256':digest(output),'recovered_from_intent':False,
                'commit_state':'committed','receipt_verified':False,'commit_intent':intent_path.relative_to(root).as_posix()}
            intent_doc={'schema':COMMIT_SCHEMA,'kind':'vwa.tuning-commit','session':str(path),'session_id':spec['id'],
                'signature':signature,'source_sha256':spec['input_sha256'],'options':copy.deepcopy(options),
                'dependencies':copy.deepcopy(deps),'output':target.relative_to(root).as_posix(),'output_sha256':payload_sha,
                'output_bytes':payload_size,'serialized_content_sha256':digest(output),'report':copy.deepcopy(report),
                'preserved_copy':preserved,'preserved_receipt':preserved_receipt,'media_references':media}
            if preset_binding is not None:
                result['preset_binding']=copy.deepcopy(preset_binding)
                intent_doc['preset_binding']=copy.deepcopy(preset_binding)
            atomic_json(intent_path,intent_doc)
            # Recheck cancellation and inputs while the transaction is still abortable.
            cancel();_check_source(root,spec)
            if dependencies()!=deps:raise ValueError('调音提交前参考音频、配置或算法发生变化，未提交，请重试。')
            if (file_hash(target) if _exists(target) else None)!=before_existing:
                raise ValueError('提交意图写入后现有工程发生变化，未覆盖；请重试。')
            if file_hash(pending)!=payload_sha:raise ValueError('调音临时文件在提交前发生变化，未覆盖；请重试。')
            pending.replace(Path(native_path(target)));pending=None
            published=Path(native_path(target))
            if not published.is_file() or file_hash(target)!=payload_sha or published.stat().st_size!=payload_size:
                raise OSError('调音工程发布后哈希校验失败。')
            committed=True
            observer=_notify(progress,'独立调音工程已提交：'+report['status'])
            result['observer_errors']=[observer] if observer else []
            receipt_payload={**result,'commit_state':'receipted','receipt_verified':True}
            receipt_error=None
            try:atomic_json(receipt_path,receipt_payload)
            except Exception as error:receipt_error=error
            verified=_verified_receipt(receipt_path,target,signature,spec,options,deps) if receipt_error is None else None
            if verified is not None:
                result=receipt_payload;result['receipt_verified']=True;state='done'
            else:
                result['receipt_verified']=False;result['commit_state']='committed_unreceipted'
                result['receipt_error']=_observer_error('receipt',receipt_error or RuntimeError('回执写入后校验失败'))
                state='committed_unreceipted'
            status_error=_status(root,{'state':state,'signature':signature,'output':str(target),'cached':False,
                'receipt_verified':result['receipt_verified']})
            if status_error:result['observer_errors'].append(status_error)
            return result
        except Exception as error:
            state='cancelled' if isinstance(error,InterruptedError) else 'failed'
            if committed and _isfile(target):
                receipt_ok=_verified_receipt(receipt_path,target,signature,spec,options,deps) is not None
                intent_ok=_intent(root,intent_path,path,spec,options,deps,signature,target) is not None
                if receipt_ok:state='done'
                elif intent_ok:state='committed_unreceipted'
            _status(root,{'state':state,'signature':signature,'error_type':type(error).__name__,'error':str(error)})
            raise
        finally:
            if pending is not None:pending.unlink(missing_ok=True)


def verified_result(session):
    """Verify the latest committed candidate without opening or registering it."""
    path=Path(session).resolve();path=path/'session.json' if Path(native_path(path)).is_dir() else path
    root=path.parent;spec=read_session(path);state=_read(root/'status.json')
    if state.get('state')!='done':raise ValueError('请先完成并核对调音结果，回执待补全时不能登记。')
    signature=state.get('signature')
    if not isinstance(signature,str):raise ValueError('调音状态缺少完整签名，不能登记。')
    output=_owned(root,Path(state.get('output','')))
    format=spec.get('format','svp')
    target=_owned(root,root/'outputs'/('tuned-'+signature[:16]+'.'+format))
    receipt_path=_owned(root,receipt_path_for(target))
    if output.resolve()!=target.resolve() or not _isfile(target):
        raise ValueError('调音状态没有指向已提交的独立候选，不能登记。')
    receipt=_read(receipt_path)
    if (not isinstance(receipt,dict) or receipt.get('schema')!=SCHEMA or canonical_kind(receipt.get('kind'))!='vwa.tuning-result'
            or receipt.get('session')!=str(path) or receipt.get('signature')!=signature
            or receipt.get('receipt')!=str(receipt_path) or receipt.get('report',{}).get('status')!=receipt.get('status')):
        raise ValueError('调音回执结构或会话身份不完整，不能登记。')
    options=_normalize(receipt.get('options'))
    snapshot=_check_source(root,spec)
    data=read_project(snapshot,format)
    original=SourceSnapshot(snapshot,format,spec['input_sha256'],_stat(snapshot).st_size,data)
    preset_binding=_preset_context(receipt.get('preset_binding'),spec,options,data)
    handoff = prepared_reference_handoff(spec.get('job'), spec['source'])
    dependencies = _run_dependencies(options, preset_binding, format, handoff=handoff,
                                     input_sha256=spec['input_sha256'], score_snapshot=original)
    expected=digest({'schema':SCHEMA,'input':spec['input_sha256'],'options':options,'dependencies':dependencies})
    if signature!=expected or receipt.get('dependencies')!=dependencies:
        raise ValueError('调音回执与当前输入、选项或算法依赖不匹配，不能登记。')
    _check_source(root,spec)
    if file_hash(target)!=receipt.get('output_sha256'):
        raise ValueError('调音结果已改变，不能登记；请先核对独立候选。')
    verified=_verified_receipt(receipt_path,target,signature,spec,options,dependencies)
    if verified is None or state.get('receipt_verified') is False:
        raise ValueError('调音回执未通过完整验签，不能登记。')
    return verified


def _publish_new_file(pending,destination):
    if os.name=='nt':
        os.rename(pending,native_path(destination))
    else:
        os.link(pending,native_path(destination))


def _publish_file(pending, destination, *, overwrite=False):
    if overwrite:
        from vwa.app.vwa_io import replace_file

        replace_file(pending, destination)
    else:
        _publish_new_file(pending, destination)


EXPRESSION_CHANNELS = ('loudness', 'tension', 'breathiness')
_USTX_EXPRESSION = {
    'loudness': ('dyn', -240, 120), 'tension': ('tenc', -100, 100),
    'breathiness': ('brec', -100, 100), 'voicing': ('voic', 0, 100),
}


def _interp_gesture_points(points, t):
    if t <= points[0][0]:
        return points[0][1]
    if t >= points[-1][0]:
        return points[-1][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= t <= x1:
            if x1 == x0:
                return y1
            return y0 + (y1 - y0) * (t - x0) / (x1 - x0)
    return points[-1][1]


def _simplify_gesture_points(points, tol):
    if len(points) <= 2:
        return points
    keep = {0, len(points) - 1}
    stack = [(0, len(points) - 1)]
    while stack:
        lo, hi = stack.pop()
        if hi - lo < 2:
            continue
        x0, y0 = points[lo]
        x1, y1 = points[hi]
        dx = x1 - x0
        best_idx = -1
        best_err = tol
        for i in range(lo + 1, hi):
            px, py = points[i]
            est = y0 if dx == 0 else y0 + (y1 - y0) * (px - x0) / dx
            err = abs(py - est)
            if err > best_err:
                best_err = err
                best_idx = i
        if best_idx != -1:
            keep.add(best_idx)
            stack.append((lo, best_idx))
            stack.append((best_idx, hi))
    return [points[i] for i in sorted(keep)]


def _compact_expression_gestures(rows):
    """Compact overlapping/redundant gestures per (track, channel), preserving latest painted values."""
    by_lane = {}
    lane_order = []
    for row in rows:
        key = (row['track'], row['channel'])
        if key not in by_lane:
            by_lane[key] = []
            lane_order.append(key)
        by_lane[key].append(row)

    compacted = []
    for track, channel in lane_order:
        segments = []  # list of (tool, [[t, y], ...]) sorted by start time
        for row in by_lane[(track, channel)]:
            tool = row['tool']
            dedup = {}
            for pt in row['points']:
                dedup[float(pt[0])] = float(pt[1])
            pts = [[t, y] for t, y in sorted(dedup.items())]
            lo, hi = pts[0][0], pts[-1][0]
            if tool == 'erase' and len(pts) > 2:
                pts = [[lo, 0.0], [hi, 0.0]]
            next_segments = []
            for seg_tool, seg_pts in segments:
                s_lo, s_hi = seg_pts[0][0], seg_pts[-1][0]
                if s_hi < lo or s_lo > hi:
                    next_segments.append((seg_tool, seg_pts))
                    continue
                if s_lo < lo:
                    left = [p for p in seg_pts if p[0] < lo]
                    eps = min(1e-4, (lo - (left[-1][0] if left else s_lo)) * 0.5)
                    if eps > 0:
                        left.append([lo - eps, _interp_gesture_points(seg_pts, lo)])
                    if left:
                        if seg_tool == 'erase' and len(left) > 2:
                            left = [[left[0][0], 0.0], [left[-1][0], 0.0]]
                        next_segments.append((seg_tool, left))
                if s_hi > hi:
                    right = [p for p in seg_pts if p[0] > hi]
                    eps = min(1e-4, ((right[0][0] if right else s_hi) - hi) * 0.5)
                    if eps > 0:
                        right.insert(0, [hi + eps, _interp_gesture_points(seg_pts, hi)])
                    if right:
                        if seg_tool == 'erase' and len(right) > 2:
                            right = [[right[0][0], 0.0], [right[-1][0], 0.0]]
                        next_segments.append((seg_tool, right))
            next_segments.append((tool, pts))
            next_segments.sort(key=lambda item: (item[1][0][0], item[1][-1][0]))
            segments = next_segments
        for tool, pts in segments:
            if tool == 'draw' and len(pts) > 512:
                pts = _simplify_gesture_points(pts, 0.005)
            if len(pts) <= 512:
                compacted.append({'track': track, 'channel': channel, 'tool': tool, 'points': pts})
            else:
                for start_i in range(0, len(pts), 511):
                    chunk = pts[start_i:start_i + 512]
                    if chunk:
                        compacted.append({'track': track, 'channel': channel, 'tool': tool, 'points': chunk})

    if sum(len(row['points']) for row in compacted) > 12000:
        for tol in (0.005, 0.015, 0.03):
            for row in compacted:
                if row['tool'] == 'draw' and len(row['points']) > 2:
                    row['points'] = _simplify_gesture_points(row['points'], tol)
            if sum(len(row['points']) for row in compacted) <= 12000:
                break
    return compacted


def normalize_expression_gestures(rows):
    if not isinstance(rows, list):
        raise ValueError('无法读取手绘曲线。')
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'track', 'channel', 'tool', 'points'}
                or type(row['track']) is not int or row['track'] < 0
                or row['channel'] not in EXPRESSION_CHANNELS or row['tool'] not in ('draw', 'erase')
                or not isinstance(row['points'], list) or not 1 <= len(row['points']) <= 512):
            raise ValueError('无法读取手绘曲线。')
        if any(not isinstance(point, list) or len(point) != 2
               or any(type(v) not in (int, float) or not math.isfinite(v) for v in point)
               or abs(point[0]) > 86400 or not -1 <= point[1] <= 1 for point in row['points']):
            raise ValueError('手绘曲线的位置或幅度无效。')
    if len(rows) > 256 or sum(len(row['points']) for row in rows) > 12000:
        return _compact_expression_gestures(rows)
    return copy.deepcopy(rows)


_USTX_EXPRESSION_META = {
    'loudness': ('dynamics (curve)', 'dyn', -240, 120),
    'tension': ('tension (curve)', 'tenc', -100, 100),
    'breathiness': ('breathiness (curve)', 'brec', -100, 100),
    'voicing': ('voicing (curve)', 'voic', 0, 100),
}
_VPR_EXPRESSION = {
    'loudness': (('dynamics', 'DYN'), 'dynamics', 64, 64.0, 0, 127),
    'breathiness': (('breathiness', 'BRE'), 'breathiness', 0, 127.0, 0, 127),
}
_ACEP_EXPRESSION = {
    'loudness': ('energy', 1.0, 0.0, 2.0),
    'tension': ('tension', 1.0, 0.7, 1.5),
    'breathiness': ('breathiness', 1.0, 0.2, 2.5),
}


def _acep_to_norm(value, neutral, low, high):
    if value >= neutral:
        return max(-1.0, min(1.0, (value - neutral) / (high - neutral)))
    return max(-1.0, min(1.0, (value - neutral) / (neutral - low)))


def _norm_to_acep(norm, neutral, low, high):
    if norm >= 0.0:
        return round(min(high, neutral + norm * (high - neutral)), 6)
    return round(max(low, neutral + norm * (neutral - low)), 6)


def _acep_curve_from_segments(segments, neutral, low, high):
    pts = []
    for row in segments or ():
        if not isinstance(row, dict) or row.get('type', 'data') != 'data':
            continue
        offset = int(row.get('offset', 0))
        values = row.get('values') or ()
        stride = max(1, len(values) // 512)
        for i, val in enumerate(values):
            if val is None:
                continue
            if i == 0 or i == len(values) - 1 or i % stride == 0:
                pts.extend((offset + i, _acep_to_norm(float(val), neutral, low, high)))
    return {'default': 0.0, 'points': pts}


def _paint_acep_curve_segments(original_segments, gestures, channel, clock, part_pos, part_end):
    import numpy as np

    _, neutral, low, high = _ACEP_EXPRESSION[channel]
    anchors = [copy.deepcopy(row) for row in (original_segments or ())
               if isinstance(row, dict) and row.get('type', 'data') != 'data']
    orig_map = {}
    for row in original_segments or ():
        if isinstance(row, dict) and row.get('type', 'data') == 'data':
            off = int(row.get('offset', 0))
            for i, val in enumerate(row.get('values') or ()):
                if val is not None:
                    orig_map[off + i] = float(val)
    cur_map = dict(orig_map)
    for row in gestures:
        samples = sorted({
            round((clock.to_position(time) - part_pos * clock.step) / clock.step): float(value)
            for time, value in row['points']
        }.items())
        if not samples:
            continue
        left = max(0, samples[0][0])
        right = min(part_end, samples[-1][0])
        if left > right:
            continue
        if row['tool'] == 'erase':
            for tick in range(left, right + 1):
                if tick in orig_map:
                    cur_map[tick] = orig_map[tick]
                else:
                    cur_map.pop(tick, None)
        else:
            xs = np.asarray([p[0] for p in samples], dtype=float)
            ys = np.asarray([p[1] for p in samples], dtype=float)
            grid = np.arange(left, right + 1, dtype=int)
            interp = np.interp(grid, xs, ys)
            for tick, y in zip(grid.tolist(), interp.tolist()):
                cur_map[tick] = _norm_to_acep(y, neutral, low, high)
    if cur_map == orig_map:
        return None
    data_rows = []
    sorted_ticks = sorted(cur_map)
    if sorted_ticks:
        run_start = sorted_ticks[0]
        run_vals = [cur_map[run_start]]
        prev_tick = run_start
        for tick in sorted_ticks[1:]:
            if tick == prev_tick + 1:
                run_vals.append(cur_map[tick])
            else:
                data_rows.append({'type': 'data', 'offset': run_start, 'values': run_vals})
                run_start = tick
                run_vals = [cur_map[tick]]
            prev_tick = tick
        data_rows.append({'type': 'data', 'offset': run_start, 'values': run_vals})
    return anchors + data_rows


def _ustx_expression(data, part, channel, *, ensure=False):
    from vwa.formats.ustx_adapter import _native_curve

    abbr, low, high = _USTX_EXPRESSION[channel]
    expressions = data.get('expressions')
    if channel != 'loudness' and (not isinstance(expressions, dict) or abbr not in expressions):
        if not ensure:
            return None, None
        if not isinstance(expressions, dict):
            expressions = {}
            data['expressions'] = expressions
        name, _, lo, hi = _USTX_EXPRESSION_META[channel]
        expressions[abbr] = {
            'name': name, 'abbr': abbr, 'type': 'Curve',
            'min': lo, 'max': hi, 'default_value': 0, 'is_flag': False, 'flag': '',
        }
    index, curve, reason = _native_curve(data, part, abbr, limits=(low, high))
    return index, curve if not reason else None


def _vpr_controller_entry(part, channel):
    aliases, canonical, default_val, scale, low, high = _VPR_EXPRESSION[channel]
    controllers = part.get('controllers') or []
    for idx, entry in enumerate(controllers):
        if isinstance(entry, dict) and entry.get('name') in aliases:
            return idx, entry, canonical, default_val, scale, low, high
    return None, None, canonical, default_val, scale, low, high


def _vpr_curve_from_events(events, default_val, scale):
    return {
        'default': 0.0,
        'points': [
            value
            for row in (events or ())
            if isinstance(row, dict) and 'pos' in row and 'value' in row
            for value in (row['pos'], max(-1.0, min(1.0, (row['value'] - default_val) / scale)))
        ],
    }


def _expression_parts(data, format):
    layout = score_layout(data, format)[1]
    if format == 'svp':
        for track in layout.tracks:
            for part in track.placements:
                if part.protection is None:
                    yield track.index, part.offset, part.group.get('parameters') or {}, layout.clock
    elif format == 'ustx':
        for part in data.get('voice_parts', []):
            yield part['track_no'], part.get('position', 0) * layout.clock.step, {
                name: _ustx_expression(data, part, name)[1] for name in _USTX_EXPRESSION
            }, layout.clock
    elif format in ('vpr', 'vprx', 'vsqx'):
        # Native channel protection and archive media stay with the adapter.
        seq = layout.sequence if format == 'vsqx' else data
        for track_index, track in enumerate(seq.get('tracks', [])):
            for part in track.get('parts', ()):
                curves = {}
                for channel in _VPR_EXPRESSION:
                    _, entry, _, default_val, scale, _, _ = _vpr_controller_entry(part, channel)
                    events = (entry or {}).get('events') or []
                    if events:
                        curves[channel] = _vpr_curve_from_events(events, default_val, scale)
                if curves:
                    yield track_index, part.get('pos', 0) * layout.clock.step, curves, layout.clock
    elif format == 'acep':
        project_doc = data.get('project') if isinstance(data.get('project'), dict) else data
        for track_index, track in enumerate(project_doc.get('tracks', [])):
            if not isinstance(track, dict) or track.get('type') == 'audio':
                continue
            for part in track.get('patterns', ()):
                params = part.get('parameters') or {}
                curves = {}
                for channel, (ace_name, neutral, low, high) in _ACEP_EXPRESSION.items():
                    segs = params.get(ace_name)
                    if segs:
                        curve = _acep_curve_from_segments(segs, neutral, low, high)
                        if curve['points']:
                            curves[channel] = curve
                if curves:
                    yield track_index, int(part.get('pos', 0)) * layout.clock.step, curves, layout.clock


def _expression_points(curve, format, channel):
    if format == 'ustx':
        return zip(curve.get('xs', ()), (value / 100. for value in curve.get('ys', ())))
    points = curve.get('points', ())
    scale = 12. if channel == 'loudness' and format == 'svp' else 1.
    return ((x, y / scale) for x, y in zip(points[::2], points[1::2]))


def studio_expression(data, format, track_index):
    result = {name: [] for name in EXPRESSION_CHANNELS}
    for index, offset, curves, clock in _expression_parts(data, format):
        if index != track_index:
            continue
        for name, rows in result.items():
            curve = curves.get(name)
            if isinstance(curve, dict):
                rows.append([[clock.to_seconds(offset + clock.step * x), y]
                             for x, y in _expression_points(curve, format, name)])
    return result


def studio_blend_amounts(options, amounts):
    if options and options.get('expression_mode') == 'reference':
        # The reference mapper already uses the loudness slider as its strength.
        return {**amounts, 'loudness': 1.}
    return {**amounts, 'voicing': 1.}


def blend_studio_expression(original, output, format, amounts):
    """Scale only generated changes. Untouched native and shared groups remain intact."""
    if format == 'acep' and original != output:
        from vwa.formats.acep_adapter import blend_reference_expression
        return blend_reference_expression(original, output, amounts)
    if format not in ('svp', 'ustx') or original == output:
        return output
    from bisect import bisect_right
    result = copy.deepcopy(output)
    for before, after in zip(_expression_parts(original, format), _expression_parts(result, format)):
        if before[:2] != after[:2]:
            continue
        for name in (*EXPRESSION_CHANNELS, 'voicing'):
            amount = amounts.get(name, 1.)
            curve = after[2].get(name)
            base = before[2].get(name) or {}
            if amount == 1 or not isinstance(curve, dict) or curve == base:
                continue
            if format == 'ustx':
                positions, values = curve.get('xs', []), curve.get('ys', [])
                bx, by = base.get('xs', []), base.get('ys', [])
            else:
                points = curve.get('points', [])
                positions, values = points[::2], points[1::2]
                original_points = base.get('points', [])
                bx, by = original_points[::2], original_points[1::2]
            mix = []
            default = base.get('default', 100 if format == 'ustx' and name == 'voicing' else 0)
            for x, value in zip(positions, values):
                pos = bisect_right(bx, x)
                if not bx or (format == 'ustx' and (x < bx[0] or x > bx[-1])):
                    old = default
                elif pos == 0 or pos == len(bx):
                    old = by[0 if pos == 0 else -1]
                else:
                    fraction = (x - bx[pos - 1]) / (bx[pos] - bx[pos - 1])
                    old = by[pos - 1] + (by[pos] - by[pos - 1]) * fraction
                mix.append(old + (value - old) * amount)
            if format == 'ustx':
                curve['ys'] = [round(value) for value in mix]
            else:
                curve['points'] = [item for point in zip(positions, mix) for item in point]
    return result


def _curve_sample(knots, x, default, *, flat):
    from bisect import bisect_left

    i = bisect_left(knots, (x, -math.inf))
    if i < len(knots) and knots[i][0] == x:
        return knots[i][1]
    if not knots or (not flat and i in (0, len(knots))):
        return default
    if i == 0 or i == len(knots):
        return knots[0 if i == 0 else -1][1]
    left, right = knots[i - 1], knots[i]
    return left[1] + (right[1] - left[1]) * (x - left[0]) / (right[0] - left[0])


def _paint_native_curve(curve, gestures, channel, format, clock, offset, start, end, *, receipts=None):
    if format == 'svp':
        from dataclasses import asdict
        from vwa.tuning.curve_edit_engine import CurveEditEngine
        from vwa.formats.edit_ir import SplineAnchor
        from vwa.tuning.curve_evaluator import evaluate_anchors

        lane = copy.deepcopy(curve)
        raw = curve.get('points', [])
        original = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(zip(raw[::2], raw[1::2]))]
        scale = 12 if channel == 'loudness' else 1
        for row in gestures:
            samples = sorted({round((clock.to_position(time)-offset)/clock.step): y*scale
                              for time, y in row['points']}.items())
            left = max(start, samples[0][0]) if samples else start
            right = min(end, samples[-1][0]) if samples else start-1
            if row['tool'] == 'erase':
                grid = sorted({left, right, *(a.time for a in original if left <= a.time <= right)})
                values = evaluate_anchors(original, grid, mode=curve.get('mode', 'linear'),
                                          default=curve.get('default', float(channel == 'voicing')))
                samples = list(zip(grid, values.tolist())) if lane != curve and left <= right else []
            elif left <= right:
                clip = {x: y for x, y in samples if left <= x <= right}
                for x in (left, right):
                    clip.setdefault(x, _curve_sample(samples, x, 0, flat=True))
                samples = sorted(clip.items())
            receipt = CurveEditEngine.patch_region(lane, left, right+1, channel=channel, samples=samples)
            if receipts is not None:
                receipts.append(asdict(receipt))
            elif receipt.status != 'applied':
                import logging
                logging.getLogger(__name__).warning('SVP gesture: %s', receipt)
        return lane if lane != curve else curve
    points = sorted(_expression_points(curve, format, channel))
    original = points
    flat = format == 'svp'
    default = curve.get('default', 0) / (12 if channel == 'loudness' and flat else 1)
    for row in gestures:
        sample = sorted({round((clock.to_position(time) - offset) / clock.step): value
                         for time, value in row['points']}.items())
        left, right = max(start, sample[0][0]), min(end, sample[-1][0])
        if left > right or (row['tool'] == 'erase' and points == original):
            continue
        source = original if row['tool'] == 'erase' else sample
        clip = {x: y for x, y in source if left <= x <= right}
        for x in (left, right):
            clip.setdefault(x, _curve_sample(source, x, default, flat=flat or source is sample))
        result = {x: y for x, y in points if x < left or x > right}
        for x in (left - 1, right + 1):
            result.setdefault(x, _curve_sample(points, x, default, flat=flat))
        result.update(clip)
        points = sorted(result.items())
    if points == original:
        return curve
    if format == 'ustx':
        _, low, high = _USTX_EXPRESSION[channel]
        return {**curve, 'xs': [x for x, _ in points],
                'ys': [max(low, min(high, round(y * 100))) for _, y in points]}
    scale = 12 if channel == 'loudness' else 1
    return {**curve, 'points': [v for x, y in points for v in (x, y * scale)]}


def paint_studio_expression(data, format, gestures, *, receipts=None):
    """Overlay manual gestures on the finished curve, keeping original data outside the stroke."""
    if not gestures:
        return data
    if format not in ('svp', 'ustx', 'vpr', 'vprx', 'vsqx', 'acep'):
        raise ValueError('这种工程格式的参数曲线只能查看。')
    if format == 'acep' and data.get('container') == 'acep2':
        from vwa.formats.acep_adapter import ACE_READ_ONLY
        raise ValueError(ACE_READ_ONLY)
    result = copy.deepcopy(data)
    layout = score_layout(result, format)[1]
    by_track = {}
    for row in gestures:
        by_track.setdefault(row['track'], {}).setdefault(row['channel'], []).append(row)
    if format == 'svp':
        import logging
        for index, channels in by_track.items():
            placements = layout.tracks[index].placements if 0 <= index < len(layout.tracks) else []
            for part in placements or [None]:
                for channel, rows in channels.items():
                    if not part or part.protection or not part.notes:
                        record = dict(status='skipped', reason='protected_or_missing_placement',
                                      track=index, channel=channel, gestures=len(rows))
                        if receipts is None:
                            logging.getLogger(__name__).warning('SVP gesture: %s', record)
                        else:
                            receipts.append(record)
                        continue
                    note_max = max(note.end - part.offset for note in part.notes)
                    abs_begin = part.ref.get('blickAbsoluteBegin', 0)
                    abs_end = part.ref.get('blickAbsoluteEnd', -1)
                    local_start = max(0, abs_begin - part.offset) if abs_begin > 0 else 0
                    local_end = min(note_max, abs_end - part.offset) if abs_end != -1 else note_max
                    if local_end <= local_start:
                        record = dict(status='skipped', reason='empty_trimmed_window',
                                      track=index, channel=channel, gestures=len(rows))
                        if receipts is not None:
                            receipts.append(record)
                        continue
                    curves = part.group.get('parameters') or {}
                    curve = curves.get(channel, {'mode': 'linear', 'points': []})
                    painted = _paint_native_curve(curve, rows, channel, format, layout.clock, part.offset,
                                                  local_start, local_end, receipts=receipts)
                    if painted is not curve:
                        part.group['parameters'] = {**curves, channel: painted}
    elif format == 'ustx':
        for part in result.get('voice_parts', []):
            for channel, rows in by_track.get(part['track_no'], {}).items():
                index, curve = _ustx_expression(result, part, channel, ensure=True)
                if curve is None:
                    continue
                end = max((note['position'] + note['duration'] for note in part.get('notes', ())), default=0)
                if end <= 0:
                    continue
                painted = _paint_native_curve(curve, rows, channel, format, layout.clock,
                                              part.get('position', 0) * layout.clock.step, 0, end)
                if painted is not curve:
                    curves = part.setdefault('curves', [])
                    if index is None:
                        curves.append(painted)
                    else:
                        curves[index] = painted
    elif format == 'acep':
        from vwa.formats.acep_adapter import _ace_curve
        project_doc = result.get('project') if isinstance(result.get('project'), dict) else result
        for track_index, track in enumerate(project_doc.get('tracks', [])):
            channel_rows = by_track.get(track_index, {})
            if not channel_rows or not isinstance(track, dict) or track.get('type') == 'audio':
                continue
            for part in track.get('patterns', ()):
                notes = part.get('notes') or []
                if not notes:
                    continue
                part_pos = int(part.get('pos', 0))
                part_end = max((int(n.get('pos', 0)) + int(n.get('dur', 0)) for n in notes), default=0)
                if part_end <= 0:
                    continue
                for channel, rows in channel_rows.items():
                    if channel not in _ACEP_EXPRESSION:
                        continue
                    ace_name = _ACEP_EXPRESSION[channel][0]
                    existing = _ace_curve(part, ace_name)
                    if existing is None:
                        continue
                    updated_segs = _paint_acep_curve_segments(existing, rows, channel, layout.clock, part_pos, part_end)
                    if updated_segs is not None:
                        part.setdefault('parameters', {})[ace_name] = updated_segs
    elif format == 'vsqx':
        from vwa.formats.vsqx_adapter import merge_sequence, verify_sequence
        original_seq = layout.sequence
        updated_seq = copy.deepcopy(original_seq)
        changed = False
        for track_index, track in enumerate(updated_seq.get('tracks', [])):
            channel_rows = by_track.get(track_index, {})
            if not channel_rows:
                continue
            for part in track.get('parts', ()):
                notes = part.get('notes') or []
                if not notes:
                    continue
                part_pos = int(part.get('pos', 0))
                note_end = max((int(n.get('pos', 0)) + int(n.get('duration', 0)) for n in notes), default=0)
                part_end = min(int(part.get('duration', note_end)), note_end) if part.get('duration') else note_end
                if part_end <= 0:
                    continue
                for channel, rows in channel_rows.items():
                    if channel not in _VPR_EXPRESSION:
                        continue
                    idx, entry, canonical, default_val, scale, low, high = _vpr_controller_entry(part, channel)
                    curve = _vpr_curve_from_events((entry or {}).get('events') or [], default_val, scale)
                    painted = _paint_native_curve(curve, rows, channel, format, layout.clock,
                                                  part_pos * layout.clock.step, 0, part_end)
                    if painted is not curve:
                        pts = painted.get('points', ())
                        new_events = [
                            {'pos': int(round(x)), 'value': max(low, min(high, int(round(default_val + y * scale))))}
                            for x, y in zip(pts[::2], pts[1::2])
                        ]
                        controllers = part.setdefault('controllers', [])
                        if idx is None:
                            controllers.append({'name': canonical, 'events': new_events})
                        else:
                            controllers[idx] = {**controllers[idx], 'events': new_events}
                        changed = True
        if changed:
            merged = merge_sequence(result, original_seq, updated_seq, remove_missing_controls=True)
            verify_sequence(merged, updated_seq)
            result = merged
    else:
        for track_index, track in enumerate(result.get('tracks', [])):
            channel_rows = by_track.get(track_index, {})
            if not channel_rows:
                continue
            for part in track.get('parts', ()):
                notes = part.get('notes') or []
                if not notes:
                    continue
                part_pos = int(part.get('pos', 0))
                part_end = max((int(n.get('pos', 0)) + int(n.get('duration', 0)) for n in notes), default=0)
                if part_end <= 0:
                    continue
                for channel, rows in channel_rows.items():
                    if channel not in _VPR_EXPRESSION:
                        continue
                    idx, entry, canonical, default_val, scale, low, high = _vpr_controller_entry(part, channel)
                    curve = _vpr_curve_from_events((entry or {}).get('events') or [], default_val, scale)
                    painted = _paint_native_curve(curve, rows, channel, format, layout.clock, part_pos * layout.clock.step, 0, part_end)
                    if painted is not curve:
                        pts = painted.get('points', ())
                        new_events = [
                            {'pos': int(round(x)), 'value': max(low, min(high, int(round(default_val + y * scale))))}
                            for x, y in zip(pts[::2], pts[1::2])
                        ]
                        controllers = part.setdefault('controllers', [])
                        if idx is None:
                            controllers.append({'name': canonical, 'events': new_events})
                        else:
                            controllers[idx] = {**controllers[idx], 'events': new_events}
    return result


_BACKUP_STAMP_RE = re.compile(r'^\d{8}-\d{6}(?:-\d+)?(?:-\d+)?$')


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


def export_current_project(source, expected_sha, options, destination, amounts, *, expression_gestures=(), job=None, receipts=None,
                           cancel=lambda: None, progress=lambda _text: None, analysis_report=None,
                           allow_inplace=False, max_backups=10, snapshot_override=None):
    """Write current edits directly to a verified native project copy (or in-place with rolling backup)."""
    source, destination = Path(source).resolve(), Path(destination).absolute()
    inplace = destination.resolve() == source
    if inplace:
        if not allow_inplace:
            raise ValueError('请选择同格式的新工程文件名。')
        snapshot = read_source(source)
        if snapshot.sha256 != expected_sha:
            raise ValueError('原工程已更改，请刷新同步。')
    elif snapshot_override is not None:
        snapshot = snapshot_override
    else:
        snapshot = read_source(source)
        if expected_sha and snapshot.sha256 != expected_sha:
            raise ValueError('原工程已更改，请刷新同步。')
    format = snapshot.format
    if project_format(destination) != format:
        raise ValueError('请选择同格式的新工程文件名。')
    handoff = prepared_reference_handoff(job, source)
    baseline = reference_snapshot(snapshot, options or {}, handoff)
    score_base = [baseline.data]
    from vwa.analysis.vocal_analyzer import reference_analysis
    with reference_analysis(job):
        output, report = apply_snapshot(
            baseline, options, cancel=cancel, progress=progress, cache=handoff.get('cache'), handoff=handoff,
            identity_snapshot=snapshot,
            observe_score=lambda data: score_base.__setitem__(0, data)) if options else (baseline.data, {})
    if analysis_report is not None:
        analysis_report.update(report)
    output = blend_studio_expression(score_base[0], output, format, studio_blend_amounts(options, amounts))
    output = paint_studio_expression(output, format, expression_gestures, receipts=receipts)
    return export_processed_project(
        snapshot, output, destination, cancel=cancel,
        backup_inplace=inplace and allow_inplace, max_backups=max_backups,
        check_source_sha=inplace,
    )


def export_processed_project(snapshot, output, destination, *, cancel=lambda: None, relocate_media=True,
                             backup_inplace=False, max_backups=10, check_source_sha=None):
    """Publish an already processed native document with lightweight structural verification."""
    source, format, expected_sha = snapshot.path, snapshot.format, snapshot.sha256
    inplace = destination.resolve() == source.resolve()
    if check_source_sha is None:
        check_source_sha = inplace
    if relocate_media and destination.parent.resolve() != source.parent:
        output = copy.deepcopy(output)
        _relocate_media(output, source, format)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=native_path(destination.parent),
                                          prefix='.vwa-project-', suffix='.pending', delete=False) as stream:
            pending = Path(stream.name)
            if format in ('vpr', 'vprx'):
                style_adapter(format).write_candidate(source, stream, output, snapshot.data, cancel=cancel)
            else:
                raw_bytes = _raw(source) if _isfile(source) else b''
                raw_matches = bool(raw_bytes) and hashlib.sha256(raw_bytes).hexdigest() == expected_sha
                stream.write(_candidate_payload(output, snapshot.data, raw_bytes, format,
                                                raw_matches_source=raw_matches))
        _verify_roundtrip_structure(pending, format, output, error_message='导出的工程无法完整读回。')
        cancel()
        if check_source_sha and file_hash(source) != expected_sha:
            raise ValueError('导出时检测到原工程改动，请刷新后重试。')
        if backup_inplace and inplace:
            _backup_project_inplace(source, max_backups=max_backups)
        _publish_file(pending, destination, overwrite=True)
        pending = None
        return str(destination)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def export_verified_copy(result, destination, *, cancel=lambda:None):
    """Publish an independent project and its portable, hash-bound origin."""
    source=Path(result['output']);destination=Path(destination).absolute()
    format=project_format(source)
    if project_format(destination)!=format or not _isfile(source):
        raise ValueError('请选择与候选工程格式相同的新文件名。')
    if result.get('receipt_verified') is not True:
        raise ValueError('请先核验调音候选和回执，再另存。')
    origin=receipt_path_for(destination)
    if any(os.path.lexists(native_path(path)) for path in (destination,origin)):
        raise FileExistsError('目标工程或同名回执已存在，请使用新名称。')
    pending=origin_pending=origin_identity=None
    published=False
    try:
        checksum=hashlib.sha256();size=0
        with open(native_path(source),'rb') as original, tempfile.NamedTemporaryFile(
                dir=native_path(destination.parent),prefix='.vwa-tuning-',suffix='.pending',delete=False) as stream:
            pending=stream.name
            for block in iter(lambda:original.read(1024*1024),b''):
                cancel();stream.write(block);checksum.update(block);size+=len(block)
            stream.flush();os.fsync(stream.fileno())
        if checksum.hexdigest()!=result['output_sha256'] or size!=result['output_bytes']:
            raise ValueError('候选在另存期间已改变，请重新核对。')
        # A saved copy must be recognizable when imported again. Keep only
        # the two hashes and format; do not leak session paths or local inputs.
        identity={'schema':SCHEMA,'kind':'vwa.tuning-result','format':format,
                  'receipt_verified':True,'source_sha256':result['source_sha256'],
                  'output_sha256':result['output_sha256']}
        with tempfile.NamedTemporaryFile(dir=native_path(destination.parent),prefix='.vwa-origin-',
                                         suffix='.pending',delete=False) as stream:
            origin_pending=stream.name
            stream.write(json.dumps(identity,ensure_ascii=False,separators=(',',':')).encode('utf-8'))
            stream.flush();os.fsync(stream.fileno())
            temp_identity=os.fstat(stream.fileno())
        cancel()
        _publish_new_file(origin_pending,origin)
        origin_identity=temp_identity
        _publish_new_file(pending,destination)
        published=True
        if file_hash(destination)!=result['output_sha256']:
            raise OSError('另存文件读回校验失败，请检查目标文件。')
        return str(destination)
    finally:
        if origin_identity is not None and not published:
            # Remove only the sidecar made by this transaction if the project
            # name was taken before the final rename.
            try:
                if os.path.samestat(origin_identity,os.lstat(native_path(origin))):
                    Path(native_path(origin)).unlink()
            except OSError:
                pass
        for path in (pending,origin_pending):
            if path is not None:
                Path(path).unlink(missing_ok=True)


def register_result(session,*,job=None):
    spec=read_session(session)
    result=verified_result(session)
    target=Path(result['output'])
    job=Path(job or spec.get('job') or '').resolve()
    if not _isfile(job/'request.json'):raise ValueError('请选择要登记到的已有准备任务。')
    from vwa.state.task_contract import bind
    bind(job,'project',target,expected_sha256=result['output_sha256'])
    return target


if __name__=='__main__':
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',required=True,type=Path)
    parser.add_argument('--options',required=True,type=Path)
    parser.add_argument('--preset-binding',type=Path)
    arguments=parser.parse_args()
    result=run_session(arguments.session,_read(arguments.options),progress=lambda text:print(text,flush=True),
                       preset_binding=_read(arguments.preset_binding) if arguments.preset_binding else None)
    print(json.dumps(result,ensure_ascii=False),flush=True)
