"""Note-scoped native pitch corrections with an independent contour readback."""
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from vwa.analysis.tone_alignment import RESCUE_INTENSITIES, analyze_tone_alignment, plan_tone_rescue_points
from vwa.app.common import file_hash
from vwa.app.vwa_io import publish_without_overwrite
from vwa.formats import project_io
from vwa.formats.edit_ir import music_time_to_ticks
from .edit_plan import EditOperation, EditPlan
from .harmony_native import HOSTS
from .score_edit_engine import ScoreEditEngine
from .tuning_native_pitch import snapshot_tone_sampler


def score_notes_for_track(score, track_index):
    return [dict(id=n.id or f'{track_index}:{i}', trackId=str(track_index), start=float(n.start_sec),
                 end=float(n.end_sec), pitch=int(n.pitch), lyric=str(n.lyric or ''))
            for i, n in enumerate(score.tracks[track_index].notes)]


def note_targets(score, index, placements):
    return {f'{index}:{part.key}:{n.binding.native_path[-1]}': n
            for part, placement in zip(score.geometry[1].tracks[index].placements, placements)
            for n in placement.notes}


def _operation(fmt, clock, ir, target, note, points):
    offset = ir.placements[target.placement_id].time_offset
    ppq = ir.metadata['ppq']
    first = music_time_to_ticks(target.start - offset, ppq)
    last = music_time_to_ticks(target.end - offset, ppq) - 1
    anchors = {}
    for seconds, cents in points:
        tick = music_time_to_ticks(clock.to_position(note['start'] + seconds) - offset, ppq)
        anchors[max(first, min(last, tick))] = cents / 100 if fmt == 'acep' else cents
    if len(anchors) < len(points):
        return None
    payload = dict(note_id=target.note_id, channel='pitd' if fmt == 'ustx' else 'pitchDelta',
                   anchors=list(anchors.items()))
    if fmt == 'acep':
        payload['value_basis'] = 'relative_pitch'
    return EditOperation('set_anchors', payload)


def _rescue(snapshot, *, track_index=0, language='auto', reference_text=None, note_ids=None, min_severity='high',
            intensity='standard', dry_run=False, phrases=None, destination=None):
    fmt, score = snapshot.format, snapshot.score
    if fmt not in HOSTS or not 0 <= track_index < len(score.tracks):
        raise ValueError('Expected an editable native vocal track.')
    if intensity not in RESCUE_INTENSITIES or min_severity not in ('high', 'medium', 'info'):
        raise ValueError('Invalid intensity or min_severity.')
    if isinstance(note_ids, str):
        raise ValueError('Expected a list of note IDs.')
    selected = set(note_ids) if note_ids is not None else None
    notes = score_notes_for_track(score, track_index)
    by_id = {n['id']: n for n in notes}

    def audit(source):
        return analyze_tone_alignment(notes, language=language, reference_text=reference_text, phrases=phrases,
                                      pitch_sampler=snapshot_tone_sampler(source, track_index))

    before = audit(snapshot)
    operations, planned, skipped = [], [], []
    overlapping = set()
    previous = None
    for note in sorted(notes, key=lambda n: n['start']):
        if previous and previous['end'] > note['start'] + 1e-7:
            overlapping.update((previous['id'], note['id']))
        if not previous or previous['end'] < note['end']:
            previous = note
    ir = None
    for issue in before['issues']:
        key = issue['note_id']
        if selected is not None:
            if key not in selected:
                continue
        elif min_severity == 'high' and issue['severity'] != 'high':
            continue
        note = by_id[key]
        points = plan_tone_rescue_points(note['end'] - note['start'], issue['tone'], before['language'],
                                         intensity=intensity, delta_pitch=issue.get('delta_pitch', 0))
        if key in overlapping or issue['category'] == 'checked_tone_too_long' or len(points) == 2:
            skipped.append(key)
            continue
        if ir is None:
            ir = score.to_editable_score()
            targets = note_targets(score, track_index, ir.tracks[track_index].placements)
        op = _operation(fmt, score.geometry[1].clock, ir, targets[key], note, points)
        if op is None:
            skipped.append(key)
            continue
        operations.append(op)
        planned.append(key)
    after = before
    if operations:
        plan = EditPlan(tuple(operations), timebase='native_ticks')
        if dry_run:
            preview = ScoreEditEngine.preview(snapshot.data, fmt, plan)
        else:
            result = ScoreEditEngine.apply(snapshot.data, fmt, plan)
            preview = result.preview
        if not preview.ok:
            raise ValueError(str(preview.conflicts[0]))
        if not dry_run:
            candidate = replace(snapshot, data=result.output_data)
            if destination is not None:
                candidate = _write_candidate(snapshot, destination, result.output_data)
            if any(a.notes != b.notes for a, b in zip(score.tracks, candidate.score.tracks, strict=True)):
                raise ValueError('Tone rescue changed score notes.')
            after = audit(candidate)
            if (after['rescued_count'] != before['rescued_count'] + len(planned)
                    or len(after['issues']) != len(before['issues']) - len(planned)
                    or set(planned).intersection(i['note_id'] for i in after['issues'])):
                raise ValueError('Native pitch readback did not confirm tone rescue.')
    return dict(rescued_notes=[] if dry_run else planned, planned_notes=planned, skipped_notes=skipped,
                intensity=intensity, before_issue_count=len(before['issues']), after_issue_count=len(after['issues']),
                after_rescued_count=after['rescued_count'], dry_run=dry_run, operations_count=len(operations))


def rescue_tone_pitch_in_snapshot(snapshot, *, track_index=0, language='auto', reference_text=None,
                                  note_ids=None, min_severity='high', intensity='standard', dry_run=False,
                                  phrases=None):
    return _rescue(snapshot, track_index=track_index, language=language, reference_text=reference_text,
                   note_ids=note_ids, min_severity=min_severity, intensity=intensity, dry_run=dry_run, phrases=phrases)


def _write_candidate(snapshot, destination, data):
    path = Path(destination)
    adapter = project_io.native_adapter(snapshot.format)
    if file_hash(snapshot.path) != snapshot.sha256:
        raise ValueError('Source changed during tone rescue.')
    with path.open('x+b') as stream:
        if snapshot.format in ('vpr', 'vprx'):
            adapter.write_candidate(snapshot.path, stream, data, snapshot.data, cancel=lambda: None)
        else:
            stream.write(adapter.encode(data, snapshot.path.read_bytes()))
    return project_io.read_source(path)


def write_tone_rescue(snapshot, destination, **options):
    """Keep the candidate private until the host decoder confirms the rescue."""
    path = Path(destination)
    if path.suffix.lower() != snapshot.path.suffix.lower():
        raise ValueError('Tone rescue requires the original native format.')
    staged = path.with_name(f'.vwa-{uuid4().hex}{path.suffix}')
    try:
        summary = _rescue(snapshot, destination=staged, **options)
        if summary['operations_count'] and not summary['dry_run']:
            if file_hash(snapshot.path) != snapshot.sha256:
                raise ValueError('Source changed during tone rescue.')
            if not publish_without_overwrite(staged, path):
                raise FileExistsError(path)
        return summary
    finally:
        staged.unlink(missing_ok=True)
