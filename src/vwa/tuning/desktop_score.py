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

FIELD_LABELS = dict(onset='起点（原生刻度）', duration='时长（原生刻度）', pitch='音高', lyric='歌词',
                    lyric_kind='歌词类型', fine_tune_cents='微调（音分）', pronunciation='发音', phonemes='音素',
                    enabled='启用', start_ms='起点（毫秒）', fade_in_ms='渐入（毫秒）', fade_out_ms='渐出（毫秒）',
                    depth_cents='深度（音分）', frequency_hz='频率（Hz）', period_ms='周期（毫秒）',
                    phase_rad='相位（弧度）', modulation='调制', offset_ms='偏移（毫秒）', left_ms='左侧（毫秒）',
                    right_ms='右侧（毫秒）', left_depth_cents='左侧深度（音分）', right_depth_cents='右侧深度（音分）',
                    drift_cents='漂移（音分）', velocity='力度', opening='开口度', breathiness='气声',
                    vocal_mode='声线模式', voice_color='音色', take_id='演唱版本 ID')


def apply_native(editor, data, rows, *, validate_core=None, review=False):
    if review and editor.format == 'ustx':
        # USTX part lengths can grow on insertion. Use the planner's checked
        # extent (including the next part limit) for the native transaction.
        from copy import deepcopy
        original = data
        for row in rows:
            if row.get('op') == 'insert':
                path, _, _ = editor._plan_insert(row)
                _, (place, _, step, *_) = editor._insert_part(row)
                end = row['onset'] + row['duration'] - place.offset // step
                length = at_path(data, path).get('duration')
                if isinstance(length, int) and end > length:
                    if data is original:
                        data = deepcopy(data)
                    at_path(data, path)['duration'] = end
    score = extract_editable_score(data, editor.format)
    by_path = {}
    for note in score.notes.values():
        path = note.binding.native_path
        by_path.setdefault(path[1:] if path[:1] == ('xml',) else path, []).append(note)
    ops, detached = [], set()
    for row in rows:
        identity = row.get('note_id')
        native = row.get('native', {})
        if review and row.get('op') == 'insert':
            _, (place, path, step, *_) = editor._insert_part(row)
            owners = {n.placement_id for key, notes in by_path.items() if key[:-2] == path for n in notes}
            if len(owners) != 1:
                raise HardBoundaryError('AMBIGUOUS_TARGET')
            patch = {k: row[k] for k in ('onset', 'duration', 'pitch', 'lyric')}
            patch['onset'] -= place.offset // step
            ops.append(EditOperation('add', dict(placement_id=owners.pop(), note=patch)))
            continue
        if not review and not native and (validate_core is None or identity != validate_core):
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
        if review and row.get('deleted'):
            ops.insert(0, EditOperation('delete', dict(note_id=note.note_id)))
            continue
        if review or identity == validate_core:
            for k in ('pitch', 'lyric', 'onset', 'duration'):
                if k in row:
                    patch[k] = row[k] - target.pitch_offset if (k == 'pitch' and target.pitch_offset) else row[k]
        if patch:
            if any((editor.format, k) not in SPECS for k in patch):
                raise HardBoundaryError('UNREPRESENTABLE_CURVE')
            ops.append(EditOperation('update', dict(note_id=note.note_id, patch=patch)))
        if review and (split := row.get('split')):
            ops.append(EditOperation('split', dict(note_id=note.note_id, at=split['onset'], right_temp_id=identity)))
            ops.append(EditOperation('update', dict(note_id='$' + identity, patch={'pitch': split['pitch']})))
        for start, end, points in native.get('splices', []):
            ops.append(EditOperation('set_anchors', dict(placement_id=pid, channel='pitchDelta',
                                                         start=start, end=end, anchors=points, splice=True)))
    policy = replace(editor.policy, legacy_protection=False,
                     loss_policy='strict' if review else 'allow_approved_approximations')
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
