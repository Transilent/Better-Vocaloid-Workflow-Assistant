"""Expression-source capabilities shared by the editor and the transaction."""

from copy import deepcopy
from pathlib import Path

from vwa.formats.host_capabilities import (
    NATIVE_DYNAMICS, NATIVE_TIMBRE, USTX_REFERENCE_CHANNELS,
    inspect_project_capabilities, negotiate_expression, requested_expression,
)
from vwa.formats.svp_adapter import GROUP_STYLE_ONLY
from vwa.tuning.expression_proposal import ExpressionProposal, build_track_expression_proposal
from vwa.tuning.tuning_expression_helpers import singing_lyric
from vwa.tuning.tuning_native import at_path, native_group_path


SVP_REFERENCE_CONTROLS = ('dynamics', 'tension', 'breathiness', 'voicing')
REFERENCE_CONTROLS = (*SVP_REFERENCE_CONTROLS, 'falsetto')
NATIVE_REFERENCE_FORMATS = frozenset(NATIVE_DYNAMICS)
RETAINED_FORMATS = NATIVE_REFERENCE_FORMATS | {'ufdata', 'svp'}
NO_CALIBRATION = '旧试音设置已停用。请选择保留原表现，或重新选择参考音频。'
NO_REFERENCE = 'UFData 仅保存音高曲线，无法写入参考力度或音色。'
NO_REFERENCE_CONTROLS = '所选工程格式无法写入此参考参数。请选择可用的参考通道。'
RETAINED_CHANNELS = {
    'vpr': ('dynamics',), 'vprx': ('dynamics',), 'vsqx': ('dynamics', 'breathiness'),
    'ustx': tuple(USTX_REFERENCE_CHANNELS.values()),
    'acep': ('energy', 'tension', 'breathiness', 'falsetto'), 'ufdata': ('pitch',),
}


def all_standard_vpr(tracks, indices):
    return bool(indices and all(tracks[i].get('type') == 0 for i in indices))


def reference_controls(format, *, grouped=False, vpr_standard=False):
    if format == 'svp':
        return SVP_REFERENCE_CONTROLS
    if format not in NATIVE_REFERENCE_FORMATS:
        return ()
    timbre = () if format == 'vpr' and not vpr_standard else NATIVE_TIMBRE.get(format, ())
    return ('dynamics', *timbre)


def source_reason(format, mode, *, grouped=False):
    if mode == 'preserve':
        return ''
    if format == 'svp' and grouped and mode == 'retained':
        return GROUP_STYLE_ONLY
    if mode == 'calibrated':
        return NO_CALIBRATION
    if mode == 'reference' and not reference_controls(format, grouped=grouped):
        return NO_REFERENCE
    if mode == 'retained' and format not in RETAINED_FORMATS:
        return '当前工程无法沿用原参数。'
    return ''


def validate_source(format, options, *, grouped=False, vpr_standard=False):
    mode = options['expression_mode']
    if reason := source_reason(format, mode, grouped=grouped):
        raise ValueError(reason)
    if mode == 'reference':
        requested = {name for name in REFERENCE_CONTROLS if options.get('reference_' + name)}
        if requested - set(reference_controls(format, grouped=grouped, vpr_standard=vpr_standard)):
            raise ValueError(NO_REFERENCE_CONTROLS)


def retained_rows(options, indices):
    rows = options['retained_sources'] or [
        {'track_index': index, 'project': options['retained_project'],
         'source_track_index': options['retained_track_index']} for index in indices]
    if (not all(isinstance(row, dict) and type(row.get('track_index')) is int for row in rows)
            or {row['track_index'] for row in rows} != set(indices) or len(rows) != len(indices)):
        raise ValueError('沿用参数必须明确覆盖每条所选演唱轨，不能重复或漏配。')
    if any(not isinstance(row.get('project'), str) or not row['project'].strip()
           or type(row.get('source_track_index', 0)) is not int or row.get('source_track_index', 0) < 0
           for row in rows):
        raise ValueError('沿用工程需要有效的文件路径和源轨索引。')
    return rows


def _part_data(data, format, part):
    if format == 'svp' and part.library_index is not None:
        return data['library'][part.library_index]
    return at_path(data, native_group_path(format, part.track_index, getattr(part, 'index', None)))


def _curve(data, format, part, name):
    raw = _part_data(data, format, part)
    if format in ('vpr', 'vprx', 'vsqx'):
        from vwa.formats.vpr_adapter import _curve as controller
        index, value = controller(raw, name)
        return index, value, 'vpr_invalid_controller_preserved' if value is None else ''
    if format == 'ustx':
        from vwa.formats.ustx_adapter import _native_curve
        return _native_curve(data, raw, name)
    if format == 'acep':
        from vwa.formats.acep_adapter import _ace_curve
        value = _ace_curve(raw, name)
        return None, value, 'ace_expression_curve_preserved' if value is None else ''
    from vwa.formats.acep_adapter import _uf_curve
    value = _uf_curve(raw)
    return None, value, 'ufdata_pitch_controls' if value is None else ''


def _put(data, format, part, name, index, curve):
    dest = _part_data(data, format, part)
    if format in ('vpr', 'vprx', 'vsqx', 'ustx'):
        key = 'curves' if format == 'ustx' else 'controllers'
        if format == 'ustx':
            from vwa.formats.ustx_adapter import declare_reference_curve
            declare_reference_curve(data, name)
        if dest.get(key) is None:
            dest[key] = []
        if index is None:
            dest[key].append(curve)
        else:
            dest[key][index] = curve
    elif format == 'acep':
        dest.setdefault('parameters', {})[name] = curve
    else:
        dest['pitch'] = curve


def _voiced_notes(part, clock):
    rows, previous_end = [], None
    for note in sorted(part.notes, key=lambda note: note.start):
        lyric = note.data.get('lyrics')
        if not isinstance(lyric, str) or (not singing_lyric(lyric) and (lyric != '-' or previous_end != note.start)):
            continue
        start, end = max(0., clock.to_seconds(note.start)), clock.to_seconds(note.end)
        if start < end:
            rows.append((start, end, note.pitch, note.data))
            previous_end = note.end
    return rows


def _merge_intervals(intervals, gap=1e-6):
    merged = []
    for start, end in sorted(intervals):
        left, right = float(start), float(end)
        if right <= left:
            continue
        if merged and left - merged[-1][1] <= gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    return merged


def _reference_automation(points, intervals, clock, offset):
    """Align analysis to a part and fade to its unchanged native values at phrase boundaries."""
    import numpy as np
    from vwa.tuning.vocal_expression import automation

    x, y = np.asarray(points, dtype=float).T
    scoped = {}
    for start, end in _merge_intervals(intervals):
        left, right = float(max(start, x[0])), float(min(end, x[-1]))
        if right <= left:
            continue
        span = right - left
        onset_guard = min(.02, span / 4)
        release_guard = min(.06, span / 3)
        a, b = left + onset_guard, right - release_guard
        lo, hi = np.searchsorted(x, [a, b])
        times = np.r_[a, x[lo:hi], b]
        scoped.update(zip(times.tolist(), np.interp(times, x, y).tolist()))
        scoped[left] = scoped[right] = 0.
    return automation(sorted(scoped.items()), clock, offset) if len(scoped) >= 2 else None


def _audio_delta(data, format, part, clock, parameter, original, rendered):
    if format in ('vpr', 'vprx', 'vsqx'):
        from vwa.formats.vpr_adapter import _add_delta
        return _add_delta(part, _part_data(data, format, part), parameter, original, rendered, saturate=True)
    if format == 'ustx':
        from vwa.formats.ustx_adapter import _add_native_delta
        replacement, reason = _add_native_delta(original, rendered, parameter, saturate=True)
        return replacement, reason, []
    from vwa.formats.acep_adapter import reference_expression_delta
    return reference_expression_delta(part, rendered, clock, parameter, original)


def _analyze_reference(reference, notes, options, format, phonemes, *, cancel, cache, pitch_binding=None):
    from vwa.tuning.vocal_expression import analyze

    strength, path = options['dynamics_strength'], reference['path']
    measured = {}
    if options['reference_dynamics']:
        measured['dynamics'] = analyze(path, [(a, b) for a, b, _, _ in notes], strength, cancel,
                                       preserve_samples=True, phonemes=phonemes)
        if format == 'ustx':
            measured['energy'] = measured['dynamics'].copy()
    timbre = tuple(name for name in NATIVE_TIMBRE.get(format, ())
                   if name != 'falsetto' and options.get('reference_' + name))
    falsetto = format == 'acep' and options.get('reference_falsetto')
    if timbre or falsetto:
        from vwa.tuning.vocal_timbre import analyze as analyze_timbre, phonetic_context
        feature_cache = Path(cache) / (reference['cache_key'] + '.timbre.npz') if cache else None
        nuclei = phonetic_context([raw for _, _, _, raw in notes], None) if 'tension' in timbre else None
        report = analyze_timbre(path, [(a, b, pitch) for a, b, pitch, _ in notes],
                                strength, timbre, cancel, cache=feature_cache, nuclei=nuclei,
                                preserve_samples=True, phonemes=phonemes, falsetto_synergy=False,
                                falsetto_only=bool(falsetto and not timbre),
                                **({'pitch_binding': pitch_binding} if pitch_binding else {}))
        measured.update(report['parameters'])
        if falsetto:
            detection = report['falsetto']
            points = [[t, value * strength] for t, value in detection['points']]
            measured['falsetto'] = {**detection, 'points': points, 'detection': detection['status'],
                                    'status': 'applied' if detection['status'] == 'detected' else 'not_selected'}
    return measured


def sources_for(options, indices):
    rows = options['reference_sources']
    mapping = {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get('track_index')) is not int:
            raise ValueError('参考音频缺少明确的工程轨索引。')
        index = row['track_index']
        voice = row.get('voice')
        path = row.get('path')
        if index in mapping or not isinstance(voice, str) or voice not in ('lead', 'backing', 'vocals'):
            raise ValueError('参考声部映射重复或名称无效。')
        if not isinstance(path, str) or not path.strip() or not Path(path).is_file():
            raise ValueError('参考音频不存在。')
        mapping[index] = {'voice': voice, 'path': Path(path).resolve(), 'cache_key': 'track-' + str(index)}
        if row.get('phoneme_report'):
            mapping[index]['phoneme_report'] = Path(row['phoneme_report']).resolve()
    if set(mapping) != set(indices):
        raise ValueError('每条所选演唱轨都需要明确对应的参考音频；不能把主唱静默套用到和声。')
    return [mapping[index] for index in indices]


def prepared_reference_source(job, index, track):
    root = Path(job).resolve()
    voice = track['voice']
    row = {'track_index': index, 'voice': voice, 'path': str(root / 'audio' / (voice + '.wav'))}
    if report := track.get('phoneme_report'):
        row['phoneme_report'] = str(root / report)
    return row


def reference_pitch_measure(reference, handoff, cancel):
    """Read cached continuous F0 for the exact bound recording."""
    import json

    from vwa.analysis.pitch_accuracy import load_pitch
    from vwa.analysis.vocal_analyzer import cached_rmvpe_pitch

    cancel()
    path, voice, index = Path(reference['path']).resolve(), reference['voice'], reference['track_index']
    prepared = handoff.get('sources', {}).get(index, {})
    if handoff and prepared.get('path') == str(path) and prepared.get('voice') == voice:
        folder = handoff['job'] / 'midi' / ('' if voice == 'vocals' else voice)
        candidate = folder / (voice + '.pitch.npz')
        if candidate.is_file():
            measure = load_pitch(candidate)
            expected = handoff.get('measured_pitch', {}).get(index)
            report = folder / 'report.json'
            if report.is_file():
                receipt = json.loads(report.read_text(encoding='utf-8'))
                hashes = receipt.get('output_sha256') if isinstance(receipt, dict) else None
                recorded = hashes.get('pitch.npz') if isinstance(hashes, dict) else None
                if recorded != measure.source_sha256:
                    raise ValueError('连续音高缓存已改变，请重新提取音高。')
            if expected is not None and expected != measure.source_sha256:
                raise ValueError('连续音高缓存已改变，请重新提取音高。')
            if not measure.voiced_mask.any():
                raise ValueError('连续音高缓存没有可用的有声帧。')
            return measure
    measure = cached_rmvpe_pitch(path, cancel)
    if measure is None:
        raise ValueError('缺少此参考声部的连续音高缓存，请先提取参考音高。')
    return measure


def _reference(source, output, format, layout, indices, options, *, cancel, progress, cache, pitch_bindings):
    from vwa.tuning.vocal_expression import estimate_phoneme_timing, load_job_phonemes

    changes, skipped, reports, incomplete = [], [], [], False
    expression = ExpressionProposal(strength=options['dynamics_strength'])
    wanted = options.get('requested_features', requested_expression(options))
    tracks = source.get('project', source).get('tracks', [])
    selected = {'tracks': [tracks[i] for i in indices]} if format == 'vpr' else source
    capabilities = inspect_project_capabilities(selected, format)
    written = set()
    clock = layout.clock
    for index, reference in zip(indices, sources_for(options, indices)):
        cancel()
        parts = [(part, _voiced_notes(part, clock)) for part in layout.tracks[index].style_placements]
        progress('正在分析参考音频…')
        phonemes = load_job_phonemes(reference['path'], reference['voice'], report_path=reference.get('phoneme_report'))
        measurements = _analyze_reference(reference, [note for _, notes in parts for note in notes],
                                          options, format, phonemes, cancel=cancel, cache=cache,
                                          pitch_binding=pitch_bindings.get(index) if pitch_bindings else None)
        timing = {}
        events = {}
        if format == 'ustx' and options['reference_phoneme_timing']:
            for part, notes in parts:
                proposal = estimate_phoneme_timing(notes, phonemes, strength=options['dynamics_strength'])
                timing[part.key] = proposal['velc']
                events.setdefault('phoneme_timing', []).extend(proposal['notes'])
            measurements['phoneme_timing'] = {'status': 'applied' if any(timing.values()) else 'not_selected',
                                             'points': []}
        raw = tracks[index] if index < len(tracks) else {}
        track = build_track_expression_proposal(
            index, raw.get('track_name') or raw.get('name') or reference['voice'], reference['path'],
            expression.strength, measurements, events=events, metadata={'voice': reference['voice']})
        expression.tracks.append(track)
        if len(indices) == 1:
            expression.source_audio = track.source_audio
        reports.append({'track_index': index, 'voice': reference['voice'], 'parameters': measurements})
        for control, measurement in measurements.items():
            report = measurements[control] = measurement.copy()
            report.pop('points')
            channel = 'loudness' if control in ('dynamics', 'energy') else control
            name = (USTX_REFERENCE_CHANNELS[control] if format == 'ustx'
                    else NATIVE_DYNAMICS[format] if control == 'dynamics' else control)
            report.update(parameter=name, written_parts=0)
            if report['status'] != 'applied':
                incomplete |= report['status'] == 'skipped' and options['dynamics_strength'] > 0
                continue
            points = track.curves[channel].points() if channel in track.curves else []
            for part, notes in parts:
                cancel()
                part_points = timing[part.key] if name == 'velc' else points
                if not part_points:
                    continue
                if name == 'voic':
                    part_points = [(t, value - 1.) for t, value in part_points]
                rendered = _reference_automation(part_points, [(a, b) for a, b, _, _ in notes], clock, part.offset)
                if not rendered or not rendered['points']:
                    continue
                idx, original, reason = _curve(output, format, part, name)
                evidence = {'track_index': index, 'group_placement': part.key, 'parameter': name}
                if original is not None:
                    value, reason, protections = _audio_delta(source, format, part, clock, name, original, rendered)
                    skipped.extend({**evidence, 'status': 'skipped', 'reason': why} for why in protections)
                    if value is not None:
                        _put(output, format, part, name, idx, value)
                        changes.append(evidence)
                        report['written_parts'] += 1
                        if control != 'energy':
                            written.add(channel)
                if reason:
                    skipped.append({**evidence, 'status': 'skipped', 'reason': reason})
            if not report['written_parts']:
                report.update(status='skipped', reason='reference_no_native_curve')
                incomplete = True
    return changes, skipped, {'status': 'partial' if skipped or incomplete else 'applied' if changes else 'unchanged',
                              'mode': 'reference', 'operation': 'bounded_native_expression',
                              'expression_proposal': expression.summary(),
                              'capability_negotiation': negotiate_expression(
                                  expression, capabilities, requested=wanted, written=written),
                              'tracks': reports, 'strength': options['dynamics_strength']}


def _part_signature(part, step):
    notes = tuple(sorted((n.start, n.end, n.pitch) for n in part.notes))
    return part.offset, getattr(part, 'length', None), getattr(part, 'step', step), notes


def _populated(format, raw):
    if format in ('vpr', 'vprx', 'vsqx'):
        return bool(raw['events'])
    if format == 'ustx':
        return bool(raw['xs'])
    if format == 'ufdata':
        return bool(raw['ticks'])
    return bool(raw)


def _retained_curve(format, name, current, prior):
    if format in ('vpr', 'vprx', 'vsqx'):
        from vwa.formats.vpr_adapter import CONTROLLERS, MAX_EVENTS
        from vwa.formats.vocaloid_pitch import step_values
        # Preserve destination XML/controller anchors and their metadata. Old
        # anchors become redundant steps with the exact source value.
        positions = sorted({event['pos'] for entry in (current, prior) for event in entry['events']})
        if len(positions) > MAX_EVENTS:
            raise ValueError('沿用后的控制曲线超过格式容量。')
        values = step_values(positions, prior['events'], CONTROLLERS[name][0])
        return {**current, 'events': [{'pos': tick, 'value': value} for tick, value in zip(positions, values.tolist())]}
    if format == 'ustx':
        return {**current, 'xs': prior['xs'].copy(), 'ys': prior['ys'].copy()}
    return deepcopy(prior)


def _retained(source, output, format, layout, indices, options, *, cancel, progress):
    from vwa.formats.project_io import read_source, score_layout

    if options['retained_match_policy'] != 'exact':
        raise ValueError('当前格式的沿用参数需要音符、片段和时间轴完全匹配。')
    snapshots, changes, reports = {}, [], []
    for row in retained_rows(options, indices):
        cancel()
        index = row['track_index']
        progress('正在核对原参数工程…')
        path = Path(row['project']).resolve()
        if path not in snapshots:
            previous = read_source(path)
            if previous.format != format:
                raise ValueError('沿用原参数需要选择与当前工程同格式的文件。')
            snapshots[path] = previous.data, score_layout(previous.data, format)[1]
        before, old = snapshots[path]
        if (getattr(old, 'step', 1) != getattr(layout, 'step', 1)
                or old.clock.native_origin != layout.clock.native_origin or old.clock.measure_prefix != layout.clock.measure_prefix
                or old.score['time'] != layout.score['time']):
            raise ValueError('工程的速度、拍号或时间原点已改变，无法沿用原参数。')
        vocals = [track for track in old.tracks if track.instrumental is False]
        prior = row.get('source_track_index', 0)
        if prior >= len(vocals):
            raise ValueError('原参数工程的演唱轨索引无效。')
        a, b = layout.tracks[index], vocals[prior]
        target = {p.key: p for p in a.style_placements}
        earlier = {p.key: p for p in b.placements}
        if (a.raw_count != b.raw_count or set(target) != set(earlier) or not target or len(target) != len(a.placements)
                or any(_part_signature(p, layout.clock.step) != _part_signature(earlier[key], old.clock.step)
                       for key, p in target.items())):
            raise ValueError('沿用参数需要源轨和目标轨的音符及片段完整对应。')
        if format == 'vsqx':
            before = old.sequence
        transferred = 0
        channels = RETAINED_CHANNELS[format]
        if format == 'vpr' and all_standard_vpr(source['tracks'], [index]) and all_standard_vpr(before['tracks'], [b.index]):
            channels += ('breathiness',)
        for key, part in target.items():
            for name in channels:
                _, curve, reason = _curve(before, format, earlier[key], name)
                if reason:
                    raise ValueError('原参数工程包含无法安全复制的曲线。')
                if not _populated(format, curve):
                    continue
                idx, current, reason = _curve(source, format, part, name)
                if reason:
                    raise ValueError('目标轨道有无法安全替换的原生曲线。')
                transferred += 1
                replacement = _retained_curve(format, name, current, curve)
                if current != replacement:
                    _put(output, format, part, name, idx, replacement)
                    changes.append({'track_index': index, 'group_placement': key, 'parameter': name})
        if not transferred:
            raise ValueError('来源工程没有此格式可沿用的演唱曲线。')
        reports.append({'track_index': index, 'source_track_index': b.index, 'matched_notes': a.note_count,
                        'curves': transferred, 'match_policy': 'exact'})
    return changes, [], {'mode': 'retained', 'status': 'applied' if changes else 'unchanged',
                         'tracks': reports, 'new_fit': False}


def apply_native_source(data, format, layout, indices, options, *, cancel, progress, cache=None, pitch_bindings=None):
    """Apply a source to the native project without a conversion/export round trip."""
    original = layout.sequence if format == 'vsqx' else data
    assembled = deepcopy(original)
    if options['expression_mode'] == 'reference':
        changes, skipped, report = _reference(original, assembled, format, layout, indices, options,
                                              cancel=cancel, progress=progress, cache=cache, pitch_bindings=pitch_bindings)
    else:
        changes, skipped, report = _retained(original, assembled, format, layout, indices, options,
                                             cancel=cancel, progress=progress)
    if format == 'vsqx':
        from vwa.formats.vsqx_adapter import merge_sequence, verify_sequence
        remove_missing = options['expression_mode'] == 'reference'
        output = merge_sequence(data, original, assembled, remove_missing_controls=remove_missing)
        verify_sequence(output, assembled)
    else:
        output = assembled
    return output, changes, skipped, report


def restore_prepared_curves(data, clean, format, applied, changes):
    """Restore only the native slots written by the Preparation receipt."""
    from vwa.formats.project_io import copy_project_data, score_layout

    _, layout = score_layout(data, format)
    _, base = score_layout(clean, format)
    original = layout.sequence if format == 'vsqx' else data
    baseline = base.sequence if format == 'vsqx' else clean
    output = copy_project_data(original) if format != 'ustx' else deepcopy(original)
    selected = {(row['track_index'], row['group_placement'], row['parameter']) for row in changes
                if row['parameter'] in applied.get(row['track_index'], ())}
    for index, key, name in sorted(selected):
        part = next(p for p in layout.tracks[index].placements if p.key == key)
        prior = next(p for p in base.tracks[index].placements if p.key == key)
        if _part_signature(part, layout.clock.step) != _part_signature(prior, base.clock.step):
            raise ValueError('无法核验准备时的纯音符底稿。请保留已写入的唱腔，或重新导出准备工程。')
        raw, old = (_part_data(document, format, placement)
                    for document, placement in ((output, part), (baseline, prior)))
        if format == 'acep':
            parameters = raw['parameters']
            if name in old.get('parameters', {}):
                parameters[name] = deepcopy(old['parameters'][name])
            else:
                parameters.pop(name, None)
        else:
            field, identity = ('curves', 'abbr') if format == 'ustx' else ('controllers', 'name')
            curves = raw[field]
            replacement = next((row for row in old.get(field, []) if row[identity] == name), None)
            slot = next(i for i, row in enumerate(curves) if row[identity] == name)
            if replacement is None:
                curves.pop(slot)
            else:
                curves[slot] = deepcopy(replacement)
    if format == 'vsqx':
        from vwa.formats.vsqx_adapter import merge_sequence, verify_sequence
        data = merge_sequence(data, original, output, remove_missing_controls=True)
        verify_sequence(data, output)
        return data
    return output


def restore_prepared_pitch(data, clean, format, indices):
    """Restore the clean pitch lanes owned by a verified Preparation export."""
    from vwa.formats.project_io import copy_project_data, score_layout

    _, layout = score_layout(data, format)
    _, base = score_layout(clean, format)
    original = layout.sequence if format == 'vsqx' else data
    baseline = base.sequence if format == 'vsqx' else clean
    output = copy_project_data(original) if format != 'ustx' else deepcopy(original)
    for index in indices:
        prior = {part.key: part for part in base.tracks[index].placements}
        for part in layout.tracks[index].style_placements:
            if part.key not in prior:
                raise ValueError('无法核验准备时的纯音符底稿。')
            raw, old = (_part_data(document, format, placement)
                        for document, placement in ((output, part), (baseline, prior[part.key])))
            if format in ('svp', 'acep'):
                for name in ('pitchDelta', 'vibratoEnv'):
                    raw.get('parameters', {}).pop(name, None)
                    if name in old.get('parameters', {}):
                        raw.setdefault('parameters', {})[name] = deepcopy(old['parameters'][name])
                if format == 'svp':
                    raw.pop('pitchControls', None)
                    if 'pitchControls' in old:
                        from vwa.formats.svp_curve_codec import encode_pitch_patch
                        encode_pitch_patch(raw, controls=old['pitchControls'])
            else:
                if format == 'ustx':
                    field, identifier, names = 'curves', 'abbr', {'pitd'}
                else:
                    from vwa.formats.vpr_adapter import PBS, PIT
                    field, identifier, names = 'controllers', 'name', {PIT, PBS}
                if field in raw or field in old:
                    raw[field] = [row for row in raw.get(field) or [] if row[identifier] not in names]
                    raw[field].extend(deepcopy(row) for row in old.get(field) or [] if row[identifier] in names)
                if format == 'ustx':
                    fields = ('position', 'duration', 'tone', 'lyric')
                    clean_notes = {tuple(note.get(key) for key in fields): note for note in old['notes']}
                    for note in raw['notes']:
                        prior_note = clean_notes.get(tuple(note.get(key) for key in fields))
                        if prior_note is None:
                            continue
                        for name in ('pitch', 'vibrato'):
                            if name in prior_note:
                                note[name] = deepcopy(prior_note[name])
                            else:
                                note.pop(name, None)
    if format == 'vsqx':
        from vwa.formats.vsqx_adapter import merge_sequence, verify_sequence

        output, expected = merge_sequence(data, original, output, remove_missing_controls=True), output
        verify_sequence(output, expected)
    return output


def restore_vsqx_sequence(layout, clean, applied, changes, pitch_indices):
    """Assemble the same restored lanes for editor projections and native writes."""
    from vwa.formats.vpr_adapter import PBS, PIT

    source = layout.sequence
    changed_parts = {}

    def restore(part, prior, names, *, require_existing=False):
        key = part.track_index, part.index
        raw = changed_parts.get(key) or _part_data(source, 'vsqx', part)
        base = _part_data(clean.sequence, 'vsqx', prior)
        current = dict((row['name'], row) for row in raw['controllers'])
        if require_existing and not names <= current.keys():
            raise ValueError('无法核验准备时的纯音符底稿。')
        for name in names:
            current.pop(name, None)
        current.update((row['name'], row) for row in base['controllers'] if row['name'] in names)
        changed_parts[key] = {**raw, 'controllers': list(current.values())}

    changes_by_part = {}
    for change in changes:
        track, key, name = (change[field] for field in ('track_index', 'group_placement', 'parameter'))
        if name in applied.get(track, ()):
            changes_by_part.setdefault((track, key), set()).add(name)
    for (track, key), names in changes_by_part.items():
        part = next((p for p in layout.tracks[track].placements if p.key == key), None)
        prior = next((p for p in clean.tracks[track].placements if p.key == key), None)
        if (part is None or prior is None
                or _part_signature(part, layout.clock.step) != _part_signature(prior, clean.clock.step)):
            raise ValueError('无法核验准备时的纯音符底稿。请保留已写入的唱腔，或重新导出准备工程。')
        restore(part, prior, names, require_existing=True)
    for track in pitch_indices:
        prior = {part.key: part for part in clean.tracks[track].placements}
        for part in layout.tracks[track].style_placements:
            if part.key not in prior:
                raise ValueError('无法核验准备时的纯音符底稿。')
            restore(part, prior[part.key], {PIT, PBS})
    tracks = list(source['tracks'])
    for track in {index for index, _ in changed_parts}:
        original = tracks[track]
        parts = [changed_parts.get((track, index), part) for index, part in enumerate(original['parts'])]
        tracks[track] = {**original, 'parts': parts}
    return {**source, 'tracks': tracks}
