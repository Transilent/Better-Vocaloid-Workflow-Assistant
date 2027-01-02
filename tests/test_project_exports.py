"""Round-trip real pitched USTX/VSQX/SVP files and encode actual audio."""
import unittest
import json
import os
from pathlib import Path
import tempfile
import shutil
from types import SimpleNamespace
from unittest.mock import patch

APP=Path(__file__).resolve().parents[1]
from vwa.app.common import native_path
from vwa.app.v2m_runtime import configure
import numpy as np
import soundfile as sf
from vwa.formats.project_exports import export_job,library,outputs_intact
from vwa.app.common import load_config


class ProjectExportsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ['NUMBA_CACHE_DIR']=native_path(APP/'work/test-numba-cache')
        configure(Path(os.environ.get('VWA_TEST_V2M_ROOT', APP / 'dependencies/vocal2midi2')), pitch_only=True)

    def test_stem_wav_depth_and_shared_headroom(self):
        from vwa.formats.project_exports import audio_signature, export_audio
        from vwa.preparation.artifact_cache import fingerprint

        legacy = fingerprint([1, 'hash', 'wav'])
        self.assertEqual(audio_signature('hash', 'wav', .5), legacy)
        self.assertEqual(audio_signature('hash', 'wav', 1., 'float32'), legacy)
        self.assertNotEqual(audio_signature('hash', 'wav', .5, 'pcm16'),
                            audio_signature('hash', 'wav', .5, 'pcm24'))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            (job / 'audio').mkdir()
            original = {}
            for voice, peak in (('vocals', 2.), ('instrumental', .5)):
                path = job / 'audio' / (voice + '.wav')
                sf.write(path, np.full((4800, 2), peak), 48000, subtype='FLOAT')
                original[path] = path.read_bytes()
            request = dict(voice_mode='single', audio_formats=['wav'], project_formats=[], tools=load_config(False))
            with patch('vwa.app.process_control.run_process', side_effect=AssertionError('Redundant encode')):
                raw = export_audio(job, request)
                self.assertTrue(outputs_intact(job, request))
                self.assertEqual([job / row['file'] for row in raw], list(original))
            for depth, subtype in [('pcm16', 'PCM_16'), ('pcm24', 'PCM_24')]:
                request['wav_bit_depth'] = depth
                self.assertFalse(outputs_intact(job, request))
                rows = export_audio(job, request)
                self.assertTrue(outputs_intact(job, request))
                for row, src, peak in zip(rows, original, (.95, .2375), strict=True):
                    path = job / row['file']
                    self.assertEqual(path, job / 'exports/audio' / src.name)
                    info = sf.info(path)
                    self.assertEqual((info.subtype, info.samplerate, info.frames, info.channels),
                                     (subtype, 48000, 4800, 2))
                    self.assertEqual(row['wav_bit_depth'], depth)
                    self.assertAlmostEqual(row['gain'], .475)
                    self.assertAlmostEqual(float(sf.read(path)[0].max()), peak, delta=.00002)
                    self.assertEqual(src.read_bytes(), original[src])
                with patch('vwa.app.process_control.run_process', side_effect=AssertionError('Cache missed')):
                    self.assertEqual(export_audio(job, request), rows)
            from vwa.state import task_contract as tc
            from vwa.ui.quick_results import _delivery
            (job / 'request.json').write_text(json.dumps({
                'voice_mode': 'single', 'audio_formats': ['wav'], 'wav_bit_depth': 'pcm24',
            }), encoding='utf-8')
            tc.index_stage(job, 'separation', ['audio/vocals.wav', 'audio/instrumental.wav'], replace=True)
            tc.reconcile(job)
            delivered, _ = _delivery(job, 'audio_ready', tc.inspect(job))
            self.assertEqual([Path(r['path']).relative_to(job).as_posix() for r in delivered],
                             ['exports/audio/vocals.wav', 'exports/audio/instrumental.wav'])
            request['wav_bit_depth'] = 'float32'
            self.assertFalse(outputs_intact(job, request))
            self.assertEqual(export_audio(job, request), raw)
            self.assertTrue(outputs_intact(job, request))
            self.assertFalse((job / 'exports/audio/vocals.wav').exists())
            self.assertFalse((job / 'exports/audio/instrumental.wav').exists())

    def test_ccs_lyrics_and_companions_in_both_export_paths(self):
        import xml.etree.ElementTree as ET
        from inference.API.ustx_api import save_ustx
        from vwa.formats.project_convert_service import convert_project_file
        from vwa.formats.project_exports import vsqx_audio_path, vsqx_audio_required
        from vwa.formats.ustx_adapter import read_ustx

        def verify(path, audio):
            xml = ET.parse(path)
            self.assertEqual([n.get('Lyric') for n in xml.findall('.//Note')], list('あなたのひとみわ'))
            self.assertIn(str(audio), [u.get('FilePath') for u in xml.findall('.//Unit')])
            info = sf.info(audio)
            self.assertEqual((info.samplerate, info.channels, info.subtype), (44100, 2, 'PCM_16'))

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            folder = job / 'midi'
            folder.mkdir(parents=True)
            tokens = 'a na ta no hi to mi wa'.split()
            notes = [SimpleNamespace(onset=i+.5, offset=i+1., pitch=60, lyric=t) for i, t in enumerate(tokens)]
            save_ustx(notes, folder / 'vocals.ustx', tempo=120)
            (job / 'audio').mkdir()
            source = job / 'audio/instrumental.wav'
            sf.write(source, np.full(48000, 1.25), 48000, subtype='FLOAT')
            request = dict(voice_mode='single', language='ja', project_formats=['ccs', 'ustx'],
                           audio_formats=[], export_pitch=False, tools=load_config(False))
            self.assertTrue(vsqx_audio_required(job, request))
            export_job(job, request)
            verify(job / 'exports/voices.ccs', vsqx_audio_path(job))
            self.assertTrue(outputs_intact(job, request))
            with patch('vwa.formats.export_receipts.CCS_COMPAT_VERSION', 999):
                self.assertFalse(outputs_intact(job, request))
            ustx = job / 'exports/voices.ustx'
            self.assertEqual([n['lyric'] for n in read_ustx(ustx)['voice_parts'][0]['notes']], tokens)
            result = convert_project_file(ustx, 'ccs', job / 'converted')
            self.assertEqual(result['detectedLanguage'], 'ja')
            verify(result['outputs'][0]['path'], result['companionFiles'][0])
            self.assertEqual(sf.info(source).subtype, 'FLOAT')
            export_job(job, dict(request, language='en', project_formats=['ccs']))
            xml = ET.parse(job / 'exports/voices.ccs')
            self.assertEqual([n.get('Lyric') for n in xml.findall('.//Note')], tokens)

    def test_auto_harmony_exports(self):
        from inference.API.ustx_api import save_ustx
        from vwa.tuning.harmony_native import HOSTS
        from vwa.formats.project_io import read_source

        with tempfile.TemporaryDirectory(dir=APP/'work', ignore_cleanup_errors=True) as temp:
            job = Path(temp)
            for voice, pitch in (('lead', 60), ('backing', 67)):
                folder = job / 'midi' / voice
                folder.mkdir(parents=True)
                notes = [SimpleNamespace(onset=.5, offset=1.4, pitch=pitch, lyric='你'),
                         SimpleNamespace(onset=1.5, offset=2.4, pitch=pitch+2, lyric='好')]
                save_ustx(notes, folder / (voice + '.ustx'), tempo=120)
            request = dict(voice_mode='dual', language='zh', project_formats=[*HOSTS, 'mid'],
                           audio_formats=[], export_pitch=False, include_instrumental=False)
            baseline = {}
            for mode, count in [('none', 0), ('upper_3rd', 1), ('dual_3rd', 2)]:
                request['auto_harmony_mode'] = mode
                report = export_job(job, request)
                for item in report['projects']['outputs']:
                    path = job / item['file']
                    with self.subTest(mode=mode, suffix=path.suffix):
                        if path.suffix == '.mid':
                            self.assertNotIn('auto_harmony_mode', item)
                            self.assertEqual(baseline.setdefault(path, path.read_bytes()), path.read_bytes())
                            continue
                        tracks = read_source(path).score.tracks
                        self.assertEqual(len(tracks), 2 + count)
                        original = [(t.name, [(n.pitch, n.lyric, n.start_tick, n.end_tick) for n in t.notes])
                                    for t in tracks[:2]]
                        self.assertEqual(baseline.setdefault(path, original), original)
                        if count:
                            names = ['Harmony - upper_3rd', 'Harmony - lower_3rd'][:count]
                            self.assertEqual([t.name for t in tracks[2:]], names)
                            self.assertEqual(item['auto_harmony_mode'], mode)
                            self.assertEqual(item['harmony_tracks'], names)
                            self.assertEqual(item['harmony_track_count'], count)
                            self.assertTrue(all(t.notes for t in tracks[2:]))
                            self.assertEqual(item['verified_notes'], sum(len(t.notes) for t in tracks))
                self.assertTrue(outputs_intact(job, request))

    def test_native_formats_audio_and_parameters(self):
        from inference.API.ustx_api import save_ustx
        from inference.API.rmvpe_api import RmvpeResult
        with tempfile.TemporaryDirectory(dir=APP/'work',prefix='project-formats-', ignore_cleanup_errors=True) as temp:
            job=Path(temp)
            (job/'audio').mkdir()
            wave=(.2*np.sin(np.arange(44100*3)*2*np.pi*440/44100)).astype('float32')
            for voice in ('lead','backing','instrumental'):
                sf.write(job/'audio'/(voice+'.wav'),wave,44100,subtype='PCM_16')
            for voice,base in (('lead',60),('backing',64)):
                out=job/'midi'/voice
                out.mkdir(parents=True)
                notes=[SimpleNamespace(onset=.5,offset=1.4,pitch=base,lyric='你'),
                       SimpleNamespace(onset=1.5,offset=2.4,pitch=base+2,lyric='好')]
                pitch=np.zeros(300,dtype='float32')
                pitch[50:140]=base+.3*np.sin(np.arange(90)*.3)
                pitch[150:240]=base+2+.3*np.sin(np.arange(90)*.3)
                rmvpe=RmvpeResult(.01,pitch,pitch>0)
                save_ustx(notes,out/(voice+'.ustx'),tempo=120,rmvpe_result=rmvpe)
            request={'voice_mode':'dual','language':'zh','project_formats':['ustx','vsqx','svp'],
                     'audio_formats':['wav','flac','mp3','ogg'],'export_pitch':True,'tools':load_config(False)}
            starting_directory=Path.cwd()
            with patch('vwa.formats.project_exports.os.chdir',side_effect=AssertionError('Project export changed the global working directory')):
                report=export_job(job,request)
            assert Path.cwd()==starting_directory
            assert len(report['projects']['outputs'])==3 and len(report['audio'])==12
            # Styles are independent SVP candidates over the verified cached baseline.
            # Switching/retrying a style must not reconvert or compound the baseline.
            from vwa.app.common import file_hash
            from vwa.state import task_contract
            base_hashes={fmt:file_hash(job/'exports'/('voices.'+fmt)) for fmt in ('ustx','vsqx','svp')}
            baseline=json.loads((job/'exports/voices.svp').read_text(encoding='utf-8-sig').rstrip('\x00'))
            styled={**request,'performance_style':'soft_ballad','style_strength':.6,'style_scope':'lead'}
            with patch('vwa.formats.project_exports.library',side_effect=AssertionError('A cached baseline was reconverted')):
                style_report=export_job(job,styled)
            style_item=style_report['styles']['outputs'][0];candidate=job/style_item['file']
            styled_data=json.loads(candidate.read_text(encoding='utf-8'))
            assert styled_data['tracks'][1:]==baseline['tracks'][1:]
            assert styled_data['tracks'][0]['mainGroup']['notes']==baseline['tracks'][0]['mainGroup']['notes']
            assert all(file_hash(job/'exports'/('voices.'+fmt))==digest for fmt,digest in base_hashes.items())
            assert outputs_intact(job,styled)
            # Explicit version bumps must invalidate candidate reuse even when the
            # verified baseline bytes and user settings remain unchanged; .py source
            # file hashes must no longer poison the candidate key.
            from vwa.formats import project_exports
            from vwa.tuning import style_pitch, style_presets, tuning_plan_core, vocal_expression
            style_path,style_signature=project_exports._style_target(job,styled,{'sha256':base_hashes['svp']})
            detailed_path,detailed_signature=project_exports._style_target(job,{**styled,'style_detail':{'onset':.625}},
                                                                           {'sha256':base_hashes['svp']})
            assert detailed_path!=style_path and detailed_signature!=style_signature,'Phase controls must invalidate candidate cache'
            for module, attr in (
                (project_exports, 'STYLE_CANDIDATE_CACHE_VERSION'),
                (style_presets, 'VERSION'),
                (style_pitch, 'VERSION'),
                (tuning_plan_core, 'VERSION'),
                (vocal_expression, 'ALGORITHM_VERSION'),
            ):
                with patch.object(module, attr, getattr(module, attr) + 1):
                    updated_path,updated_signature=project_exports._style_target(job,styled,{'sha256':base_hashes['svp']})
                    assert updated_signature!=style_signature and updated_path!=style_path,f'{module.__name__}.{attr}'
            style_bytes=candidate.read_bytes()
            with patch('vwa.tuning.style_presets.apply_style',side_effect=AssertionError('Cached style was compounded')):
                export_job(job,styled)
            assert candidate.read_bytes()==style_bytes
            candidate.write_bytes(style_bytes+b' ')
            assert not outputs_intact(job,styled)
            restored=export_job(job,styled)['styles']['outputs'][0]
            assert candidate.read_bytes()==style_bytes and (job/restored['preserved_copy']).is_file()
            all_voices={**styled,'style_scope':'all_vocals'}
            assert not outputs_intact(job,all_voices)
            next_item=export_job(job,all_voices)['styles']['outputs'][0]
            assert next_item['file']!=style_item['file'] and candidate.is_file()
            assert outputs_intact(job,all_voices)
            entries=task_contract.read(job)['entries'].values()
            assert any(row.get('active') is False and row.get('location',{}).get('path')==style_item['file'] for row in entries)
            pitched_request={**styled,'style_pitch':True}
            pitched_item=export_job(job,pitched_request)['styles']['outputs'][0]
            assert pitched_item['file'] not in (style_item['file'],next_item['file'])
            pitch_receipt=pitched_item['adaptation']['pitch']
            assert pitch_receipt['enabled'] and outputs_intact(job,pitched_request)
            source_mode=baseline['tracks'][0]['mainGroup']['parameters']['pitchDelta'].get('mode','cubic')
            if source_mode!='linear':
                assert pitch_receipt['status']=='skipped' and not pitched_item['adaptation']['pitch_changed']
                assert pitch_receipt['tracks'][0]['reason']=='preserved_nonlinear'
            else:assert pitched_item['adaptation']['pitch_changed'],json.dumps(pitch_receipt,ensure_ascii=False)
            assert all(file_hash(job/'exports'/('voices.'+fmt))==digest for fmt,digest in base_hashes.items())
            pitched_path=job/pitched_item['file'];pitched_bytes=pitched_path.read_bytes()
            with patch('vwa.tuning.style_presets.apply_style',side_effect=AssertionError('Pitch candidate was compounded')):
                export_job(job,pitched_request)
            assert pitched_path.read_bytes()==pitched_bytes
            # Disabling styles retires receipts without deleting either trial; the
            # ordinary original-format output and subsequent tests remain unaffected.
            export_job(job,request)
            assert outputs_intact(job,request) and candidate.is_file() and (job/next_item['file']).is_file()
            assert pitched_path.is_file()
            from vwa.state import task_contract
            task_contract.begin_stage(job,'exports')
            export_job(job,request)
            assert all(row['state']=='verified' for row in task_contract.inspect(job)), 'Cache reuse left committed files stale'
            assert all(item['pitch_points']>10 for item in report['projects']['tracks'])
            # Project export remains independent when the audio-export card is disabled.
            with patch('vwa.formats.project_exports.audio_inputs', side_effect=AssertionError('Disabled audio was scanned')):
                projects_only=dict(request,audio_formats=[])
                project_report=export_job(job,projects_only)
                assert len(project_report['projects']['outputs'])==3 and project_report['audio']==[]
                assert outputs_intact(job,projects_only)
            converters,_,SingingTrack,_=library()
            # Import the actual accompaniment after moving the complete task folder.
            with tempfile.TemporaryDirectory(dir=APP/'work',prefix='relocated-', ignore_cleanup_errors=True) as moved:
                moved_job=Path(moved)/'中文 song';shutil.copytree(job,moved_job)
                for fmt in ('ustx','vsqx','svp'):
                    target=moved_job/'exports'/('voices.'+fmt)
                    assert str(job) not in target.read_text(encoding='utf-8'),fmt
                    loaded=converters[fmt].load(target,{'import_pitch':True,'import_instrumental_track':True})
                    audio=[track for track in loaded.track_list if hasattr(track,'audio_file_path')]
                    assert len(audio)==1,(fmt,'Missing accompaniment')
                    audio_path=Path(audio[0].audio_file_path)
                    if not audio_path.is_absolute():audio_path=target.parent/audio_path
                    assert audio_path.resolve().is_relative_to(moved_job) and audio_path.is_file(),(fmt,audio_path)
                    if fmt=='vsqx':
                        info=sf.info(audio_path)
                        assert info.subtype=='PCM_16' and info.samplerate==44100 and info.channels==2
            companion=job/'exports/voices.wavparts/instrumental.wav'
            assert companion.is_file()
            old_bytes=companion.read_bytes();companion.unlink()
            assert next(row for row in task_contract.inspect(job) if row['path']==str(job/'exports/voices.vsqx'))['state']=='stale'
            assert not outputs_intact(job,request)
            export_job(job,request)
            assert companion.read_bytes()==old_bytes and outputs_intact(job,request)
            assert next(row for row in task_contract.inspect(job) if row['path']==str(job/'exports/voices.vsqx'))['state']=='verified'
            for fmt in ('ustx','vsqx','svp'):
                project=converters[fmt].load(job/'exports'/('voices.'+fmt),{'import_pitch':True,'import_instrumental_track':False})
                tracks=[track for track in project.track_list if isinstance(track,SingingTrack)]
                assert len(tracks)==2 and [len(track.note_list) for track in tracks]==[2,2]
                assert [note.key_number for note in tracks[0].note_list]==[60,62]
                assert abs(tracks[0].note_list[0].start_pos-480)<=1
                assert abs(tracks[0].note_list[0].length-864)<=1
                assert [note.lyric for note in tracks[0].note_list]==['你','好']
                for track in tracks:
                    points=[point for point in track.edited_params.pitch.points.root if point.y!=-100]
                    assert len(points)>10, (fmt,'Lost pitch curve')
                    assert len({point.y for point in points})>3, (fmt,'Pitch flattened')
            for voice in ('lead','backing','instrumental'):
                info=sf.info(job/'exports/audio'/(voice+'.flac'))
                assert info.frames==len(wave) and info.samplerate==44100
            assert outputs_intact(job,request)
            originals={item['file']:(job/item['file']).stat().st_mtime_ns for item in report['projects']['outputs']+report['audio']}
            with patch('vwa.app.process_control.run_process',side_effect=AssertionError('Unnecessary audio encoding')), \
                 patch('vwa.formats.project_exports.library',side_effect=AssertionError('Unnecessary project conversion')):
                export_job(job,request)
            (job/'exports/audio/backing.flac').write_bytes(b'broken file')
            assert not outputs_intact(job,request)
            from vwa.app.process_control import run_process as real_run_process
            commands=[]
            def encode(command,*args,**kwargs):
                commands.append(command)
                return real_run_process(command,*args,**kwargs)
            with patch('vwa.app.process_control.run_process',side_effect=encode):
                export_job(job,request)
            assert len(commands)==1 and 'backing.pending.flac' in commands[0][-1]
            assert outputs_intact(job,request)
            assert all((job/name).stat().st_mtime_ns==modified for name,modified in originals.items() if name!='exports/audio/backing.flac')
            selected_formats=dict(request,audio_formats=['wav','flac','mp3'])
            with patch('vwa.app.process_control.run_process',side_effect=AssertionError('Previously encoded format lost')):
                export_job(job,selected_formats)
            # A user can tune and save the generated SVP in place. Regeneration must
            # preserve those bytes, while leaving unrelated generated outputs alone.
            edited=converters['svp'].load(job/'exports/voices.svp',{'import_pitch':True,'import_instrumental_track':False})
            next(track for track in edited.track_list if isinstance(track,SingingTrack)).note_list[0].lyric='改'
            converters['svp'].dump(job/'exports/voices.svp',edited,{'down_sample':0,'language_override':'mandarin'})
            edited_bytes=(job/'exports/voices.svp').read_bytes()
            kept_stamps={item['file']:(job/item['file']).stat().st_mtime_ns for item in report['projects']['outputs']+report['audio'] if item['file']!='exports/voices.svp'}
            repaired=export_job(job,request)
            svp=next(item for item in repaired['projects']['outputs'] if item['file']=='exports/voices.svp')
            assert (job/svp['preserved_copy']).read_bytes()==edited_bytes,'In-place tuning was lost'
            assert all((job/name).stat().st_mtime_ns==stamp for name,stamp in kept_stamps.items())
            backup_count=len(list((job/'backups').iterdir()))
            export_job(job,request)
            assert len(list((job/'backups').iterdir()))==backup_count,'Intact generated files created redundant backups'
            # Disabling pitch must ignore old pitched native caches and remove flat
            # converter defaults. Notes, lyrics, timing and accompaniment still survive.
            notes_only=dict(request,export_pitch=False,audio_formats=['wav'])
            assert not outputs_intact(job,notes_only), 'Pitch toggle reused the previous project'
            plain=export_job(job,notes_only)
            assert all(item['pitch_points']==0 for item in plain['projects']['tracks'])
            import yaml
            import xml.etree.ElementTree as ET
            ustx=yaml.safe_load((job/'exports/voices.ustx').read_text(encoding='utf-8'))
            for part in ustx['voice_parts']:
                assert not any(curve.get('abbr') in ('pitd','pbs') for curve in part.get('curves',[]))
                assert all('pitch' not in note and note['vibrato']=={'length':0} for note in part['notes'])
            svp=json.loads((job/'exports/voices.svp').read_bytes().removesuffix(b'\x00'))
            for track in svp['tracks']:
                group=track['mainGroup']
                assert 'pitchDelta' not in group.get('parameters',{}) and not group.get('pitchControls')
                assert all(not any(key.startswith(('tF0','dF0','pF0')) for key in note.get('attributes',{})) for note in group['notes'])
            assert any(track.get('mainRef',{}).get('isInstrumental') for track in svp['tracks'])
            vsqx=ET.parse(job/'exports/voices.vsqx')
            assert not any(element.get('id') in ('P','S','PIT','PBS','pit','pbs') for element in vsqx.iter())
            for fmt in ('ustx','vsqx','svp'):
                loaded=converters[fmt].load(job/'exports'/('voices.'+fmt),{'import_pitch':False,'import_instrumental_track':False})
                vocal=[track for track in loaded.track_list if isinstance(track,SingingTrack)]
                assert [len(track.note_list) for track in vocal]==[2,2]
                assert [note.lyric for note in vocal[0].note_list]==['你','好']
                assert [(note.start_pos,note.length) for note in vocal[0].note_list]==[(480,864),(1440,864)]
            assert outputs_intact(job,notes_only)
            restored=export_job(job,request)
            assert all(row['pitch_points']>10 for row in restored['projects']['tracks'])
            # A silent backing part still needs an editable named track in native files.
            save_ustx([],job/'midi/backing/backing.ustx',tempo=120)
            request['audio_formats']=['wav']
            empty_report=export_job(job,request)
            assert [track['notes'] for track in empty_report['projects']['tracks']]==[2,0]
            empty_svp=next(row for row in empty_report['projects']['outputs'] if row['file'].endswith('.svp'))
            assert empty_svp['tuning_transaction']['skipped_empty_tracks']==[1]
            for fmt in ('ustx','vsqx','svp'):
                text=(job/'exports'/('voices.'+fmt)).read_text(encoding='utf-8')
                assert 'Backing Vocal' in text, (fmt,'Lost empty voice track')
            # Real full-song feedback: minimum-duration padding must not create
            # overlaps between adjacent, sub-10-tick notes in an editor project.
            short=[SimpleNamespace(onset=1.,offset=1.008,pitch=69,lyric='你'),
                   SimpleNamespace(onset=1.008,offset=1.016,pitch=69,lyric='好'),
                   SimpleNamespace(onset=1.016,offset=1.5,pitch=69,lyric='呀')]
            save_ustx(short,job/'midi/lead/lead.ustx',tempo=120)
            short_report=export_job(job,request)
            assert [row['notes'] for row in short_report['projects']['tracks']]==[3,0]
            for fmt in ('ustx','vsqx','svp'):
                project=converters[fmt].load(job/'exports'/('voices.'+fmt),{'import_pitch':True,'import_instrumental_track':False})
                track=next(track for track in project.track_list if isinstance(track,SingingTrack) and track.note_list)
                assert [(note.start_pos,note.length,note.key_number,note.lyric) for note in track.note_list]==[
                    (960,8,69,'你'),(968,7,69,'好'),(975,465,69,'呀')],fmt
                assert all(a.end_pos<=b.start_pos for a,b in zip(track.note_list,track.note_list[1:]))
            # Float separation stems can legitimately exceed full scale. Integer FLAC
            # must preserve their shape with one shared gain instead of hard clipping.
            from vwa.app.common import file_hash
            for voice,scale in (('lead',10),('backing',8),('instrumental',12)):
                sf.write(job/'audio'/(voice+'.wav'),wave*scale,44100,subtype='FLOAT')
            before={voice:file_hash(job/'audio'/(voice+'.wav')) for voice in ('lead','backing','instrumental')}
            request['audio_formats']=['wav','flac']
            peak_report=export_job(job,request)
            gain=peak_report['audio_encoding']['gain']
            assert .39 < gain < .40
            for voice in before:
                original,_=sf.read(job/'audio'/(voice+'.wav'),dtype='float32')
                encoded,_=sf.read(job/'exports/audio'/(voice+'.flac'),dtype='float32')
                assert file_hash(job/'audio'/(voice+'.wav'))==before[voice]
                assert encoded.shape==original.shape and np.max(np.abs(encoded))<=.950001
                assert np.max(np.abs(encoded-original*gain))<2e-7,'Integer export clipped or changed stem balance'
            assert outputs_intact(job,request)
            encoded_stamps={item['file']:(job/item['file']).stat().st_mtime_ns for item in peak_report['audio']}
            with patch('vwa.app.process_control.run_process',side_effect=AssertionError('Stable gain triggered redundant encoding')):
                export_job(job,request)
            assert all((job/name).stat().st_mtime_ns==stamp for name,stamp in encoded_stamps.items())
            # A same-song redo must retain the fitted controls while keeping revised
            # notes and measured pitch. Losing the source fails before replacing output.
            from vwa.formats.project_io import project_data
            from vwa.tuning.tuning_expression_helpers import inherit_expression, score_identity
            from vwa.tuning.tuning_expression_helpers import CONTROL_SPECS
            controls = CONTROL_SPECS
            from vwa.app.common import atomic_json,file_hash
            sf.write(job/'audio/source.wav',wave,44100,subtype='FLOAT')
            atomic_json(job/'request.json',request)
            tuned=project_data(job/'exports/voices.svp')
            for name, spec in controls.items():
                neutral, step = spec.neutral, spec.calibration_step
                tuned['tracks'][0]['mainGroup'].setdefault('parameters',{})[name]={
                    'mode':'linear','points':[0,neutral,705600000,neutral+step*.3,1411200000,neutral]}
            tuned['tracks'][0]['mainRef']['database']={'name':'Retained Test Voice'}
            original_tuning=job/'exports/fitted.svp';atomic_json(original_tuning,tuned)
            # Older jobs recorded their last expressive project here.
            atomic_json(job/'expression-result.json', {
                'schema': 1, 'source_audio_sha256': file_hash(job/'audio/source.wav'),
                'tracks': {'lead': {'project': str(original_tuning), 'sha256': file_hash(original_tuning),
                                    'track_index': 0, 'score_sha256': score_identity(tuned['tracks'][0], tuned),
                                    'database': tuned['tracks'][0]['mainRef']['database']}},
            })
            # A user can save or refine the same score in SV before using redo.
            tuned['tracks'][0]['mainGroup']['parameters']['tension']['points'][3]=.11
            atomic_json(original_tuning,tuned)
            child=job/'redo';child.mkdir()
            for folder in ('audio','midi'):shutil.copytree(job/folder,child/folder)
            # Retained knots use editable density by default. Request the 5 ms grid explicitly.
            new_request={'voice_mode':'dual','language':'zh','project_formats':['svp'],'audio_formats':['wav'],
                         'export_pitch':True,'tools':request['tools'], 'expression_density': 'dense'}
            # First serialize the revised score without parameters as a comparison.
            export_job(child,new_request)
            fresh=project_data(child/'exports/voices.svp')
            inherit_expression(job,child,new_request)
            editable_request = new_request.copy()
            del editable_request['expression_density']
            editable = export_job(child, editable_request)
            assert editable['projects']['outputs'][0]['expression_density']['mode'] == 'editable'
            restored=export_job(child,new_request)
            saved=project_data(child/'exports/voices.svp')
            for current,baseline in zip(saved['tracks'],fresh['tracks']):
                # LibreSVIP assigns fresh UUIDs on every serialization.
                musical_notes=lambda t:[{k:v for k,v in n.items() if k!='uuid'} for n in t.get('mainGroup',{}).get('notes',[])]
                assert musical_notes(current)==musical_notes(baseline)
                assert current.get('mainGroup',{}).get('parameters',{}).get('pitchDelta')==baseline.get('mainGroup',{}).get('parameters',{}).get('pitchDelta')
            for name in controls:
                curve=saved['tracks'][0]['mainGroup']['parameters'][name]
                prior=tuned['tracks'][0]['mainGroup']['parameters'][name]
                lookup=dict(zip(curve['points'][::2],curve['points'][1::2]))
                assert all(lookup[x]==v for x,v in zip(prior['points'][::2],prior['points'][1::2]))
                assert len(curve['points'])>len(prior['points']) and curve['mode']==prior['mode']
                state=restored['projects']['outputs'][0]['expression_density']['tracks'][0]['controls'][name]
                assert state['original_knots_preserved'] and state['max_changing_gap_ms']<=5.00001
            assert restored['projects']['outputs'][0]['retained_expression']['lead']['new_fit'] is False
            assert outputs_intact(child,new_request)
            # Sampling mode must reach retained automation and change only SVP cache.
            raw_request={**new_request,'expression_density':'original'}
            raw_export=export_job(child,raw_request)
            raw_saved=project_data(child/'exports/voices.svp')
            for name in controls:
                assert raw_saved['tracks'][0]['mainGroup']['parameters'][name]==tuned['tracks'][0]['mainGroup']['parameters'][name]
            assert raw_export['projects']['outputs'][0]['expression_density']['status']=='preserved_original'
            assert outputs_intact(child,raw_request) and not outputs_intact(child,new_request)
            export_job(child,new_request)
            final_hash=file_hash(child/'exports/voices.svp')
            (child/new_request['retained_expression']['tracks']['lead']['file']).write_text('{}')
            try:export_job(child,new_request)
            except ValueError:pass
            else:raise AssertionError('Missing expression silently became a neutral project')
            assert file_hash(child/'exports/voices.svp')==final_hash
            continuation_job = job / 'continuations'
            (continuation_job / 'midi').mkdir(parents=True)
            notes = [SimpleNamespace(onset=i * .5, offset=(i + 1) * .5, pitch=60 + i, lyric=lyric)
                     for i, lyric in enumerate(('love', '-', '+', 'me'))]
            save_ustx(notes, continuation_job / 'midi/vocals.ustx', tempo=120)
            export_job(continuation_job, {'voice_mode': 'single', 'language': 'en',
                                         'project_formats': ['svp'], 'audio_formats': [],
                                         'include_instrumental': False})
            svp = project_data(continuation_job / 'exports/voices.svp')
            written = svp['tracks'][0]['mainGroup']['notes']
            assert [note['lyrics'] for note in written] == ['love', '-', '+', 'me'], written
            assert all(note.get('phonemes') in (None, '', '-', '+') for note in written[1:3]), written

    def test_prepared_reference_and_tuning_cache(self):
        from inference.API.ustx_api import save_ustx
        from inference.API.rmvpe_api import RmvpeResult
        from vwa.app.common import file_hash

        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='prepared-reference-', ignore_cleanup_errors=True) as temp:
            from vwa.analysis.pitch_accuracy import save_pitch
            from vwa.formats.project_io import project_data, read_source
            from vwa.tuning import tuning_workflow

            job = Path(temp)
            (job / 'audio').mkdir()
            (job / 'midi').mkdir()
            (job / 'request.json').write_text('{"language":"zh"}', encoding='utf-8')
            time = np.arange(12 * 24000) / 24000
            from scipy.signal import butter, sosfiltfilt
            signal = (.14 + .09 * np.sin(2.1 * time)) * np.sin(2 * np.pi * 262 * time)
            signal[(time < .94) | ((time >= 7.) & (time < 8.94))] = 0.
            noise = sosfiltfilt(butter(6, [1200, 4500], fs=24000, btype='bandpass', output='sos'),
                                np.random.default_rng(750).standard_normal(len(time)))
            for onset in (.55, 8.55):
                mask = (time >= onset) & (time < onset + .30)
                signal[mask] = .04 * noise[mask] * np.hanning(mask.sum())
            sf.write(job / 'audio/vocals.wav', signal, 24000)
            notes = [SimpleNamespace(onset=a, offset=b, pitch=60, lyric=lyric)
                     for a, b, lyric in ((1, 4, '你'), (4, 7, '好'), (9, 11, '呀'))]
            grid = np.arange(600) * .02
            pitch = (60.26 + .04 * np.sin(np.arange(1200) * .04)).astype('float32')
            voiced = np.ones(1200, dtype=bool)
            voiced[:94] = voiced[700:894] = False
            measure = RmvpeResult(.01, pitch, voiced)
            save_ustx(notes, job / 'midi/vocals.ustx', tempo=120,
                      rmvpe_result=measure)
            save_pitch(job / 'midi/vocals.pitch.npz', measure)
            (job / 'midi/report.json').write_text(json.dumps({
                'voice': 'vocals', 'pitch_source': 'absolute_rmvpe',
                'native_sha256': {'ustx': file_hash(job / 'midi/vocals.ustx')},
                'output_sha256': {'pitch.npz': file_hash(job / 'midi/vocals.pitch.npz')},
                'aligned_phonemes': [
                    {'start': 1., 'end': 1.125, 'phone': 'n', 'kind': 'voiced_consonant'},
                    {'start': 1.125, 'end': 3.99, 'phone': 'i', 'kind': 'vowel'},
                ],
            }), encoding='utf-8')
            frames = np.column_stack([grid, 4 * np.sin(grid), -16 + 6 * np.sin(grid * 1.4),
                                      .86 - .12 * np.sin(grid * 1.4), np.full(600, -10),
                                      np.full(600, 60), np.ones(600)])
            request = {'voice_mode': 'single', 'language': 'zh', 'project_formats': ['svp', 'ustx', 'vpr', 'vsqx', 'acep'],
                       'audio_formats': [], 'prepare_only': True, 'expression_tier': 'full_reference',
                       'expression_density': 'original', 'dynamics_strength': .6, 'tools': load_config(False)}
            with patch('vwa.tuning.vocal_timbre.feature_frames', return_value=(frames, {'analyzer': 'test'})) as extract:
                result = export_job(job, request)
            assert extract.call_count >= 1
            assert set(result['base_outputs']) == set(request['project_formats'])
            assert result['projects']['reference_status'] == 'as_requested'
            assert result['reference_handoff']['tracks'] == [
                {'voice': 'vocals', 'track_index': 0, 'audio_path': 'audio/vocals.wav', 'phoneme_report': 'midi/report.json',
                 'applied_controls': ['loudness', 'tension', 'breathiness', 'voicing']}]
            expected_channels = {'svp': {'loudness', 'tension', 'breathiness', 'voicing'},
                                 'ustx': {'dyn', 'tenc', 'brec', 'voic', 'ene'}, 'acep': {'energy', 'tension', 'breathiness'},
                                 'vpr': {'dynamics', 'breathiness'}, 'vsqx': {'dynamics', 'breathiness'}}
            base_hashes = {}
            for item in result['projects']['outputs']:
                fmt = Path(item['file']).suffix[1:]
                assert set(item['reference_channels']) == expected_channels[fmt], item.get('native_reference')
                base_hashes[fmt] = file_hash(job / item['base_output'])
            assert result['reference_handoff']['stabilize_pitch_intonation'] is True
            assert result['projects']['tracks'][0]['pitch_source']['intonation_stabilization']['corrected_notes'] > 0
            assert outputs_intact(job, request)
            assert (job / 'temp/reference-features/track-0.timbre.npz').is_file()
            source = job / 'exports/voices.svp'
            base = job / result['base_outputs']['svp']
            original = read_source(source)
            clean = read_source(base)
            current_curves = original.data['tracks'][0]['mainGroup']['parameters']
            clean_curves = clean.data['tracks'][0]['mainGroup']['parameters']
            assert current_curves['pitchDelta']['points']
            assert not any(clean_curves.get(name, {}).get('points') for name in
                           ('pitchDelta', 'loudness', 'tension', 'breathiness', 'voicing'))
            assert [row['lyrics'] for row in original.data['tracks'][0]['mainGroup']['notes']] == [
                row['lyrics'] for row in clean.data['tracks'][0]['mainGroup']['notes']]
            handoff = tuning_workflow.prepared_reference_handoff(job, source, [0])
            assert handoff['sources'][0]['path'] == str(job / 'audio/vocals.wav')
            controls = {f'reference_{name}': True for name in ('dynamics', 'tension', 'breathiness', 'voicing')}
            options = {'track_indices': [0], 'expression_mode': 'reference', 'reference_sources': list(handoff['sources'].values()),
                       **controls, 'dynamics_strength': .8, 'expression_density': 'original'}
            rebuilt = tuning_workflow.reference_snapshot(original, {**options, 'stabilize_pitch_intonation': False}, handoff)
            assert rebuilt.data['tracks'][0]['mainGroup']['parameters']['pitchDelta'] != current_curves['pitchDelta']
            session = tuning_workflow.create_session(source, job / 'tuning-sessions/test', job=job)
            destination = job / 'exports/remapped.svp'
            amounts = {'loudness': .8, 'tension': 1., 'breathiness': 1.}
            with patch('vwa.tuning.vocal_timbre.feature_frames', side_effect=AssertionError('Tuning reran WORLD')):
                processed = tuning_workflow.run_session(session, options)
                tuning_workflow.export_current_project(source, original.sha256, options, destination, amounts, job=job)
                disabled = job / 'exports/no-tension.svp'
                tuning_workflow.export_current_project(source, original.sha256, {**options, 'reference_tension': False},
                                                       disabled, amounts, job=job)
            assert not project_data(disabled)['tracks'][0]['mainGroup']['parameters'].get('tension', {}).get('points')
            assert processed['report']['primary']['tracks'][0]['timbre']['cache_hit']
            remapped = project_data(destination)['tracks'][0]['mainGroup']['parameters']
            assert remapped == project_data(processed['output'])['tracks'][0]['mainGroup']['parameters']
            assert remapped['pitchDelta'] == current_curves['pitchDelta']
            assert remapped['loudness'] != current_curves['loudness']

            earlier_base_bytes = base.read_bytes()
            with patch('vwa.tuning.vocal_timbre.feature_frames', side_effect=AssertionError('Preparation reran WORLD')):
                fresh = export_job(job, {**request, 'dynamics_strength': .8})
            assert project_data(source)['tracks'][0]['mainGroup']['parameters'] == remapped
            assert fresh['base_outputs'] == result['base_outputs'] and base.read_bytes() == earlier_base_bytes

            opt_in = {**request, 'stabilize_pitch_intonation': False, 'reference_phoneme_timing': True,
                      'reference_mouth_opening': True, 'reference_auto_breath': True}
            from vwa.tuning.vocal_timbre import analyze as measure_timbre

            def measure_with_mouth(path, notes, strength, channels, *args, **kwargs):
                normal = tuple(name for name in channels if name != 'mouthOpening')
                report = measure_timbre(path, notes, strength, normal, *args, **kwargs)
                if 'mouthOpening' in channels:
                    report['parameters']['mouthOpening'] = {'status': 'applied', 'points': [[1., 0.], [2., .13], [4., 0.]]}
                return report

            with patch('vwa.tuning.vocal_timbre.analyze', side_effect=measure_with_mouth):
                advanced = export_job(job, opt_in)
            assert advanced['base_outputs'] == result['base_outputs']
            assert {fmt: file_hash(job / name) for fmt, name in advanced['base_outputs'].items()} == base_hashes
            assert advanced['projects']['tracks'][0]['pitch_source']['intonation_stabilization']['status'] == 'disabled'
            advanced_project = read_source(source)
            rendered = advanced_project.data['tracks'][0]['mainGroup']
            assert rendered['parameters']['pitchDelta'] == rebuilt.data['tracks'][0]['mainGroup']['parameters']['pitchDelta']
            assert rendered['parameters']['mouthOpening']['points']
            assert [n['lyrics'] for n in rendered['notes']] == ['br', '你', '好', 'br', '呀']
            attributes = rendered['notes'][1]['attributes']
            assert attributes['phonemeDuration'][0] > 1.
            assert attributes['phonemeStrength'][0] > 1.
            assert attributes['dur'] == attributes['phonemeDuration']
            assert attributes['strength'] == attributes['phonemeStrength']
            advanced_handoff = tuning_workflow.prepared_reference_handoff(job, source, [0])
            rebase = tuning_workflow.reference_snapshot(
                advanced_project, {**options, 'stabilize_pitch_intonation': False}, advanced_handoff)
            rebased_notes = rebase.data['tracks'][0]['mainGroup']['notes']
            expected_notes = [dict(note) for note in rendered['notes'] if note['lyrics'] != 'br']
            timing_fields = {'phonemeDuration', 'phonemeStrength', 'dur', 'strength'}
            expected_notes[0]['attributes'] = {name: value for name, value in expected_notes[0]['attributes'].items()
                                               if name not in timing_fields}
            assert rebased_notes == expected_notes
            identity = ('onset', 'duration', 'pitch', 'lyrics')
            assert [tuple(note[key] for key in identity) for note in rebased_notes] == [
                tuple(note[key] for key in identity) for note in clean.data['tracks'][0]['mainGroup']['notes']]

            from vwa.formats.export_receipts import project_signatures
            from vwa.preparation.workflow import REFERENCE_FLAGS
            only = {**request, **dict.fromkeys(REFERENCE_FLAGS, False), 'project_formats': ['svp'],
                    'reference_auto_breath': True}
            for version in ('sv1_compat', 'sv2_native'):
                only['svp_version'] = version
                prepared = export_job(job, only)
                assert prepared['reference_handoff']['tracks'][0]['applied_controls'] == ['auto_breath']
                snapshot = read_source(source)
                group = snapshot.data['tracks'][0]['mainGroup']
                assert [n['lyrics'] for n in group['notes']] == ['br', '你', '好', 'br', '呀']
                handoff = tuning_workflow.prepared_reference_handoff(job, source, [0])
                before = tuning_workflow.reference_snapshot(snapshot, options, handoff)
                assert before.data['tracks'][0]['mainGroup']['notes'] == [
                    n for n in group['notes'] if n['lyrics'] != 'br']
            legacy = {key: value for key, value in only.items() if key not in ('expression_tier', 'prepare_only')}
            disabled = {**legacy, 'reference_auto_breath': False}
            for feature in ('reference_auto_breath', 'reference_phoneme_timing', 'reference_mouth_opening'):
                assert project_signatures(job, disabled) != project_signatures(job, {**disabled, feature: True})
            from vwa.tuning.tuning_plan_core import settings as tuning_settings
            tuning = tuning_settings({**options, 'reference_auto_breath': True})
            dependencies = tuning_workflow._dependencies(tuning, 'svp')
            signature = project_signatures(job, legacy)
            sidecar = job / 'midi/vocals.pitch.npz'
            original_pitch = sidecar.read_bytes()
            try:
                save_pitch(sidecar, RmvpeResult(.01, pitch, np.ones_like(voiced)))
                assert project_signatures(job, legacy) != signature
                assert tuning_workflow._dependencies(tuning, 'svp') != dependencies
            finally:
                sidecar.write_bytes(original_pitch)
            export_job(job, legacy)
            assert sum(n['lyrics'] == 'br' for n in read_source(source).data['tracks'][0]['mainGroup']['notes']) == 2
            export_job(job, {**request, 'dynamics_strength': .8})

            # Wave T1 (A3): When the prepared clean base is missing or the source was
            # edited externally, Reference Mode must NOT trap the user in
            # PREPARED_BASE_UNAVAILABLE — it overwrites only the requested expression
            # channels directly on the current snapshot while preserving external
            # track metadata (e.g. singer database) and notes.
            remap_source = read_source(source)
            base.unlink()
            unavailable = job / 'exports/no-base.svp'
            tuning_workflow.export_current_project(source, remap_source.sha256, options, unavailable, amounts, job=job)
            assert unavailable.is_file()
            remapped_doc = project_data(unavailable)
            assert remapped_doc['tracks'][0]['mainGroup']['parameters']['loudness']['points']
            unavailable.unlink()
            base.write_bytes(earlier_base_bytes)

            notes_result = export_job(job, {**request, 'project_formats': ['ustx'], 'expression_tier': 'notes_only'})
            assert not notes_result['base_outputs']
            assert notes_result['projects']['reference_status'] == 'as_requested'
            assert base.read_bytes() == earlier_base_bytes

            # VPR/VPRX require 44.1 kHz 16-bit PCM companion WAV just like VSQX when
            # embedding float32 instrumental.wav, and receipts.json must stay compact.
            from vwa.formats.project_exports import vsqx_audio_path, vsqx_audio_required
            sf.write(job / 'audio/instrumental.wav', np.column_stack([
                0.2 * np.sin(2 * np.pi * 220 * np.arange(44100 * 2, dtype=np.float32) / 44100),
                0.2 * np.sin(2 * np.pi * 330 * np.arange(44100 * 2, dtype=np.float32) / 44100),
            ]), 44100, subtype='FLOAT')
            assert vsqx_audio_required(job, {'project_formats': ['vprx'], 'include_instrumental': True})
            assert vsqx_audio_required(job, {'project_formats': ['vpr'], 'include_instrumental': True})
            assert vsqx_audio_required(job, {'project_formats': ['vsqx'], 'include_instrumental': True})
            assert not vsqx_audio_required(job, {'project_formats': ['svp'], 'include_instrumental': True})
            _vprx_result = export_job(job, {**request, 'project_formats': ['vprx', 'vpr', 'svp'], 'include_instrumental': True})
            assert sf.info(vsqx_audio_path(job)).subtype == 'PCM_16'
            assert (job / 'exports/voices.vprx').is_file() and (job / 'exports/voices.vpr').is_file()
            receipts_data = json.loads((job / 'exports/receipts.json').read_text(encoding='utf-8'))
            svp_receipt = receipts_data['exports/voices.svp']
            for track_row in svp_receipt.get('reference_dynamics', {}).get('tracks', []):
                assert 'points' not in track_row
                for ch_row in (track_row.get('timbre') or {}).values():
                    if isinstance(ch_row, dict):
                        assert 'points' not in ch_row
            assert (job / 'exports/receipts.json').stat().st_size < 256 * 1024

            # Wave 2: Target-aware SVP export — sv1_compat (v135 default) vs sv2_native (v182 pitchControls)
            sv1_doc = project_data(job / 'exports/voices.svp')
            assert sv1_doc['version'] == 135
            assert sv1_doc['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points']
            assert not sv1_doc['tracks'][0]['mainGroup'].get('pitchControls')
            sv2_request = {**request, 'project_formats': ['svp', 'ustx'], 'svp_version': 'sv2_native', 'include_instrumental': False}
            assert not outputs_intact(job, sv2_request)
            _sv2_result = export_job(job, sv2_request)
            assert outputs_intact(job, sv2_request)
            sv2_doc = project_data(job / 'exports/voices.svp')
            assert sv2_doc['version'] == 182
            assert sv2_doc['tracks'][0]['mainGroup'].get('pitchControls'), 'SV2 native export missing pitchControls'
            # Full reference channels (loudness/tension/breathiness/voicing) still apply cleanly alongside pitchControls!
            sv2_params = sv2_doc['tracks'][0]['mainGroup']['parameters']
            assert all(sv2_params.get(ch, {}).get('points') for ch in ('loudness', 'tension', 'breathiness', 'voicing'))
            # Rebuilding pitch on SV2 native SVP preserves pitchControls instead of overwriting pitchDelta
            sv2_source = read_source(job / 'exports/voices.svp')
            sv2_handoff = tuning_workflow.prepared_reference_handoff(job, job / 'exports/voices.svp', [0])
            sv2_rebuilt = tuning_workflow.reference_snapshot(
                sv2_source,
                {**options, 'reference_sources': list(sv2_handoff['sources'].values()), 'stabilize_pitch_intonation': False},
                sv2_handoff,
            )
            assert sv2_rebuilt.data['tracks'][0]['mainGroup'].get('pitchControls')

        print('PASS: native formats, audio, parameter retention, clean scores, prepared reference and tuning cache reuse')


if __name__ == '__main__':
    unittest.main()
