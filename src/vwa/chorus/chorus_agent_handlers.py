"""Read/inspect/analysis/render operation handlers for headless chorus_agent_ops.

Kept strictly Qt-free and acyclic (never imports chorus_agent_ops).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

import numpy as np

from vwa.chorus import chorus_precision_ops as precise
from vwa.chorus.chorus_analysis import (
    _local_score_scale,
    _score_scale_set,
    harmony_region_to_score,
)
from vwa.chorus.chorus_audio import (
    balance_vocal_level,
    compiled_pitch_semitones,
    effective_recording,
    export_stems as render_export_stems,
    render_region,
)
from vwa.chorus.chorus_notes import segment_vocal_notes
from vwa.chorus.chorus_project import (
    ChorusProject,
    Recording,
    SYLLABLE_GAIN,
    VARIANTS,
)
from vwa.chorus.chorus_score_match import (
    inspect_score_anomalies,
    match_note_across_lanes,
)

CONSONANT_ST = frozenset((0, 3, 4, 5, 7, 8, 9, 12))
DISSONANT_ST = frozenset((1, 2, 6, 10, 11))


@dataclass(frozen=True)
class OpContext:
    """Per-dispatch dependencies injected by chorus_agent_ops."""

    target: Path
    before: str | None
    curve_cache: dict
    extract_curve: Callable
    infer_pitch: Callable
    apply_mutation: Callable


def resolve_track(project: ChorusProject, ref: str) -> Recording:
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


def resolve_tracks(project: ChorusProject, refs=None, *, vocals_only: bool = True) -> tuple[Recording, ...]:
    if not refs:
        return tuple(t for t in project.tracks if not vocals_only or t.role == 'vocal')
    if isinstance(refs, str):
        refs = [refs]
    return tuple(resolve_track(project, r) for r in refs)


def safe_label(label: str) -> str:
    cleaned = ''.join(ch if ch.isalnum() or ch in ('-', '_', '.') else '_' for ch in str(label or '').strip())
    if not cleaned:
        raise ValueError('请提供有效的检查点名称。')
    return cleaned[:64]


def audition_path(path, project: ChorusProject, target: Path) -> Path:
    output = Path(path).expanduser().resolve()
    protected = [target, *(Path(track.path) for track in project.tracks)]
    if project.score is not None:
        protected.append(Path(project.score.path))
    if output in protected or (output.exists() and any(p.exists() and output.samefile(p) for p in protected)):
        raise ValueError('试听输出不能覆盖工程、源录音或乐谱。')
    return output


def extract_svp_pitch_delta_summary(path: Path) -> dict:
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


def extract_svp_pitch_delta_window(path_str: str, start: float, end: float) -> dict:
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


def track_summary(project: ChorusProject, track: Recording) -> dict:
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


def project_status(project: ChorusProject, *, compact: bool = False) -> dict:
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
        row = track_summary(project, t)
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


def validate_track_gain_keys(project: ChorusProject, gains: dict) -> None:
    if not gains:
        return
    valid_keys = set()
    for t in project.tracks:
        valid_keys.add(t.id)
        valid_keys.add(t.name)
    unknown = sorted(set(gains.keys()) - valid_keys)
    if unknown:
        raise ValueError(f'track_gains_db 包含不存在的音轨：{", ".join(unknown)}')


def is_harmonized_note(project: ChorusProject, track_id: str, start: float, end: float) -> bool:
    return any(
        e.kind == 'pitch' and e.basis.startswith('harmony:') and e.end > start + 1e-4 and e.start < end - 1e-4
        for e in project.edits_for(track_id, 'pitch')
    )


def quick_note_rms_db(track: Recording, start_s: float, end_s: float) -> float | None:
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


def inferred_scale_set(project: ChorusProject, start: float, end: float) -> frozenset[int]:
    if not project.score or not project.score.lanes:
        return frozenset(range(12))
    all_notes = tuple(sn for ln in project.score.lanes for sn in ln.notes)
    sc = _local_score_scale(all_notes, start, end, fallback=_score_scale_set(all_notes))
    return frozenset(sc) if sc is not None else frozenset(range(12))


def eval_normalized_pitch(
    project: ChorusProject,
    track: Recording,
    midi: np.ndarray,
    step: float,
    grid: np.ndarray,
    *,
    include_edits: bool,
) -> np.ndarray:
    tk = precise.source_times(project, track, grid)
    idx = np.rint(tk / step).astype(np.int64)
    ok = (idx >= 0) & (idx < len(midi))
    out = np.full(len(grid), np.nan)
    out[ok] = midi[idx[ok]]
    if include_edits:
        pe = project.edits_for(track.id, 'pitch')
        if pe:
            out = out + compiled_pitch_semitones(
                pe, np.clip(tk, 0.0, track.duration),
                duration=track.duration, sample_rate=1000,
            )
    return out - track.score_octave


def note_err_stats(
    project: ChorusProject,
    track: Recording,
    midi: np.ndarray,
    step: float,
    start: float,
    end: float,
    *,
    include_edits: bool,
    min_rms_db: float = -50.0,
) -> dict:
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
        rms_db = quick_note_rms_db(track, vn.start, vn.end)
        if rms_db is not None and rms_db < min_rms_db:
            low_energy_tails += 1
            continue
        if include_edits and is_harmonized_note(project, track.id, vn.start, vn.end):
            harmonized_skipped += 1
            continue
        mid_t = 0.5 * (vn.start + vn.end)
        shift_st = float(compiled_pitch_semitones(
            pitch_edits, np.array([mid_t]), duration=track.duration, sample_rate=1000,
        )[0]) if pitch_edits else 0.0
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
            hit = match_note_across_lanes(
                dummy, project.score, octave=b_oct,
                time_to_output=lambda a, b: (precise.output_time(project, track, a),
                                             precise.output_time(project, track, b)),
                max_cents=450.0,
            )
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


def handle_status(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    return dict(project_status(project, compact=bool(args.get('compact', True))), revision=ctx.before)


def handle_scan_recordings(_ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    return precise.scan(project, args)


def handle_detect_artifacts(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    return precise.observe(project, resolve_track(project, args['track']), 'detect_artifacts', args, ctx.infer_pitch)


def handle_measure_rendered(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    return precise.observe(project, resolve_track(project, args['track']), 'measure_rendered', args, ctx.infer_pitch)


def handle_find_takes(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    tr = resolve_track(project, args['track'])
    takes = precise.recordings(project, args)
    plans = precise.audition_takes(project, tr, takes, args)
    return dict(revision=ctx.before, scanned=len(takes), candidates=[row for row, _ in plans])


def handle_inspect_window(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    tr = resolve_track(project, args['track'])
    start = float(args.get('start', project.start))
    end = float(args.get('end', min(project.end, start + 10.0)))
    downsample = max(1, int(args.get('downsample', 2)))
    compact = bool(args.get('compact', True))
    include_f0 = bool(args.get('include_f0', not compact))
    include_rms = bool(args.get('include_rms', True))
    tr = effective_recording(project, tr)
    midi, step = ctx.extract_curve(tr, ctx.curve_cache)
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
        sh = float(compiled_pitch_semitones(
            p_edits, np.array([mid_t]), duration=tr.duration, sample_rate=1000,
        )[0]) if p_edits else 0.0
        _, b_oct = project.score_binding_for(tr.id, precise.output_time(project, tr, mid_t))
        hit = match_note_across_lanes(
            vn, project.score, octave=b_oct,
            time_to_output=lambda x, y: (precise.output_time(project, tr, x),
                                         precise.output_time(project, tr, y)),
            max_cents=1200.0,
        ) if project.score else None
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
            row['rms_db'] = quick_note_rms_db(tr, vn.start, vn.end)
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
        svp_pitch_delta = extract_svp_pitch_delta_window(project.score.path, start, end)
    edits_out = [
        {'kind': e.kind, 'start': round(e.start, 3), 'end': round(e.end, 3),
         'value': round(e.value, 2), 'points': len(e.points), 'manual': e.manual, 'basis': e.basis,
         'source': e.source, 'source_start': e.source_start,
         'clock': 'take' if e.kind in ('pitch', SYLLABLE_GAIN) else 'project_before_timing'
                  if e.kind in ('take', 'repair') else 'project'}
        for e in project.edits
        if e.track == tr.id and (
            (e.kind in ('pitch', SYLLABLE_GAIN) and e.end > take_a and e.start < take_b)
            or (e.kind not in ('pitch', SYLLABLE_GAIN) and e.end > start and e.start < end)
        )
    ]
    score_offset = project.score.offset if project.score is not None else 0.0
    svp_pd_times = [pt[0] + score_offset for rows in svp_pitch_delta.values() for pt in rows]
    for row in notes_out:
        out_a = precise.output_time(project, tr, row['start'])
        out_b = precise.output_time(project, tr, row['end'])
        if any(out_a <= t_pd <= out_b for t_pd in svp_pd_times):
            row['has_svp_pitch_delta'] = True
    result = {
        'track': track_summary(project, tr),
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


def handle_diff_report(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    tr = resolve_track(project, args['track'])
    start = float(args.get('start', project.start))
    end = float(args.get('end', project.end))
    compact = bool(args.get('compact', True))
    tr = effective_recording(project, tr)
    midi, step = ctx.extract_curve(tr, ctx.curve_cache)
    take_a, take_b = precise.bounds(project, tr, start, end)
    p_edits = project.edits_for(tr.id, 'pitch')
    scale_set = inferred_scale_set(project, start, end)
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
        sh_st = float(compiled_pitch_semitones(
            p_edits, np.array([mid_t]), duration=tr.duration, sample_rate=1000,
        )[0]) if p_edits else 0.0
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
                    if abs(iv) in CONSONANT_ST:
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


def handle_find_issues(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    targets = resolve_tracks(project, args.get('tracks'))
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
        midi, step = ctx.extract_curve(tr, ctx.curve_cache)
        curves[tr.id] = (midi, step)
        take_a, take_b = precise.bounds(project, tr, start, end)
        p_edits = project.edits_for(tr.id, 'pitch') if include_edits else ()
        vnotes = [n for n in segment_vocal_notes(midi, step, note_edits=project.note_edits_for(tr.id))
                  if n.end > take_a and n.start < take_b and n.duration >= 0.06]
        if project.score:
            err_rows = []
            for vn in vnotes:
                rms_db = quick_note_rms_db(tr, vn.start, vn.end)
                if rms_db is not None and rms_db < min_rms_db:
                    low_energy_tails += 1
                    continue
                if include_edits and is_harmonized_note(project, tr.id, vn.start, vn.end):
                    harmonized_skipped += 1
                    continue
                mid_t = 0.5 * (vn.start + vn.end)
                sh = float(compiled_pitch_semitones(
                    p_edits, np.array([mid_t]), duration=tr.duration, sample_rate=1000,
                )[0]) if p_edits else 0.0
                eff = vn.center_midi + sh
                _, b_oct = project.score_binding_for(tr.id, precise.output_time(project, tr, mid_t))
                hit = match_note_across_lanes(
                    replace(vn, center_midi=eff), project.score, octave=b_oct,
                    time_to_output=lambda x, y: (precise.output_time(project, tr, x),
                                                 precise.output_time(project, tr, y)),
                    max_cents=1200.0,
                )
                if hit is None:
                    continue
                err_c = hit['errCents']
                err_rows.append((vn.start, vn.end, err_c, hit['laneId'], hit['targetMidi'], hit['scoreNote'].lyric))
                iv = abs(int(round(eff)) - int(hit['targetMidi']))
                if iv in DISSONANT_ST and vn.duration >= 0.08:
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
    for i in range(len(targets)):
        for j in range(i + 1, len(targets)):
            ta, tb = targets[i], targets[j]
            ma, sa = curves[ta.id]
            mb, sb = curves[tb.id]
            step_u = min(sa, sb)
            grid = np.arange(max(start, project.start), min(end, project.end), step_u)
            if len(grid) < 10:
                continue
            na = eval_normalized_pitch(project, ta, ma, sa, grid, include_edits=include_edits)
            nb = eval_normalized_pitch(project, tb, mb, sb, grid, include_edits=include_edits)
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
                    if (any(is_harmonized_note(project, ta.id, sa_s, sb_s) for sa_s, sb_s in ta_spans)
                            or any(is_harmonized_note(project, tb.id, sa_s, sb_s) for sa_s, sb_s in tb_spans)):
                        continue
                peak_u = float(np.percentile(np.abs(diff_c[cl]), 90))
                issues.append({
                    'priority': 3, 'type': 'unison_spread',
                    'track': f'{ta.name}+{tb.name}',
                    'start': round(ta_s, 3), 'end': round(tb_s, 3),
                    'detail': f'齐唱音差偏大（P90={peak_u:.0f}¢，持续 {len(cl) * step_u:.2f}s）',
                    'err_cents': round(peak_u, 1),
                })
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


def handle_report_accuracy(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    targets = resolve_tracks(project, args.get('tracks'))
    start = float(args.get('start', project.start))
    end = float(args.get('end', project.end))
    include_edits = bool(args.get('include_edits', True))
    min_rms_db = float(args.get('min_rms_db', -50.0))
    tracks_report = []
    curves = {}
    for tr in targets:
        tr = effective_recording(project, tr)
        midi, step = ctx.extract_curve(tr, ctx.curve_cache)
        curves[tr.id] = (midi, step)
        tracks_report.append(note_err_stats(
            project, tr, midi, step, start, end,
            include_edits=include_edits, min_rms_db=min_rms_db,
        ))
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
            na = eval_normalized_pitch(project, ta, ma, sa, grid, include_edits=include_edits)
            nb = eval_normalized_pitch(project, tb, mb, sb, grid, include_edits=include_edits)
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
    return {
        'window': [start, end], 'measurement': 'predicted',
        'include_edits': include_edits, 'tracks': tracks_report, 'unison': unison,
    }


def handle_render_clip(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    import soundfile as sf

    start = float(args['start'])
    end = float(args['end'])
    if start >= end:
        raise ValueError('导出区间无效。')
    variant = str(args.get('variant', 'processed'))
    if variant not in (*VARIANTS, 'raw', 'comp'):
        raise ValueError(f'无效版本：{variant}')
    out_path = audition_path(args['output'], project, ctx.target)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tracks = resolve_tracks(project, args.get('tracks'), vocals_only=True)
    include_backing = bool(args.get('include_backing', False))
    backing_gain_db = float(args.get('backing_gain_db', -10.0))
    vocal_gain_db = float(args.get('vocal_gain_db', 0.0))
    balance = bool(args.get('balance_vocals', False))
    track_gains_db = args.get('track_gains_db') or {}
    validate_track_gain_keys(project, track_gains_db)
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


def handle_render_ab_matrix(ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    import soundfile as sf

    candidates = args.get('candidates') or ()
    if not isinstance(candidates, list) or not candidates:
        raise ValueError('render_ab_matrix 需要非空的 candidates 列表。')
    out_dir = Path(args['output_dir']).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    start = float(args['start'])
    end = float(args['end'])
    shared_gains = args.get('track_gains_db') or {}
    validate_track_gain_keys(project, shared_gains)
    shared_match = args.get('match_rms_db')
    match_lufs = args.get('match_lufs')
    if match_lufs is not None:
        from vwa.mixdown.mixdown_metering import StreamingMeter
        if not -60 <= float(match_lufs) <= 0 or shared_match is not None:
            raise ValueError('请使用 -60 至 0 LUFS 的单一匹配目标。')
    ceiling = 1.0
    rows = []
    sources = {}
    for idx, cand in enumerate(candidates):
        label = safe_label(cand.get('label', f'cand_{idx}'))
        variant = str(cand.get('variant', 'processed'))
        tracks = cand.get('tracks', args.get('tracks'))
        out_wav = out_dir / f'{idx + 1:02d}_{label}.wav'
        sub_project = project
        metrics = {}
        if 'engine' in cand:
            sub_project, _ = ctx.apply_mutation(sub_project, 'set_pitch_engine', cand, ctx.curve_cache)
        for op in cand.get('ops', ()):
            if not isinstance(op, dict) or op.get('action') not in precise.TRIAL_OPS:
                raise ValueError('此操作不能用于临时试听。')
            sub_project, info = ctx.apply_mutation(sub_project, op['action'], op, ctx.curve_cache)
            metrics.setdefault('edits', []).append(info)
        if 'harmony_mode' in cand and cand.get('harmony_track'):
            ht = resolve_track(sub_project, cand['harmony_track'])
            curve = ctx.extract_curve(effective_recording(sub_project, ht), ctx.curve_cache)
            sub_project, harmony_metrics = harmony_region_to_score(
                sub_project, ht, curve, start, end,
                mode=str(cand['harmony_mode']),
                lane_id=str(cand.get('lane_id', '')),
                target_octave=None if cand.get('target_octave') is None else int(cand['target_octave']),
                pitch_strength=float(cand.get('pitch_strength', 0.88)),
            )
            metrics.update(harmony_metrics)
        out_wav = audition_path(out_wav, sub_project, ctx.target)
        if out_wav.parent != out_dir:
            raise ValueError('候选试听输出超出了目标目录。')
        sel_tracks = resolve_tracks(sub_project, tracks, vocals_only=True)
        first = max(sub_project.first_frame, round(start * sub_project.rate))
        last = min(sub_project.first_frame + sub_project.frames, round(end * sub_project.rate))
        if last <= first:
            raise ValueError('裁剪区间为空。')
        s0, s1 = first - sub_project.first_frame, last - sub_project.first_frame
        mix = np.zeros((s1 - s0, 2), dtype=np.float32)
        gains = cand.get('track_gains_db', shared_gains) or {}
        validate_track_gain_keys(sub_project, gains)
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
            mix *= np.float32(10 ** ((float(match_lufs) - loudness) / 20.0))
        elif m_rms is not None and len(mix):
            cr = float(np.sqrt(np.mean(mix.astype(np.float64) ** 2)))
            if cr > 1e-6:
                mix = mix * np.float32(min(4.0, (10.0 ** (float(m_rms) / 20.0)) / cr))
        pk = float(np.max(np.abs(mix), initial=0.0))
        if match_lufs is not None:
            ceiling = min(ceiling, 0.98 / max(1.0e-10, pk))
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
            'gain_db': round(20.0 * np.log10(max(1.0e-12, rms) / max(1.0e-12, raw_rms)), 4),
            'metrics': metrics,
        })
    if match_lufs is not None:
        trim = 20.0 * float(np.log10(ceiling))
        for row in rows:
            if ceiling < 1.0:
                wave, sr = sf.read(row['file'], dtype='float32')
                sf.write(row['file'], wave * np.float32(ceiling), sr, subtype='FLOAT')
                for field in ('peak_db', 'rms_db', 'gain_db'):
                    row[field] = round(row[field] + trim, 4)
            row['target_lufs'] = round(float(match_lufs) + trim, 3)
    return {'window': [start, end], 'count': len(rows), 'candidates': rows}


def handle_export_stems(_ctx: OpContext, project: ChorusProject, args: dict) -> dict:
    folder = Path(args['output_dir']).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    variant = str(args.get('variant', 'processed'))
    start = float(args.get('start', project.start))
    end = float(args.get('end', project.end))
    vocal_ids = None
    if args.get('tracks'):
        vocal_ids = tuple(t.id for t in resolve_tracks(project, args['tracks'], vocals_only=True))
    out_dir, receipt = render_export_stems(
        project, folder, variant, (start, end), lambda: None, lambda *_: None,
        include_mix=bool(args.get('include_mix', False)),
        balance_vocals=bool(args.get('balance_vocals', False)),
        vocal_ids=vocal_ids,
    )
    return {'folder': str(out_dir), 'receipt': receipt}


PROJECT_OP_HANDLERS: dict[str, Callable] = {
    'status': handle_status,
    'scan_recordings': handle_scan_recordings,
    'detect_artifacts': handle_detect_artifacts,
    'measure_rendered': handle_measure_rendered,
    'find_takes': handle_find_takes,
    'inspect_window': handle_inspect_window,
    'diff_report': handle_diff_report,
    'find_issues': handle_find_issues,
    'report_accuracy': handle_report_accuracy,
    'render_clip': handle_render_clip,
    'render_ab_matrix': handle_render_ab_matrix,
    'export_stems': handle_export_stems,
}
