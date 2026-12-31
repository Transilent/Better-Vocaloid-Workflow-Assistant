"""Shared SVP expression controls, curve preparation and parameter retention."""
from __future__ import annotations

import copy
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
from types import MappingProxyType

from vwa.app.common import atomic_json, file_hash


@dataclass(frozen=True)
class ExpressionControl:
    minimum: float
    maximum: float
    neutral: float
    calibration_step: float
    adaptation_step: float | None = None
    label: str | None = None
STYLE_CONTROL_NAMES = ('loudness', 'tension', 'breathiness', 'voicing')
TIMBRE_CONTROL_NAMES = ('tension', 'breathiness', 'voicing')
REFERENCE_DETAIL_DEFAULTS = MappingProxyType({
    'stabilize_pitch_intonation': True,
    'reference_phoneme_timing': False,
    'reference_mouth_opening': False,
    'reference_auto_breath': False,
})
REFERENCE_DETAIL_FLAGS = tuple(key for key in REFERENCE_DETAIL_DEFAULTS if key.startswith('reference_'))
SVP_PHONEME_ATTRIBUTES = MappingProxyType({'phonemeDuration': 'dur', 'phonemeStrength': 'strength'})


def reference_detail_options(options):
    values = {key: options.get(key, default) for key, default in REFERENCE_DETAIL_DEFAULTS.items()}
    if any(type(value) is not bool for value in values.values()):
        raise ValueError('参考参数开关必须为布尔值。')
    return values


def singing_lyric(lyric):
    text = (lyric or '').strip().casefold()
    return text not in ('', 'r', 'ap', '-', 'sil', 'pau', 'sp', 'br') and not (text.startswith('br') and text[2:].isdigit())


CONTROL_SPECS = MappingProxyType({
    'loudness': ExpressionControl(-48., 12., 0., 3., 1.5, '力度'),
    'tension': ExpressionControl(-1., 1., 0., .3, .08, '张力'),
    'breathiness': ExpressionControl(-1., 1., 0., .3, .08, '气声'),
    'voicing': ExpressionControl(0., 1., 1., -.2, .04, '发声强度'),
    'gender': ExpressionControl(-1., 1., 0., .25),
    'toneShift': ExpressionControl(-800., 800., 0., 200.),
    'mouthOpening': ExpressionControl(-.35, .35, 0., .2),
})


def control_limits(names=None):
    """Return an independent legacy-compatible (low, high, neutral) mapping."""
    return {name: (CONTROL_SPECS[name].minimum, CONTROL_SPECS[name].maximum,
                   CONTROL_SPECS[name].neutral)
            for name in (CONTROL_SPECS if names is None else names)}


def neutral_values(names=None):
    return {name: CONTROL_SPECS[name].neutral
            for name in (CONTROL_SPECS if names is None else names)}


def control_labels(names=STYLE_CONTROL_NAMES):
    return {name: CONTROL_SPECS[name].label for name in names}


def density_settings(options):
    schema = options.get('schema_version', options.get('schema', 2))
    legacy = (isinstance(schema, int) and schema < 2) or schema in ('1', 'vwa.track-tuning-plan/v1')
    mode = options.get('expression_density', 'dense' if legacy else 'editable')
    if mode not in ('editable', 'original', 'dense'):
        raise ValueError('Expected editable, original or dense expression density.')
    return mode


def _curve_points(curve, *, track_index, channel, source, collect=True):
    """Validate one serialized curve and return exact Python coordinates."""
    def failure(detail):
        return ValueError(f'参数曲线{detail}（来源={source}，轨道={track_index}，通道={channel}）。')
    if not isinstance(curve,dict):
        raise failure('格式无效')
    points=curve.get('points',[])
    if not isinstance(points,list) or len(points)%2:
        raise failure('点对数量无效')
    result=[]
    previous = None
    for index in range(0,len(points),2):
        x,y=points[index],points[index+1]
        if type(x) not in (int,float) or not math.isfinite(x) or abs(x)>2**53:
            raise failure(f'坐标不是有限安全数值（样本={index//2}，坐标={x!r}）')
        if type(y) not in (int,float) or not math.isfinite(y):
            raise failure(f'数值不是有限数值（样本={index//2}，坐标={x!r}，数值={y!r}）')
        if previous is not None and previous >= x:
            index //= 2
            if previous == x:
                raise failure(f'坐标重复（相邻样本={index-1}/{index}，坐标={x!r}）')
            raise failure(f'坐标乱序（相邻样本={index-1}/{index}，坐标={previous!r}>{x!r}）')
        previous = x
        if collect:
            result.append((x,y))
    return result if collect else bool(points)


def _serialized_position(value):
    """Represent a computed blick compactly without truncating fractions."""
    value=float(value);nearest=round(value)
    return int(nearest) if math.isclose(value,nearest,rel_tol=1e-12,abs_tol=1e-9) else value


def _pitch_landmarks(x, y):
    """Keep small intentional scoops even when the whole gesture is below 15 cents."""
    import numpy as np

    moving = np.abs(y) > 1e-6
    turns = np.diff(np.sign(np.diff(y))) != 0
    keep = np.zeros(len(x), dtype=bool)
    keep[1:-1] = turns & (np.abs(y[1:-1]) >= 1.)
    keep[:-1] |= ~moving[:-1] & moving[1:]
    keep[1:] |= moving[:-1] & ~moving[1:]
    return x[keep].tolist()


def finalize_expression(data, *, step=.005, mode='editable', cancel=lambda:None, generated_channels=None,
                        regions_by_track=None, pitch_knots=None):
    """Fit editable automation or densify serialized linear SVP expression.

    Keep every input knot, including neutral and manually edited knots. Sample
    changing spans and existing controls during sustained notes on an audio-time
    grid. Constant rests remain compact; flat controls acquire no movement.
    Interpolate in blicks so tempo changes
    and group offsets remain correct. Repeated finalization is idempotent.
    Nonlinear editor curves retain their original interpolation unchanged.
    """
    import numpy as np
    from vwa.tuning.tuning_clock import SV_QUARTER, TempoMap
    from vwa.tuning.curve_fit import fit_editable_curve, editable_budget
    from vwa.formats.svp_curve_codec import encode_automation_patch
    editable = []
    limits = control_limits()
    if mode == 'editable':
        limits['pitchDelta'] = (-1200., 1200., 0.)
    if type(step) not in (int,float) or not math.isfinite(step) or not .001<=step<=.02:
        raise ValueError('参数曲线的采样间隔无效。')
    density_settings({'expression_density':mode})
    clock=TempoMap(data['time']['tempo']);rows=[];updates=[]
    tempo_seconds=np.asarray(clock.seconds);tempo_positions=np.asarray(clock.positions)
    tempo_bpms=np.asarray(clock.bpms)
    for index,track in enumerate(data.get('tracks',[])):
        cancel()
        if track.get('mainRef',{}).get('isInstrumental'):continue
        offset=track.get('mainRef',{}).get('blickOffset',0)
        if type(offset) is not int:raise ValueError('演唱轨的时间偏移无效。')
        notes=track.get('mainGroup',{}).get('notes',[])
        note_spans=[]
        for note in notes if mode!='original' else ():
            onset,duration=note.get('onset'),note.get('duration')
            if type(onset) is not int or type(duration) is not int or duration<=0:
                raise ValueError('演唱轨的音符时间无效。')
            note_spans.append((clock.to_seconds(onset+offset),clock.to_seconds(onset+duration+offset)))
        controls={}
        for name, (lo, hi, _) in limits.items():
            curve=track.get('mainGroup',{}).get('parameters',{}).get(name)
            if curve is None:continue
            if not isinstance(curve,dict):raise ValueError('参数曲线格式无效：'+name)
            parsed=_curve_points(curve,track_index=index,channel=name,source='expression_density')
            points=curve.get('points',[])
            count=len(parsed)
            fractional_positions=any(type(x) is float for x,_ in parsed)
            state={'points_before':count,'points_after':count,'added_points':0,
                   'original_knots_preserved':True,'original_coordinate_types_preserved':True,
                   'fractional_input_positions':fractional_positions,
                   'range_unchanged':True,
                   'outside_nominal_solver_range':any(v<lo or v>hi for _,v in parsed)}
            controls[name]=state
            if mode=='original':
                state['status']='preserved_original';continue
            if mode == 'editable' and generated_channels is not None and name not in generated_channels:
                state['status'] = 'preserved_original'
                continue
            if not count:
                state['status']='empty';continue
            # Do not replace a user's cubic interpolation with another spline.
            if curve.get('mode','cubic')!='linear':
                state['status']='preserved_editable' if mode == 'editable' else 'preserved_nonlinear'
                state['mode_after'] = curve.get('mode', 'cubic')
                continue
            x=np.asarray([value for value,_ in parsed],dtype=np.float64)
            y=np.asarray([value for _,value in parsed],dtype=np.float64)
            seconds=np.asarray([clock.to_seconds(float(v)+offset) for v in x])
            changing=np.diff(y)!=0
            state.update(minimum=float(y.min()),maximum=float(y.max()),
                         max_changing_gap_ms_before=float(np.diff(seconds)[changing].max(initial=0)*1000))
            if mode == 'editable':
                native = [(n['onset'], n['onset']+n['duration']) for n in notes]
                regions = (regions_by_track or {}).get(index)
                if regions:
                    # Keep the lane linear so untouched spans retain their exact interpolation.
                    replacement, fits = [], []
                    cursor = 0
                    for start, end in regions:
                        cancel()
                        left = int(x.searchsorted(clock.to_position(start)-offset))
                        right = int(x.searchsorted(clock.to_position(end)-offset, side='right'))
                        replacement.extend(parsed[cursor:left])
                        cursor = right
                        if right-left < 3:
                            replacement.extend(parsed[left:right])
                            continue
                        selected = [span for span in native if span[0] < x[right-1] and span[1] > x[left]]
                        guards = _pitch_landmarks(x[left:right], y[left:right]) if name == 'pitchDelta' else ()
                        fit = fit_editable_curve(x[left:right], y[left:right], channel=name, mode='linear',
                                                 protected_times=guards,
                                                 note_spans=selected, enforce_budget=True)
                        fits.append(fit)
                        replacement.extend((k.time, k.value) for k in fit.anchors)
                    replacement.extend(parsed[cursor:])
                    updates.append((curve, [v for pair in replacement for v in pair]))
                    state.update(status='editable', points_after=len(replacement), mode_after='linear',
                                 original_knots_preserved=False, budget_capped=any(f.receipt['budget_capped'] for f in fits),
                                 max_error=max((f.max_error for f in fits), default=0.))
                    continue
            # Densify flat sustained controls too, without padding long rests.
            edges=np.diff(np.r_[False,changing,False].astype(int))
            runs=list(zip(np.where(edges==1)[0],np.where(edges==-1)[0]))
            spans=[(seconds[a],seconds[b]) for a,b in runs]
            if count==1:
                # A single linear knot represents a constant value. Sampling
                # it on known vocal spans changes no part of that function.
                spans.extend(note_spans)
            else:
                spans.extend((max(a,seconds[0]),min(b,seconds[-1])) for a,b in note_spans
                             if min(b,seconds[-1])>max(a,seconds[0]))
            merged=[]
            for a,b in sorted(spans):
                if merged and a<=merged[-1][1]:merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
                else:merged.append((a,b))
            estimated=count+sum(math.ceil((b-a)/step)+4 for a,b in merged)
            if estimated>2_000_000:raise ValueError('参数曲线过长，请分段处理。')
            candidates=[x]
            for a,b in merged:
                cancel()
                t=np.unique(np.r_[a,np.arange(math.ceil(a/step),math.floor(b/step)+1)*step,b])
                ti=np.maximum(0,np.searchsorted(tempo_seconds,t,side='right')-1)
                absolute=tempo_positions[ti]+(t-tempo_seconds[ti])*tempo_bpms[ti]/60*SV_QUARTER
                if fractional_positions:
                    positions=absolute.astype(np.float64)-offset
                    nearest=np.rint(positions)
                    positions=np.where(np.isclose(positions,nearest,rtol=1e-12,atol=1e-9),nearest,positions)
                else:
                    positions=np.rint(absolute).astype(np.int64)-offset
                candidates.append(positions if count==1 else positions[(positions>x[0])&(positions<x[-1])])
            # Include tempo boundaries in changing spans even off the 5-ms grid.
            anchors=tempo_positions-offset
            adjacent=np.searchsorted(x,anchors,side='right')-1
            usable=(adjacent>=0)&(adjacent<len(changing))
            if len(changing):
                candidates.append(anchors[usable&changing[np.clip(adjacent,0,len(changing)-1)]])
            dense_x=np.unique(np.concatenate(candidates))
            if len(dense_x)==len(x):
                dense_y=y
            else:
                dense_y=np.interp(dense_x,x,y)
                knots=np.searchsorted(dense_x,x);dense_y[knots]=y
                if not np.array_equal(dense_y[knots],y):raise ValueError('原参数控制点校验失败。')
                if dense_y.min()<y.min()-1e-12 or dense_y.max()>y.max()+1e-12:
                    raise ValueError('参数插值超出原曲线范围。')
            if mode == 'editable':
                spans = [(n['onset'], n['onset']+n['duration']) for n in notes]
                # Long constant rests are absent from the 5 ms grid. Pin flat
                # shoulders only at rest ends adjacent to real variation so cubic
                # derivatives vanish without starving sparse tracks' anchor budget.
                gaps = np.flatnonzero((np.diff(dense_x) > SV_QUARTER/4) & (np.diff(dense_y) == 0))
                protected = set()
                n_dense = len(dense_x)
                for j in gaps:
                    if j > 0 and dense_y[j - 1] != dense_y[j]:
                        protected.update((dense_x[j], dense_x[j] + 1))
                    if j + 2 < n_dense and dense_y[j + 2] != dense_y[j + 1]:
                        protected.update((dense_x[j + 1] - 1, dense_x[j + 1]))
                if name == 'pitchDelta':
                    protected.update(_pitch_landmarks(x, y))
                    protected.update((pitch_knots or {}).get(index, ()))
                sparse_input = count <= editable_budget(name)*max(1, len(spans))
                fit = fit_editable_curve(dense_x, dense_y, channel=name, note_spans=spans,
                                         protected_times=protected, enforce_budget=not sparse_input)
                editable.append((curve, name, fit))
                state.update(fit.receipt, status='editable', original_knots_preserved=False,
                             original_coordinate_types_preserved=False, range_unchanged=False,
                             source_points=count)
                continue
            if len(dense_x) != len(x):
                original_at={int(slot):source_index for source_index,slot in enumerate(knots)}
                replacement=[]
                for output_index,(position,value) in enumerate(zip(dense_x.tolist(),dense_y.tolist())):
                    source_index=original_at.get(output_index)
                    if source_index is None:
                        replacement.extend((_serialized_position(position),float(value)))
                    else:
                        replacement.extend((parsed[source_index][0],parsed[source_index][1]))
                updates.append((curve,replacement))
            written_seconds=np.asarray([clock.to_seconds(float(v)+offset) for v in dense_x])
            gaps=np.diff(written_seconds)[np.diff(dense_y)!=0]*1000
            max_gap=float(gaps.max(initial=0))
            if max_gap>step*1000+1e-5:raise ValueError('参数曲线加密后的间隔校验失败。')
            sampled_gap=0.
            for a,b in merged:
                inside=(written_seconds[:-1]<b-1e-8)&(written_seconds[1:]>a+1e-8)
                sampled_gap=max(sampled_gap,float(np.diff(written_seconds)[inside].max(initial=0)*1000))
            if sampled_gap>step*1000+1e-5:raise ValueError('持音参数采样间隔校验失败。')
            state.update(status='densified' if len(dense_x)>count else ('no_sampling_span' if count==1 else 'constant' if not changing.any() else 'already_dense'),
                         points_after=len(dense_x),added_points=len(dense_x)-count,
                         continuous_linear_function_preserved=True,
                         sampling_spans_seconds=[[float(a),float(b)] for a,b in merged],
                         max_sampled_gap_ms=sampled_gap,
                         max_changing_gap_ms=max_gap,p95_changing_gap_ms=float(np.percentile(gaps,95)) if len(gaps) else 0.)
        if controls:rows.append({'track_index':index,'track_name':track.get('name',''),'controls':controls})
    # Validation/cancellation cannot leave a partially finalized in-memory file.
    cancel()
    for curve, name, fit in editable:
        group = {'parameters': {name: curve}}
        pairs = [(_serialized_position(a.time), float(a.value)) for a in fit.anchors]
        curve.update(encode_automation_patch(group, name, pairs, mode=fit.target_mode,
                                             preserve_existing_mode=False))
    for curve,points in updates:curve['points']=points
    controls=[c for row in rows for c in row['controls'].values()]
    unsupported_nonlinear=sum(c.get('status')=='preserved_nonlinear' for c in controls)
    unsupported_fractional=sum(c.get('status')=='preserved_unsupported_fractional_time' for c in controls)
    unsupported=unsupported_nonlinear+unsupported_fractional
    added=sum(c['added_points'] for c in controls)
    present=sum(c['points_before']>0 for c in controls)
    no_span=any(c.get('status')=='no_sampling_span' for c in controls)
    status=('preserved_original' if mode=='original' else 'partial_unsupported' if unsupported else
            'densified' if added else 'no_sampling_span' if no_span else 'already_dense' if present else 'no_curves')
    if mode == 'editable':
        status = 'editable' if editable or updates else 'preserved_editable' if present else 'no_curves'
    return {'schema':2,'mode':mode,'status':status,'added_points':added,
            'unsupported_nonlinear_controls':unsupported_nonlinear,
            'unsupported_fractional_time_controls':unsupported_fractional,
            'step_seconds':step,'interpolation':'native' if mode == 'editable' else 'original_piecewise_linear',
            'scope':'main_group_expression','pitch_and_notes_untouched':not any(
                r['controls'].get('pitchDelta', {}).get('status') == 'editable' for r in rows),
            'constant_rests_expanded':False,'sustained_note_spans_sampled':mode=='dense','tracks':rows}


def score_identity(track, data):
    notes=[{key:n.get(key,'' if key in ('lyrics','phonemes') else 0) for key in ('onset','duration','pitch','lyrics','phonemes')}
           for n in track.get('mainGroup',{}).get('notes',[])]
    parameters=track.get('mainGroup',{}).get('parameters',{})
    values = [notes, data.get('time',{}).get('tempo'),
              track.get('mainRef', {}).get('blickOffset', 0), track.get('mainRef',{}).get('pitchOffset',0),
              {name:parameters[name] for name in ('pitchDelta','vibratoEnv') if name in parameters}]
    return hashlib.sha256(json.dumps(values,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def calibration_identity(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
                                     separators=(',',':'),allow_nan=False).encode('utf-8')).hexdigest()


def read_profile(path, *, require_audio=True):
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if path.parent.name=='profiles' and path.parent.parent.name=='calibration-bindings':
        if not isinstance(data,dict) or 'preset_sha256' not in data or calibration_identity(data)!=path.stem:
            raise ValueError('本机校准绑定文件已改变，请检查或重新关联试音目录。')
    if not isinstance(data,dict) or data.get('schema')!=1 or not isinstance(data.get('tracks'),dict) or not data['tracks']:
        raise ValueError('声库校准配置格式无效。')
    limits = control_limits()
    result = copy.deepcopy(data)
    if result.get('fit_strategy','detailed') not in ('detailed','preserve','match'):
        raise ValueError('校准拟合方式无效。')
    for voice, row in result['tracks'].items():
        if voice not in ('lead','backing','vocals') or not isinstance(row,dict):
            raise ValueError('声库校准声部无效。')
        if row.get('render_channel_mode','standard') not in ('standard','sv-extra','sv-isolated'):
            raise ValueError('校准配置中的气声输出方式无效。')
        if (not isinstance(row.get('score_sha256'),str) or not re.fullmatch('[a-f0-9]{64}',row['score_sha256'])
                or not isinstance(row.get('database'),dict) or not isinstance(row['database'].get('name'),str)
                or not row['database']['name'].strip() or not isinstance(row.get('voice',{}),dict)):
            raise ValueError('校准配置缺少音符身份或目标声库。')
        probes = row.get('probes')
        if not isinstance(probes,list) or not 1<=len(probes)<=len(limits):
            raise ValueError('校准配置需要 1–6 个参数试音。')
        names = []
        for probe in probes:
            name = probe.get('parameter') if isinstance(probe,dict) else None
            step = probe.get('step') if isinstance(probe,dict) else None
            if name not in limits or name in names or type(step) not in (int,float) or not math.isfinite(step):
                raise ValueError('参数试音名称或数值无效。')
            lo,hi,neutral = limits[name]
            if abs(step)<1e-6 or not lo<=neutral+step<=hi:
                raise ValueError('参数试音超出有效范围。')
            names.append(name)
        for entry,key,hash_key in [(row,'baseline','baseline_sha256')]+[(probe,'audio','sha256') for probe in probes]:
            value=entry.get(key)
            if not isinstance(value,str) or not value.strip(): raise ValueError('校准音频路径为空。')
            if ('preset_sha256' in result or hash_key in entry) and (
                    not isinstance(entry.get(hash_key),str) or not re.fullmatch('[a-f0-9]{64}',entry[hash_key])):
                raise ValueError('校准预设缺少有效的试音摘要。')
            audio=(path.parent/value).resolve()
            if require_audio and not audio.is_file():
                raise FileNotFoundError('缺少校准试音：'+audio.name+'。请先在同一声库中渲染校准工程。')
            entry[key]=str(audio)
    return result


def expected_render_digests(spec):
    return {path: digest for row in spec['tracks'].values()
            for path,digest in [(row['baseline'],row.get('baseline_sha256')),
                                *((probe['audio'],probe.get('sha256')) for probe in row['probes'])]
            if digest is not None}


def check_render_digest(path,digest,expected):
    if expected is not None and digest!=expected:
        raise ValueError('试音文件内容与校准预设不匹配：'+Path(path).name)
    return digest


def _retained_note_values(note,label,index):
    if not isinstance(note,dict):
        raise ValueError(f'{label}音符[{index}]不是有效对象。')
    values=[]
    for key in ('onset','duration','pitch'):
        value=note.get(key)
        if type(value) not in (int,float) or not math.isfinite(value):
            raise ValueError(f'{label}音符[{index}]的 {key} 不是有限数值。')
        values.append(value)
    return tuple(values)


def _retained_note_label(note,label,index,values):
    onset,duration,pitch=values
    return f'{label}音符[{index}] onset={onset!r}, duration={duration!r}, pitch={pitch!r}'


def _strict_retained_note_matches(source_notes,target_notes):
    target_by_key={}
    target_values={}
    for index,note in enumerate(target_notes):
        values=_retained_note_values(note,'新版工程',index)
        target_values[index]=values
        target_by_key.setdefault(values,[]).append(index)
    rows=[]
    used_targets=set()
    for source_index,note in enumerate(source_notes):
        values=_retained_note_values(note,'来源工程',source_index)
        candidates=[index for index in target_by_key.get(values,[]) if index not in used_targets]
        if not candidates:
            raise ValueError('严格沿用参数时来源音符未匹配：'+
                _retained_note_label(note,'来源',source_index,values)+'。')
        if len(candidates)!=1:
            details='、'.join(_retained_note_label(target_notes[i],'新版',i,target_values[i]) for i in candidates)
            raise ValueError('严格沿用参数时音符匹配不唯一，无法保证一对一：'+
                _retained_note_label(note,'来源',source_index,values)+' -> '+details+'。')
        target_index=candidates[0]
        used_targets.add(target_index)
        rows.append({'source_index':source_index,'target_index':target_index,
            'source':dict(zip(('onset','duration','pitch'),values)),
            'target':dict(zip(('onset','duration','pitch'),target_values[target_index])),
            'time_delta_seconds':0.0,'pitch_delta_semitones':0.0,'duration_delta':0,
            'used_time_tolerance':False,'used_pitch_tolerance':False})
    extras=[index for index in range(len(target_notes)) if index not in used_targets]
    if extras:
        details='、'.join(_retained_note_label(target_notes[i],'新版',i,target_values[i]) for i in extras)
        raise ValueError('严格沿用参数时新版工程包含额外音符：'+details+
            '。为避免把绝对作者曲线用于新增音符，已停止沿用。')
    rows.sort(key=lambda row:row['source_index'])
    return rows


def _legacy_retained_note_matches(source_notes,target_notes,clock):
    time_tolerance=.12
    pitch_tolerance=1.
    source_values=[_retained_note_values(note,'来源工程',index)
        for index,note in enumerate(source_notes)]
    target_values=[_retained_note_values(note,'新版工程',index)
        for index,note in enumerate(target_notes)]
    candidates_by_source={};conflicts=[]
    for source_index,old_values in enumerate(source_values):
        old_onset,_,old_pitch=old_values
        candidates=[]
        for target_index,new_values in enumerate(target_values):
            new_onset,_,new_pitch=new_values
            time_delta=abs(clock.to_seconds(new_onset)-clock.to_seconds(old_onset))
            pitch_delta=abs(new_pitch-old_pitch)
            if time_delta<=time_tolerance and pitch_delta<=pitch_tolerance:
                candidate={'target_index':target_index,'time_delta_seconds':time_delta,
                    'pitch_delta_semitones':pitch_delta}
                candidates.append(candidate)
        candidates_by_source[source_index]=candidates
        if len(candidates)>1:
            conflicts.append({'source_index':source_index,'source':
                dict(zip(('onset','duration','pitch'),old_values)),'candidates':candidates})
    for candidates in candidates_by_source.values():
        candidates.sort(key=lambda row:(row['time_delta_seconds'],row['pitch_delta_semitones'],row['target_index']))
    assigned_targets={}
    def assign(source_index,seen):
        for candidate in candidates_by_source.get(source_index,[]):
            target_index=candidate['target_index']
            if target_index in seen:continue
            seen.add(target_index)
            other=assigned_targets.get(target_index)
            if other is None or assign(other,seen):
                assigned_targets[target_index]=source_index
                return True
        return False
    for source_index in sorted(candidates_by_source):
        assign(source_index,set())
    assigned_sources={}
    for target_index,source_index in assigned_targets.items():
        assigned_sources[source_index]=next(candidate for candidate in candidates_by_source[source_index]
            if candidate['target_index']==target_index)
    unmatched=[index for index in range(len(source_notes)) if index not in assigned_sources]
    if unmatched:
        details='、'.join(_retained_note_label(source_notes[i],'来源',i,source_values[i]) for i in unmatched)
        raise ValueError('legacy 沿用参数仍有来源音符未匹配：'+details+
            f'。仅在 {time_tolerance:.2f} 秒、{pitch_tolerance:g} 半音容差内做一对一匹配。')
    extras=[index for index in range(len(target_notes)) if index not in assigned_targets]
    if extras:
        details='、'.join(_retained_note_label(target_notes[i],'新版',i,target_values[i]) for i in extras)
        raise ValueError('legacy 沿用参数的新版工程包含额外音符：'+details+
            '。即使启用旧容差也不会把作者绝对曲线扩展到新增音符。')
    rows=[]
    for source_index,old_values in enumerate(source_values):
        target_index=assigned_sources[source_index]['target_index']
        new_values=target_values[target_index]
        candidate=assigned_sources[source_index]
        rows.append({'source_index':source_index,'target_index':target_index,
            'source':dict(zip(('onset','duration','pitch'),old_values)),
            'target':dict(zip(('onset','duration','pitch'),new_values)),
            'time_delta_seconds':candidate['time_delta_seconds'],
            'pitch_delta_semitones':candidate['pitch_delta_semitones'],
            'duration_delta':new_values[1]-old_values[1],
            'used_time_tolerance':candidate['time_delta_seconds']>0,
            'used_pitch_tolerance':candidate['pitch_delta_semitones']>0})
    return rows,conflicts


def _authored_retained_curves(parameters,controls):
    if not isinstance(parameters,dict):
        raise ValueError('来源工程的参数容器无效。')
    curves={}
    for name in controls:
        curve=parameters.get(name)
        if not curve:continue
        points=curve.get('points') if isinstance(curve,dict) else None
        if not points:continue
        if (not isinstance(points,list) or len(points)<2 or len(points)%2
                or any(type(value) not in (int,float) or not math.isfinite(value) for value in points)):
            raise ValueError('来源工程的参数曲线结构或有限数值无效：'+name)
        positions=points[::2]
        if any(left>=right for left,right in zip(positions,positions[1:])):
            raise ValueError('来源工程的参数曲线时间坐标未严格递增：'+name)
        # The solver's nominal range is not an SVP authoring constraint. Keep
        # the complete curve object exactly as authored, including mode/value
        # types and all points outside that range.
        curves[name]=copy.deepcopy(curve)
    return curves


def _retained_control_report(name,curve,controls):
    points=curve['points'];values=points[1::2];lo,hi,_=controls[name]
    outside=[{'point_index':index,'position':points[index*2],'value':points[index*2+1],
              'nominal_minimum':lo,'nominal_maximum':hi}
             for index,value in enumerate(values) if value<lo or value>hi]
    return {'points':len(values),'minimum':min(values),'maximum':max(values),
        'interpolation':curve.get('mode'),'provenance':'author_authored_preserved',
        'outside_nominal_range_count':len(outside),'outside_nominal_range':outside}


def retain_project(target_data, source_data, *, track_index=0, source_track_index=0,
                   match_policy='exact'):
    """Copy authored expression onto an unambiguously corresponding score revision.

    ``exact`` is the pure API used by the tuning engine: every source note must
    match one target note by onset, duration and pitch, and every target note
    must be claimed by exactly one source note. ``legacy`` is reserved for the
    old file wrapper and note-regeneration compatibility: it may use the
    historical 120 ms / one-semitone onset-pitch tolerance, but still requires
    complete one-to-one coverage and records every tolerance and candidate
    conflict. Both policies fail closed on unmatched or extra notes.
    """
    controls = control_limits()
    if match_policy not in ('exact','legacy'):
        raise ValueError('沿用参数匹配策略必须为 exact 或 legacy。')
    if not isinstance(target_data,dict) or not isinstance(source_data,dict):
        raise ValueError('保留参数需要两个有效的 SVP 工程。')
    output,prior=copy.deepcopy(target_data),copy.deepcopy(source_data)
    target_index,track=selected_track(output,track_index)
    source_index,old=selected_track(prior,source_track_index)
    if track.get('groups') or old.get('groups'):
        raise ValueError('保留参数目前需要单一主音符组。')
    ref,old_ref=track.get('mainRef',{}),old.get('mainRef',{})
    for label,main_ref in (('新版',ref),('原参数',old_ref)):
        if main_ref.get('blickAbsoluteBegin',0)!=0 or main_ref.get('blickAbsoluteEnd',-1)!=-1:
            raise ValueError(label+'工程使用了裁剪 mainRef（blickAbsoluteBegin='+
                repr(main_ref.get('blickAbsoluteBegin'))+'，blickAbsoluteEnd='+
                repr(main_ref.get('blickAbsoluteEnd'))+'）；沿用参数要求 source/target 都是未裁剪 mainGroup。')
    if output.get('time')!=prior.get('time') or ref.get('blickOffset',0)!=old_ref.get('blickOffset',0):
        raise ValueError('工程速度表或时间位置已经变化，无法直接沿用原参数。')
    new_group,old_group=track.get('mainGroup',{}),old.get('mainGroup',{})
    new_notes,old_notes=new_group.get('notes'),old_group.get('notes')
    if not isinstance(new_notes,list) or not isinstance(old_notes,list) or not old_notes:
        raise ValueError('新版或原参数工程缺少可核对的演唱音符。')
    if match_policy=='exact':
        match_rows=_strict_retained_note_matches(old_notes,new_notes);conflicts=[]
        time_tolerance=0.;pitch_tolerance=0.
    else:
        from vwa.tuning.tuning_clock import TempoMap
        match_rows,conflicts=_legacy_retained_note_matches(old_notes,new_notes,TempoMap(output['time']['tempo']))
        time_tolerance=.12;pitch_tolerance=1.
    curves=_authored_retained_curves(old_group.get('parameters',{}),controls)
    if not curves:raise ValueError('来源工程没有可保留的演唱参数，已停止导出。')
    control_report={name:_retained_control_report(name,curve,controls) for name,curve in curves.items()}
    outside_nominal={name:row['outside_nominal_range'] for name,row in control_report.items()
        if row['outside_nominal_range_count']}
    old_bank=old_ref.get('database',{})
    current_bank=ref.get('database',{})
    if current_bank.get('name') and current_bank.get('name')!=old_bank.get('name'):
        raise ValueError('新版工程与原参数工程的声库不同。')
    params=new_group.setdefault('parameters',{})
    params.update(curves)
    if old_bank.get('name'):
        track.setdefault('mainRef',{})['database']=copy.deepcopy(old_bank)
    # Preserve score/pitch controls; carry only expression offsets from the
    # uniquely matched source note and list every bias replaced during transfer.
    keys=['param'+name[0].upper()+name[1:] for name in controls]
    removed_voice,restored_voice=[],[]
    voice=track.setdefault('mainRef',{}).setdefault('voice',{})
    old_voice=old_ref.get('voice',{})
    for key in keys:
        if key in voice:
            voice.pop(key,None);removed_voice.append(key)
        if key in old_voice:
            voice[key]=copy.deepcopy(old_voice[key]);restored_voice.append(key)
    removed_notes,restored_notes=[],[]
    for row in match_rows:
        old_note,new_note=old_notes[row['source_index']],new_notes[row['target_index']]
        attributes=new_note.get('attributes',{})
        source_attributes=old_note.get('attributes',{})
        for key in keys:
            if key in attributes:
                attributes.pop(key,None);removed_notes.append({'note_onset':new_note['onset'],'key':key})
            if key in source_attributes:
                new_note.setdefault('attributes',{})[key]=copy.deepcopy(source_attributes[key])
                restored_notes.append({'note_onset':new_note['onset'],'key':key})
    report={
        'kind':'retained_automation','target_track_index':target_index,
        'source_track_index':source_index,'matched_source_notes':len(match_rows),
        'source_notes':len(old_notes),'target_notes':len(new_notes),'new_fit':False,
        'match_policy':match_policy,
        'matching':{'one_to_one':True,'complete':True,
            'time_tolerance_seconds':time_tolerance,'pitch_tolerance_semitones':pitch_tolerance,
            'duration_required':match_policy=='exact','unmatched_policy':'fail_closed',
            'extra_target_policy':'fail_closed',
            'legacy_tolerance_used':any(row['used_time_tolerance'] or row['used_pitch_tolerance']
                for row in match_rows),
            'absolute_curve_retiming':'explicit_legacy' if match_policy=='legacy' and any(
                row['time_delta_seconds'] for row in match_rows) else 'none',
            'matches':match_rows,'candidate_conflicts':conflicts},
        'controls':control_report,'curve_source':'author_authored_preserved',
        'nominal_ranges_are_solver_only':True,
        'author_authored_outside_nominal_range':outside_nominal,
        'bias_cleanup':{'track_voice_removed':removed_voice,
            'track_voice_restored':restored_voice,
            'note_offsets_removed':removed_notes,'note_offsets_restored':restored_notes,
            'removed_count':len(removed_voice)+len(removed_notes)}
    }
    return output,report


def inherit_expression(previous,job,request):
    """Snapshot the previous verified result; do not point at mutable old files."""
    import shutil
    from vwa.app.common import app_path
    previous,job=Path(previous).resolve(),Path(job).resolve()
    record=previous/'expression-result.json'
    if 'svp' not in request.get('project_formats',[]) or request.get('reference_calibration') or not record.is_file():return
    data=json.loads(record.read_text(encoding='utf-8'))
    if data.get('schema')!=1 or data.get('source_audio_sha256')!=file_hash(previous/'audio/source.wav'):
        raise ValueError('原演唱参数与音乐来源不一致，已停止重新处理。')
    entries={}
    from vwa.formats.project_io import voices_for
    for voice,row in data['tracks'].items():
        if voice not in voices_for(request):continue
        source=app_path(row['project'])
        digest=file_hash(source)
        if digest!=row['sha256']:
            from vwa.formats.project_io import project_data
            value=project_data(source);_,track=selected_track(value,row['track_index'])
            if (score_identity(track,value)!=row.get('score_sha256')
                    or track.get('mainRef',{}).get('database',{})!=row.get('database')):
                raise ValueError('原参数工程的乐谱或声库已改变，无法自动沿用。')
            # Editor saves and expression-only edits are safe to snapshot;
            # do not require an invisible manual re-registration step.
            row['sha256']=digest
        target=job/'input'/('retained-'+voice+'.svp');target.parent.mkdir(exist_ok=True)
        shutil.copy2(source,target)
        if file_hash(target)!=digest or file_hash(source)!=digest:raise ValueError('复制期间原参数工程发生变化，请重试。')
        entries[voice]={'file':target.relative_to(job).as_posix(),'sha256':file_hash(target),'track_index':row['track_index']}
    if entries:
        request['retained_expression']={'source_audio_sha256':data['source_audio_sha256'],'tracks':entries}
        atomic_json(job/'request.json',request)


def selected_track(data,index):
    tracks=[(i,t) for i,t in enumerate(data.get('tracks',[])) if not t.get('mainRef',{}).get('isInstrumental')]
    if type(index) is not int or not 0<=index<len(tracks):raise ValueError('请选择有效的演唱轨。')
    return tracks[index]


RETAINED_CACHE_SCHEMA_VERSION = 2  # Bump when retained-expression compatibility or extraction changes.


def retained_signature(job, request):
    spec = request['retained_expression']
    job = Path(job).resolve()
    if file_hash(job / 'audio/source.wav') != spec['source_audio_sha256']:
        raise ValueError('当前音乐与原参数的来源不同，无法保留参数。')
    for row in spec['tracks'].values():
        path = (job / row['file']).resolve()
        if not path.is_relative_to(job) or file_hash(path) != row['sha256']:
            raise ValueError('待保留的参数工程缺失或已改变，已停止导出。')
    return {'spec': spec, 'adapter': RETAINED_CACHE_SCHEMA_VERSION}


def retain_parameters(target, source, *, track_index=0, source_track_index=0,
                      match_policy='legacy'):
    """Keep an existing performance on a compatible score revision.

    This compatibility wrapper explicitly uses the one-to-one ``legacy``
    tolerance by default for old note-regeneration tasks. Callers that know the
    score has exact note identity can request ``match_policy='exact'``. The
    tuning engine's pure retained route calls :func:`retain_project` directly
    and therefore defaults to exact matching.
    """
    from vwa.formats.project_io import project_data
    target,source=Path(target).resolve(),Path(source).resolve()
    if target==source:raise ValueError('请选择两个不同的工程文件。')
    before={str(p):file_hash(p) for p in (target,source)}
    data,prior=project_data(target),project_data(source)
    output,report=retain_project(data,prior,track_index=track_index,
        source_track_index=source_track_index,match_policy=match_policy)
    if any(file_hash(Path(p))!=h for p,h in before.items()):
        raise ValueError('工程发生了变化，请重新打开后再试。')
    atomic_json(target,output)
    written=project_data(target)['tracks'][report['target_track_index']]['mainGroup']['parameters']
    expected=output['tracks'][report['target_track_index']]['mainGroup']['parameters']
    if any(written.get(name)!=value for name,value in expected.items() if name in report['controls']):
        raise ValueError('演唱参数未能正确保存，请重新打开工程后再试。')
    report['source_sha256']=before[str(source)]
    report['wrapper']={'name':'retain_parameters','match_policy':match_policy}
    return report


def finalize_svp(path, *, step=.005, mode='editable', cancel=lambda:None, generated_channels=None):
    """Validate actual serialized output and commit expression changes atomically."""
    import json
    import os
    import tempfile
    from pathlib import Path
    from vwa.app.common import native_path
    path=Path(path);raw=path.read_bytes()
    data=json.loads(raw.removesuffix(b'\x00').decode('utf-8-sig'))
    report=finalize_expression(data,step=step,mode=mode,cancel=cancel,generated_channels=generated_channels)
    changed=report['status']=='editable' or any(c['added_points'] for row in report['tracks'] for c in row['controls'].values())
    report['changed']=changed
    if not changed:return report
    payload=json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
    if json.loads(payload)!=data:raise ValueError('曲线未能正确保存，请重新打开工程后再试。')
    if raw.endswith(b'\x00'):payload+=b'\x00'
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(dir=native_path(path.parent),prefix=path.name+'.',suffix='.pending',delete=False) as stream:
            temporary=stream.name;stream.write(payload);stream.flush();os.fsync(stream.fileno())
        cancel()
        if path.read_bytes()!=raw:raise ValueError('保存曲线前工程发生了变化，请重新打开后再试。')
        from vwa.app.vwa_io import replace_file
        replace_file(temporary, path); temporary=None
    finally:
        if temporary:Path(temporary).unlink(missing_ok=True)
    return report
