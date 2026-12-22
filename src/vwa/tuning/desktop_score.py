"""Map desktop draft identities to native score bindings at the transaction boundary."""
from bisect import bisect_left
from dataclasses import replace

from vwa.formats.edit_bindings import extract_editable_score
from vwa.formats.host_capabilities import inspect_project_capabilities
from .edit_plan import EditOperation, EditPlan
from .edit_policy import HardBoundaryError
from .note_field_specs import NOTE_FIELD_SPECS, SPECS, _field
from .score_edit_engine import ScoreEditEngine
from .tuning_native import at_path


def apply_native(editor, data, rows, *, validate_core=None):
    score = extract_editable_score(data, editor.format)
    by_path = {}
    for note in score.notes.values():
        path = note.binding.native_path
        by_path.setdefault(path[1:] if path[:1] == ('xml',) else path, []).append(note)
    ops, detached = [], set()
    for row in rows:
        identity = row.get('note_id')
        native = row.get('native', {})
        if not native and (validate_core is None or identity != validate_core):
            continue
        target = editor.targets.get(identity)
        if target is None:
            raise HardBoundaryError('AMBIGUOUS_TARGET')
        choices = by_path.get(target.path, [])
        if len(choices) > 1:
            group = editor.rows[identity].get('group_placement', 'main')
            ref = (('tracks', target.track, 'mainRef') if group == 'main' else
                   ('tracks', target.track, 'groups', int(group.split(':')[1])))
            choices = [n for n in choices if score.placements[n.placement_id].binding.native_path == ref]
        if len(choices) != 1:
            raise HardBoundaryError('AMBIGUOUS_TARGET')
        note = choices[0]
        pid = note.placement_id
        if native.get('detach') and pid not in detached:
            ops.insert(0, EditOperation('detach_group', dict(placement_id=pid)))
            detached.add(pid)
        patch = dict(native.get('patch', {}))
        if identity == validate_core:
            patch.update({k: row[k] for k in ('pitch', 'lyric', 'onset', 'duration') if k in row})
        if patch:
            if any((editor.format, k) not in SPECS for k in patch):
                raise HardBoundaryError('UNREPRESENTABLE_CURVE')
            ops.append(EditOperation('update', dict(note_id=note.note_id, patch=patch)))
        for start, end, points in native.get('splices', []):
            ops.append(EditOperation('set_anchors', dict(placement_id=pid, channel='pitchDelta',
                                                         start=start, end=end, anchors=points, splice=True)))
    policy = replace(editor.policy, legacy_protection=False, loss_policy='allow_approved_approximations')
    receipt = ScoreEditEngine.apply(data, editor.format, EditPlan(tuple(ops), policy, timebase='native_ticks'))
    if not receipt.ok:
        raise HardBoundaryError(receipt.preview.conflicts[0])
    if any(r['status'] == 'unsupported' for r in receipt.preview.capability_rows):
        raise HardBoundaryError('UNREPRESENTABLE_CURVE')
    return receipt.output_data


def current_path(editor, identity, data):
    target = editor.targets[identity]
    if identity not in editor.shared_ids:
        return target.path
    group = editor.rows[identity].get('group_placement', 'main')
    track = data['tracks'][target.track]
    ref = track['mainRef'] if group == 'main' else track['groups'][int(group.split(':')[1])]
    slot = next(i for i, row in enumerate(data['library']) if row.get('uuid') == ref['groupID'])
    return ('library', slot, *target.path[2:])


def note_fields(project, identity):
    editor = project.score_editor
    target = editor.targets.get(identity) if editor else None
    if not target or identity.startswith('ins_'):
        return []
    fmt = editor.format
    data = getattr(project, 'native_preview', project.snapshot.data)
    caps = inspect_project_capabilities(data, fmt, track_index=target.track)
    native = at_path(editor.vsqx_sequence if fmt == 'vsqx' else data, current_path(editor, identity, data))
    patch = project.note_patches.get(identity, {})
    duration = project.notes[identity]['end'] - project.notes[identity]['start']
    fields = []
    for key in dict.fromkeys(s.key for s in NOTE_FIELD_SPECS):
        spec = SPECS.get((fmt, key))
        try:
            status, value = _field(native, fmt, caps.host_variant, key, caps, duration_ms=duration * 1000)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            status, value = 'unsupported', None
        fields.append(dict(key=key, group=key.partition('.')[0] if '.' in key else 'core',
                           kind=spec.value_type if spec else '', status=status,
                           value=patch.get(key, value), creatable=bool(spec and spec.creatable)))
    return fields


def pitch_lane(project, identity):
    editor = project.score_editor
    if editor.format != 'svp' or identity not in editor.targets:
        return None
    target = editor.targets[identity]
    data = getattr(project, 'native_preview', project.snapshot.data)
    group = at_path(data, current_path(editor, identity, data)[:-2])
    curve = group.get('parameters', {}).get('pitchDelta', {})
    return editor.clock, target.offset, curve.get('mode', 'linear'), curve.get('points', [])


def local_knots(lane, left, right):
    clock, offset, mode, raw = lane
    indices = range(0, len(raw), 2)
    start, end = (bisect_left(indices, clock.to_position(s) - offset, key=raw.__getitem__) for s in (left, right))
    if end - start > 1200:
        return []
    return [dict(index=i, seconds=clock.to_seconds(offset + raw[2*i]), value=raw[2*i+1])
            for i in range(start, end)]
