"""Headless Qt-free JSON operations core for fine-grained chorus tuning (CLI & MCP shared)."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import time

import numpy as np

from vwa.analysis.vocal_analyzer import infer_pitch
from vwa.app.vwa_io import atomic_write_bytes
from vwa.chorus.chorus_analysis import (
    _local_score_scale,
    _score_scale_set,
    apply_suggestions,
    harmony_region_to_score,
    proposals,
    transpose_region_to_score,
)
from vwa.chorus.chorus_audio import (
    balance_vocal_level,
    compiled_pitch_semitones,
    export_stems as render_export_stems,
    level_project,
    effective_recording,
    render_region,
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
    VARIANTS,
    number,
)
from vwa.chorus import chorus_precision_ops as precise
from vwa.chorus.chorus_score_match import (
    inspect_score_anomalies,
    match_note_across_lanes,
    recommend_score_lanes,
)


def _resolve_track(project: ChorusProject, ref: str) -> Recording:
    if not ref:
        raise ValueError('请指定音轨 ID 或名称。')
    exact = project.track(ref)
    if exact is not None:
        return exact
    named = [t for t in project.tracks if t.name == ref]
    if len(named) == 1:
        return named[0]
    by_name = [t for t in project.tracks if t.name == ref or t.name.startswith(ref + '_')]
    if len(by_name) == 1:
        return by_name[0]
    by_part = [t for t in project.tracks if t.part == ref]
    if len(by_part) == 1:
        return by_part[0]
    raise ValueError(f'找不到唯一对应的音轨：{ref}')


def _resolve_tracks(project: ChorusProject, refs=None, *, vocals_only=True) -> tuple[Recording, ...]:
    if not refs:
        return tuple(t for t in project.tracks if not vocals_only or t.role == 'vocal')
    if isinstance(refs, str):
        refs = [refs]
    return tuple(_resolve_track(project, r) for r in refs)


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
    # Retain latest 25 snapshots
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


def _audition_path(path, project, target):
    output = Path(path).expanduser().resolve()
    protected = [target, *(Path(track.path) for track in project.tracks)]
    if project.score is not None:
        protected.append(Path(project.score.path))
    if output in protected or (output.exists() and any(p.exists() and output.samefile(p) for p in protected)):
        raise ValueError('试听输出不能覆盖工程、源录音或乐谱。')
    return output


def _save_project(project: ChorusProject, project_path: str | Path, *, push_history=True) -> Path:
    target = Path(project_path).expanduser().resolve()
    if not 8000 <= project.rate <= 384000:
        raise ValueError('工程采样率无效。')
    if push_history:
        _push_history_snapshot(target)
    return project.save(target)


def _extract_svp_pitch_delta_summary(path: Path) -> dict:
    if path.suffix.casefold() != '.svp':
        return {}
    try:
        from vwa.formats import svp_adapter
        raw = svp_adapter.project_data(path)
    except (OSError, ValueError):
        return {}
    tracks_info = []
    for idx, tr in enumerate(raw.get('tracks', ())):
        mg = tr.get('mainGroup', {}) if isinstance(tr, dict) else {}
        params = mg.get('parameters', {}) if isinstance(mg, dict) else {}
        pd = params.get('pitchDelta', {}) if isinstance(params, dict) else {}
        pts = pd.get('points', []) if isinstance(pd, dict) else []
        tracks_info.append({
            'index': idx,
            'name': tr.get('name', ''),
            'pitchDeltaPoints': len(pts) // 2,
            'extraGroups': len(tr.get('groups', ())),
            'pitchOffset': int((tr.get('mainRef') or {}).get('pitchOffset', 0) or 0),
        })
    return {'svpVersion': raw.get('version'), 'tempo': raw.get('time', {}).get('tempo', []), 'tracks': tracks_info}


def _track_summary(project: ChorusProject, track: Recording) -> dict:
    return {
        'id': track.id,
        'name': track.name,
        'path': track.path,
        'role': track.role,
        'part': track.part,
        'offset': round(track.offset, 5),
        'duration': round(track.duration, 3),
        'rate': track.rate,
        'channels': track.channels,
        'score_lane': track.score_lane,
        'score_octave': track.score_octave,
        'muted': track.muted,
        'edits': {
            'take': len(project.edits_for(track.id, 'take')),
            'repair': len(project.edits_for(track.id, 'repair')),
            'pitch': len(project.edits_for(track.id, 'pitch')),
            'timing': len(project.edits_for(track.id, 'timing')),
            'gain': len(project.edits_for(track.id, 'gain')),
            SYLLABLE_GAIN: len(project.edits_for(track.id, SYLLABLE_GAIN)),
        },
        'note_edits': len(project.note_edits_for(track.id)),
        'lane_bindings': len(project.lane_bindings_for(track.id)),
    }


def _project_status(project: ChorusProject, *, compact: bool = False) -> dict:
    score_info = None
    if project.score:
        anom = inspect_score_anomalies(project.score)
        score_info = {
            'path': Path(project.score.path).name if compact else project.score.path,
            'offset': round(project.score.offset, 5),
            'confirmed': project.score.confirmed,
            'lanes': [
                {'id': ln.id, 'name': ln.name, 'notes': len(ln.notes),
                 'start': round(ln.notes[0].start, 3) if ln.notes else None,
                 'end': round(ln.notes[-1].end, 3) if ln.notes else None}
                for ln in project.score.lanes
            ],
            'anomalies_count': len(anom['anomalies']),
            'anomalies': anom['anomalies'][:5 if compact else 20],
            'mixed_script_lanes': anom['mixed_script_lanes'],
            'overlap_spans_count': len(anom['overlap_spans']),
        }
    tracks_out = []
    for t in project.tracks:
        row = _track_summary(project, t)
        if compact:
            row['path'] = Path(row['path']).name
        tracks_out.append(row)
    return {
        'title': project.title,
        'id': project.id,
        'rate': project.rate,
        'duration': round(project.end - project.start, 3),
        'pitch_engine': project.pitch_engine,
        'tracks': tracks_out,
        'score': score_info,
        'phrases': len(project.phrases),
        'lane_bindings': [
            {'track': b.track, 'start': b.start, 'end': b.end, 'lane': b.lane, 'octave': b.octave}
            for b in project.lane_bindings
        ],
    }


def _validate_track_gain_keys(project: ChorusProject, gains: dict) -> None:
    if not gains:
        return
    valid_keys = set()
    for t in project.tracks:
        valid_keys.add(t.id)
        valid_keys.add(t.name)
    unknown = sorted(set(gains.keys()) - valid_keys)
    if unknown:
        raise ValueError(f'track_gains_db 包含不存在的音轨：{", ".join(unknown)}')


def _is_harmonized_note(project: ChorusProject, track_id: str, start: float, end: float) -> bool:
    return any(
        e.kind == 'pitch' and e.basis.startswith('harmony:') and e.end > start + 1e-4 and e.start < end - 1e-4
        for e in project.edits_for(track_id, 'pitch')
    )


def _note_err_stats(project: ChorusProject, track: Recording, midi: np.ndarray, step: float,
                    start: float, end: float, *, include_edits: bool, min_rms_db: float = -50.0) -> dict:
    take_a, take_b = precise.bounds(project, track, start, end)
    vnotes = [n for n in segment_vocal_notes(midi, step, note_edits=project.note_edits_for(track.id))
              if n.end > take_a and n.start < take_b and n.duration >= 0.06]
    pitch_edits = project.edits_for(track.id, 'pitch') if include_edits else ()
    errs = []
    large = []
    unmatched = 0
    low_energy_tails = 0
    harmonized_skipped = 0
    for vn in vnotes:
        rms_db = _quick_note_rms_db(track, vn.start, vn.end)
        if rms_db is not None and rms_db < min_rms_db:
            low_energy_tails += 1
            continue
        if include_edits and _is_harmonized_note(project, track.id, vn.start, vn.end):
            harmonized_skipped += 1
            continue
        mid_t = 0.5 * (vn.start + vn.end)
        shift_st = float(compiled_pitch_semitones(pitch_edits, np.array([mid_t]), duration=track.duration,
                                                  sample_rate=1000)[0]) if pitch_edits else 0.0
        eff_midi = vn.center_midi + shift_st
        out_mid = precise.output_time(project, track, mid_t)
        b_lane, b_oct = project.score_binding_for(track.id, out_mid)
        if project.score is None:
            continue
        bound_hit = next((b for b in project.lane_bindings_for(track.id) if b.start <= out_mid < b.end), None)
        if bound_hit is not None:
            lane = next((ln for ln in project.score.lanes if ln.id == b_lane), None)
            if lane is None:
                unmatched += 1
                continue
            ov_note = max(
                (sn for sn in lane.notes
                 if min(precise.output_time(project, track, vn.end), sn.end + project.score.offset)
                 - max(precise.output_time(project, track, vn.start), sn.start + project.score.offset) > 0.025),
                key=lambda sn: min(precise.output_time(project, track, vn.end), sn.end + project.score.offset)
                - max(precise.output_time(project, track, vn.start), sn.start + project.score.offset),
                default=None,
            )
            if ov_note is None:
                unmatched += 1
                continue
            target = ov_note.pitch + b_oct
            err_c = (eff_midi - target) * 100.0
            lid, lyr = lane.id, ov_note.lyric
        else:
            dummy = replace(vn, center_midi=eff_midi)
            hit = match_note_across_lanes(dummy, project.score, octave=b_oct,
                                          time_to_output=lambda a, b: (precise.output_time(project, track, a),
                                                                        precise.output_time(project, track, b)),
                                          max_cents=450.0)
            if hit is None:
                unmatched += 1
                continue
            err_c = hit['errCents']
            target = hit['targetMidi']
            lid, lyr = hit['laneId'], hit['scoreNote'].lyric
        errs.append(err_c)
        if abs(err_c) > 100.0:
            large.append({
                'start': round(vn.start, 3), 'end': round(vn.end, 3),
                'lane': lid, 'lyric': lyr,
                'midi': round(eff_midi, 2), 'target': int(target), 'err_cents': round(err_c, 1),
            })
    if not errs:
        return {'track': track.name, 'id': track.id, 'notes': len(vnotes), 'matched': 0,
                'unmatched': unmatched, 'low_energy_tails': low_energy_tails,
                'harmonized_skipped': harmonized_skipped}
    arr = np.asarray(errs, dtype=np.float64)
    aarr = np.abs(arr)
    large.sort(key=lambda x: abs(x['err_cents']), reverse=True)
    return {
        'track': track.name,
        'id': track.id,
        'notes': len(vnotes),
        'matched': len(errs),
        'unmatched': unmatched,
        'low_energy_tails': low_energy_tails,
        'harmonized_skipped': harmonized_skipped,
        'median_signed_cents': round(float(np.median(arr)), 1),
        'median_abs_cents': round(float(np.median(aarr)), 1),
        'p90_abs_cents': round(float(np.percentile(aarr, 90)), 1),
        'pct_gt_25c': round(float(np.mean(aarr > 25.0)) * 100.0, 1),
        'pct_gt_50c': round(float(np.mean(aarr > 50.0)) * 100.0, 1),
        'pct_gt_100c': round(float(np.mean(aarr > 100.0)) * 100.0, 1),
        'worst': large[:10],
    }


_CONSONANT_ST = frozenset((0, 3, 4, 5, 7, 8, 9, 12))
_DISSONANT_ST = frozenset((1, 2, 6, 10, 11))


def _checkpoint_dir(project_path: Path) -> Path:
    return _snapshot_dir(project_path) / 'checkpoints'


def _safe_label(label: str) -> str:
    cleaned = ''.join(ch if ch.isalnum() or ch in ('-', '_', '.') else '_' for ch in str(label or '').strip())
    if not cleaned:
        raise ValueError('请提供有效的检查点名称。')
    return cleaned[:64]


def _extract_svp_pitch_delta_window(path_str: str, start: float, end: float) -> dict:
    p = Path(path_str)
    if p.suffix.casefold() != '.svp' or not p.is_file():
        return {}
    try:
        from vwa.formats import svp_adapter
        raw = svp_adapter.project_data(p)
    except (OSError, ValueError):
        return {}
    tempos = (raw.get('time') or {}).get('tempo') or [{'bpm': 120.0}]
    bpm = float(tempos[0].get('bpm', 120.0) or 120.0)
    sec_per_blick = (60.0 / bpm) / 705600000.0
    hits = {}
    for idx, tr in enumerate(raw.get('tracks', ())):
        mg = tr.get('mainGroup') or {}
        pd = (mg.get('parameters') or {}).get('pitchDelta') or {}
        pts = pd.get('points') or []
        win_pts = []
        for tick, val in zip(pts[::2], pts[1::2]):
            t_s = float(tick) * sec_per_blick
            if start <= t_s <= end:
                win_pts.append([round(t_s, 3), round(float(val), 1)])
        if win_pts:
            hits[str(idx)] = win_pts[:40]
    return hits


def _quick_note_rms_db(track: Recording, start_s: float, end_s: float) -> float | None:
    try:
        import soundfile as sf
        a = max(0, int(round(start_s * track.rate)))
        b = min(track.frames, int(round(end_s * track.rate)))
        if b <= a:
            return None
        with sf.SoundFile(track.path) as fh:
            fh.seek(a)
            seg = fh.read(b - a, dtype='float32', always_2d=True)
        rms = float(np.sqrt(np.mean(seg.astype(np.float64) ** 2)))
        return round(20.0 * float(np.log10(max(rms, 1e-12))), 1)
    except (OSError, ValueError):
        return None


def _inferred_scale_set(project: ChorusProject, start: float, end: float) -> frozenset[int]:
    if not project.score or not project.score.lanes:
        return frozenset(range(12))
    all_notes = tuple(sn for ln in project.score.lanes for sn in ln.notes)
    sc = _local_score_scale(all_notes, start, end, fallback=_score_scale_set(all_notes))
    return frozenset(sc) if sc is not None else frozenset(range(12))


def _apply_mutation(project: ChorusProject, action: str, args: dict, curve_cache: dict):
    """Apply one mutation op to an in-memory ChorusProject; return (next_project, payload)."""
    if action in ('select_take', 'repair_region', 'protect_region', 'nudge_pitch'):
        return precise.change(project, _resolve_track(project, args['track']), action, args)
    if action == 'add_track':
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

    if action == 'update_track':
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

    if action == 'import_score':
        score_path = Path(args['path']).expanduser().resolve(strict=True)
        score = Score.read(score_path, confirmed=bool(args.get('confirmed', True)))
        if 'offset' in args and args['offset'] is not None:
            score = replace(score, offset=number(args['offset']))
        updated = replace(project, score=score)
        recs = {}
        if args.get('auto_bind'):
            curves = {t.id: _extract_curve(effective_recording(updated, t), curve_cache) for t in updated.tracks if t.role == 'vocal'}
            recs = recommend_score_lanes(updated, curves)
            for t in updated.tracks:
                if t.role == 'vocal' and recs.get(t.id):
                    top = recs[t.id][0]
                    updated = updated.update_track(t.id, score_lane=top['laneId'],
                                                   score_octave=int(top.get('recommendedOctave', 0)))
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

    if action == 'set_lane_binding':
        tr = _resolve_track(project, args['track'])
        updated = project.set_lane_binding(
            tr.id, float(args['start']), float(args['end']),
            str(args.get('lane', '')),
            None if args.get('octave') is None else int(args['octave']),
        )
        return updated, {'lane_bindings': len(updated.lane_bindings_for(tr.id))}

    if action == 'set_pitch_engine':
        engine = str(args['engine'])
        if engine not in PITCH_ENGINES:
            raise ValueError(f'无效修音引擎：{engine}')
        return replace(project, pitch_engine=engine), {'pitch_engine': engine}

    if action == 'split_note':
        tr = _resolve_track(project, args['track'])
        updated = split_vocal_note(project, tr.id, float(args['note_start']),
                                   float(args['note_end']), float(args['split_time']))
        return updated, {'note_edits': len(updated.note_edits_for(tr.id))}

    if action == 'merge_notes':
        tr = _resolve_track(project, args['track'])
        spans = [(float(a), float(b)) for a, b in args['spans']]
        midi, step = _extract_curve(effective_recording(project, tr), curve_cache)
        all_notes = segment_vocal_notes(midi, step, note_edits=project.note_edits_for(tr.id))
        updated = merge_vocal_notes(project, tr.id, spans, all_notes=all_notes)
        return updated, {'note_edits': len(updated.note_edits_for(tr.id))}

    if action == 'shift_notes':
        tr = _resolve_track(project, args['track'])
        spans = [(float(a), float(b)) for a, b in args['spans']]
        updated = shift_vocal_notes(project, tr.id, spans, float(args['delta_cents']))
        return updated, {'pitch_edits': len(updated.edits_for(tr.id, 'pitch'))}

    if action == 'set_note_target':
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

    if action == 'snap_notes':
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

    if action in ('reset_notes', 'lock_original'):
        tr = _resolve_track(project, args['track'])
        spans = [(float(a), float(b)) for a, b in args['spans']]
        lock = True if action == 'lock_original' else bool(args.get('lock_original', False))
        updated = reset_vocal_notes(project, tr.id, spans, lock_original=lock)
        return updated, {'pitch_edits': len(updated.edits_for(tr.id, 'pitch')), 'locked': lock}

    if action == 'set_pitch_curve':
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
        edit = Edit(tr.id, 'pitch', start, end, 0.0 if pts else val, pts, manual=bool(args.get('manual', True)), basis=basis)
        updated = project.replace_region(tr.id, 'pitch', start, end, (edit,))
        return updated, {'pitch_edits': len(updated.edits_for(tr.id, 'pitch'))}

    if action == 'set_timing_edit':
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

    if action == 'set_gain_curve':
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

    if action == 'clear_region':
        tr = _resolve_track(project, args['track'])
        kind = str(args.get('kind', 'pitch'))
        if kind not in ('pitch', 'take', 'gain', 'repair', 'timing', SYLLABLE_GAIN):
            raise ValueError('未知编辑类型。')
        take_clock = kind in ('pitch', SYLLABLE_GAIN)
        start = number(args.get('start', 0. if take_clock else project.start))
        end = number(args.get('end', tr.duration if take_clock else project.end))
        if start >= end:
            raise ValueError('清除区间无效。')
        updated = project.replace_region(tr.id, kind, start, end, ())
        return updated, {f'{kind}_edits': len(updated.edits_for(tr.id, kind))}

    if action == 'level_phrases':
        targets = _resolve_tracks(project, args.get('tracks'))
        updated = level_project(project, targets, float(args.get('target_db', -18.0)),
                                float(args.get('smooth_ms', 30.0)), lambda: None, lambda *_: None)
        return updated, {'tracks': [t.name for t in targets]}

    if action == 'transpose_region':
        tr = _resolve_track(project, args['track'])
        curve = _extract_curve(effective_recording(project, tr), curve_cache)
        updated, info = transpose_region_to_score(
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
        return updated, info

    if action == 'harmony_region':
        tr = _resolve_track(project, args['track'])
        curve = _extract_curve(effective_recording(project, tr), curve_cache)
        scale_arg = args.get('scale_pcs')
        updated, info = harmony_region_to_score(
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
        return updated, info

    if action == 'auto_tune_region':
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

    raise ValueError(f'不支持的操作：{action}')


def dispatch_op(project_path: str | Path, action: str, args: dict | None = None) -> dict:
    """Execute one fine-grained chorus operation against a .vwachorus project file."""
    from vwa.app.vwa_io import exclusive_sidecar

    args = dict(args or {})
    target = Path(project_path).expanduser().resolve()
    if action == 'describe_capabilities':
        return precise.describe(args.get('name', ''))
    readonly_actions = frozenset((
        'get_changes', 'list_checkpoints', 'status', 'scan_recordings',
        'detect_artifacts', 'measure_rendered', 'find_takes', 'inspect_window',
        'diff_report', 'find_issues', 'report_accuracy', 'render_clip',
        'render_ab_matrix', 'export_stems',
    ))
    if action in readonly_actions:
        return _dispatch_op_unlocked(target, action, args)
    lock_dir = _snapshot_dir(target)
    lock_dir.mkdir(parents=True, exist_ok=True)
    with exclusive_sidecar(lock_dir / '.lock', blocking=True, timeout=15.0):
        return _dispatch_op_unlocked(target, action, args)


def _dispatch_op_unlocked(target: Path, action: str, args: dict) -> dict:
    before = _revision(target)
    _guard(target, args)
    if action == 'get_changes':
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
    if action == 'init':
        if target.exists() and not args.get('overwrite', False):
            raise FileExistsError(f'目标工程已存在：{target}')
        project = ChorusProject.fresh(str(args.get('title', target.stem)))
        if 'rate' in args and args['rate'] is not None:
            project = replace(project, rate=int(args['rate']))
        target.parent.mkdir(parents=True, exist_ok=True)
        _save_project(project, target, push_history=False)
        return {'project': str(target), 'status': _project_status(project)}

    if action == 'undo':
        hdir = _snapshot_dir(target)
        snaps = sorted(hdir.glob('*.vwachorus')) if hdir.is_dir() else []
        if not snaps:
            raise ValueError('没有可撤销的历史快照。')
        latest = snaps[-1]
        project = _restore_snapshot(target, latest, args)
        latest.unlink(missing_ok=True)
        _log(target, action, args, before)
        return {'project': str(target), 'restored': latest.name,
                'status': _project_status(project, compact=bool(args.get('compact', True)))}

    if action == 'checkpoint':
        _load_project(target)
        label = _safe_label(args['label'])
        cdir = _checkpoint_dir(target)
        cdir.mkdir(parents=True, exist_ok=True)
        dst = cdir / f'{label}.vwachorus'
        atomic_write_bytes(dst, target.read_bytes())
        return {'project': str(target), 'checkpoint': label, 'path': str(dst)}

    if action == 'list_checkpoints':
        cdir = _checkpoint_dir(target)
        rows = sorted(
            ({'label': p.stem, 'size': p.stat().st_size, 'mtime': round(p.stat().st_mtime, 1)}
             for p in (cdir.glob('*.vwachorus') if cdir.is_dir() else ())),
            key=lambda r: r['mtime'],
        )
        return {'project': str(target), 'checkpoints': rows}

    if action == 'restore':
        label = _safe_label(args['label'])
        src = _checkpoint_dir(target) / f'{label}.vwachorus'
        if not src.is_file():
            raise ValueError(f'找不到检查点：{label}')
        project = _restore_snapshot(target, src, args, push_history=True)
        _log(target, action, args, before)
        return {'project': str(target), 'restored': label, 'status': _project_status(project)}

    project = _load_project(target)
    curve_cache: dict = {}

    if action == 'status':
        return dict(_project_status(project, compact=bool(args.get('compact', True))), revision=before)

    if action == 'scan_recordings':
        return precise.scan(project, args)
    if action in ('detect_artifacts', 'measure_rendered'):
        return precise.observe(project, _resolve_track(project, args['track']), action, args, infer_pitch)
    if action == 'find_takes':
        tr = _resolve_track(project, args['track'])
        takes = precise.recordings(project, args)
        plans = precise.audition_takes(project, tr, takes, args)
        return dict(revision=before, scanned=len(takes), candidates=[row for row, _ in plans])

    if action == 'inspect_window':
        tr = _resolve_track(project, args['track'])
        start = float(args.get('start', project.start))
        end = float(args.get('end', min(project.end, start + 10.0)))
        downsample = max(1, int(args.get('downsample', 2)))
        compact = bool(args.get('compact', True))
        include_f0 = bool(args.get('include_f0', not compact))
        include_rms = bool(args.get('include_rms', True))
        tr = effective_recording(project, tr)
        midi, step = _extract_curve(tr, curve_cache)
        take_a, take_b = precise.bounds(project, tr, start, end)
        i0 = max(0, int(round(take_a / step)))
        i1 = min(len(midi), int(round(take_b / step)))
        p_edits = project.edits_for(tr.id, 'pitch')
        f0_points = []
        if include_f0:
            times_s = np.arange(i0, i1, downsample) * step
            raw_f0 = midi[i0:i1:downsample]
            shift_st = (compiled_pitch_semitones(p_edits, times_s, duration=tr.duration, sample_rate=1000)
                        if p_edits else np.zeros_like(times_s))
            f0_points = [
                [round(float(t), 3), None if not np.isfinite(m) else round(float(m), 2),
                 None if not np.isfinite(m) else round(float(m + sh), 2)]
                for t, m, sh in zip(times_s, raw_f0, shift_st)
            ]
        vnotes = [n for n in segment_vocal_notes(midi, step, note_edits=project.note_edits_for(tr.id))
                  if n.end > take_a and n.start < take_b]
        notes_out = []
        for vn in vnotes:
            mid_t = 0.5 * (vn.start + vn.end)
            sh = float(compiled_pitch_semitones(p_edits, np.array([mid_t]), duration=tr.duration, sample_rate=1000)[0]) if p_edits else 0.0
            _, b_oct = project.score_binding_for(tr.id, precise.output_time(project, tr, mid_t))
            hit = match_note_across_lanes(vn, project.score, octave=b_oct,
                                          time_to_output=lambda x, y: (precise.output_time(project, tr, x),
                                                                        precise.output_time(project, tr, y)),
                                          max_cents=1200.0) if project.score else None
            row = {
                'start': round(vn.start, 3), 'end': round(vn.end, 3),
                'project_start': round(precise.output_time(project, tr, vn.start), 6),
                'project_end': round(precise.output_time(project, tr, vn.end), 6),
                'center_midi': round(vn.center_midi, 2),
                'edited_midi': round(vn.center_midi + sh, 2),
                'shift_cents': round(sh * 100.0, 1),
                'spread_st': round(vn.high_midi - vn.low_midi, 2),
                'match': None if hit is None else {
                    'lane': hit['laneId'], 'target_midi': hit['targetMidi'],
                    'lyric': hit['scoreNote'].lyric, 'err_cents': hit['errCents'],
                },
            }
            if include_rms:
                row['rms_db'] = _quick_note_rms_db(tr, vn.start, vn.end)
            notes_out.append(row)
        score_window = {}
        svp_pitch_delta = {}
        if project.score:
            for ln in project.score.lanes:
                rows = [
                    {'start': round(sn.start + project.score.offset, 3),
                     'end': round(sn.end + project.score.offset, 3),
                     'pitch': int(sn.pitch), 'lyric': sn.lyric}
                    for sn in ln.notes
                    if sn.end + project.score.offset > start and sn.start + project.score.offset < end
                ]
                if rows:
                    score_window[ln.id] = rows
            svp_pitch_delta = _extract_svp_pitch_delta_window(project.score.path, start, end)
        edits_out = [
            {'kind': e.kind, 'start': round(e.start, 3), 'end': round(e.end, 3),
             'value': round(e.value, 2), 'points': len(e.points), 'manual': e.manual, 'basis': e.basis,
             'source': e.source, 'source_start': e.source_start,
             'clock': 'take' if e.kind in ('pitch', SYLLABLE_GAIN) else 'project_before_timing'
                      if e.kind in ('take', 'repair') else 'project'}
            for e in project.edits
            if e.track == tr.id and ((e.kind in ('pitch', SYLLABLE_GAIN) and e.end > take_a and e.start < take_b)
                or (e.kind not in ('pitch', SYLLABLE_GAIN) and e.end > start and e.start < end))
        ]
        score_offset = project.score.offset if project.score is not None else 0.0
        svp_pd_times = [pt[0] + score_offset for rows in svp_pitch_delta.values() for pt in rows]
        for row in notes_out:
            out_a = precise.output_time(project, tr, row['start'])
            out_b = precise.output_time(project, tr, row['end'])
            if any(out_a <= t_pd <= out_b for t_pd in svp_pd_times):
                row['has_svp_pitch_delta'] = True
        result = {
            'track': _track_summary(project, tr),
            'source_sha': tr.sha, 'measurement': 'predicted', 'time_base': 'take',
            'take_spans': list(precise.take_spans(project, tr, (start, end))),
            'project_frames': [round(t * project.rate) for t in (start, end)],
            'window': [start, end],
            'compact': compact,
            'notes': notes_out,
            'edits': edits_out,
            'score_lanes': score_window,
        }
        if svp_pitch_delta:
            result['svp_pitch_delta'] = svp_pitch_delta
        if include_f0:
            result['f0_step_s'] = round(step * downsample, 4)
            result['f0_points'] = f0_points
        return result

    if action == 'diff_report':
        tr = _resolve_track(project, args['track'])
        start = float(args.get('start', project.start))
        end = float(args.get('end', project.end))
        compact = bool(args.get('compact', True))
        tr = effective_recording(project, tr)
        midi, step = _extract_curve(tr, curve_cache)
        take_a, take_b = precise.bounds(project, tr, start, end)
        p_edits = project.edits_for(tr.id, 'pitch')
        scale_set = _inferred_scale_set(project, start, end)
        vnotes = [n for n in segment_vocal_notes(midi, step, note_edits=project.note_edits_for(tr.id))
                  if n.end > take_a and n.start < take_b and n.duration >= 0.04]
        rows = []
        shifts = []
        in_key = 0
        cons = 0
        matched_n = 0
        warnings = []
        for vn in vnotes:
            mid_t = 0.5 * (vn.start + vn.end)
            sh_st = float(compiled_pitch_semitones(p_edits, np.array([mid_t]), duration=tr.duration, sample_rate=1000)[0]) if p_edits else 0.0
            sh_c = sh_st * 100.0
            eff = vn.center_midi + sh_st
            shifts.append(sh_c)
            b_lane, b_oct = project.score_binding_for(tr.id, precise.output_time(project, tr, mid_t))
            lead_midi = None
            iv = None
            lyric = ''
            if project.score:
                ln = next((x for x in project.score.lanes if x.id == b_lane), None)
                if ln is not None:
                    best_sn = max(
                        (sn for sn in ln.notes if min(precise.output_time(project, tr, vn.end), sn.end + project.score.offset)
                         - max(precise.output_time(project, tr, vn.start), sn.start + project.score.offset) > 0.02),
                        key=lambda sn: min(precise.output_time(project, tr, vn.end), sn.end + project.score.offset)
                        - max(precise.output_time(project, tr, vn.start), sn.start + project.score.offset),
                        default=None,
                    )
                    if best_sn is not None:
                        lead_midi = int(best_sn.pitch) + b_oct
                        iv = int(round(eff) - lead_midi)
                        lyric = best_sn.lyric
                        matched_n += 1
                        if (int(round(eff)) % 12) in scale_set:
                            in_key += 1
                        if abs(iv) in _CONSONANT_ST:
                            cons += 1
            if abs(sh_c) >= 250.0:
                warnings.append({'start': round(vn.start, 3), 'end': round(vn.end, 3),
                                 'shift_cents': round(sh_c, 1), 'lyric': lyric})
            rows.append({
                'start': round(vn.start, 3), 'end': round(vn.end, 3), 'lyric': lyric,
                'orig_midi': round(vn.center_midi, 2), 'edited_midi': round(eff, 2),
                'shift_cents': round(sh_c, 1), 'lead_midi': lead_midi, 'interval_st': iv,
            })
        sh_arr = np.asarray(shifts, dtype=np.float64) if shifts else np.zeros(1)
        a_arr = np.abs(sh_arr)
        summary = {
            'track': tr.name,
            'window': [start, end],
            'notes': len(vnotes),
            'matched': matched_n,
            'scale_pcs': sorted(scale_set),
            'median_signed_shift_cents': round(float(np.median(sh_arr)), 1) if shifts else 0.0,
            'median_abs_shift_cents': round(float(np.median(a_arr)), 1) if shifts else 0.0,
            'p90_abs_shift_cents': round(float(np.percentile(a_arr, 90)), 1) if shifts else 0.0,
            'max_abs_shift_cents': round(float(np.max(a_arr)), 1) if shifts else 0.0,
            'in_key_pct': round(in_key / matched_n * 100.0, 1) if matched_n else None,
            'consonant_pct': round(cons / matched_n * 100.0, 1) if matched_n else None,
            'shift_warnings_count': len(warnings),
            'shift_warnings': warnings[:15],
        }
        if not compact:
            summary['notes_detail'] = rows
        return summary

    if action == 'find_issues':
        targets = _resolve_tracks(project, args.get('tracks'))
        start = float(args.get('start', project.start))
        end = float(args.get('end', project.end))
        limit = max(1, int(args.get('limit', 40)))
        include_edits = bool(args.get('include_edits', True))
        min_rms_db = float(args.get('min_rms_db', -50.0))
        issues = []
        curves = {}
        low_energy_tails = 0
        harmonized_skipped = 0
        for tr in targets:
            tr = effective_recording(project, tr)
            midi, step = _extract_curve(tr, curve_cache)
            curves[tr.id] = (midi, step)
            take_a, take_b = precise.bounds(project, tr, start, end)
            p_edits = project.edits_for(tr.id, 'pitch') if include_edits else ()
            vnotes = [n for n in segment_vocal_notes(midi, step, note_edits=project.note_edits_for(tr.id))
                      if n.end > take_a and n.start < take_b and n.duration >= 0.06]
            # 1. Detect wrong-key contiguous phrases (filtering silent noise tails & deliberate harmonies)
            if project.score:
                err_rows = []
                for vn in vnotes:
                    rms_db = _quick_note_rms_db(tr, vn.start, vn.end)
                    if rms_db is not None and rms_db < min_rms_db:
                        low_energy_tails += 1
                        continue
                    if include_edits and _is_harmonized_note(project, tr.id, vn.start, vn.end):
                        harmonized_skipped += 1
                        continue
                    mid_t = 0.5 * (vn.start + vn.end)
                    sh = float(compiled_pitch_semitones(p_edits, np.array([mid_t]), duration=tr.duration, sample_rate=1000)[0]) if p_edits else 0.0
                    eff = vn.center_midi + sh
                    _, b_oct = project.score_binding_for(tr.id, precise.output_time(project, tr, mid_t))
                    hit = match_note_across_lanes(replace(vn, center_midi=eff), project.score, octave=b_oct,
                                                  time_to_output=lambda x, y: (precise.output_time(project, tr, x),
                                                                        precise.output_time(project, tr, y)),
                                                  max_cents=1200.0)
                    if hit is None:
                        continue
                    err_c = hit['errCents']
                    err_rows.append((vn.start, vn.end, err_c, hit['laneId'], hit['targetMidi'], hit['scoreNote'].lyric))
                    iv = abs(int(round(eff)) - int(hit['targetMidi']))
                    if iv in _DISSONANT_ST and vn.duration >= 0.08:
                        issues.append({
                            'priority': 2, 'type': 'dissonant_interval', 'track': tr.name,
                            'start': round(vn.start, 3), 'end': round(vn.end, 3),
                            'rms_db': rms_db,
                            'detail': f'不协和音程 ({iv} 半音, {err_c:+.0f}¢) vs L{hit["laneId"]} {hit["scoreNote"].lyric}',
                            'err_cents': err_c,
                        })
                    elif abs(err_c) > 100.0:
                        issues.append({
                            'priority': 3, 'type': 'large_pitch_error', 'track': tr.name,
                            'start': round(vn.start, 3), 'end': round(vn.end, 3),
                            'rms_db': rms_db,
                            'detail': f'偏差 {err_c:+.0f}¢ vs L{hit["laneId"]} {hit["scoreNote"].lyric}',
                            'err_cents': err_c,
                        })
                # Group consecutive |err| >= 250c notes into wrong_key_region alerts
                run = []
                for row in err_rows:
                    if abs(row[2]) >= 250.0 and (not run or row[0] - run[-1][1] < 0.8):
                        run.append(row)
                    else:
                        if len(run) >= 5:
                            med = float(np.median([r[2] for r in run]))
                            issues.append({
                                'priority': 1, 'type': 'wrong_key_region', 'track': tr.name,
                                'start': round(run[0][0], 3), 'end': round(run[-1][1], 3),
                                'detail': f'连续 {len(run)} 音符严重偏离 (中位 {med:+.0f}¢)，建议用 harmony_region 或 transpose_region',
                                'err_cents': round(med, 1),
                            })
                        run = [row] if abs(row[2]) >= 250.0 else []
                if len(run) >= 5:
                    med = float(np.median([r[2] for r in run]))
                    issues.append({
                        'priority': 1, 'type': 'wrong_key_region', 'track': tr.name,
                        'start': round(run[0][0], 3), 'end': round(run[-1][1], 3),
                        'detail': f'连续 {len(run)} 音符严重偏离 (中位 {med:+.0f}¢)，建议用 harmony_region 或 transpose_region',
                        'err_cents': round(med, 1),
                    })
        # 3. Localized unison spread spans (simultaneous unison singers diverging > 60c for >= 250ms)
        for i in range(len(targets)):
            for j in range(i + 1, len(targets)):
                ta, tb = targets[i], targets[j]
                ma, sa = curves[ta.id]
                mb, sb = curves[tb.id]
                step_u = min(sa, sb)
                grid = np.arange(max(start, project.start), min(end, project.end), step_u)
                if len(grid) < 10:
                    continue
                def _norm_eval(tr, m, st):
                    tk = precise.source_times(project, tr, grid)
                    idx = np.rint(tk / st).astype(np.int64)
                    ok = (idx >= 0) & (idx < len(m))
                    out = np.full(len(grid), np.nan)
                    out[ok] = m[idx[ok]]
                    if include_edits:
                        pe = project.edits_for(tr.id, 'pitch')
                        if pe:
                            out = out + compiled_pitch_semitones(pe, np.clip(tk, 0.0, tr.duration),
                                                                 duration=tr.duration, sample_rate=1000)
                    return out - tr.score_octave
                na, nb = _norm_eval(ta, ma, sa), _norm_eval(tb, mb, sb)
                both = np.isfinite(na) & np.isfinite(nb)
                diff_c = np.where(both, (na - nb) * 100.0, np.nan)
                bad = both & (np.abs(diff_c) >= 60.0) & (np.abs(diff_c) < 180.0)
                idx_bad = np.flatnonzero(bad)
                if not len(idx_bad):
                    continue
                clusters = [[idx_bad[0]]]
                for k in idx_bad[1:]:
                    if k - clusters[-1][-1] <= 8:
                        clusters[-1].append(k)
                    else:
                        clusters.append([k])
                for cl in clusters:
                    if len(cl) * step_u < 0.25:
                        continue
                    ta_s, tb_s = float(grid[cl[0]]), float(grid[cl[-1]])
                    if include_edits:
                        ta_spans = precise.take_spans(project, ta, (ta_s, tb_s))
                        tb_spans = precise.take_spans(project, tb, (ta_s, tb_s))
                        if (any(_is_harmonized_note(project, ta.id, sa, sb) for sa, sb in ta_spans)
                                or any(_is_harmonized_note(project, tb.id, sa, sb) for sa, sb in tb_spans)):
                            continue
                    peak_u = float(np.percentile(np.abs(diff_c[cl]), 90))
                    issues.append({
                        'priority': 3, 'type': 'unison_spread',
                        'track': f'{ta.name}+{tb.name}',
                        'start': round(ta_s, 3), 'end': round(tb_s, 3),
                        'detail': f'齐唱音差偏大（P90={peak_u:.0f}¢，持续 {len(cl) * step_u:.2f}s）',
                        'err_cents': round(peak_u, 1),
                    })
        # 4. Score anomalies
        if project.score:
            anom = inspect_score_anomalies(project.score)
            for a in anom['anomalies']:
                if a['end'] > start and a['start'] < end:
                    issues.append({
                        'priority': 4, 'type': f'score_{a["kind"]}', 'track': f'L{a["laneId"]}',
                        'start': a['start'], 'end': a['end'], 'detail': a['detail'], 'err_cents': None,
                    })
        issues.sort(key=lambda x: (x['priority'], -(abs(x['err_cents']) if x['err_cents'] is not None else 0.0)))
        counts = {}
        for item in issues:
            counts[item['type']] = counts.get(item['type'], 0) + 1
        return {
            'window': [start, end], 'include_edits': include_edits, 'min_rms_db': min_rms_db,
            'low_energy_tails_skipped': low_energy_tails, 'harmonized_skipped': harmonized_skipped,
            'total': len(issues), 'counts': counts, 'issues': issues[:limit],
        }

    if action == 'report_accuracy':
        targets = _resolve_tracks(project, args.get('tracks'))
        start = float(args.get('start', project.start))
        end = float(args.get('end', project.end))
        include_edits = bool(args.get('include_edits', True))
        min_rms_db = float(args.get('min_rms_db', -50.0))
        tracks_report = []
        curves = {}
        for tr in targets:
            tr = effective_recording(project, tr)
            midi, step = _extract_curve(tr, curve_cache)
            curves[tr.id] = (midi, step)
            tracks_report.append(_note_err_stats(project, tr, midi, step, start, end,
                                                 include_edits=include_edits, min_rms_db=min_rms_db))
        # Pairwise unison detune across simultaneous vocals
        unison = []
        for i in range(len(targets)):
            for j in range(i + 1, len(targets)):
                ta, tb = targets[i], targets[j]
                ma, sa = curves[ta.id]
                mb, sb = curves[tb.id]
                step = min(sa, sb)
                grid = np.arange(max(start, project.start), min(end, project.end), step)
                if len(grid) < 5:
                    continue
                def eval_norm(tr, m, st):
                    tk = precise.source_times(project, tr, grid)
                    idx = np.rint(tk / st).astype(np.int64)
                    ok = (idx >= 0) & (idx < len(m))
                    out = np.full(len(grid), np.nan)
                    out[ok] = m[idx[ok]]
                    if include_edits:
                        pe = project.edits_for(tr.id, 'pitch')
                        if pe:
                            out = out + compiled_pitch_semitones(pe, np.clip(tk, 0.0, tr.duration),
                                                                 duration=tr.duration, sample_rate=1000)
                    return out - tr.score_octave
                na, nb = eval_norm(ta, ma, sa), eval_norm(tb, mb, sb)
                both = np.isfinite(na) & np.isfinite(nb)
                diff = (na[both] - nb[both]) * 100.0
                uni = diff[np.abs(diff) < 180.0]
                if len(uni) >= 10:
                    unison.append({
                        'pair': f'{ta.name} vs {tb.name}',
                        'frames': int(len(uni)),
                        'median_cents': round(float(np.median(uni)), 1),
                        'p90_abs_cents': round(float(np.percentile(np.abs(uni), 90)), 1),
                    })
        return {'window': [start, end], 'measurement': 'predicted', 'include_edits': include_edits, 'tracks': tracks_report, 'unison': unison}

    if action == 'render_clip':
        import soundfile as sf

        start = float(args['start'])
        end = float(args['end'])
        if start >= end:
            raise ValueError('导出区间无效。')
        variant = str(args.get('variant', 'processed'))
        if variant not in (*VARIANTS, 'raw', 'comp'):
            raise ValueError(f'无效版本：{variant}')
        out_path = _audition_path(args['output'], project, target)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tracks = _resolve_tracks(project, args.get('tracks'), vocals_only=True)
        include_backing = bool(args.get('include_backing', False))
        backing_gain_db = float(args.get('backing_gain_db', -10.0))
        vocal_gain_db = float(args.get('vocal_gain_db', 0.0))
        balance = bool(args.get('balance_vocals', False))
        track_gains_db = args.get('track_gains_db') or {}
        _validate_track_gain_keys(project, track_gains_db)
        match_rms_db = args.get('match_rms_db')
        first = max(project.first_frame, round(start * project.rate))
        last = min(project.first_frame + project.frames, round(end * project.rate))
        if last <= first:
            raise ValueError('裁剪区间为空。')
        s0, s1 = first - project.first_frame, last - project.first_frame
        mix = np.zeros((s1 - s0, 2), dtype=np.float32)
        for tr in tracks:
            pcm = render_region(project, tr, variant, first, last)
            if balance:
                pcm, _ = balance_vocal_level(pcm)
            g_db = float(track_gains_db.get(tr.id, track_gains_db.get(tr.name, vocal_gain_db)))
            if g_db:
                pcm = pcm * np.float32(10.0 ** (g_db / 20.0))
            if pcm.shape[1] == 1:
                mix += pcm
            else:
                mix += pcm[:, :2]
        if include_backing:
            bk = next((t for t in project.tracks if t.role == 'backing' and not t.muted), None)
            if bk is not None:
                bpcm = render_region(project, bk, 'original', first, last)
                bk_g = float(track_gains_db.get(bk.id, track_gains_db.get(bk.name, backing_gain_db)))
                bpcm = bpcm * np.float32(10.0 ** (bk_g / 20.0))
                mix += bpcm if bpcm.shape[1] == 1 else bpcm[:, :2]
        if match_rms_db is not None and len(mix):
            cur_rms = float(np.sqrt(np.mean(mix.astype(np.float64) ** 2)))
            if cur_rms > 1e-6:
                gain = min(4.0, (10.0 ** (float(match_rms_db) / 20.0)) / cur_rms)
                mix = mix * np.float32(gain)
        peak = float(np.max(np.abs(mix), initial=0.0))
        if peak > 0.98:
            mix = mix * np.float32(0.98 / peak)
            peak = 0.98
        rms = float(np.sqrt(np.mean(mix.astype(np.float64) ** 2))) if len(mix) else 0.0
        sf.write(str(out_path), mix, project.rate, format='WAV', subtype='FLOAT')
        return {
            'file': str(out_path),
            'variant': variant,
            'window': [round(first / project.rate, 3), round(last / project.rate, 3)],
            'tracks': [t.name for t in tracks],
            'include_backing': include_backing,
            'peak_db': round(20.0 * float(np.log10(max(peak, 1e-12))), 2),
            'rms_db': round(20.0 * float(np.log10(max(rms, 1e-12))), 2),
        }

    if action == 'render_ab_matrix':
        candidates = args.get('candidates') or ()
        if not isinstance(candidates, list) or not candidates:
            raise ValueError('render_ab_matrix 需要非空的 candidates 列表。')
        out_dir = Path(args['output_dir']).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        start = float(args['start'])
        end = float(args['end'])
        shared_gains = args.get('track_gains_db') or {}
        _validate_track_gain_keys(project, shared_gains)
        shared_match = args.get('match_rms_db')
        match_lufs = args.get('match_lufs')
        if match_lufs is not None:
            from vwa.mixdown.mixdown_metering import StreamingMeter
            if not -60 <= float(match_lufs) <= 0 or shared_match is not None:
                raise ValueError('请使用 -60 至 0 LUFS 的单一匹配目标。')
        ceiling = 1.
        rows = []
        sources = {}
        for idx, cand in enumerate(candidates):
            label = _safe_label(cand.get('label', f'cand_{idx}'))
            variant = str(cand.get('variant', 'processed'))
            tracks = cand.get('tracks', args.get('tracks'))
            out_wav = out_dir / f'{idx + 1:02d}_{label}.wav'
            sub_project = project
            metrics = {}
            if 'engine' in cand:
                sub_project, _ = _apply_mutation(sub_project, 'set_pitch_engine', cand, curve_cache)
            for op in cand.get('ops', ()):
                if not isinstance(op, dict) or op.get('action') not in precise.TRIAL_OPS:
                    raise ValueError('此操作不能用于临时试听。')
                sub_project, info = _apply_mutation(sub_project, op['action'], op, curve_cache)
                metrics.setdefault('edits', []).append(info)
            if 'harmony_mode' in cand and cand.get('harmony_track'):
                ht = _resolve_track(sub_project, cand['harmony_track'])
                curve = _extract_curve(effective_recording(sub_project, ht), curve_cache)
                sub_project, harmony_metrics = harmony_region_to_score(
                    sub_project, ht, curve, start, end,
                    mode=str(cand['harmony_mode']),
                    lane_id=str(cand.get('lane_id', '')),
                    target_octave=None if cand.get('target_octave') is None else int(cand['target_octave']),
                    pitch_strength=float(cand.get('pitch_strength', 0.88)),
                )
                metrics.update(harmony_metrics)
            out_wav = _audition_path(out_wav, sub_project, target)
            if out_wav.parent != out_dir:
                raise ValueError('候选试听输出超出了目标目录。')
            import soundfile as sf
            sel_tracks = _resolve_tracks(sub_project, tracks, vocals_only=True)
            first = max(sub_project.first_frame, round(start * sub_project.rate))
            last = min(sub_project.first_frame + sub_project.frames, round(end * sub_project.rate))
            if last <= first:
                raise ValueError('裁剪区间为空。')
            s0, s1 = first - sub_project.first_frame, last - sub_project.first_frame
            mix = np.zeros((s1 - s0, 2), dtype=np.float32)
            gains = cand.get('track_gains_db', shared_gains) or {}
            _validate_track_gain_keys(sub_project, gains)
            for tr in sel_tracks:
                pcm = render_region(sub_project, tr, variant, first, last, sources=sources)
                g_db = float(gains.get(tr.id, gains.get(tr.name, 0.0)))
                if g_db:
                    pcm = pcm * np.float32(10.0 ** (g_db / 20.0))
                mix += pcm if pcm.shape[1] == 1 else pcm[:, :2]
            if cand.get('include_backing', args.get('include_backing', True)):
                bk = next((t for t in sub_project.tracks if t.role == 'backing' and not t.muted), None)
                if bk is not None:
                    bpcm = render_region(sub_project, bk, 'original', first, last, sources=sources)
                    bg = float(gains.get(bk.id, gains.get(bk.name, args.get('backing_gain_db', -10.0))))
                    mix += (bpcm * np.float32(10.0 ** (bg / 20.0)))[:, :2]
            if not np.isfinite(mix).all():
                raise ValueError('试听混音包含非有限采样。')
            raw_rms = float(np.sqrt(np.mean(mix.astype(float) ** 2)))
            m_rms = cand.get('match_rms_db', shared_match)
            if match_lufs is not None:
                meter = StreamingMeter(sub_project.rate, channels=2, measure_peak=False)
                meter.observe(mix, 0)
                loudness = meter.report()['integrated_lufs']
                if loudness is None:
                    raise ValueError('片段不足 400 毫秒或电平过低，请扩大选区或使用 RMS 匹配。')
                mix *= np.float32(10 ** ((float(match_lufs) - loudness) / 20.))
            elif m_rms is not None and len(mix):
                cr = float(np.sqrt(np.mean(mix.astype(np.float64) ** 2)))
                if cr > 1e-6:
                    mix = mix * np.float32(min(4.0, (10.0 ** (float(m_rms) / 20.0)) / cr))
            pk = float(np.max(np.abs(mix), initial=0.0))
            if match_lufs is not None:
                ceiling = min(ceiling, .98 / max(1.e-10, pk))
            elif pk > 0.98:
                mix = mix * np.float32(0.98 / pk)
                pk = 0.98
            rms = float(np.sqrt(np.mean(mix.astype(np.float64) ** 2))) if len(mix) else 0.0
            sf.write(str(out_wav), mix, sub_project.rate, format='WAV', subtype='FLOAT')
            rows.append({
                'label': label, 'file': str(out_wav),
                'peak_db': round(20.0 * float(np.log10(max(pk, 1e-12))), 2),
                'rms_db': round(20.0 * float(np.log10(max(rms, 1e-12))), 2),
                'engine': sub_project.pitch_engine,
                'gain_db': round(20. * np.log10(max(1.e-12, rms) / max(1.e-12, raw_rms)), 4),
                'metrics': metrics,
            })
        if match_lufs is not None:
            trim = 20. * float(np.log10(ceiling))
            for row in rows:
                if ceiling < 1.:
                    wave, sr = sf.read(row['file'], dtype='float32')
                    sf.write(row['file'], wave * np.float32(ceiling), sr, subtype='FLOAT')
                    for field in ('peak_db', 'rms_db', 'gain_db'):
                        row[field] = round(row[field] + trim, 4)
                row['target_lufs'] = round(float(match_lufs) + trim, 3)
        return {'window': [start, end], 'count': len(rows), 'candidates': rows}

    if action == 'export_stems':
        folder = Path(args['output_dir']).expanduser().resolve()
        folder.mkdir(parents=True, exist_ok=True)
        variant = str(args.get('variant', 'processed'))
        start = float(args.get('start', project.start))
        end = float(args.get('end', project.end))
        vocal_ids = None
        if args.get('tracks'):
            vocal_ids = tuple(t.id for t in _resolve_tracks(project, args['tracks'], vocals_only=True))
        out_dir, receipt = render_export_stems(
            project, folder, variant, (start, end), lambda: None, lambda *_: None,
            include_mix=bool(args.get('include_mix', False)),
            balance_vocals=bool(args.get('balance_vocals', False)),
            vocal_ids=vocal_ids,
        )
        return {'folder': str(out_dir), 'receipt': receipt}

    if action == 'batch':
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
            updated, payload = _apply_mutation(updated, sub_action, sub_args, curve_cache)
            results.append({'index': idx, 'action': sub_action, 'result': payload})
        _guard(target, args)
        _save_project(updated, target)
        return {'committed': True, 'revision': _log(target, action, args, before), 'count': len(results), 'results': results}

    updated, payload = _apply_mutation(project, action, args, curve_cache)
    if not (action == 'auto_tune_region' and not payload['committed']):
        _guard(target, args)
        _save_project(updated, target)
        before = _log(target, action, args, before)
    return {'action': action, 'project': str(target), 'revision': before, **payload}
