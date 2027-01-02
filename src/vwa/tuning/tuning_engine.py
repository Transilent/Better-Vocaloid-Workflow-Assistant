"""One in-memory tuning transaction: exclusive source, style, final density.

This module does not write projects. Acoustic analysis may use its own feature
cache. Candidate/session I/O belongs to tuning_workflow.
"""
import copy
import json
from pathlib import Path

from vwa.formats.svp_adapter import Layout
from vwa.tuning.tuning_plan_core import (
    DEFAULTS as DEFAULTS,
    EXPRESSION,
    REFERENCE_CONTROLS as REFERENCE,
    StyleTargets,
    VERSION,
    _has_incomplete,
    apply_style_plan,
    digest,
    selected_indices,
    settings,
)
from vwa.tuning.tuning_expression_helpers import (
    REFERENCE_DETAIL_FLAGS, SVP_PHONEME_ATTRIBUTES, control_limits, reference_detail_options,
)
from vwa.tuning.tuning_sources import NO_CALIBRATION, prepared_reference_source, retained_rows, sources_for, validate_source


def _values_equal_tolerant(a, b, tol=1e-9):
    if a is b:
        return True
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= tol
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_values_equal_tolerant(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_values_equal_tolerant(a[k], b[k], tol) for k in a)
    return a == b


def _verify_svp_invariants(before, after, indices, controls, pitch=False, calibrated=False, *,
                           layout=None, reference_details=None):
    """Lightweight structural invariant check without extra full-project deepcopies."""
    allowed = set(controls)
    if pitch:
        allowed.add('pitchDelta')
    selected = set(indices)
    if before.keys() != after.keys():
        return False
    for key in before:
        if key in ('tracks', 'library'):
            continue
        if not _values_equal_tolerant(before[key], after[key]):
            return False
    b_tracks, a_tracks = before.get('tracks', []), after.get('tracks', [])
    if len(b_tracks) != len(a_tracks):
        return False
    for i, (bt, at) in enumerate(zip(b_tracks, a_tracks)):
        if i not in selected:
            if bt != at and not _values_equal_tolerant(bt, at):
                return False
            continue
        if bt.get('mainRef', {}).get('isInstrumental') != at.get('mainRef', {}).get('isInstrumental'):
            return False
        groups_b = ([p.group_in(before) for p in layout.tracks[i].style_placements]
                    if layout and layout.tracks[i].style_only else [bt.get('mainGroup', {})])
        groups_a = ([p.group_in(after) for p in layout.tracks[i].style_placements]
                    if layout and layout.tracks[i].style_only else [at.get('mainGroup', {})])
        if len(groups_b) != len(groups_a):
            return False
        detail = (reference_details or {}).get(i, {})
        inserted_breaths = len(detail.get('inserted_breath_notes', ()))
        for gb, ga in zip(groups_b, groups_a):
            bn, an = gb.get('notes', []), ga.get('notes', [])
            if not detail and len(bn) != len(an):
                return False
            if detail and len(an) < len(bn):
                return False
            if detail and len(an) != len(bn) + inserted_breaths and len(an) != len(bn):
                return False
            bp, ap = gb.get('parameters', {}), ga.get('parameters', {})
            for name in bp.keys() | ap.keys():
                if name in allowed:
                    continue
                if bp.get(name) != ap.get(name) and not _values_equal_tolerant(bp.get(name), ap.get(name)):
                    return False
    return True


def _protected(data,indices,controls,pitch=False,calibrated=False,*,layout=None,reference_details=None):
    value=copy.deepcopy(data)
    for index in indices:
        track=value['tracks'][index]
        if reference_details and index in reference_details:
            detail = reference_details[index]
            group = track['mainGroup']
            inserted = detail.get('inserted_breath_notes', [])
            notes = [note for note in group['notes'] if note not in inserted]
            for slot in detail.get('phoneme_timing_notes', []):
                attributes = notes[slot].get('attributes', {})
                for name in (*SVP_PHONEME_ATTRIBUTES, *SVP_PHONEME_ATTRIBUTES.values()):
                    attributes.pop(name, None)
                if not attributes:
                    notes[slot].pop('attributes', None)
            group['notes'] = notes
        groups=([p.group_in(value) for p in layout.tracks[index].style_placements]
                if layout and layout.tracks[index].style_only else [track.get('mainGroup',{})])
        for group in groups:
            parameters=group.get('parameters',{})
            for name in (*controls,*(('pitchDelta',) if pitch else ())):parameters.pop(name,None)
            if not parameters:group.pop('parameters',None)
        if calibrated:
            group=track.get('mainGroup',{})
            ref=track.get('mainRef',{});ref.pop('database',None)
            voice=ref.get('voice',{})
            for name in EXPRESSION:voice.pop('param'+name[0].upper()+name[1:],None)
            if not voice:ref.pop('voice',None)
            for note in group.get('notes',[]):
                attr=note.get('attributes',{})
                for name in EXPRESSION:attr.pop('param'+name[0].upper()+name[1:],None)
                if not attr:note.pop('attributes',None)
    return value


def _svp_targets(output,layout,indices):
    if not any(layout.tracks[index].style_only for index in indices):
        return StyleTargets(output)
    placements=tuple(p for index in indices for p in layout.tracks[index].style_placements)
    return StyleTargets({'time':output['time'],'tracks':[p.style_track(output) for p in placements]},placements)


def _write_svp_style(output,targets):
    if not targets.placements:
        return targets.project
    for placement,styled in zip(targets.placements,targets.project['tracks']):
        group=placement.group_in(output)
        original=group.get('parameters',{})
        for name,value in styled['mainGroup'].get('parameters',{}).items():
            if name in (*EXPRESSION,'pitchDelta') and value!=original.get(name):
                group.setdefault('parameters',{})[name]=value
    return output


def _svp_protected_style_groups(layout,indices,project,regions):
    from vwa.tuning.vocal_expression import TempoMap
    groups=[p for index in indices for p in layout.tracks[index].placements if p.protection]
    if not groups:
        return []
    clock=TempoMap(project['time']['tempo'])
    rows=[]
    for placement in groups:
        if regions and not any(
                region.get('track_index',placement.track_index)==placement.track_index
                and any(clock.to_seconds(note.start)<region['end'] and clock.to_seconds(note.end)>region['start']
                        for note in placement.notes) for region in regions):
            continue
        rows.append({'track_index':placement.track_index,'group_placement':placement.key,
                     'status':'skipped','reason':placement.protection[0],'message':placement.protection[1]})
    return rows


def _curve_changes(before,after,layout,indices):
    result=[]
    for index in indices:
        for placement in layout.tracks[index].placements:
            old=placement.group_in(before).get('parameters',{})
            new=placement.group_in(after).get('parameters',{})
            for name in sorted(old.keys()|new.keys()):
                if old.get(name)!=new.get(name):
                    result.append({'track_index':index,'group_placement':placement.key,'parameter':name})
    return result


def _review_reference_offsets(data,indices,options):
    """Inspect existing voice/note offsets as baseline bias (non-blocking)."""
    names=[('loudness' if name=='dynamics' else name) for name in REFERENCE if options['reference_'+name]]
    offsets=[]
    for index in indices:
        track=data['tracks'][index]
        for name in names:
            key='param'+name[0].upper()+name[1:]
            if track.get('mainRef',{}).get('voice',{}).get(key,0)!=0:
                offsets.append({'track_index':index,'parameter':name,'location':'voice'})
            for note_index,note in enumerate(track.get('mainGroup',{}).get('notes',[])):
                if note.get('attributes',{}).get(key,0)!=0:
                    offsets.append({'track_index':index,'parameter':name,'location':'note','note_index':note_index})
    return offsets


def finalize_project(output,indices,mode,cancel,*,before=None,regions=()):
    from vwa.tuning.tuning_expression_helpers import finalize_expression
    view={'time':output['time'],'tracks':[output['tracks'][i] for i in indices]}
    if before is not None:
        for index, track in enumerate(view['tracks']):
            group = track['mainGroup']
            original = before['tracks'][indices[index]]['mainGroup'].get('parameters', {})
            changed = {name: curve for name, curve in group.get('parameters', {}).items()
                       if curve != original.get(name)}
            view['tracks'][index] = {**track, 'mainGroup': {**group, 'parameters': changed}}
    scoped = {}
    if mode == 'editable':
        for index, track in enumerate(view['tracks']):
            spans = []
            for row in regions:
                if row.get('track_index', indices[index]) != indices[index]:
                    continue
                if spans and row['start'] <= spans[-1][1] + 1e-6:
                    spans[-1] = (spans[-1][0], max(spans[-1][1], row['end']))
                else:
                    spans.append((row['start'], row['end']))
            scoped[index] = spans
    report=finalize_expression(view,mode=mode,cancel=cancel,regions_by_track=scoped,
                               generated_channels=(*EXPRESSION, 'mouthOpening') if before is None and mode == 'editable' else None)
    for row in report['tracks']:row['track_index']=indices[row['track_index']]
    return report


def process_project(data,options,*,cancel=lambda:None,progress=lambda text:None,cache=None,finalize=True,
                    pitch_bindings=None, sv2_native=None, requested_features=None):
    """Pure project transaction. No intermediate SVP serialize/read/overwrite."""
    if not isinstance(data,dict) or not isinstance(data.get('tracks'),list) or not isinstance(data.get('time'),dict):
        raise ValueError('请选择有效的SVP工程。')
    options=settings(options);layout=Layout(data)
    if options['expression_mode']=='calibrated':
        raise ValueError(NO_CALIBRATION)
    indices=selected_indices(data,options,layout=layout);source_sha=digest(data)
    validate_source('svp', options)
    regions=options['style_regions']
    if any('track_index' in region and region['track_index'] not in indices for region in regions):
        raise ValueError('风格片段包含本次未选中的演唱轨。')
    output=copy.deepcopy(data);mode=options['expression_mode'];cancel()
    report={'schema':VERSION,'mode':mode,'track_indices':indices,'stages':[],
            'source_content_sha256':source_sha,'semantic_model_used':False,'synthesized':False,'listened':False,
            'acoustic_improvement_verified':False,'expression_source_exclusive':True}
    primary={'status':'preserved','mode':mode};strength=options['dynamics_strength']
    grouped_reference = False
    if mode=='reference':
        sources=sources_for(options,indices)
        if strength>0:
            progress('处理参数来源：'+mode)
            from vwa.tuning.vocal_expression import apply_project
            _review_reference_offsets(output,indices,options)
            timbre = tuple(name for name in ('tension','breathiness','voicing') if options['reference_'+name])
            if options['reference_mouth_opening']:
                timbre += ('mouthOpening',)
            grouped_reference = any(layout.tracks[i].style_only for i in indices)
            if grouped_reference:
                ref_placements = []
                ref_sources = []
                ref_pitch_bindings = []
                for source, i in zip(sources, indices):
                    for p in layout.tracks[i].style_placements:
                        ref_placements.append(p)
                        ref_sources.append(dict(source, track_index=len(ref_sources)))
                        if pitch_bindings:
                            ref_pitch_bindings.append(pitch_bindings.get(i))
                view={'time':output['time'],'tracks':[p.style_track(output) for p in ref_placements],
                      'version':output.get('version'), 'library':[]}
                transformed,primary=apply_project(view,ref_sources,strength,cancel,
                    sv2_native=sv2_native, requested_features=requested_features,
                    dynamics=options['reference_dynamics'],
                    timbre=timbre, feature_cache=cache,density_mode=options['expression_density'],finalize=False,
                    phoneme_timing=False, auto_breath=False,
                    **({'pitch_bindings': ref_pitch_bindings} if pitch_bindings else {}))
                for placement, styled in zip(ref_placements, transformed['tracks']):
                    group = placement.group_in(output)
                    for name, value in styled['mainGroup'].get('parameters', {}).items():
                        if name in (*EXPRESSION, 'mouthOpening', 'pitchDelta'):
                            group.setdefault('parameters', {})[name] = value
            else:
                view={'time':output['time'],'tracks':[output['tracks'][i] for i in indices],
                      'version':output.get('version'), 'library':output.get('library', [])}
                sources = [dict(source, track_index=i) for source, i in zip(sources, indices)]
                transformed,primary=apply_project(view,sources,strength,cancel,
                    sv2_native=sv2_native, requested_features=requested_features,
                    dynamics=options['reference_dynamics'],
                    timbre=timbre, feature_cache=cache,density_mode=options['expression_density'],finalize=False,
                    phoneme_timing=options['reference_phoneme_timing'], auto_breath=options['reference_auto_breath'],
                    **({'pitch_bindings': [pitch_bindings.get(i) for i in indices]} if pitch_bindings else {}))
                for index,track in zip(indices,transformed['tracks']):output['tracks'][index]=track
        else:primary={'status':'not_selected','reason':'zero_strength','mode':mode,'strength':strength,
                      'tracks':[],'voicebank_calibrated':False}
    elif mode=='retained':
        from vwa.formats.project_io import project_data
        from vwa.tuning.tuning_expression_helpers import retain_project
        tracks=[]
        for row in retained_rows(options,indices):
            cancel();index=row['track_index'];path=Path(row['project']).resolve()
            prior=project_data(path)
            # retain_project indexes vocal tracks ordinally, not raw project indices.
            vocal_indices=[i for i,t in enumerate(output['tracks']) if not t.get('mainRef',{}).get('isInstrumental')]
            policy={} if options['retained_match_policy']=='exact' else {'match_policy':'legacy'}
            output,result=retain_project(output,prior,track_index=vocal_indices.index(index),
                source_track_index=row.get('source_track_index',0),**policy)
            tracks.append({'track_index':index,'voice':row.get('voice'),'result':result})
        primary={'status':'applied','mode':mode,'tracks':tracks,'new_fit':False}
    primary_controls=tuple(control_limits()) if mode=='retained' else tuple(
        ('loudness' if name=='dynamics' else name) for name in REFERENCE if options['reference_'+name])
    if mode == 'reference' and options['reference_mouth_opening']:
        primary_controls += ('mouthOpening',)
    details = dict(zip(indices, primary.get('tracks', []))) if (mode == 'reference' and not grouped_reference) else {}
    if mode != 'preserve' and not _verify_svp_invariants(
        data, output, indices, primary_controls, False, mode == 'retained',
        layout=layout, reference_details=details,
    ):
        raise ValueError('参数来源处理改变了未选择的通道或工程对象，未提交。')
    replacements=[]
    for index in indices if primary_controls else ():
        groups_before = ([p.group_in(data) for p in layout.tracks[index].style_placements]
                         if layout.tracks[index].style_only else [data['tracks'][index].get('mainGroup',{})])
        groups_after = ([p.group_in(output) for p in layout.tracks[index].style_placements]
                        if layout.tracks[index].style_only else [output['tracks'][index].get('mainGroup',{})])
        for gb, ga in zip(groups_before, groups_after):
            before=gb.get('parameters',{})
            after=ga.get('parameters',{})
            for name in primary_controls:
                old,new=before.get(name),after.get(name)
                if old!=new:
                    replacements.append({'track_index':index,'parameter':name,
                        'before_sha256':digest(old),'after_sha256':digest(new),
                        'points_before':len((old or {}).get('points',[]))//2,
                        'points_after':len((new or {}).get('points',[]))//2,
                        'operation':'explicit_primary_source_replacement','recoverable_from_input':True})
    report['primary_curve_replacements']=replacements
    report['primary']=primary;report['stages'].append('primary')
    targets=_svp_targets(output,layout,indices)
    style,attempted=apply_style_plan(targets,options,indices,cancel=cancel,progress=progress)
    if attempted:report['stages'].append('style')
    output=_write_svp_style(output,targets)
    if attempted and (protected_groups:=_svp_protected_style_groups(layout,indices,output,regions)):
        style['protected_groups']=protected_groups
        if style['status']=='applied':style['status']='partial'
    report['style']=style
    progress('统一保形加密与保护校验')
    density_indices=[i for i in indices if not layout.tracks[i].style_only]
    finalized=bool(finalize and density_indices)
    external_style = any(row.get('style_recipe') for row in regions) if regions else options.get('style_recipe')
    density=finalize_project(output,density_indices,options['expression_density'],cancel,
                             regions=regions if mode == 'preserve' else (),
                             before=data if (mode=='preserve' and external_style or
                                             options['expression_density']=='editable') else None) if finalized else {
        'status':'deferred','mode':options['expression_density'],'added_points':0,'unsupported_nonlinear_controls':0}
    if targets.placements:
        density['preserved_native_group_tracks']=[i for i in indices if i not in density_indices]
        if not density_indices:
            density['status']='preserved_native_groups'
    report['expression_density']=density
    if finalized:report['stages'].append('density')
    # Primary retention can legitimately install the selected bank's
    # expression offsets; all score/pitch/retake/unknown objects still compare.
    pitch_allowed=any(r['pitch'] or (r.get('technique')=='chinese_opera' and r.get('technique_pitch',True))
        for r in regions) if regions else options['style_pitch'] or (
            options['style_technique']!='none' and options['technique_pitch'])
    controls = (*EXPRESSION, *primary_controls)
    if not _verify_svp_invariants(
        data, output, indices, controls, pitch_allowed, mode == 'retained',
        layout=layout, reference_details=details,
    ):
        raise ValueError('调音处理改变了保护范围之外的工程内容，未提交。')
    if digest(data)!=source_sha:raise ValueError('调音处理意外修改了输入对象，未提交。')
    cancel();changed=digest(output)!=source_sha
    incomplete=(mode not in ('preserve','retained') and strength>0 and _has_incomplete(primary)) or _has_incomplete(style) or bool(density['unsupported_nonlinear_controls'])
    report.update(status='partial' if incomplete else 'applied' if changed else 'unchanged',
                  output_content_sha256=digest(output),changed=changed,
                  protected_content_unchanged=True,original_input_unchanged=True,
                  notes_and_timing_unchanged=True,pitch_changed=bool(style.get('pitch_changed')),
                  note_expression_offsets_may_change=mode=='retained',
                  project_writes=0,final_density_passes=int(finalized),
                  curve_changes=_curve_changes(data,output,layout,indices))
    return output,report


def primary_report(output,report):
    """Expose final curve counts without changing the primary-stage evidence."""
    from vwa.tuning.vocal_expression import curve_statistics
    compatible=copy.deepcopy(report['primary'])
    compatible.update(expression_density=report['expression_density'],deferred=[])
    for index,row in zip(report['track_indices'],compatible.get('tracks',[])):
        parameters=output['tracks'][index]['mainGroup'].get('parameters',{})
        if report['mode']=='reference':
            for name,state in row.get('parameter_status',{}).items():
                stats=curve_statistics(parameters,name,require_variation=state.get('status')=='applied')
                state.update(stats)
                measured=row if name=='loudness' else row.get('timbre',{}).get('parameters',{}).get(name,{})
                if measured.get('status')=='applied':measured['written_points']=stats['point_count']
    return compatible


def _write_pitch(original, group, use_sv2, mode, region):
    from vwa.formats.svp_curve_codec import encode_pitch_patch, transform_pitch_controls
    from vwa.tuning.curve_follow import Interval
    from vwa.tuning.curve_edit_engine import CurveEditEngine

    old = original.get('pitchControls', [])
    receipt = dict(pitch_write_mode=mode, replaced_native_pitch_controls=0)
    if mode == 'preserve':
        return receipt
    if use_sv2:
        incoming = group.get('pitchControls', [])
        if mode == 'replace_region':
            a, b = region
            cut = Interval(a, b, a, b, deleted=True)
            kept = transform_pitch_controls(old, [cut])
            incoming = transform_pitch_controls(incoming, [
                Interval(-2**53, a, -2**53, a, deleted=True),
                Interval(b, 2**53, b, 2**53, deleted=True)])
            receipt['replaced_native_pitch_controls'] = sum(
                bool(transform_pitch_controls([c], [cut]) != [c]) for c in old)
        elif mode == 'overlay':
            kept = old
        else:
            kept = []
            receipt['replaced_native_pitch_controls'] = len(old)
            original.get('parameters', {}).pop('pitchDelta', None)
        if kept or incoming:
            encode_pitch_patch(original, controls=[*kept, *incoming])
        else:
            original.pop('pitchControls', None)
    else:
        import numpy as np
        for name in ('pitchDelta', 'vibratoEnv'):
            lane = group.get('parameters', {}).get(name)
            if lane is None:
                continue
            if mode == 'regenerate_track':
                original.setdefault('parameters', {})[name] = lane
            elif name == 'pitchDelta':
                raw = lane['points']
                if not raw:
                    continue
                curve = original.setdefault('parameters', {}).setdefault(name, {'mode': 'linear', 'points': []})
                samples = list(zip(raw[::2], raw[1::2]))
                if mode == 'overlay':
                    prior = curve['points']
                    if prior:
                        grid = np.union1d(raw[::2], prior[::2])
                        grid = grid[(grid >= raw[0]) & (grid <= raw[-2])]
                        values = np.interp(grid, raw[::2], raw[1::2]) + np.interp(grid, prior[::2], prior[1::2])
                        samples = list(zip(grid.tolist(), values.tolist()))
                a, b = region or (raw[0], raw[-2]+1)
                patch = CurveEditEngine.patch_region(curve, a, b, samples=samples, channel=name)
                receipt.update(status=patch.status, reason=patch.reason)
    return receipt


def rebuild_prepared_svp_pitch(data, job, inputs, stabilize, *, pitch_write_mode='regenerate_track',
                               region=None):
    """Recreate only measured SVP pitch from verified Preparation inputs."""
    if pitch_write_mode not in ('preserve', 'overlay', 'replace_region', 'regenerate_track'):
        raise ValueError('Invalid pitch_write_mode')
    if pitch_write_mode == 'replace_region' and (not region or region[0] >= region[1]):
        raise ValueError('Expected a nonempty pitch region')
    receipt = dict(pitch_write_mode=pitch_write_mode, replaced_native_pitch_controls=0, tracks=[])
    if pitch_write_mode == 'preserve' or not inputs:
        return receipt
    from vwa.analysis.pitch_accuracy import absolute_curve, load_pitch, soften_svp_pitch_delta
    from vwa.app.common import cancelled, file_hash
    from vwa.formats.project_io import library, ustx_playback
    from vwa.formats.svp_adapter import SV2_MIN

    converters, _, SingingTrack, _ = library()
    from libresvip.plugins.svp.synthv_generator import SynthVGenerator

    version = data.get('version')
    sv2_native = isinstance(version, int) and version >= SV2_MIN
    for index, (voice, expected_sha) in inputs.items():
        cancelled(job)
        folder = job / 'midi' / ('' if voice == 'vocals' else voice)
        path = folder / (voice + '.ustx')
        metadata = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
        measure = load_pitch(folder / (voice + '.pitch.npz'))
        if (measure.source_sha256 != expected_sha or metadata.get('output_sha256', {}).get('pitch.npz') != expected_sha
                or file_hash(path) != metadata.get('native_sha256', {}).get('ustx')):
            raise ValueError('连续音高缓存缺失或已改变，请重新提取 MIDI。')
        original = data['tracks'][index]['mainGroup']
        use_sv2 = sv2_native or bool(original.get('pitchControls'))
        language = data['tracks'][index]['mainRef'].get('database', {}).get('languageOverride', 'mandarin')
        options = {'import_pitch': False, 'import_instrumental_track': False,
                   'plus_handling_mode': 'monosyllabic' if language == 'mandarin' else 'polysyllabic'}
        if language == 'english':
            options.update(breath_lyrics='', silence_lyrics='')
        project = converters['ustx'].load(path, options)
        track, = [track for track in project.track_list if isinstance(track, SingingTrack)]
        absolute_curve(
            track,
            ustx_playback(project),
            measure,
            stabilize_intonation=stabilize,
            target_mode='absolute_controls',
        )
        # Phoneme generation is incidental to the temporary pitch conversion.
        for note in track.note_list:
            note.lyric, note.pronunciation = 'a', None
        gen_opts = (
            converters['svp'].output_option_cls(down_sample=5, version_compatibility=182)
            if use_sv2 else
            converters['svp'].output_option_cls(down_sample=0, version_compatibility=135)
        )
        generator = SynthVGenerator(options=gen_opts)
        rebuilt = generator.generate_project(project).model_dump(mode='json', by_alias=True, exclude_none=True)
        if not use_sv2:
            soften_svp_pitch_delta(rebuilt)
        group = rebuilt['tracks'][0]['mainGroup']
        identity = ('onset', 'duration', 'pitch')
        if ([tuple(note[key] for key in identity) for note in group['notes']]
                != [tuple(note[key] for key in identity) for note in original['notes']]
                or rebuilt['time'] != data['time']):
            raise ValueError('连续音高缓存与声部无法一一对应，请重新提取 MIDI。')
        row = _write_pitch(original, group, use_sv2, pitch_write_mode, region)
        receipt['tracks'].append(dict(row, track_index=index))
        receipt['replaced_native_pitch_controls'] += row['replaced_native_pitch_controls']
    return receipt


def legacy_export(data,job,request,tracks,*,cancel=lambda:None):
    """Adapt old requests deterministically, without sequential source overwrites.

    Explicit preparation reference mapping and legacy retained automation share this transaction.
    """
    from vwa.tuning.vocal_expression import expression_settings
    from vwa.tuning.tuning_expression_helpers import density_settings
    dynamics,strength,timbre=expression_settings(request)
    vocals=[i for i,t in enumerate(data['tracks']) if not t.get('mainRef',{}).get('isInstrumental')]
    generated=list(zip(vocals,tracks,strict=True))
    empty=[i for i,row in generated if row.get('notes')==0]
    indices=[i for i in vocals if i not in empty]
    options={'track_indices':indices,'expression_density':density_settings(request),
             **reference_detail_options(request)}
    profile=request.get('reference_calibration') if not request.get('prepare_only') and strength>0 else None
    retained=request.get('retained_expression')
    if profile and not retained:
        raise ValueError(NO_CALIBRATION)
    detail_selected = any(options[key] for key in REFERENCE_DETAIL_FLAGS)
    prepared_reference = request.get('prepare_only') and (
        request.get('expression_tier') == 'full_reference' or ('expression_tier' not in request and detail_selected))
    if retained and not prepared_reference:
        from vwa.tuning.tuning_expression_helpers import retained_signature
        retained_signature(Path(job),request)
        voices={}
        for i,row in generated:
            voices.setdefault(row['voice'],i)
        options.update(expression_mode='retained',retained_match_policy='legacy',retained_sources=[{'track_index':voices[voice],
            'project':str((Path(job)/row['file']).resolve()),'source_track_index':row['track_index'],'voice':voice}
            for voice,row in retained['tracks'].items() if voices[voice] in indices])
        # Some tasks retain only an authored lead, not all generated voices.
        options['track_indices']=[row['track_index'] for row in options['retained_sources']]
    elif (prepared_reference or not request.get('prepare_only')) and (dynamics or timbre or detail_selected) and strength>0:
        options.update(expression_mode='reference',reference_dynamics=dynamics,dynamics_strength=strength,
                       **{'reference_'+name:name in timbre for name in ('tension','breathiness','voicing')})
    mode=options.get('expression_mode','preserve')
    if mode=='reference':
        options['reference_sources']=[prepared_reference_source(job, i, row) for i,row in generated if i in indices]
    if options['track_indices']:
        output,report=process_project(data,options,cancel=cancel,cache=Path(job)/'temp/reference-features',finalize=False,
            sv2_native=request.get('svp_version') == 'sv2_native',
            requested_features={'falsetto': request.get('reference_falsetto', False),
                                'vocal_modes': request.get('reference_vocal_modes', False)})
    else:
        cancel()
        output=copy.deepcopy(data)
        report={'schema':VERSION,'mode':mode,'track_indices':[],'stages':[],'status':'unchanged',
                'primary':{'status':'not_selected','reason':'no_target_notes','mode':mode,'tracks':[]},
                'source_content_sha256':digest(data),'notes_and_timing_unchanged':True,
                'protected_content_unchanged':True,'pitch_changed':False}
    # Retaining only one part must still allow the requested final density on
    # other generated tracks. Their untouched source curves remain authoritative.
    density=finalize_project(output,indices,options['expression_density'],cancel)
    report.update(expression_density=density,final_density_passes=1,output_content_sha256=digest(output),
                  changed=digest(output)!=digest(data),skipped_empty_tracks=empty)
    report['stages'].append('density')
    if density['unsupported_nonlinear_controls']:report['status']='partial'
    elif report['status']!='partial':report['status']='applied' if digest(output)!=digest(data) else 'unchanged'
    details={'expression_density':density,'tuning_transaction':report}
    if mode=='reference':
        details['reference_dynamics']=primary_report(output,report)
    elif mode=='retained':details['retained_expression']={row['voice']:row['result'] for row in report['primary']['tracks']}
    details['parameter_source_policy']='retained_then_reference_exclusive'
    return output,details
