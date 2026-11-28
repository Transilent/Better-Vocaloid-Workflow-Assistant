"""User-facing calibration checks and safe preparation; no editor automation."""
import copy
import difflib
import json
import math
import re
from pathlib import Path
from common import atomic_json,file_hash
from tuning_expression_helpers import (
    _infer_pitch, inherit_expression, retain_project, retained_signature, selected_track,
)


def retain_parameters(target, source, *, track_index=0, source_track_index=0,
                      match_policy='legacy'):
    """Keep an existing performance on a compatible score revision.

    This compatibility wrapper explicitly uses the one-to-one ``legacy``
    tolerance by default for old note-regeneration tasks. Callers that know the
    score has exact note identity can request ``match_policy='exact'``. The
    tuning engine's pure retained route calls :func:`retain_project` directly
    and therefore defaults to exact matching.
    """
    from project_io import project_data
    target,source=Path(target).resolve(),Path(source).resolve()
    if target==source:raise ValueError('请为保留参数的新版工程使用不同文件。')
    before={str(p):file_hash(p) for p in (target,source)}
    data,prior=project_data(target),project_data(source)
    output,report=retain_project(data,prior,track_index=track_index,
        source_track_index=source_track_index,match_policy=match_policy)
    if any(file_hash(Path(p))!=h for p,h in before.items()):
        raise ValueError('保留参数期间工程发生变化，请重试。')
    atomic_json(target,output)
    written=project_data(target)['tracks'][report['target_track_index']]['mainGroup']['parameters']
    expected=output['tracks'][report['target_track_index']]['mainGroup']['parameters']
    if any(written.get(name)!=value for name,value in expected.items() if name in report['controls']):
        raise ValueError('演唱参数写入后校验失败。')
    report['source_sha256']=before[str(source)]
    report['wrapper']={'name':'retain_parameters','match_policy':match_policy}
    return report


def register_expression(job, project, voice='lead', track_index=0):
    """Remember the actual parameter-bearing result for subsequent reprocessing."""
    from common import saved_path
    from project_io import project_data
    from expression_calibration import CONTROLS,score_identity
    job,project=Path(job).resolve(),Path(project).resolve()
    if not (job/'request.json').is_file() or not (job/'audio/source.wav').is_file():return False
    project_value=project_data(project)
    _,track=selected_track(project_value,track_index)
    if not any(track.get('mainGroup',{}).get('parameters',{}).get(k,{}).get('points') for k in CONTROLS):return False
    record=job/'expression-result.json'
    data=json.loads(record.read_text(encoding='utf-8')) if record.is_file() else {'schema':1,'tracks':{}}
    data['source_audio_sha256']=file_hash(job/'audio/source.wav')
    data['tracks'][voice]={'project':saved_path(project),'sha256':file_hash(project),'track_index':track_index,
        'score_sha256':score_identity(track,project_value),'database':track.get('mainRef',{}).get('database',{})}
    atomic_json(record,data)
    from task_contract import register
    register(job, [{'path':project,'role':'calibrated_project'}], 'calibration_result', parents=('audio','midi'))
    return True


def lyric_review(data,index,reference):
    """Locate text differences; never invent note timings or new lyrics."""
    from common import clean_lyrics
    from vocal_expression import TempoMap
    _,track=selected_track(data,index);clock=TempoMap(data['time']['tempo'])
    wanted=clean_lyrics(reference);tokens=[];owners=[];offset=track.get('mainRef',{}).get('blickOffset',0)
    for note in track.get('mainGroup',{}).get('notes',[]):
        text=clean_lyrics(note.get('lyrics',''))
        if text in ('','-','+','_'):continue
        for char in text:tokens.append(char);owners.append(note)
    actual=''.join(tokens)
    if not wanted:return {'status':'no_reference','candidates':[]}
    # Comparing Chinese text with Japanese romaji or Chinese pinyin creates
    # false omissions. Restrict this first review to matching Hanzi scripts.
    han=lambda text:len(re.findall(r'[\u3400-\u9fff]',text))/max(1,len(text))
    if han(wanted)<.8 or han(actual)<.8:return {'status':'different_script','candidates':[]}
    candidates=[]
    for kind,a,b,c,d in difflib.SequenceMatcher(None,wanted,actual,autojunk=False).get_opcodes():
        if kind=='equal':continue
        before=owners[c-1] if c else None;after=owners[d] if d<len(owners) else None
        start=clock.to_seconds((before['onset']+before['duration'] if before else 0)+offset)
        end=clock.to_seconds(after['onset']+offset) if after else start
        candidates.append({'kind':kind,'expected':wanted[a:b],'actual':actual[c:d],
                           'start':round(start,3),'end':round(max(start,end),3)})
    return {'status':'review' if candidates else 'matched','reference_characters':len(wanted),
            'recognized_characters':len(actual),'candidates':candidates}


def inspect_inputs(project,reference,*,track_index=0,job=None,voice='lead',reference_lyrics=None):
    from project_io import project_data
    from vocal_expression import TempoMap
    from pitch_accuracy import audit_svp_pitch
    import soundfile as sf
    issues=[];result={'issues':issues,'ready':False,'bank':'','lyrics':{'status':'no_reference','candidates':[]}}
    try:
        data=project_data(project);_,track=selected_track(data,track_index)
        notes=track.get('mainGroup',{}).get('notes',[])
        if not notes:raise ValueError('所选轨道没有音符，请选择包含演唱音符的轨道。')
        if track.get('mainRef',{}).get('mute') is True:
            raise ValueError('所选音符组已静音。请在 SV 中解除静音并保存，再准备校准。')
        if track.get('groups'):raise ValueError('所选轨道包含引用音符组，请先在 SV 中合并到主音符组并保存副本。')
        result['bank']=track.get('mainRef',{}).get('database',{}).get('name','')
        if not result['bank']:
            issues.append({'code':'bank_missing','level':'error','message':'尚未指定声库：可从已指定声库的 SVP 读取设置，或在 SV 中选择声库并保存。'})
        clock=TempoMap(data['time']['tempo']);offset=track.get('mainRef',{}).get('blickOffset',0)
        end=max(clock.to_seconds(n['onset']+n['duration']+offset) for n in notes)
        info=sf.info(str(reference))
        if info.channels not in (1,2) or info.samplerate<8000 or info.duration<end-.1:
            raise ValueError(f'参考演唱需为普通单／双声道，从零秒覆盖至 {end:.2f} 秒；当前长度 {info.duration:.2f} 秒。')
        result.update(notes=len(notes),minimum_duration=end,pitch=audit_svp_pitch(track))
        if result['pitch']['status'] in ('invalid','suspicious'):
            issues.append({'code':'pitch_quality','level':'error' if result['pitch']['status']=='invalid' else 'warning',
                'message':'音高数据异常或疑似缺少连续变化。可以只重建音高，保留现有音符与歌词，并另存工程。'})
        elif result['pitch']['status']=='absent':
            issues.append({'code':'pitch_absent','level':'warning','message':'此工程未包含音高曲线。需要参考演唱的连续音高时，可先重建音高；也可保留当前乐谱。'})
        if reference_lyrics is None and job:
            request=json.loads((Path(job)/'request.json').read_text(encoding='utf-8'))
            expected=(Path(job)/'audio'/(voice+'.wav')).resolve()
            if Path(reference).resolve()==expected:
                reference_lyrics=request.get('backing_lyrics','') if voice=='backing' else request.get('lyrics','')
        result['lyrics']=lyric_review(data,track_index,reference_lyrics or '')
        if result['lyrics']['candidates']:
            issues.append({'code':'lyrics_review','level':'warning','message':'参考歌词与乐谱文字存在差异，请按下方时间范围试听、修正。程序不会按字数硬塞音符。'})
        result['ready']=not any(i['level']=='error' for i in issues)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError) as error:
        issues.append({'code':'input_invalid','level':'error','message':str(error)})
    return result


def prepare_copy(project,reference,destination,*,track_index=0,template=None,repair_pitch=False,
                 language=None,cancel=lambda:None,progress=lambda text:None):
    """Prepare a separate score without copying another song's curves or notes."""
    from project_io import project_data
    project,reference,destination=Path(project).resolve(),Path(reference).resolve(),Path(destination).resolve()
    if destination.exists():raise FileExistsError('准备目录已存在，请换用新的目录。')
    originals={str(project):file_hash(project),str(reference):file_hash(reference)}
    data=project_data(project);_,track=selected_track(data,track_index)
    if not track.get('mainGroup',{}).get('notes') or track.get('groups'):raise ValueError('请选择主音符组中有音符的演唱轨。')
    if language not in (None,'zh','ja'):raise ValueError('校准语言请选择中文或日语。')
    if template:
        template=Path(template).resolve();originals[str(template)]=file_hash(template)
        settings=next((t.get('mainRef',{}) for t in project_data(template).get('tracks',[])
                       if not t.get('mainRef',{}).get('isInstrumental') and t.get('mainRef',{}).get('database',{}).get('name')),None)
        if settings is None:raise ValueError('所选声库设置工程没有已指定声库的演唱轨，请先在 SV 中设置并保存。')
        ref=track.setdefault('mainRef',{});old_database=ref.get('database',{})
        ref['database']=copy.deepcopy(settings['database'])
        voice=ref.setdefault('voice',{})
        for key,value in settings.get('voice',{}).items():
            if not key.startswith(('tF0','dF0','pF0','fF0','param')):voice[key]=copy.deepcopy(value)
        if language:ref['database'].update(languageOverride='japanese' if language=='ja' else 'mandarin',
                                           phonesetOverride='romaji' if language=='ja' else 'xsampa')
        else:
            for key in ('languageOverride','phonesetOverride'):
                if old_database.get(key):ref['database'][key]=old_database[key]
    cancel();destination.mkdir(parents=True)
    pending=destination/'pitch.pending.svp';source=destination/'input.pending.svp'
    try:
        if repair_pitch:
            from pitch_accuracy import absolute_curve,clear_explicit_pitch_scaffolding
            from calibration_refinement import dense_points
            from vocal_expression import TempoMap,automation
            from project_io import library
            import os
            result=_infer_pitch(reference,cancel,progress);cancel()
            single=copy.deepcopy(data);single['tracks']=[copy.deepcopy(track)]
            atomic_json(source,single)
            old_env={k:os.environ.get(k) for k in ('APPDATA','LOCALAPPDATA')}
            try:
                converters,_,SingingTrack,_=library()
                model=converters['svp'].load(source,{'import_pitch':False,'import_instrumental_track':False})
                vocals=[t for t in model.track_list if isinstance(t,SingingTrack)]
                if len(vocals)!=1:raise ValueError('音高重建需要单一主音符组。')
                measurement=absolute_curve(vocals[0],model,result)
                if measurement['points']<3:raise ValueError('没有足够可靠的连续音高；原工程已保留，请检查参考演唱。')
                progress('重建连续音高：写入并检查工程…');cancel()
                converters['svp'].dump(pending,model,{'down_sample':0})
                points=project_data(pending)['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points']
            finally:
                for key,value in old_env.items():
                    if value is None:os.environ.pop(key,None)
                    else:os.environ[key]=value
            clock=TempoMap(data['time']['tempo']);offset=track.get('mainRef',{}).get('blickOffset',0)
            clear_explicit_pitch_scaffolding(track['mainGroup'])
            track['mainGroup'].setdefault('parameters',{})['pitchDelta']=automation(
                dense_points([(clock.to_seconds(pos),value) for pos,value in zip(points[::2],points[1::2])],cancel=cancel),clock,offset)
            track.setdefault('mainRef',{}).pop('systemPitchDelta',None)
            for key in ('tF0Left','tF0Right','dF0Left','dF0Right'):track['mainRef'].setdefault('voice',{})[key]=0.
            for note in track['mainGroup']['notes']:
                note['instantMode']=False;note.setdefault('attributes',{})['dF0Vbr']=0.
        # Media references are relative to the original file, never its copy.
        for part in data.get('tracks',[]):
            for ref in [part.get('mainRef',{}),*part.get('groups',[])]:
                audio=ref.get('audio')
                if isinstance(audio,dict) and audio.get('filename') and not Path(audio['filename']).is_absolute():
                    audio['filename']=str((project.parent/audio['filename']).resolve())
        cancel()
        if any(file_hash(p)!=digest for p,digest in originals.items()):raise ValueError('准备期间输入发生变化，请重新检查。')
        output=destination/'prepared.svp';atomic_json(output,data)
        report={'project':str(output),'source':str(project),'repair_pitch':repair_pitch,'template':str(template) if template else None,
                'track_index':track_index,'source_hashes':originals,'sha256':file_hash(output)}
        atomic_json(destination/'preparation.json',report);return report
    finally:
        pending.unlink(missing_ok=True);source.unlink(missing_ok=True)


def read_session(path):
    from common import native_path
    from expression_calibration import CONTROLS
    path=Path(path).resolve();spec=json.loads(Path(native_path(path)).read_text(encoding='utf-8-sig'))
    if (not isinstance(spec,dict) or spec.get('schema')!=1 or spec.get('voice') not in ('lead','backing','vocals')
            or not isinstance(spec.get('outputs'),dict) or set(spec['outputs'])!={'neutral',*CONTROLS}
            or any(not isinstance(v,str) or not v.startswith(('VWA_', 'BVWA_')) or any(c in v for c in '/\\:') for v in spec['outputs'].values())
            or len(set(spec['outputs'].values()))!=7 or type(spec.get('track_index')) is not int
            or type(spec.get('minimum_duration')) not in (float,int) or not math.isfinite(spec['minimum_duration'])
            or spec['minimum_duration']<=0 or type(spec.get('strength')) not in (float,int)
            or not math.isfinite(spec['strength']) or not 0<spec['strength']<=1):
        raise ValueError('自动校准会话无效。')
    for key in ('project','reference','project_sha256','reference_sha256','score_sha256','render_folder'):
        if not isinstance(spec.get(key),str) or not spec[key]:raise ValueError('自动校准会话缺少输入记录。')
    if spec.get('render_channel_mode','standard') not in ('standard','sv-extra','sv-isolated'):
        raise ValueError('校准会话中的气声输出方式无效。')
    return spec


def neutral_project(session,original):
    """Create a neutral comparison with matching notes, pitch, voice and media."""
    from expression_calibration import CONTROLS,_clear_control_offsets
    root=Path(session).resolve().parent;spec=read_session(session)
    receipt=root/'neutral-receipt.json'
    try:
        saved=json.loads(receipt.read_text(encoding='utf-8'));path=root/saved['file']
        if path.parent==root and path.suffix.lower()=='.svp' and saved['source_sha256']==spec['project_sha256'] and file_hash(path)==saved['sha256']:return path
    except (OSError,ValueError,KeyError):pass
    data=copy.deepcopy(original);track=data['tracks'][spec['track_index']];_clear_control_offsets(track)
    for name in CONTROLS:track['mainGroup'].setdefault('parameters',{}).pop(name,None)
    path=root/'neutral-baseline.svp'
    if path.exists():
        import uuid
        path=root/('neutral-baseline-'+uuid.uuid4().hex[:10]+'.svp')
    atomic_json(path,data);atomic_json(receipt,{'file':path.name,'sha256':file_hash(path),'source_sha256':spec['project_sha256']})
    return path


def latest_result(session):
    """Read the last generated result, including dated refits and older sessions."""
    root=Path(session).resolve().parent
    reports=list(root.glob('*.fit-report.json'))+[root/'fit-report.json']
    for path in sorted((p for p in reports if p.is_file()),key=lambda p:p.stat().st_mtime_ns,reverse=True):
        try:
            data=json.loads(path.read_text(encoding='utf-8'));output=Path(data['output']).resolve()
            if output.parent==root and output.suffix.lower()=='.svp' and output.is_file():
                if data.get('neutral'):
                    neutral=Path(data['neutral']).resolve()
                    if neutral.parent!=root or neutral.suffix.lower()!='.svp' or not neutral.is_file():data.pop('neutral',None)
                return data
        except (OSError,ValueError,KeyError,TypeError):continue
    path=root/'calibrated.svp'
    return {'output':str(path)} if path.is_file() else None


def recovery_hint(message):
    if '声道' in message or '气声' in message:return '选择与 SV 相同的气声输出方式，再点“继续等待并拟合”，已有 WAV 可以复用。'
    if '过短' in message or '长度' in message:return '从零秒重新导出七条完整试音到同一目录，保持统一终点，再继续。'
    if '多份' in message or '重复' in message:return '打开导出目录，移走重复试音；保留每种参数一份，然后继续。'
    if '已改变' in message or '已变化' in message:return '工程或参考演唱已修改。点击“重新准备试音”，为新乐谱另建会话。'
    if '超时' in message:return '会话已保留。完成 SV 分轨导出后可以直接继续，不需要重做下载或分离。'
    return '检查输入与导出目录后重试；原工程和已经生成的文件会保留。'
