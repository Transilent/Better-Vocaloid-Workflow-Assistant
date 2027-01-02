"""Independent, recoverable tuning sessions over immutable project snapshots."""


if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
from contextlib import contextmanager
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import uuid

from vwa.app.common import atomic_json, file_hash, native_path, preserve_changed_file, exclusive_sidecar, SidecarBusy
from vwa.tuning.tuning_engine import (
    REFERENCE,
    digest,
    process_project,
    rebuild_prepared_svp_pitch,  # noqa: F401
    settings,
)
from vwa.tuning.tuning_expression_helpers import (  # noqa: F401
    REFERENCE_DETAIL_DEFAULTS,
    SVP_PHONEME_ATTRIBUTES,
    reference_detail_options,
)
from vwa.tuning.tuning_sources import (
    RETAINED_CHANNELS,  # noqa: F401
    apply_native_source,
    reference_pitch_measure,
    restore_prepared_curves,  # noqa: F401
    restore_prepared_pitch,  # noqa: F401
    restore_vsqx_sequence,  # noqa: F401
    sources_for,
)
from vwa.formats.svp_adapter import encode as encode_svp  # noqa: F401
from vwa.formats.project_io import (
    STYLE_ADAPTERS,
    TUNING_SUFFIXES,  # noqa: F401
    SourceSnapshot,
    _project,
    copy_project_data,  # noqa: F401
    inspect_project,
    project_format,
    read_project,
    read_source,
    score_layout,
    style_adapter,
)
from vwa.tuning.tuning_execution import (
    EDITOR_OPTION_KEYS,
    check_targets,
    normalize_options as _normalize,
    dependencies as _execution_dependencies,
    preset_context as _preset_context,
    preset_dependency,
    receipt_binding_matches,
    project_context,
)
from vwa.tuning import tuning_workflow_handoff as _handoff
from vwa.tuning.tuning_workflow_expression import (  # noqa: F401
    EXPRESSION_CHANNELS,
    _ACEP_EXPRESSION,
    _USTX_EXPRESSION,
    _USTX_EXPRESSION_META,
    _VPR_EXPRESSION,
    _acep_curve_from_segments,
    _acep_to_norm,
    _compact_expression_gestures,
    _curve_sample,
    _expression_parts,
    _expression_points,
    _interp_gesture_points,
    _norm_to_acep,
    _paint_acep_curve_segments,
    _paint_native_curve,
    _simplify_gesture_points,
    _ustx_expression,
    _vpr_controller_entry,
    _vpr_curve_from_events,
    blend_studio_expression,
    normalize_expression_gestures,
    paint_studio_expression,
    studio_blend_amounts,
    studio_expression,
)
from vwa.tuning.tuning_workflow_handoff import (  # noqa: F401
    PREPARED_BASE_UNAVAILABLE,
    PREPARED_REFERENCE_CONTROLS,
    _BACKUP_STAMP_RE,
    _GEOMETRY_EDIT_FIELDS,
    _GEOMETRY_EDIT_OPS,
    _backup_project_inplace,
    _candidate_payload,
    _clear_requested_native_channels,
    _geometry_edits,
    _is_geometry_edit,
    _prepared_edited_pitch,
    _prepared_pitch_inputs,
    _reference_base,
    _relocate_media,
    _requested_native_reference_channels,
    _verify_roundtrip_structure,
    canonical_kind,
    job_projects,
    prepared_reference_handoff,
)

SCHEMA = 1
COMMIT_SCHEMA = 1
TUNING_CACHE_SCHEMA_VERSION = 2  # Bump when tuning runtime cache/receipt semantics change.
_LOCKS = {}
_LOCK_GUARD = threading.Lock()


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
    return path.with_name(path.name + '.tuning.json')


def _reference_inputs(snapshot, options, handoff, for_score_edits):
    return _handoff.reference_inputs(
        snapshot,
        options,
        handoff,
        for_score_edits,
        reference_base_fn=_reference_base,
        read_source_fn=read_source,
    )


def reference_score_geometry(snapshot, options, handoff):
    """Project VSQX edit protections without generating a replacement XML file."""
    return _handoff.reference_score_geometry(
        snapshot,
        options,
        handoff,
        reference_base_fn=_reference_base,
        read_source_fn=read_source,
    )


def reference_snapshot(snapshot, options, handoff, *, for_score_edits=False):
    """Restore the generated expression channels while preserving measured pitch and score identity."""
    return _handoff.reference_snapshot(
        snapshot,
        options,
        handoff,
        for_score_edits=for_score_edits,
        reference_base_fn=_reference_base,
        read_source_fn=read_source,
    )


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
