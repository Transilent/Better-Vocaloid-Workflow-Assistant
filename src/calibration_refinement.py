"""Detailed expression curves and optional conservative performance transfer."""
import math
from tuning_expression_helpers import (
    _curve_points, _serialized_position, density_settings, finalize_expression, neutral_values,
)

_NEUTRAL = neutral_values()

VERSION=2
FEATURE_WEIGHTS=(1.,.9,.35,.65,.55,.45,.35,.30,.25,.20,.15,.15)
CONTROL_PENALTIES={'loudness':1.,'tension':1.3,'breathiness':2.8,'voicing':3.,'gender':7.,'toneShift':8.}


def finalize_svp(path, *, step=.005, mode='dense', cancel=lambda:None):
    """Validate actual serialized output and commit expression changes atomically."""
    import json
    import os
    import tempfile
    from pathlib import Path
    from common import native_path
    path=Path(path);raw=path.read_bytes()
    data=json.loads(raw.removesuffix(b'\x00').decode('utf-8-sig'))
    report=finalize_expression(data,step=step,mode=mode,cancel=cancel)
    changed=any(c['added_points'] for row in report['tracks'] for c in row['controls'].values())
    report['changed']=changed
    if not changed:return report
    payload=json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
    if json.loads(payload)!=data:raise ValueError('参数曲线保存后校验失败。')
    if raw.endswith(b'\x00'):payload+=b'\x00'
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(dir=native_path(path.parent),prefix=path.name+'.',suffix='.pending',delete=False) as stream:
            temporary=stream.name;stream.write(payload);stream.flush();os.fsync(stream.fileno())
        cancel()
        if path.read_bytes()!=raw:raise ValueError('加密参数曲线时工程已改变，请重试。')
        os.replace(temporary,native_path(path));temporary=None
    finally:
        if temporary:Path(temporary).unlink(missing_ok=True)
    return report


def dense_points(points,*,step=.005,neutral=0.,cancel=lambda:None):
    """Densify a measured contour without reducing its knot amplitudes.

    Shape-preserving cubic interpolation adds continuity, not new measurements.
    Every existing knot is retained; only interiors of neutral plateaus are omitted.
    """
    import numpy as np
    from scipy.interpolate import PchipInterpolator
    data=np.asarray(points,float)
    if (data.ndim!=2 or data.shape[1]!=2 or len(data)<2 or not np.isfinite(data).all()
            or not np.all(np.diff(data[:,0])>0) or type(step) not in (int,float)
            or not math.isfinite(step) or not .001<=step<=.02 or not math.isfinite(neutral)):
        raise ValueError('加密曲线的时间、数值或采样间隔无效。')
    cancel()
    start,end=data[0,0],data[-1,0]
    if (end-start)/step>2_000_000:raise ValueError('曲线过长，请分段处理。')
    regular=np.arange(math.ceil(start/step),math.floor(end/step)+1)*step
    # Avoid nearly duplicate float timestamps while retaining original knots.
    regular=regular[(regular>start+1e-9)&(regular<end-1e-9)]
    indices=np.searchsorted(data[:,0],regular)
    distance=np.minimum(abs(regular-data[np.maximum(indices-1,0),0]),abs(regular-data[np.minimum(indices,len(data)-1),0]))
    x=np.sort(np.r_[data[:,0],regular[distance>1e-9]])
    y=PchipInterpolator(data[:,0],data[:,1])(x)
    # Set original measurements exactly, including their floating point values.
    y[np.searchsorted(x,data[:,0])]=data[:,1]
    keep=np.ones(len(x),bool)
    zero=y==neutral
    if len(x)>2:keep[1:-1]=~(zero[:-2]&zero[1:-1]&zero[2:])
    cancel()
    return list(zip(x[keep].tolist(),y[keep].tolist()))


def detail_curves(curves,times,active,notes,reference,*,cancel=lambda:None):
    """Keep the original fit and bridge only short audible analysis dropouts."""
    import numpy as np
    times=np.asarray(times,float);active=np.asarray(active,bool);reference=np.asarray(reference,float)
    if (times.ndim!=1 or len(times)<2 or active.shape!=times.shape or not np.isfinite(times).all()
            or not np.all(np.diff(times)>0) or reference.ndim!=2 or reference.shape[0]!=len(times)
            or reference.shape[1]<4 or not np.isfinite(reference).all()):
        raise ValueError('细节曲线的时间或特征无效。')
    inside=np.zeros(len(times),bool)
    for start,end,pitch in notes:inside|=(times>=start)&(times<end)
    observed=active&inside;support=observed.copy();hop=float(np.median(np.diff(times)));bridges=0
    edges=np.diff(np.r_[False,~support,False].astype(int))
    for left,right in zip(np.where(edges==1)[0],np.where(edges==-1)[0]):
        if (left==0 or right==len(times) or (right-left)*hop>.080001 or not inside[left:right].all()
                or not observed[left-1] or not observed[right]):continue
        floor=min(reference[left-1,0],reference[right,0])-9.
        if (reference[left:right,0]>=floor).all() and (reference[left:right,3]>=.5).all():
            support[left:right]=True;bridges+=1
    output={}
    for name,values in curves.items():
        cancel();neutral=1. if name=='voicing' else 0.
        values=np.asarray(values,float)
        if values.shape!=times.shape or not np.isfinite(values).all():raise ValueError('细节曲线包含无效数值。')
        result=np.where(observed,values,neutral)
        missing=support&~observed
        if missing.any():result[missing]=np.interp(times[missing],times[observed],values[observed])
        output[name]=result
    return output,support,{'version':2,'strategy':'detailed','input_hop_seconds':hop,'output_step_seconds':.005,
        'interpolation':'shape_preserving_cubic','original_supported_values_preserved':True,
        'bridged_gaps':bridges,'bridged_seconds':round(float(np.count_nonzero(support&~observed))*hop,4),
        'perceptual_improvement_verified':False}


def refine_curves(curves,times,active,notes,reference,baseline,strength,*,cancel=lambda:None):
    """Note-aware continuity, noise/voicing guards and slow small identity moves.

    These are perceptual safeguards, not evidence that a rerender sounds better.
    No pitch or note positions are modified.
    """
    import numpy as np
    from scipy.ndimage import median_filter,uniform_filter1d
    times=np.asarray(times,float);active=np.asarray(active,bool)
    reference,baseline=np.asarray(reference,float),np.asarray(baseline,float)
    if (times.ndim!=1 or len(times)<2 or active.shape!=times.shape or not np.isfinite(times).all() or not np.all(np.diff(times)>0)
            or reference.ndim!=2 or reference.shape!=baseline.shape or reference.shape[0]!=len(times) or reference.shape[1]<4
            or not np.isfinite(reference).all() or not np.isfinite(baseline).all()
            or type(strength) not in (int,float) or not math.isfinite(strength) or not 0<=strength<=1):
        raise ValueError('参数稳定化的时间、特征或强度无效。')
    hop=float(np.median(np.diff(times)))
    ids=np.full(len(times),-1);long=np.zeros(len(times),bool);body=np.zeros(len(times),bool)
    for index,(start,end,pitch) in enumerate(notes):
        if not all(math.isfinite(float(v)) for v in (start,end,pitch)) or end<=start:raise ValueError('稳定化音符无效。')
        selected=(times>=start)&(times<end);ids[selected]=index
        margin=min(.06,(end-start)*.2);body|=(times>=start+margin)&(times<end-margin)
        if end-start>=.5:long|=selected
    inside=ids>=0;observed=active&inside;support=observed.copy();bridges=0
    edges=np.diff(np.r_[False,~support,False].astype(int))
    for left,right in zip(np.where(edges==1)[0],np.where(edges==-1)[0]):
        if (left==0 or right==len(times) or (right-left)*hop>.081 or not inside[left:right].all()
                or not observed[left-1] or not observed[right]):continue
        # Bridge a short analysis dropout within continuous written singing,
        # provided the reference stays audible and substantially periodic.
        floor=min(reference[left-1,0],reference[right,0])-9.
        if (reference[left:right,0]>=floor).all() and (reference[left:right,3]>=.5).all():
            support[left:right]=True;bridges+=1
    def window(seconds):return max(1,round(seconds/hop)//2*2+1)
    transitions=np.diff(np.r_[False,support,False].astype(int))
    runs=list(zip(np.where(transitions==1)[0],np.where(transitions==-1)[0]))
    output={};statistics={}
    # Limits are actual SV units at strength=1. Identity controls are kept
    # substantially smaller than a probe step, even at the highest strength.
    limits={'loudness':(-3.,3.),'tension':(-.105,.255),'breathiness':(-.15,.075),
            'voicing':(-.06,0.),'gender':(-.05,.05),'toneShift':(-40.,40.)}
    rates={'loudness':18.,'tension':1.4,'breathiness':.8,'voicing':.45,'gender':.10,'toneShift':70.}
    identity=('gender','toneShift')
    def bound_slew(delta,name,*,fade=False):
        max_step=rates[name]*strength*hop
        for left,right in runs:
            block=delta[left:right].copy()
            if fade:
                count=min(window(.08),len(block)//2)
                if count>1:
                    block[:count]*=np.linspace(0,1,count);block[-count:]*=np.linspace(1,0,count)
            # Anchor to neutral outside a run, including both endpoints.
            envelope=np.minimum(np.arange(1,len(block)+1),np.arange(len(block),0,-1))*max_step
            block=np.clip(block,-envelope,envelope)
            for i in range(1,len(block)):block[i]=np.clip(block[i],block[i-1]-max_step,block[i-1]+max_step)
            for i in range(len(block)-2,-1,-1):block[i]=np.clip(block[i],block[i+1]-max_step,block[i+1]+max_step)
            delta[left:right]=block
        delta[~support]=0
        return delta
    for name,values in curves.items():
        cancel()
        if name not in limits:raise ValueError('不支持的稳定化参数。')
        neutral=_NEUTRAL[name]
        original=np.asarray(values,float)-neutral
        if original.shape!=times.shape or not np.isfinite(original).all():raise ValueError('参数曲线含无效数值。')
        delta=original.copy();delta[~observed]=0
        for left,right in runs:
            seen=np.flatnonzero(observed[left:right])+left
            if not len(seen):continue
            block=np.interp(times[left:right],times[seen],original[seen])
            if name in identity:
                # Constant within a note body, with slow transitions between
                # notes. This cannot chase consonants or a vibrato cycle.
                for note_id in np.unique(ids[left:right]):
                    local=ids[left:right]==note_id;reliable=local&observed[left:right]&body[left:right]
                    if reliable.any():block[local]=np.median(block[reliable])
                filtered=uniform_filter1d(median_filter(block,size=window(.18),mode='nearest'),size=window(.45),mode='nearest')*.3
            else:
                fast=.10 if name=='loudness' else .14
                slow=.22 if name=='loudness' else .34
                quick=uniform_filter1d(median_filter(block,size=window(.04),mode='nearest'),size=window(fast),mode='nearest')
                held=uniform_filter1d(median_filter(block,size=window(.10),mode='nearest'),size=window(slow),mode='nearest')
                weight=uniform_filter1d(long[left:right].astype(float),size=window(.08),mode='nearest')
                filtered=quick*(1-weight)+held*weight
            delta[left:right]=filtered
        lower,upper=limits[name];delta=np.clip(delta,lower*strength,upper*strength)
        if name=='breathiness':
            # A hissier reference alone does not justify synthetic aspiration.
            # Require a voiced note body and a sustained joint noise/periodicity
            # cue; unvoiced consonants retain their engine articulation.
            evidence=(reference[:,2]-baseline[:,2]>1.5)&(baseline[:,3]-reference[:,3]>.015)
            evidence&=observed&body&(reference[:,3]>=.70)
            accepted=np.zeros(len(times),bool)
            changes=np.diff(np.r_[False,evidence,False].astype(int))
            for left,right in zip(np.where(changes==1)[0],np.where(changes==-1)[0]):
                if (right-left)*hop>=.10:accepted[left:right]=True
            gate=np.zeros(len(times))
            for left,right in runs:
                gate[left:right]=uniform_filter1d(accepted[left:right].astype(float),size=window(.08),mode='nearest')
            delta=np.where(delta>0,delta*gate,delta)
        if name=='voicing':delta=np.maximum(delta,np.where(long,-.035,-.06)*strength)
        if name=='tension':delta=np.maximum(delta,np.where(long,-.065,-.105)*strength)
        delta=bound_slew(delta,name,fade=True)
        output[name]=neutral+delta
    def meaningful(name,delta):
        threshold=.05 if name=='loudness' else 1. if name=='toneShift' else .004
        edges=np.diff(np.r_[False,abs(delta)>threshold,False].astype(int))
        lengths=np.where(edges==-1)[0]-np.where(edges==1)[0]
        return lengths.max(initial=0)>=3
    if 'voicing' in output and 'breathiness' in output and meaningful('breathiness',output['breathiness']):
        breath=np.maximum(output['breathiness'],0)/max(.075*strength,1e-9)
        neutral=_NEUTRAL['voicing']
        output['voicing']=neutral+bound_slew(-(neutral-output['voicing'])*(1-.75*np.clip(breath,0,1)),'voicing')
    omitted=[]
    for name,values in list(output.items()):
        neutral=_NEUTRAL[name];delta=values-neutral
        original=np.asarray(curves[name],float)-neutral
        if not meaningful(name,delta):
            omitted.append(name);del output[name];delta=np.zeros_like(delta)
        statistics[name]={'total_variation_before':round(float(np.abs(np.diff(original)).sum()),6),
                          'total_variation_after':round(float(np.abs(np.diff(delta)).sum()),6),
                          'max_abs_before':float(np.max(abs(original),initial=0)),
                          'max_abs_after':float(np.max(abs(delta),initial=0))}
    return output,support,{'version':VERSION,'strategy':'preserve','controls':statistics,
        'omitted_neutral_controls':omitted,
        'bridged_gaps':bridges,'bridged_seconds':round(float(np.count_nonzero(support&~observed))*hop,4),
        'long_note_frames':int(np.count_nonzero(long&support)),
        'scope':'conservative_performance_transfer','perceptual_improvement_verified':False}
