"""Ordered multi-part score matching, lane recommendation and preparation score handoff."""
from __future__ import annotations

import logging
from pathlib import Path

_LOG = logging.getLogger(__name__)

import numpy as np

from vwa.formats.score_contract import SCORE_SUFFIXES
from vwa.analysis.score_matching import (
    ScoreMatch as ScoreMatch,
    _CONSONANT_HARMONY_INTERVALS as _CONSONANT_HARMONY_INTERVALS,
    detect_harmony_phrases as detect_harmony_phrases,
    _PART_HINTS as _PART_HINTS,
    _normalize_token as _normalize_token,
    _polyphonic_indices as _polyphonic_indices,
    _pair_score as _pair_score,
    match_vocal_to_score as match_vocal_to_score,
    shift_score_notes as shift_score_notes,
    expand_vocal_notes_for_score as expand_vocal_notes_for_score,
    estimate_phrase_score_shift as estimate_phrase_score_shift,
    detect_track_key_mismatch as detect_track_key_mismatch,
    midi_timing_anchors as midi_timing_anchors,
    _best_octave_for_register,
    _score_offset_grid,
    inspect_score_anomalies as inspect_score_anomalies,
    match_note_across_lanes as match_note_across_lanes,
    _part_bucket,
    _search_alignment,
    estimate_score_offset_and_octave as estimate_score_offset_and_octave,
)


def estimate_score_alignment(project, curves, *, track_ids=None, max_search_seconds=25.):
    """Estimate global score time offset and per-track (lane_id, octave_shift) from vocal F0 curves.

    Uses pitch-contour cross-correlation across vocal tracks (coarse 50 ms + fine 10 ms)
    so single-lane or multi-lane MIDIs with arbitrary intro padding or male/female octave
    differences snap accurately onto the recording.
    """
    score = project.score
    if not score or not score.lanes:
        return {'offset': 0., 'tracks': {}, 'confidence': 0., 'coverage': 0., 'median_err': 99.}
    wanted = set(track_ids) if track_ids is not None else None
    vocals = [t for t in project.tracks
              if t.role == 'vocal' and t.id in curves and (wanted is None or t.id in wanted)]
    if not vocals:
        return {'offset': score.offset, 'tracks': {}, 'confidence': 0., 'coverage': 0., 'median_err': 99.}

    step = float(curves[vocals[0].id][1])
    # Prepare per-track lane + octave candidates (prefer existing bound lane, else top recommended).
    recs = recommend_score_lanes(project, curves)
    lane_map = {lane.id: lane for lane in score.lanes}
    track_specs = []
    max_dur = max(
        max((t.offset + t.duration for t in vocals), default=10.),
        max((n.end for lane in score.lanes for n in lane.notes), default=10.),
    ) + 2.
    lane_grids = {}
    for track in vocals:
        midi, t_step = curves[track.id]
        # Resample onto common step if needed
        if abs(t_step - step) > 1e-6:
            grid_t = np.arange(0., track.duration, step)
            finite = np.isfinite(midi)
            if np.count_nonzero(finite) < 5:
                continue
            v_arr = np.full(len(grid_t), np.nan, dtype=np.float32)
            idx = np.rint(grid_t / t_step).astype(np.int64)
            ok = (idx >= 0) & (idx < len(midi))
            v_arr[ok] = midi[idx[ok]]
        else:
            v_arr = np.asarray(midi, dtype=np.float32)
        # Shift vocal curve into project coordinates by track.offset
        pad_frames = int(round(track.offset / step))
        if pad_frames > 0:
            v_proj = np.concatenate((np.full(pad_frames, np.nan, dtype=np.float32), v_arr))
        elif pad_frames < 0:
            v_proj = v_arr[-pad_frames:]
        else:
            v_proj = v_arr
        valid = v_proj[np.isfinite(v_proj)]
        if len(valid) < 20:
            continue
        v_med = float(np.median(valid))
        lane_id = track.score_lane if track.score_lane in lane_map else ''
        if not lane_id:
            if len(score.lanes) == 1:
                lane_id = score.lanes[0].id
            elif recs.get(track.id):
                lane_id = recs[track.id][0]['laneId']
        if not lane_id or lane_id not in lane_map:
            continue
        lane = lane_map[lane_id]
        if lane_id not in lane_grids:
            lane_grids[lane_id] = _score_offset_grid(lane.notes, step, max_dur)
        l_med = float(np.median([n.pitch for n in lane.notes]))
        oct_primary = _best_octave_for_register(v_med, l_med)
        oct_candidates = tuple(dict.fromkeys((oct_primary, 0, -12, 12)))
        # Compute approximate start difference hint so offsets beyond +/-25s are still found.
        first_v = float(np.flatnonzero(np.isfinite(v_proj))[0]) * step
        first_s = lane.notes[0].start
        track_specs.append((track.id, v_proj, lane_id, oct_candidates, first_v - first_s))

    if not track_specs:
        return {'offset': score.offset, 'tracks': {}, 'confidence': 0., 'coverage': 0., 'median_err': 99.}

    return _search_alignment(track_specs, lane_grids, step, score.offset, max_search_seconds)


def recommend_score_lanes(project, curves):
    """Rank score lanes for each vocal track by register, active overlap and part name."""
    if not project.score or not project.score.lanes:
        return {}
    offset = project.score.offset
    recommendations = {}
    for track in project.tracks:
        if track.role != 'vocal':
            continue
        curve = curves.get(track.id)
        vocal_median = None
        vocal_times = None
        if curve is not None:
            midi, step = curve
            valid = np.isfinite(midi)
            if np.any(valid):
                vocal_median = float(np.median(midi[valid]))
                vocal_times = (np.flatnonzero(valid) * step) + track.offset
        track_bucket = _part_bucket(f'{track.part} {track.name}')
        ranked = []
        for lane in project.score.lanes:
            if not lane.notes:
                continue
            pitches = np.array([n.pitch for n in lane.notes], dtype=np.float64)
            lane_median = float(np.median(pitches))
            score = 0.
            reasons = []
            best_oct = 0
            if vocal_median is not None:
                best_oct = _best_octave_for_register(vocal_median, lane_median)
                dist = abs(vocal_median - (lane_median + best_oct))
                score += max(-4., 4. - .45 * dist)
                if dist <= 2.5:
                    reasons.append('音区接近' if best_oct == 0 else f'音区接近（{best_oct:+d}半音）')
                elif dist >= 7.:
                    reasons.append(f'音区差 {dist:.1f} 半音')
            if vocal_times is not None and len(vocal_times):
                starts = np.array([n.start + offset for n in lane.notes])
                ends = np.array([n.end + offset for n in lane.notes])
                # Subsample vocal times for fast coverage check.
                sample = vocal_times[::max(1, len(vocal_times) // 250)]
                covered = np.any((sample[:, None] >= starts[None, :] - .08) &
                                 (sample[:, None] <= ends[None, :] + .08), axis=1)
                cov = float(np.mean(covered))
                score += 2.5 * cov
                if cov >= .55:
                    reasons.append(f'时间覆盖 {round(cov * 100)}%')
            lane_bucket = _part_bucket(lane.name)
            if track_bucket and lane_bucket and track_bucket == lane_bucket:
                score += 1.6
                reasons.append('声部名称匹配')
            ranked.append({
                'laneId': lane.id,
                'name': lane.name,
                'notes': len(lane.notes),
                'medianMidi': round(lane_median, 1),
                'recommendedOctave': int(best_oct),
                'score': round(score, 3),
                'reason': ' · '.join(reasons) if reasons else f'{len(lane.notes)} 个音符',
            })
        ranked.sort(key=lambda row: row['score'], reverse=True)
        recommendations[track.id] = ranked
    return recommendations


def preparation_score_candidates(check=None):
    """List MIDI and vocal editor projects without hashing the task library."""
    from vwa.state import task_contract
    from vwa.state import task_store

    candidates = []
    for record in task_store.records(check=check):
        if check is not None and check():
            raise InterruptedError('已取消。')
        job = Path(record['path'])
        title = str(record.get('title') or job.name)
        try:
            rows = task_contract.inspect(job, verify=False, check=check)
        except InterruptedError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            _LOG.debug("inspect preparation score candidate %s failed: %s", job, exc)
            continue
        for row in rows:
            if row.get('state') not in ('unchecked', 'verified'):
                continue
            role = str(row.get('role') or '')
            if role not in ('midi', 'editor_project', 'tuned_project'):
                continue
            path_text = str(row.get('path') or '')
            if not path_text:
                continue
            path = Path(path_text)
            if path.suffix.casefold() not in SCORE_SUFFIXES:
                continue
            producer = str(row.get('producer') or '')
            is_draft = (role == 'midi') or (producer in ('midi', 'exports') and role != 'tuned_project')
            candidates.append({
                'jobId': str(job),
                'jobTitle': title,
                'artifactId': str(row.get('id') or ''),
                'path': str(path),
                'fileName': path.name,
                'role': role,
                'producer': producer,
                'sourceKind': 'preparation_draft' if is_draft else 'external',
                'draft': is_draft,
                'label': f'{title} · {path.name}',
            })
    return candidates
