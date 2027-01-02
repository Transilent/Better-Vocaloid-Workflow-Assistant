"""Headless Qt-free JSON operations core for fine-grained chorus tuning (CLI & MCP shared)."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import time
from typing import Callable

import numpy as np

from vwa.analysis.vocal_analyzer import infer_pitch
from vwa.app.vwa_io import atomic_write_bytes
from vwa.chorus import chorus_precision_ops as precise
from vwa.chorus.chorus_agent_handlers import (
    CONSONANT_ST as _CONSONANT_ST,
    DISSONANT_ST as _DISSONANT_ST,
    PROJECT_OP_HANDLERS,
    OpContext,
    audition_path as _audition_path,
    extract_svp_pitch_delta_summary as _extract_svp_pitch_delta_summary,
    extract_svp_pitch_delta_window as _extract_svp_pitch_delta_window,
    inferred_scale_set as _inferred_scale_set,
    is_harmonized_note as _is_harmonized_note,
    note_err_stats as _note_err_stats,
    project_status as _project_status,
    quick_note_rms_db as _quick_note_rms_db,
    resolve_track as _resolve_track,
    resolve_tracks as _resolve_tracks,
    safe_label as _safe_label,
    track_summary as _track_summary,
    validate_track_gain_keys as _validate_track_gain_keys,
)
from vwa.chorus.chorus_analysis import (
    apply_suggestions,
    harmony_region_to_score,
    proposals,
    transpose_region_to_score,
)
from vwa.chorus.chorus_audio import (
    effective_recording,
    level_project,
)
from vwa.chorus.chorus_notes import (
    merge_vocal_notes,
    reset_vocal_notes,
    segment_vocal_notes,
    shift_vocal_notes,
    split_vocal_note,
)
from vwa.chorus.chorus_project import (
    ChorusProject,
    Edit,
    PITCH_ENGINES,
    ROLES,
    Recording,
    SYLLABLE_GAIN,
    Score,
    number,
)
from vwa.chorus.chorus_score_match import (
    inspect_score_anomalies,
    match_note_across_lanes,
    recommend_score_lanes,
)

__all__ = [
    '_CONSONANT_ST',
    '_DISSONANT_ST',
    '_MUTATION_HANDLERS',
    '_OP_HANDLERS',
    '_apply_mutation',
    '_audition_path',
    '_dispatch_op_unlocked',
    '_extract_curve',
    '_extract_svp_pitch_delta_summary',
    '_extract_svp_pitch_delta_window',
    '_inferred_scale_set',
    '_is_harmonized_note',
    '_note_err_stats',
    '_project_status',
    '_quick_note_rms_db',
    '_resolve_track',
    '_resolve_tracks',
    '_safe_label',
    '_track_summary',
    '_validate_track_gain_keys',
    'dispatch_op',
    'infer_pitch',
]

_READONLY_ACTIONS = frozenset((
    'get_changes', 'list_checkpoints', 'status', 'scan_recordings',
    'detect_artifacts', 'measure_rendered', 'find_takes', 'inspect_window',
    'diff_report', 'find_issues', 'report_accuracy', 'render_clip',
    'render_ab_matrix', 'export_stems',
))


def _extract_curve(track: Recording, cache: dict | None = None):
    if cache is not None and track.sha in cache:
        return cache[track.sha]
    res = infer_pitch(Path(track.path), lambda: False, lambda *_: None)
    midi = np.asarray(res.midi_pitch, dtype=np.float32)
    step = float(res.time_step_seconds)
    if cache is not None:
        cache[track.sha] = (midi, step)
    return midi, step


def _load_project(project_path: str | Path) -> ChorusProject:
    return ChorusProject.open(Path(project_path).expanduser().resolve(strict=True))


def _snapshot_dir(project_path: Path) -> Path:
    return project_path.parent / f'.{project_path.stem}.history'


def _checkpoint_dir(project_path: Path) -> Path:
    return _snapshot_dir(project_path) / 'checkpoints'


def _revision(path):
    from hashlib import sha256
    return sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _guard(path, args):
    if 'if_revision' in args and args['if_revision'] != _revision(path):
        raise ValueError('工程版本已变化，请刷新状态和候选方案。')


def _log(path, action, args, before):
    log = _snapshot_dir(path) / 'edits.jsonl'
    log.parent.mkdir(exist_ok=True, parents=True)
    row = dict(action=action, revision=_revision(path), before=before, timestamp=time.time(),
               **{k: args[k] for k in ('track', 'start', 'end', 'time', 'label', 'take', 'kind', 'engine') if k in args})
    if 'ops' in args:
        row['actions'] = [e['action'] for e in args['ops']]
    if 'note' in args:
        row['note'] = str(args['note'])[:512]
    with log.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    return row['revision']


def _push_history_snapshot(target: Path) -> None:
    if not target.is_file():
        return
    hdir = _snapshot_dir(target)
    hdir.mkdir(parents=True, exist_ok=True)
    stamp = time.time_ns()
    snap = hdir / f'{stamp}.vwachorus'
    seq = 1
    while snap.exists():
        snap = hdir / f'{stamp}-{seq:02d}.vwachorus'
        seq += 1
    atomic_write_bytes(snap, target.read_bytes())
    snaps = sorted(hdir.glob('*.vwachorus'))
    for old in snaps[:-25]:
        old.unlink(missing_ok=True)


def _restore_snapshot(target, snapshot, args, *, push_history=False):
    # Relative sources in history are relative to the project, not .history.
    # Verify the snapshot and its source hashes before touching the live file.
    data = snapshot.read_bytes()
    try:
        document = json.loads(data.decode('utf-8-sig'))
        if not isinstance(document, dict):
            raise ValueError('修音工程快照无效。')
        project = ChorusProject.from_document(document, base_dir=target.parent)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError('修音工程快照不完整。') from error
    _guard(target, args)
    if push_history:
        _push_history_snapshot(target)
    atomic_write_bytes(target, data, backups=2)
    return project


def _save_project(project: ChorusProject, project_path: str | Path, *, push_history=True) -> Path:
    target = Path(project_path).expanduser().resolve()
    if not 8000 <= project.rate <= 384000:
        raise ValueError('工程采样率无效。')
    if push_history:
        _push_history_snapshot(target)
    return project.save(target)


# ---------------------------------------------------------------------------
# Declarative mutation handlers
# ---------------------------------------------------------------------------

def _mut_precise(project: ChorusProject, action: str, args: dict, _curve_cache: dict):
    return precise.change(project, _resolve_track(project, args['track']), action, args)


def _mut_add_track(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    role = str(args.get('role', 'vocal'))
    if role not in ROLES:
        raise ValueError(f'无效音轨角色：{role}')
    identity = args.get('id')
    if identity is not None and (not isinstance(identity, str) or not identity.strip()
                                 or project.track(identity) is not None):
        raise ValueError('音轨标识必须是唯一的非空字符串。')
    rec = Recording.read(args['path'], role, identity=identity)
    updates = {}
    for key in ('name', 'part', 'score_lane', 'timing_ref'):
        if key in args and args[key] is not None:
            updates[key] = str(args[key])
    if 'offset' in args and args['offset'] is not None:
        updates['offset'] = number(args['offset'])
    if 'score_octave' in args and args['score_octave'] is not None:
        updates['score_octave'] = int(args['score_octave'])
    if 'muted' in args and args['muted'] is not None:
        updates['muted'] = bool(args['muted'])
    if updates:
        rec = replace(rec, **updates)
    updated = project.add((rec,))
    return updated, {'track': _track_summary(updated, rec)}


def _mut_update_track(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    allowed = {}
    for key in ('name', 'part', 'score_lane', 'timing_ref', 'role'):
        if key in args and args[key] is not None:
            allowed[key] = str(args[key])
    if 'role' in allowed and allowed['role'] not in ROLES:
        raise ValueError(f'无效音轨角色：{allowed["role"]}')
    if 'offset' in args and args['offset'] is not None:
        allowed['offset'] = number(args['offset'])
    if 'score_octave' in args and args['score_octave'] is not None:
        allowed['score_octave'] = int(args['score_octave'])
    if 'muted' in args and args['muted'] is not None:
        allowed['muted'] = bool(args['muted'])
    updated = project.update_track(tr.id, **allowed)
    return updated, {'track': _track_summary(updated, updated.track(tr.id))}


def _mut_import_score(project: ChorusProject, _action: str, args: dict, curve_cache: dict):
    score_path = Path(args['path']).expanduser().resolve(strict=True)
    score = Score.read(score_path, confirmed=bool(args.get('confirmed', True)))
    if 'offset' in args and args['offset'] is not None:
        score = replace(score, offset=number(args['offset']))
    updated = replace(project, score=score)
    recs = {}
    if args.get('auto_bind'):
        curves = {t.id: _extract_curve(effective_recording(updated, t), curve_cache)
                  for t in updated.tracks if t.role == 'vocal'}
        recs = recommend_score_lanes(updated, curves)
        for t in updated.tracks:
            if t.role == 'vocal' and recs.get(t.id):
                top = recs[t.id][0]
                updated = updated.update_track(
                    t.id, score_lane=top['laneId'],
                    score_octave=int(top.get('recommendedOctave', 0)),
                )
    anomalies = inspect_score_anomalies(score)
    svp_meta = _extract_svp_pitch_delta_summary(score_path)
    verbose = bool(args.get('verbose', False))
    anom_out = anomalies if verbose else {
        'anomalies_count': len(anomalies['anomalies']),
        'anomalies': anomalies['anomalies'][:15],
        'mixed_script_lanes': anomalies['mixed_script_lanes'],
        'overlap_spans_count': len(anomalies['overlap_spans']),
        'overlap_spans': anomalies['overlap_spans'][:10],
        'summary': anomalies['summary'],
    }
    return updated, {
        'score': {'path': score.path, 'lanes': len(score.lanes), 'offset': score.offset},
        'anomalies': anom_out,
        'svp_meta': svp_meta,
        'recommendations': recs,
    }


def _mut_set_lane_binding(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    updated = project.set_lane_binding(
        tr.id, float(args['start']), float(args['end']),
        str(args.get('lane', '')),
        None if args.get('octave') is None else int(args['octave']),
    )
    return updated, {'lane_bindings': len(updated.lane_bindings_for(tr.id))}


def _mut_set_pitch_engine(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    engine = str(args['engine'])
    if engine not in PITCH_ENGINES:
        raise ValueError(f'无效修音引擎：{engine}')
    return replace(project, pitch_engine=engine), {'pitch_engine': engine}


def _mut_split_note(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    updated = split_vocal_note(
        project, tr.id, float(args['note_start']),
        float(args['note_end']), float(args['split_time']),
    )
    return updated, {'note_edits': len(updated.note_edits_for(tr.id))}


def _mut_merge_notes(project: ChorusProject, _action: str, args: dict, curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    spans = [(float(a), float(b)) for a, b in args['spans']]
    midi, step = _extract_curve(effective_recording(project, tr), curve_cache)
    all_notes = segment_vocal_notes(midi, step, note_edits=project.note_edits_for(tr.id))
    updated = merge_vocal_notes(project, tr.id, spans, all_notes=all_notes)
    return updated, {'note_edits': len(updated.note_edits_for(tr.id))}


def _mut_shift_notes(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    spans = [(float(a), float(b)) for a, b in args['spans']]
    updated = shift_vocal_notes(project, tr.id, spans, float(args['delta_cents']))
    return updated, {'pitch_edits': len(updated.edits_for(tr.id, 'pitch'))}


def _mut_set_note_target(project: ChorusProject, _action: str, args: dict, curve_cache: dict):
    from vwa.chorus.chorus_notes import VocalNote, effective_note_offset
    tr = _resolve_track(project, args['track'])
    target_midi = number(args['target_midi'])
    midi, step = _extract_curve(effective_recording(project, tr), curve_cache)
    updated = project
    applied = 0
    for a, b in args['spans']:
        a, b = number(a), number(b)
        seg = midi[max(0, round(a / step)):min(len(midi), max(1, round(b / step)))]
        fin = seg[np.isfinite(seg)]
        if not len(fin):
            continue
        center = float(np.median(fin))
        cur_cents, _, _, _ = effective_note_offset(
            VocalNote(a, b, center, center, center), updated.edits_for(tr.id, 'pitch'))
        delta_cents = (target_midi - (center + cur_cents / 100.0)) * 100.0
        updated = shift_vocal_notes(updated, tr.id, [(a, b)], delta_cents)
        applied += 1
    return updated, {'applied': applied, 'pitch_edits': len(updated.edits_for(tr.id, 'pitch'))}


def _mut_snap_notes(project: ChorusProject, _action: str, args: dict, curve_cache: dict):
    from vwa.chorus.chorus_notes import VocalNote, effective_note_offset
    from vwa.chorus.chorus_score_match import shift_score_notes
    tr = _resolve_track(project, args['track'])
    mode = str(args.get('mode', 'score'))
    if mode not in ('score', 'semitone'):
        raise ValueError(f'无效吸附模式：{mode}')
    midi, step = _extract_curve(effective_recording(project, tr), curve_cache)
    updated = project
    applied = 0
    raw_lanes = {ln.id: ln.notes for ln in project.score.lanes} if project.score is not None else {}
    shifted_lanes = {}
    for a, b in args['spans']:
        a, b = number(a), number(b)
        seg = midi[max(0, round(a / step)):min(len(midi), max(1, round(b / step)))]
        fin = seg[np.isfinite(seg)]
        if not len(fin):
            continue
        center = float(np.median(fin))
        cur_cents, _, _, _ = effective_note_offset(
            VocalNote(a, b, center, center, center), updated.edits_for(tr.id, 'pitch'))
        if mode == 'semitone':
            target = float(round(center))
        else:
            if project.score is None:
                raise ValueError('工程尚未绑定乐谱。')
            out_a = precise.output_time(project, tr, a)
            out_b = precise.output_time(project, tr, b)
            mid_t = 0.5 * (out_a + out_b)
            b_lane, b_oct = project.score_binding_for(tr.id, mid_t)
            target = None
            if b_lane and b_lane in raw_lanes:
                cache_key = (b_lane, b_oct)
                if cache_key not in shifted_lanes:
                    shifted_lanes[cache_key] = shift_score_notes(
                        raw_lanes[b_lane], offset=project.score.offset, octave_semitones=b_oct)
                best_sn = max(
                    (sn for sn in shifted_lanes[cache_key]
                     if min(out_b, sn.end) - max(out_a, sn.start) > 0.025),
                    key=lambda sn: min(out_b, sn.end) - max(out_a, sn.start),
                    default=None,
                )
                if best_sn is not None and abs((float(best_sn.pitch) - center) * 100.0) <= 450.0:
                    target = float(best_sn.pitch)
            if target is None:
                vn = VocalNote(a, b, center, float(np.percentile(fin, 10)), float(np.percentile(fin, 90)))
                hit = match_note_across_lanes(
                    vn, project.score, octave=b_oct,
                    time_to_output=lambda x, y: (precise.output_time(project, tr, x),
                                                 precise.output_time(project, tr, y)),
                    max_cents=450.0,
                )
                if hit is None:
                    continue
                target = float(hit['targetMidi'])
        delta_cents = (target - (center + cur_cents / 100.0)) * 100.0
        updated = shift_vocal_notes(updated, tr.id, [(a, b)], delta_cents)
        applied += 1
    return updated, {'applied': applied, 'mode': mode}


def _mut_reset_or_lock_notes(project: ChorusProject, action: str, args: dict, _curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    spans = [(float(a), float(b)) for a, b in args['spans']]
    lock = True if action == 'lock_original' else bool(args.get('lock_original', False))
    updated = reset_vocal_notes(project, tr.id, spans, lock_original=lock)
    return updated, {'pitch_edits': len(updated.edits_for(tr.id, 'pitch')), 'locked': lock}


def _mut_set_pitch_curve(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    start, end = float(args['start']), float(args['end'])
    if start < 0.0 or end > tr.duration + 0.05:
        raise ValueError(f'音高编辑区间超出音轨范围 [0, {tr.duration:.3f}]：{start}..{end}')
    raw_pts = args.get('points') or ()
    pts = tuple((float(x), float(y)) for x, y in raw_pts)
    val = float(args.get('value', 0.0))
    if pts and abs(val) > 1e-6:
        raise ValueError('set_pitch_curve 不能同时传入非零 value 与 points，请二选一。')
    if pts:
        if any(abs(y) > 1200.0 for _, y in pts):
            raise ValueError('音高曲线偏移须在 [-1200, 1200] 音分范围内。')
    elif abs(val) > 1200.0:
        raise ValueError('音高偏移 value 须在 [-1200, 1200] 音分范围内。')
    basis = str(args.get('basis', 'agent 精细曲线'))
    edit = Edit(tr.id, 'pitch', start, end, 0.0 if pts else val, pts,
                manual=bool(args.get('manual', True)), basis=basis)
    updated = project.replace_region(tr.id, 'pitch', start, end, (edit,))
    return updated, {'pitch_edits': len(updated.edits_for(tr.id, 'pitch'))}


def _mut_set_timing_edit(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    if tr.role == 'backing':
        raise ValueError('伴奏轨 (backing) 不支持时序变形编辑，请改用 offset 调整整体偏移。')
    start, end = float(args['start']), float(args['end'])
    if start < 0.0:
        raise ValueError(f'时序编辑起点不能为负数：{start}')
    raw_pts = args.get('points') or ()
    pts = tuple((float(x), float(y)) for x, y in raw_pts)
    val = float(args.get('value', 0.0))
    edit = Edit(tr.id, 'timing', start, end, val, pts, manual=bool(args.get('manual', True)),
                basis=str(args.get('basis', 'agent 时序调整')))
    updated = project.replace_region(tr.id, 'timing', start, end, (edit,))
    return updated, {'timing_edits': len(updated.edits_for(tr.id, 'timing'))}


def _mut_set_gain_curve(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    start, end = float(args['start']), float(args['end'])
    if start < 0.0:
        raise ValueError(f'增益编辑起点不能为负数：{start}')
    raw_pts = args.get('points') or ()
    pts = tuple((float(x), float(y)) for x, y in raw_pts)
    val = float(args.get('value', 0.0))
    kind = str(args.get('kind', 'gain'))
    if kind not in ('gain', SYLLABLE_GAIN):
        raise ValueError('增益类型须为 gain 或 syllable_gain。')
    if kind == 'gain' and not pts and not (-30.0 <= val <= 18.0):
        raise ValueError('标量增益 value 须在 [-30, 18] dB 范围内。')
    edit = Edit(tr.id, kind, start, end, val, pts, manual=bool(args.get('manual', True)),
                basis=str(args.get('basis', 'agent 力度调整')))
    updated = project.replace_region(tr.id, kind, start, end, (edit,))
    return updated, {f'{kind}_edits': len(updated.edits_for(tr.id, kind))}


def _mut_clear_region(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    kind = str(args.get('kind', 'pitch'))
    if kind not in ('pitch', 'take', 'gain', 'repair', 'timing', SYLLABLE_GAIN):
        raise ValueError('未知编辑类型。')
    take_clock = kind in ('pitch', SYLLABLE_GAIN)
    start = number(args.get('start', 0.0 if take_clock else project.start))
    end = number(args.get('end', tr.duration if take_clock else project.end))
    if start >= end:
        raise ValueError('清除区间无效。')
    updated = project.replace_region(tr.id, kind, start, end, ())
    return updated, {f'{kind}_edits': len(updated.edits_for(tr.id, kind))}


def _mut_level_phrases(project: ChorusProject, _action: str, args: dict, _curve_cache: dict):
    targets = _resolve_tracks(project, args.get('tracks'))
    updated = level_project(project, targets, float(args.get('target_db', -18.0)),
                            float(args.get('smooth_ms', 30.0)), lambda: None, lambda *_: None)
    return updated, {'tracks': [t.name for t in targets]}


def _mut_transpose_region(project: ChorusProject, _action: str, args: dict, curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    curve = _extract_curve(effective_recording(project, tr), curve_cache)
    return transpose_region_to_score(
        project, tr, curve,
        float(args['start']), float(args['end']),
        shift_hint=None if args.get('shift_hint') is None else float(args['shift_hint']),
        target_octave=None if args.get('target_octave') is None else int(args['target_octave']),
        lane_id=str(args.get('lane_id', '')),
        pitch_strength=float(args.get('pitch_strength', 0.90)),
        drift_strength=float(args.get('drift_strength', 0.55)),
        taper_ms=float(args.get('taper_ms', 38.0)),
        vibrato_preserve=float(args.get('vibrato_preserve', 1.0)),
        auto_detect_shift=bool(args.get('auto_detect_shift', True)),
    )


def _mut_harmony_region(project: ChorusProject, _action: str, args: dict, curve_cache: dict):
    tr = _resolve_track(project, args['track'])
    curve = _extract_curve(effective_recording(project, tr), curve_cache)
    scale_arg = args.get('scale_pcs')
    return harmony_region_to_score(
        project, tr, curve,
        float(args['start']), float(args['end']),
        mode=str(args.get('mode', 'closest_harmony')),
        lane_id=str(args.get('lane_id', '')),
        target_octave=None if args.get('target_octave') is None else int(args['target_octave']),
        scale_pcs=None if not scale_arg else tuple(int(x) for x in scale_arg),
        voice_leading_weight=float(args.get('voice_leading_weight', 35.0)),
        max_shift_cents=float(args.get('max_shift_cents', 450.0)),
        pitch_strength=float(args.get('pitch_strength', 0.88)),
        drift_strength=float(args.get('drift_strength', 0.50)),
        taper_ms=float(args.get('taper_ms', 38.0)),
        vibrato_preserve=float(args.get('vibrato_preserve', 1.0)),
    )


def _mut_auto_tune_region(project: ChorusProject, _action: str, args: dict, curve_cache: dict):
    targets = _resolve_tracks(project, args.get('tracks'))
    start = float(args.get('start', project.start))
    end = float(args.get('end', project.end))
    kind = str(args.get('layer', 'pitch'))
    if kind not in ('pitch', 'timing', 'both'):
        raise ValueError('layer 须为 pitch、timing 或 both。')
    targets = tuple(effective_recording(project, t) for t in targets)
    curves = {t.id: _extract_curve(t, curve_cache) for t in targets}
    features_map = {}
    if kind in ('timing', 'both'):
        from vwa.chorus.chorus_analysis import feature_track
        for t in targets:
            features_map[t.id] = feature_track(t, lambda: None)
        ref = project.reference()
        if ref is not None and ref.id not in features_map:
            features_map[ref.id] = feature_track(effective_recording(project, ref), lambda: None)
    _, sugs = proposals(
        project, targets, (start, end), kind,
        float(args.get('timing_strength', 0.6)),
        float(args.get('radius', 0.35)),
        features_map, curves, lambda: None, lambda *_: None,
        pitch_strength=float(args.get('pitch_strength', 0.65)),
        use_midi_timing=bool(args.get('use_midi_timing', False)),
        drift_strength=float(args.get('drift_strength', 0.55)),
        taper_ms=float(args.get('taper_ms', 38.0)),
        vibrato_preserve=float(args.get('vibrato_preserve', 1.0)),
        lane_mode=str(args.get('lane_mode', 'all_lanes')),
    )
    commit = bool(args.get('commit', True))
    include_review = bool(args.get('include_review', False))
    preview_limit = max(1, int(args.get('preview_limit', 40)))
    chosen = [s for s in sugs if s.can_apply and (include_review or not s.review)]
    updated = apply_suggestions(project, chosen, manual=False) if commit and chosen else project
    ranked_sugs = sorted(
        sugs,
        key=lambda s: (0 if s.review else 1, -(abs(s.value) if s.value is not None else 0.0), s.start),
    )
    return updated, {
        'total_suggestions': len(sugs),
        'applied': len(chosen) if commit else 0,
        'review_pending': sum(1 for s in sugs if s.review),
        'committed': commit,
        'preview_truncated': len(ranked_sugs) > preview_limit,
        'preview': [
            {'track': s.track, 'kind': s.kind, 'start': round(s.start, 3), 'end': round(s.end, 3),
             'value': None if s.value is None else round(s.value, 1), 'review': s.review, 'detail': s.detail}
            for s in ranked_sugs[:preview_limit]
        ],
    }


_MUTATION_HANDLERS: dict[str, Callable] = {
    'select_take': _mut_precise,
    'repair_region': _mut_precise,
    'protect_region': _mut_precise,
    'nudge_pitch': _mut_precise,
    'add_track': _mut_add_track,
    'update_track': _mut_update_track,
    'import_score': _mut_import_score,
    'set_lane_binding': _mut_set_lane_binding,
    'set_pitch_engine': _mut_set_pitch_engine,
    'split_note': _mut_split_note,
    'merge_notes': _mut_merge_notes,
    'shift_notes': _mut_shift_notes,
    'set_note_target': _mut_set_note_target,
    'snap_notes': _mut_snap_notes,
    'reset_notes': _mut_reset_or_lock_notes,
    'lock_original': _mut_reset_or_lock_notes,
    'set_pitch_curve': _mut_set_pitch_curve,
    'set_timing_edit': _mut_set_timing_edit,
    'set_gain_curve': _mut_set_gain_curve,
    'clear_region': _mut_clear_region,
    'level_phrases': _mut_level_phrases,
    'transpose_region': _mut_transpose_region,
    'harmony_region': _mut_harmony_region,
    'auto_tune_region': _mut_auto_tune_region,
}


def _apply_mutation(project: ChorusProject, action: str, args: dict, curve_cache: dict):
    """Apply one mutation op to an in-memory ChorusProject; return (next_project, payload)."""
    handler = _MUTATION_HANDLERS.get(action)
    if handler is None:
        raise ValueError(f'不支持的操作：{action}')
    return handler(project, action, args, curve_cache)


# ---------------------------------------------------------------------------
# Declarative lifecycle & project operation dispatch
# ---------------------------------------------------------------------------

def _op_get_changes(target: Path, args: dict, before: str | None) -> dict:
    log = _snapshot_dir(target) / 'edits.jsonl'
    changes = []
    if log.is_file():
        for line in log.read_text('utf-8', errors='replace').splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict) or 'revision' not in row:
                continue
            changes.append(row)
            if args.get('since') == row['revision']:
                changes.clear()
    return dict(revision=before, changes=changes[-max(1, int(args.get('limit', 5))):])


def _op_init(target: Path, args: dict, _before: str | None) -> dict:
    if target.exists() and not args.get('overwrite', False):
        raise FileExistsError(f'目标工程已存在：{target}')
    project = ChorusProject.fresh(str(args.get('title', target.stem)))
    if 'rate' in args and args['rate'] is not None:
        project = replace(project, rate=int(args['rate']))
    target.parent.mkdir(parents=True, exist_ok=True)
    _save_project(project, target, push_history=False)
    return {'project': str(target), 'status': _project_status(project)}


def _op_undo(target: Path, args: dict, before: str | None) -> dict:
    hdir = _snapshot_dir(target)
    snaps = sorted(hdir.glob('*.vwachorus')) if hdir.is_dir() else []
    if not snaps:
        raise ValueError('没有可撤销的历史快照。')
    latest = snaps[-1]
    project = _restore_snapshot(target, latest, args)
    latest.unlink(missing_ok=True)
    _log(target, 'undo', args, before)
    return {'project': str(target), 'restored': latest.name,
            'status': _project_status(project, compact=bool(args.get('compact', True)))}


def _op_checkpoint(target: Path, args: dict, _before: str | None) -> dict:
    _load_project(target)
    label = _safe_label(args['label'])
    cdir = _checkpoint_dir(target)
    cdir.mkdir(parents=True, exist_ok=True)
    dst = cdir / f'{label}.vwachorus'
    atomic_write_bytes(dst, target.read_bytes())
    return {'project': str(target), 'checkpoint': label, 'path': str(dst)}


def _op_list_checkpoints(target: Path, _args: dict, _before: str | None) -> dict:
    cdir = _checkpoint_dir(target)
    rows = sorted(
        ({'label': p.stem, 'size': p.stat().st_size, 'mtime': round(p.stat().st_mtime, 1)}
         for p in (cdir.glob('*.vwachorus') if cdir.is_dir() else ())),
        key=lambda r: r['mtime'],
    )
    return {'project': str(target), 'checkpoints': rows}


def _op_restore(target: Path, args: dict, before: str | None) -> dict:
    label = _safe_label(args['label'])
    src = _checkpoint_dir(target) / f'{label}.vwachorus'
    if not src.is_file():
        raise ValueError(f'找不到检查点：{label}')
    project = _restore_snapshot(target, src, args, push_history=True)
    _log(target, 'restore', args, before)
    return {'project': str(target), 'restored': label, 'status': _project_status(project)}


def _op_batch(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    ops = args.get('ops') or ()
    if not isinstance(ops, list) or not ops:
        raise ValueError('batch 需要非空的 ops 列表。')
    updated = project
    results = []
    for idx, item in enumerate(ops):
        if not isinstance(item, dict) or 'action' not in item:
            raise ValueError(f'batch 第 {idx} 项缺少 action。')
        sub_action = str(item['action'])
        sub_args = {k: v for k, v in item.items() if k != 'action'}
        updated, payload = _apply_mutation(updated, sub_action, sub_args, ctx.curve_cache)
        results.append({'index': idx, 'action': sub_action, 'result': payload})
    _guard(ctx.target, args)
    _save_project(updated, ctx.target)
    return {
        'committed': True,
        'revision': _log(ctx.target, 'batch', args, ctx.before),
        'count': len(results),
        'results': results,
    }


_LIFECYCLE_OP_HANDLERS: dict[str, Callable] = {
    'get_changes': _op_get_changes,
    'init': _op_init,
    'undo': _op_undo,
    'checkpoint': _op_checkpoint,
    'list_checkpoints': _op_list_checkpoints,
    'restore': _op_restore,
}

_PROJECT_OP_HANDLERS: dict[str, Callable] = {
    **PROJECT_OP_HANDLERS,
    'batch': _op_batch,
}

_OP_HANDLERS: dict[str, Callable] = {
    **_LIFECYCLE_OP_HANDLERS,
    **_PROJECT_OP_HANDLERS,
}


def dispatch_op(project_path: str | Path, action: str, args: dict | None = None) -> dict:
    """Execute one fine-grained chorus operation against a .vwachorus project file."""
    from vwa.app.vwa_io import exclusive_sidecar

    args = dict(args or {})
    target = Path(project_path).expanduser().resolve()
    if action == 'describe_capabilities':
        return precise.describe(args.get('name', ''))
    if action in _READONLY_ACTIONS:
        return _dispatch_op_unlocked(target, action, args)
    lock_dir = _snapshot_dir(target)
    lock_dir.mkdir(parents=True, exist_ok=True)
    with exclusive_sidecar(lock_dir / '.lock', blocking=True, timeout=15.0):
        return _dispatch_op_unlocked(target, action, args)


def _dispatch_op_unlocked(target: Path, action: str, args: dict) -> dict:
    before = _revision(target)
    _guard(target, args)
    lifecycle = _LIFECYCLE_OP_HANDLERS.get(action)
    if lifecycle is not None:
        return lifecycle(target, args, before)

    project = _load_project(target)
    curve_cache: dict = {}
    op_handler = _PROJECT_OP_HANDLERS.get(action)
    if op_handler is not None:
        ctx = OpContext(
            target=target,
            before=before,
            curve_cache=curve_cache,
            extract_curve=_extract_curve,
            infer_pitch=infer_pitch,
            apply_mutation=_apply_mutation,
        )
        return op_handler(ctx, project, args)

    updated, payload = _apply_mutation(project, action, args, curve_cache)
    if not (action == 'auto_tune_region' and not payload['committed']):
        _guard(target, args)
        _save_project(updated, target)
        before = _log(target, action, args, before)
    return {'action': action, 'project': str(target), 'revision': before, **payload}
