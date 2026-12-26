"""V2 import isolation and the Japanese gap safeguard without model inference."""
import unittest
import os
import sys
from unittest.mock import patch
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
from vwa.app.v2m_runtime import configure
from vwa.formats import midi_bridge


class V2BackendTests(unittest.TestCase):
    def test_import_isolation_and_japanese_gap_handling(self):
        runtime = str(Path(os.environ.get('VWA_TEST_V2M_ROOT', ROOT / 'dependencies/vocal2midi2')).resolve())
        configure(runtime, pitch_only=True)
        midi_bridge.configure = lambda path: configure(path, pitch_only=True)
        from inference.TiFA.align_word import _repair_short_word_boundaries
        from inference.TiFA.align_word import Word
        from inference.io.audio_io import _find_ffmpeg
        from application.config import PipelineConfig
        import json
        import tempfile
        from vwa.preparation import pipeline as assistant_pipeline
        from vwa.app.common import atomic_json
        # A model can resolve two adjacent attacks at one pitch even if the lyric
        # aligner supplies just one syllable. Both must survive the real MIDI writer.
        from types import SimpleNamespace
        from inference.API import game_api
        from inference.pipeline import auto_lyric_hybrid as hybrid
        from inference.io.note_io import _save_midi
        import mido
        import numpy as np

        chunks = [{'waveform': np.zeros(44100, dtype=np.float32), 'offset': 1.25}]
        outcome = SimpleNamespace(aligned=True, pred_dict={'chunk_0': (None, None, [object()])},
                                  chars_dict={'chunk_0': ['word']})
        fake_model = object()
        game_options = dict(ts=[0.], game_model_dir='test', batch_size=1, seg_threshold=.2,
                            seg_radius=.02, est_threshold=.2, cancel_checker=None)
        repeated_pitch = [(np.array([.5, .5]), np.array([True, True]), np.array([60., 60.]))]
        for language in ('en', 'zh', 'ja'):
            context = SimpleNamespace(device='cpu', fa_language=language)
            with patch.object(hybrid, 'load_game_model', return_value=fake_model), \
                 patch.object(game_api, 'extract_vowel_boundaries', return_value=([1.], [1], ['word'])), \
                 patch.object(game_api, '_run_game_inference_batch', return_value=repeated_pitch) as inferred:
                notes = hybrid._run_game_stage(chunks, 44100, context, outcome, **game_options)
                assert [(n.onset, n.offset, n.pitch, n.lyric) for n in notes] == [
                    (1.25, 1.75, 60., 'word'), (1.75, 2.25, 60., '-')], notes
                assert inferred.call_count == 1
            with tempfile.TemporaryDirectory(dir=ROOT/'work', ignore_cleanup_errors=True) as temporary:
                target = Path(temporary)/'repeated.mid'
                _save_midi(notes, target)
                midi = mido.MidiFile(target, charset='utf8')
                assert [m.type for m in midi.tracks[0] if not m.is_meta] == [
                    'note_on', 'note_off', 'note_on', 'note_off']

            # Valid word timing alone does not guarantee a pitched note. Trigger the
            # per-slice pitch-only retry, but do not invent any lyrics or merge attacks.
            rests = [(np.array([1.]), np.array([False]), np.array([60.]))]
            with patch.object(hybrid, 'load_game_model', return_value=fake_model), \
                 patch.object(game_api, 'extract_vowel_boundaries', return_value=([1.], [1], ['word'])), \
                 patch.object(game_api, '_run_game_inference_batch', side_effect=[rests, repeated_pitch]) as inferred:
                notes = hybrid._run_game_stage(chunks, 44100, context, outcome, **game_options)
                assert len(notes) == 2 and all(not n.lyric for n in notes), notes
                assert inferred.call_count == 2

        assert not any(name.startswith(('PySide6','qfluentwidgets')) for name in sys.modules)
        words=[Word(0,.8,'a',init_phoneme=True),Word(.8,.81,'i',init_phoneme=True),
               Word(.81,5,'SP',init_phoneme=True),Word(5,5.8,'u',init_phoneme=True)]
        _repair_short_word_boundaries(words,max_gap_sec=.15)
        assert words[1].end==.81 and len(words)==4
        assert Path(_find_ffmpeg()).is_file()
        assert PipelineConfig.__dataclass_fields__['output_pitch_curve'].default is False

        # Exercise the memory-dependent scheduling branch without allocating another
        # multi-GB model on low-memory test machines. Real inference has a separate QA.
        with tempfile.TemporaryDirectory(dir=ROOT/'work', prefix='native-session-', ignore_cleanup_errors=True) as temporary:
            job = Path(temporary)
            request = {'language':'zh', 'midi_backend':'v2', 'recognize_lyrics':True,
                       'tools':{'vocal2midi':runtime, 'midi_device':'cpu'}}
            atomic_json(job/'request.json', request)
            session = type('Session', (), {'close': lambda self: setattr(self, 'closed', True)})()
            session.closed = False
            received = []
            def voice_run(path, voice, asr_session=None):
                assert path == job
                received.append((voice, asr_session))
            with patch('vwa.app.runtime_devices.available_memory', return_value=20*1024**3), \
                 patch('application.pipeline.open_asr_session', return_value=session) as opened, \
                 patch.object(midi_bridge, 'run', side_effect=voice_run):
                midi_bridge.run_many(job, ['lead','backing'])
            assert received == [('lead',session),('backing',session)] and session.closed
            assert opened.call_count == 1
            worker = json.loads((job/'midi/worker-report.json').read_text(encoding='utf-8'))
            assert worker['asr_reused'] and set(worker['seconds']) == {'lead','backing'}

            received.clear()
            with patch('vwa.app.runtime_devices.available_memory', return_value=4*1024**3), \
                 patch('application.pipeline.open_asr_session') as opened, \
                 patch.object(midi_bridge, 'run', side_effect=voice_run):
                midi_bridge.run_many(job, ['lead','backing'])
            assert received == [('lead',None),('backing',None)] and not opened.called

            for failure in ('error', 'cancel'):
                session.closed = False
                def failing_run(path, voice, asr_session=None):
                    if voice == 'lead' and failure == 'cancel':
                        (job/'cancel.flag').touch()
                    if voice == 'backing':
                        raise RuntimeError('recognizer failure')
                with patch('vwa.app.runtime_devices.available_memory', return_value=20*1024**3), \
                     patch('application.pipeline.open_asr_session', return_value=session), \
                     patch.object(midi_bridge, 'run', side_effect=failing_run):
                    try:
                        midi_bridge.run_many(job, ['lead','backing'])
                        raise AssertionError('Worker failure was ignored')
                    except (RuntimeError, InterruptedError):
                        pass
                assert session.closed
                worker = json.loads((job/'midi/worker-report.json').read_text(encoding='utf-8'))
                assert set(worker['seconds']) == {'lead'}, 'The completed voice must survive a later failure'
                (job/'cancel.flag').unlink(missing_ok=True)

            class CapturedCommand(Exception):
                pass
            # GPU runs isolate lead/backing workers to avoid DirectML multi-session AVs;
            # CPU runs still batch voices sequentially in one worker.
            for language, device, backend, lyrics, batch in [
                ('zh','dml','v2',True,False), ('zh','cpu','v2',True,True),
                ('ja','dml','v2',True,False), ('ja','cpu','v2',True,True),
                ('zh','dml','v2',False,False),
                ('ja','dml','v1',True,False),  # Historical requests now use the v2 route.
            ]:
                case = dict(request, language=language, midi_backend=backend, recognize_lyrics=lyrics,
                            voice_mode='dual', tools={'python':sys.executable,'midi_device':device})
                commands = []
                def capture(command, *args, **kwargs):
                    commands.append(command)
                    raise CapturedCommand()
                with patch.object(assistant_pipeline, 'completed_voice', return_value=False), \
                     patch.object(assistant_pipeline, 'run_process', side_effect=capture):
                    try:
                        assistant_pipeline.midi(job,case)
                        raise AssertionError('The dispatcher did not start a voice')
                    except CapturedCommand:
                        pass
                assert ('--voices' in commands[0]) == batch, (language, device, backend, lyrics, commands[0])

            # Native DirectML crash (0xC0000005 / 3221225477) auto-retries that voice on CPU.
            calls = []
            def crash_then_succeed(command, job_arg, label, cooperative=False):
                calls.append((list(command), label))
                if len(calls) == 1:
                    raise RuntimeError('midi_backing 失败（退出码 3221225477）；详情见 midi_backing.log。')
            with patch.object(assistant_pipeline, 'run_process', side_effect=crash_then_succeed):
                assistant_pipeline._run_midi_worker(['python', 'midi_bridge.py', str(job), 'backing'], job, 'midi_backing', 'dml')
            assert len(calls) == 2
            assert calls[1][0][-2:] == ['--device', 'cpu'] and calls[1][1] == 'midi_backing_cpu'

            # Already on CPU must not loop on native crash.
            with patch.object(assistant_pipeline, 'run_process', side_effect=RuntimeError('midi_backing 失败（退出码 3221225477）；详情见 midi_backing.log。')):
                try:
                    assistant_pipeline._run_midi_worker(['python', 'midi_bridge.py', str(job), 'backing'], job, 'midi_backing', 'cpu')
                    raise AssertionError('CPU native crash must propagate')
                except RuntimeError:
                    pass

            assert midi_bridge._parse_cli_args(['jobdir', '--device', 'cpu']) == ('jobdir', ['vocals'], False, 'cpu')
            assert midi_bridge._parse_cli_args(['jobdir', 'backing', '--device', 'cpu']) == ('jobdir', ['backing'], False, 'cpu')
            assert midi_bridge._parse_cli_args(['jobdir', '--voices', 'lead', 'backing', '--device', 'cpu']) == ('jobdir', ['lead', 'backing'], True, 'cpu')

        # Run the real bridge/commit path with a deterministic native-engine fixture;
        # preserve a MIDI edited in place without loading large models in this test.
        with tempfile.TemporaryDirectory(dir=ROOT/'work',prefix='native-edit-', ignore_cleanup_errors=True) as temporary:
            import numpy as np
            import soundfile as sf
            import mido
            from vwa.app.common import load_config
            job=Path(temporary)
            (job/'audio').mkdir()
            sf.write(job/'audio/vocals.wav',np.full(44100,.1,dtype='float32'),44100,subtype='FLOAT')
            tools=load_config(False)
            tools.update(vocal2midi=runtime,midi_device='cpu',cpu_threads=4)
            request={'language':'zh','midi_backend':'v2','recognize_lyrics':True,'project_formats':[],
                     'tools':tools,'midi_steps':8,'zh_lyric_mode':'hanzi'}
            atomic_json(job/'request.json',request)
            with patch('inference.API.asr_api.AsrSubprocessSession') as factory:
                worker = factory.return_value
                worker.transcribe.side_effect = TimeoutError('ASR batch 4/16 timed out')
                try:
                    midi_bridge._IsolatedAsr().transcribe(['clip.wav'], cancel_checker=lambda: False)
                except TimeoutError:
                    pass
                else:
                    raise AssertionError('timeout must be propagated')
                assert factory.call_args.kwargs['batch_timeout_sec'] > 180
                worker.close.assert_called_once()
                assert worker.transcribe.call_args.kwargs['cancel_checker']() is False

            def native_fixture(cfg):
                name=Path(cfg.output_filename).stem
                midi=mido.MidiFile(charset='utf8')
                midi.tracks.append(mido.MidiTrack([mido.MetaMessage('set_tempo',tempo=500000),
                    mido.MetaMessage('lyrics',text='测',time=240),mido.Message('note_on',note=60,velocity=80),
                    mido.Message('note_off',note=60,time=480)]))
                midi.save(str(cfg.output_dir/(name+'.mid')))
                for suffix in ('txt','csv'):(cfg.output_dir/(name+'.'+suffix)).write_text('generated',encoding='utf-8')
                if 'ustx' in cfg.output_formats:
                    from types import SimpleNamespace
                    from inference.API.ustx_api import save_ustx
                    from inference.API.vsqx_api import save_vsqx
                    notes=[SimpleNamespace(onset=.25,offset=.75,pitch=60,lyric='测')]
                    save_ustx(notes,cfg.output_dir/(name+'.ustx'),tempo=120)
                    if 'vsqx' in cfg.output_formats:
                        save_vsqx(notes,cfg.output_dir/(name+'.vsqx'),tempo=120,language='zh')
            with patch('application.pipeline.run_auto_lyric_job',side_effect=native_fixture):
                midi_bridge.run(job)
                original=job/'midi/vocals.mid'
                edited=mido.MidiFile(str(original),charset='utf8')
                for message in edited.tracks[0]:
                    if message.type in ('note_on','note_off'):message.note=64
                edited.save(str(original))
                edited_bytes=original.read_bytes()
                midi_bridge.run(job)
            committed=json.loads((job/'midi/report.json').read_text(encoding='utf-8'))
            assert (job/committed['preserved_copies']['mid']).read_bytes()==edited_bytes
            assert len(committed['output_sha256'])==3
            request.update(project_formats=['svp'],export_pitch=False)
            atomic_json(job/'request.json',request)
            with patch('application.pipeline.run_auto_lyric_job',side_effect=native_fixture):
                midi_bridge.run(job)
            import yaml
            native=yaml.safe_load((job/'midi/vocals.ustx').read_text(encoding='utf-8'))
            assert 'pitch' not in native['voice_parts'][0]['notes'][0]
            assert native['voice_parts'][0]['notes'][0]['vibrato']=={'length':0}

        print('PASS: V2 headless runtime, Japanese gap safeguard, memory-aware reuse, failure/cancel cleanup and device isolation')


if __name__ == '__main__':
    unittest.main()
