"""Pure adapter transforms, cancellation, equivalence and retained SVP files."""
import unittest
import copy
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

APP=Path(__file__).resolve().parents[1]
import numpy as np
import soundfile as sf
from vwa.tuning import tuning_expression_helpers
from vwa.tuning import vocal_expression
from vwa.tuning.tuning_expression_helpers import retain_parameters
from vwa.tuning.tuning_expression_helpers import retain_project
from vwa.tuning.vocal_expression import SV_QUARTER as Q


def raises(kind,function,*args,**kwargs):
    try:function(*args,**kwargs)
    except kind:return
    raise AssertionError('Expected '+kind.__name__)


def stop(*args,**kwargs):
    raise InterruptedError('cancelled')


class TuningTransformsTests(unittest.TestCase):
    def test_adapter_cancellation_equivalence_and_retention(self):
        _real_json_dumps=json.dumps
        def serialized(data,suffix=False):
            return _real_json_dumps(data,ensure_ascii=False,separators=(',',':')).encode('utf-8')+(b'\x00' if suffix else b'')


        def reject_project_serialization(*args,**kwargs):
            if kwargs.get('ensure_ascii') is False:raise AssertionError('pure API serialized its project')
            return _real_json_dumps(*args,**kwargs)


        def reference_project():
            note={'onset':0,'duration':8*Q,'pitch':60,'lyrics':'ah','attributes':{'voiceColor':7}}
            lead={'name':'Lead','renderEnabled':True,
                'mainRef':{'blickOffset':0,'database':{'name':'Reference Bank'},'voice':{'keep':'lead'}},
                'mainGroup':{'notes':[note],'parameters':{
                    'pitchDelta':{'mode':'linear','points':[0,0,4*Q,18,8*Q,0]},
                    'vibratoEnv':{'mode':'linear','points':[0,.2,8*Q,.7]}}}}
            instrumental={'name':'Piano','mainRef':{'isInstrumental':True,'audio':{'filename':'piano.wav'}}}
            return {'version':153,'time':{'tempo':[{'position':0,'bpm':120}],
                'meter':[{'index':0,'numerator':4,'denominator':4}]},'tracks':[lead,instrumental]}


        def retained_project(*,source=False):
            note={'onset':0,'duration':4*Q,'pitch':62,'lyrics':'la'}
            if source:note['attributes']={'paramTension':.35,'paramGender':.2,'keepNote':4}
            voice={'paramLoudness':.1,'paramTension':.25,'keepVoice':'source' if source else 'target'}
            curves={'pitchDelta':{'mode':'linear','points':[0,0,4*Q,9]},
                'loudness':{'mode':'linear','points':[0,.5,4*Q,.9]},
                'tension':{'mode':'linear','points':[0,-.3,4*Q,-.1]}}
            if not source:
                curves['gender']={'mode':'linear','points':[0,.2,4*Q,.4]}
            track={'name':'Lead','renderEnabled':True,
                'mainRef':{'blickOffset':0,'database':{'name':'Retained Bank','language':'japanese'},'voice':voice},
                'mainGroup':{'notes':[note],'parameters':curves}}
            instrumental={'name':'Piano','mainRef':{'isInstrumental':True,'audio':{'filename':'piano.wav'}}}
            return {'version':153,'time':{'tempo':[{'position':0,'bpm':120}],
                'meter':[{'index':0,'numerator':4,'denominator':4}]},'tracks':[instrumental,track]}


        temp_root=Path(os.environ.get('BVWA_TEST_TEMP',APP/'work/temp'))
        temp_root.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='bvwa-tuning-transforms-',dir=temp_root, ignore_cleanup_errors=True) as folder:
            root=Path(folder)
            rate=24000
            seconds=5
            times=np.arange(rate*seconds)/rate
            level=np.full(len(times),-100.)
            for start,end,low,high in ((.15,.95,-28.,-17.),(1.15,1.95,-19.,-10.),(2.15,2.95,-27.,-13.),(3.15,3.95,-22.,-11.)):
                active=(times>=start)&(times<end)
                level[active]=np.linspace(low,high,int(active.sum()))
            wave=(10**(level/20)*np.sin(times*2*np.pi*220)).astype('float32')
            source=root/'reference.wav'
            sf.write(source,wave,rate,subtype='FLOAT')

            # Real sine-wave energy frames exercise the production loudness analyser;
            project=reference_project()
            untouched=copy.deepcopy(project)
            sources=[{'voice':'lead','path':source}]
            with patch('vwa.tuning.tuning_expression_helpers.finalize_expression',side_effect=AssertionError('deferred finalizer ran')), \
                 patch.object(vocal_expression.json,'dumps',side_effect=AssertionError('pure API serialized')):
                transformed,report=vocal_expression.apply_project(project,sources,density_mode='dense',finalize=False)
            assert project==untouched and transformed is not project
            assert report['deferred']==['expression_density']
            assert report['expression_density']['status']=='deferred'
            assert report['tracks'][0]['parameter_status']['loudness']['status']=='applied'
            assert report['tracks'][0]['parameter_status']['loudness']['has_variation']
            assert report['tracks'][0]['samples_preserved']
            assert transformed['time']==project['time']
            assert transformed['tracks'][0]['mainGroup']['notes']==project['tracks'][0]['mainGroup']['notes']
            assert transformed['tracks'][0]['mainGroup']['parameters']['pitchDelta']==project['tracks'][0]['mainGroup']['parameters']['pitchDelta']
            assert transformed['tracks'][0]['mainGroup']['parameters']['vibratoEnv']==project['tracks'][0]['mainGroup']['parameters']['vibratoEnv']
            assert transformed['tracks'][1]==project['tracks'][1]
            assert transformed['tracks'][0]['mainRef']==project['tracks'][0]['mainRef']

            transform_file=root/'reference-transform.svp'
            original_bytes=serialized(project,True)
            transform_file.write_bytes(original_bytes)
            serializations=[]
            def count_dumps(*args,**kwargs):
                if kwargs.get('ensure_ascii') is False:serializations.append(1)
                return _real_json_dumps(*args,**kwargs)
            with patch('vwa.tuning.tuning_expression_helpers.finalize_expression',side_effect=AssertionError('deferred finalizer ran')), \
                 patch.object(vocal_expression.json,'dumps',side_effect=count_dumps):
                wrapped_report=vocal_expression.apply_svp(transform_file,sources,density_mode='dense',finalize=False)
            assert transform_file.read_bytes()==serialized(transformed,True)
            assert len(serializations)==1
            assert wrapped_report==report

            transform_file.write_bytes(original_bytes)
            raises(InterruptedError,vocal_expression.apply_svp,transform_file,sources,.6,stop,
                density_mode='dense',finalize=False)
            assert transform_file.read_bytes()==original_bytes
            raises(InterruptedError,vocal_expression.apply_project,project,sources,.6,stop,
                density_mode='dense',finalize=False)
            assert project==untouched

            # Default wrapper behavior still performs one real final density pass.
            with patch.object(vocal_expression.json,'dumps',side_effect=AssertionError('pure API serialized')):
                finalized,finished=vocal_expression.apply_project(project,sources,density_mode='dense')
            assert finished['deferred']==[] and finished['expression_density']['status']!='deferred'
            transform_file.write_bytes(original_bytes)
            default_report=vocal_expression.apply_svp(transform_file,sources,density_mode='dense')
            assert transform_file.read_bytes()==serialized(finalized,True)
            assert default_report==finished
            assert project==untouched

            # Real .svp files exercise retain_parameters' hash/atomic-I/O wrapper; the
            # target notes deliberately omit attributes so source offsets must setdefault.
            target_project,prior_project=retained_project(),retained_project(source=True)
            target_untouched,prior_untouched=copy.deepcopy(target_project),copy.deepcopy(prior_project)
            retained,retain_report=retain_project(target_project,prior_project)
            assert target_project==target_untouched and prior_project==prior_untouched
            assert retained is not target_project
            assert retain_report['target_track_index']==1 and retain_report['source_track_index']==1
            assert retained['tracks'][0]==target_project['tracks'][0]
            assert retained['tracks'][1]['mainGroup']['notes'][0]['onset']==target_project['tracks'][1]['mainGroup']['notes'][0]['onset']
            assert retained['tracks'][1]['mainGroup']['notes'][0]['pitch']==62
            assert retained['tracks'][1]['mainGroup']['notes'][0]['attributes']=={
                'paramTension':.35,'paramGender':.2}
            assert retained['tracks'][1]['mainRef']['voice']=={
                'keepVoice':'target','paramLoudness':.1,'paramTension':.25}
            assert retained['tracks'][1]['mainGroup']['parameters']['pitchDelta']==prior_project['tracks'][1]['mainGroup']['parameters']['pitchDelta']
            assert retained['tracks'][1]['mainGroup']['parameters']['loudness']==prior_project['tracks'][1]['mainGroup']['parameters']['loudness']
            assert retained['tracks'][1]['mainGroup']['parameters']['gender']==target_project['tracks'][1]['mainGroup']['parameters']['gender']
            assert set(retain_report['controls'])=={'loudness','tension'} and not retain_report['new_fit']
            assert set(retain_report['bias_cleanup']['track_voice_removed'])=={'paramLoudness','paramTension'}
            assert set(retain_report['bias_cleanup']['track_voice_restored'])=={'paramLoudness','paramTension'}
            assert retain_report['bias_cleanup']['note_offsets_removed']==[]
            assert {row['key'] for row in retain_report['bias_cleanup']['note_offsets_restored']}=={
                'paramTension','paramGender'}

            target_file=root/'retained-target.svp'
            prior_file=root/'retained-source.svp'
            target_file.write_bytes(serialized(target_project,True))
            prior_file.write_bytes(serialized(prior_project))
            prior_bytes=prior_file.read_bytes()
            wrapper_retain=retain_parameters(target_file,prior_file)
            assert json.loads(target_file.read_bytes().removesuffix(b'\x00'))==retained
            assert prior_file.read_bytes()==prior_bytes
            assert wrapper_retain['source_sha256'] and wrapper_retain['controls']==retain_report['controls']
            assert wrapper_retain['bias_cleanup']==retain_report['bias_cleanup']

            before_target=target_file.read_bytes()
            def changed_during_retain(*args,**kwargs):
                prior_file.write_bytes(prior_file.read_bytes()+b' ')
                return retained,retain_report
            with patch.object(tuning_expression_helpers,'retain_project',side_effect=changed_during_retain):
                raises(ValueError,retain_parameters,target_file,prior_file)
            assert target_file.read_bytes()==before_target

        print('PASS: real reference loudness, pure/wrapper equivalence, NUL preservation, finalize deferral, cancellation, non-target safety, bias audit and retained real-file fixtures')


if __name__ == '__main__':
    unittest.main()
