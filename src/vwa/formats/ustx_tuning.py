"""OpenUtau style edits on DYN/PITD, after any native reference pass."""
from copy import deepcopy

from vwa.formats.ustx_adapter import (
    BLICK as BLICK, CHANNELS, Layout, MAX_BYTES as MAX_BYTES, MAX_POINTS as MAX_POINTS, MAX_SAMPLES as MAX_SAMPLES, Note as Note, Part as Part, QUARTER as QUARTER, RESOLUTION as RESOLUTION,
    STYLE_ONLY as STYLE_ONLY, Track as Track, VERSIONS as VERSIONS, _add_native_delta, _native_curve, _native_samples as _native_samples,
    encode as encode, encode_native_curve as encode_native_curve, read as read, selected_indices,
)


def process_project(data, options, *, cancel=lambda:None, progress=lambda text:None):
    from vwa.tuning.tuning_plan_core import VERSION, StyleTargets, _has_incomplete, apply_style_plan, digest, settings

    options = settings(options)
    layout = Layout(data)
    indices = selected_indices(data, options, layout=layout)
    if any(r.get('track_index') not in (*indices, None) for r in options['style_regions']):
        raise ValueError('风格片段包含本次未选中的演唱轨。')
    parts = tuple(p for i in indices for p in layout.tracks[i].placements)
    targets = StyleTargets({'time': layout.score['time'], 'tracks': [
        p.style_track(layout.score['tracks'][p.track_index]) for p in parts]}, parts)
    style, attempted = apply_style_plan(targets, options, indices, controls={'loudness'},
                                        cancel=cancel, progress=progress)
    output = deepcopy(data)
    changes, skipped, mutations = [], [], []
    for part, styled in zip(parts, targets.project['tracks']):
        cancel()
        source = data['voice_parts'][part.index]
        dest = output['voice_parts'][part.index]
        parameters = styled['mainGroup']['parameters']
        for abbr, (name, _, _, _) in CHANNELS.items():
            if name not in parameters:
                continue
            idx, original, reason = _native_curve(data, source, abbr)
            if original is not None:
                replacement, reason = _add_native_delta(original, parameters[name], abbr)
            evidence = {'track_index': part.track_index, 'group_placement': part.key, 'parameter': abbr}
            if reason:
                skipped.append({**evidence, 'status': 'skipped', 'reason': reason})
                continue
            curves = dest.setdefault('curves', [])
            if idx is None:
                curves.append(replacement)
                mutations.append((part.index, len(curves) - 1, None))
            else:
                curves[idx] = replacement
                mutations.append((part.index, idx, original))
            changes.append(evidence)
    # Lightweight structural verification without a second full deepcopy.
    mutated_parts = {part for part, _, _ in mutations}
    src_parts = data.get('voice_parts') or []
    dst_parts = output.get('voice_parts') or []
    if len(src_parts) != len(dst_parts) or len(data.get('tracks') or []) != len(output.get('tracks') or []):
        raise ValueError('USTX 处理改变了保护范围之外的工程内容。')
    for idx, (src_part, dst_part) in enumerate(zip(src_parts, dst_parts)):
        if idx not in mutated_parts:
            if dst_part != src_part:
                raise ValueError('USTX 处理改变了保护范围之外的工程内容。')
        elif dst_part.get('notes') != src_part.get('notes'):
            raise ValueError('USTX 处理改变了保护范围之外的工程内容。')
    cancel()
    changed = bool(changes)
    partial = bool(skipped or _has_incomplete(style))
    return output, {
        'schema': VERSION, 'format': 'ustx', 'mode': 'preserve', 'track_indices': indices,
        'stages': ['primary', 'style'] if attempted else ['primary'],
        'primary': {'status': 'preserved', 'mode': 'preserve'}, 'style': style,
        'curve_changes': changes, 'native_curve_skips': skipped,
        'expression_density': {'status': 'native_ticks', 'mode': 'original', 'added_points': 0},
        'status': 'partial' if partial else 'applied' if changed else 'unchanged',
        'changed': changed, 'pitch_changed': any(r['parameter'] == 'pitd' for r in changes),
        'notes_and_timing_unchanged': True, 'protected_content_unchanged': True,
        'source_content_sha256': digest(data), 'output_content_sha256': digest(output),
        'original_input_unchanged': True, 'project_writes': 0, 'final_density_passes': 0,
        'synthesized': False, 'listened': False, 'acoustic_improvement_verified': False,
    }
