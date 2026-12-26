"""Exercise the English preparation and editor-export boundaries with fixed acoustic predictions."""

from functools import partial
import unittest
import os
import json
import logging
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import xml.etree.ElementTree as ET

import mido
import numpy as np
import soundfile as sf

APP = Path(__file__).resolve().parents[1]
from vwa.app.common import atomic_json, clean_lyrics
from vwa.state.project_state import save_preparation_status
from vwa.preparation.preparation_languages import load_preparation_request
from vwa.app.v2m_runtime import configure
from vwa.formats.midi_bridge import run


class PreparationEnglishTests(unittest.TestCase):
    def test_lyric_alignment_and_editor_export(self):
        V2 = Path(os.environ.get('VWA_TEST_V2M_ROOT', APP / 'dependencies/vocal2midi2'))
        configure(V2, pitch_only=True)
        from application import pipeline as backend_pipeline
        from inference.API import asr_api, game_api
        from inference.pipeline import auto_lyric_hybrid as hybrid, lyric_alignment

        from vwa.app.common import inference_inputs
        from vwa.app.dependency_profiles import task_features
        from vwa.preparation.lyrics_sources import from_file
        from vwa.preparation.pipeline import create_job
        from vwa.preparation.preparation_commands import (
            PreparationDraft, create_from_draft, make_preset_document, progress_view, selected_component_issues,
        )
        from vwa.formats.project_exports import export_projects, read_ustx
        from vwa.formats.lyrics_io import midi_cues
        from vwa.tuning.tuning_timeline import ProjectNotes, split_batch_lyrics
        from vwa.tuning.tuning_workflow import read_project
        import yaml


        def make_word(text, start, end, phones):
            return SimpleNamespace(text=text, start=start, end=end,
                                   phonemes=[SimpleNamespace(text=phone, start=onset) for phone, onset in phones])


        def midi_events(path):
            return [event.text for track in mido.MidiFile(path, charset='utf8').tracks
                    for event in track if event.type == 'lyrics']


        def fake_game(**kwargs):
            assert kwargs['language'] == 'en'
            predictions = []
            for durations in kwargs['known_durations_np']:
                if np.any(durations):
                    predictions.append((np.array([.02, .16, .08, .22, .19, .23, .10]),
                                        np.array([False, True, True, True, True, True, False]),
                                        np.array([0, 60, 62, 64, 65, 67, 0])))
                else:
                    predictions.append((np.array([1.0]), np.array([True]), np.array([63])))
            return predictions


        with (tempfile.TemporaryDirectory(dir=APP, prefix='english-preparation-', ignore_cleanup_errors=True) as folder,
              patch('vwa.analysis.expression_component.status', return_value={'ready': True})):
            root = Path(folder)
            audio = root / 'reference.wav'
            sr = 44100
            signal = .25 * np.sin(np.arange(sr * 2) * (2 * np.pi * 262 / sr))
            sf.write(audio, signal, sr)
            raw_reference = 'Don’t melody.\nFlimzork'
            cleaned = "Don't melody Flimzork"
            assert clean_lyrics('Don’t use well‑known words, 42!', language='en') == "Don't use well-known words"
            assert clean_lyrics('春 风', language='zh') == '春风'
            text = root / 'lyrics.txt'
            text.write_text('Lyrics: TEST\n' + raw_reference, encoding='utf-8')
            draft = (PreparationDraft(music_path=str(audio), voice_mode='single').edit('language', 'en')
                     .edit('output_directory', str(root / 'tasks'))
                     .apply_lyrics('lead', from_file(text)))
            assert draft.view['lyrics'] == "Don't melody\nFlimzork"
            document = make_preset_document(draft, 'English fixture')
            assert document['payload']['options']['project_formats'] == ['svp']
            assert 'lyrics' not in document['payload']['options']
            with (patch('vwa.app.feature_components.status', return_value={'ready': False}),
                  patch('vwa.app.vwa_paths.resolve_component_path', side_effect=root.joinpath)):
                assert 'Qwen3-ASR' in selected_component_issues(draft)[0]
                assert not selected_component_issues(draft.edit('recognize_lyrics', False))
                assert any('日语读音模型' in issue for issue in selected_component_issues(draft.edit('language', 'ja')))
            tifa_marker = root / 'dependencies/vocal2midi2/models/tifa-1.0-onnx/model.onnx'
            tifa_marker.parent.mkdir(parents=True)
            tifa_marker.touch()
            with (patch('vwa.app.feature_components.status', return_value={'ready': True}),
                  patch('vwa.app.vwa_paths.resolve_component_path', side_effect=root.joinpath)):
                assert not selected_component_issues(draft)
                job = create_from_draft(draft.edit('export_pitch', False))
            request = json.loads((job / 'request.json').read_text(encoding='utf-8'))
            request['tools']['vocal2midi'] = str(V2)
            if ffmpeg := os.environ.get('VWA_TEST_FFMPEG'):
                request['tools']['ffmpeg'] = ffmpeg
            atomic_json(job / 'request.json', request)
            assert request['midi_backend'] == 'v2' and request['alignment_engine'] == 'tifa'
            assert request['project_formats'] == ['svp'] and request['lyrics'] == cleaned
            assert request['lyric_lines'] == ["Don't melody", 'Flimzork']
            assert draft.edit('language', 'ja').preferences()['midi_backend'] == 'v2'
            assert draft.edit('language', 'ja').preferences()['project_formats'] == ['svp']
            assert {'tifa', 'chinese'} <= task_features(request, {'midi'})
            assert 'alignment' not in task_features(request, {'midi'})
            assert {'tifa', 'kashi-g2p', 'japanese'} <= task_features({**request, 'language': 'ja'}, {'midi'})
            assert 'japanese' not in task_features(request, {'midi'})
            assert not {'alignment', 'tifa', 'kashi-g2p', 'chinese', 'japanese'} & task_features({**request, 'recognize_lyrics': False}, {'midi'})
            cli_job = create_job(local_music=audio, language='en', parent=root / 'tasks', remember=False)
            cli_request = json.loads((cli_job / 'request.json').read_text(encoding='utf-8'))
            assert (cli_request['midi_backend'], cli_request['alignment_engine']) == ('v2', 'tifa')
            explicit = create_job(local_music=audio, language='en', project_formats=['vsqx', 'svp'],
                                  parent=root / 'tasks', remember=False)
            assert json.loads((explicit / 'request.json').read_text(encoding='utf-8'))['project_formats'] == ['vsqx', 'svp']
            disabled = create_job(local_music=audio, language='en', project_formats=['vsqx', 'svp'],
                                  project_export_enabled=False, parent=root / 'tasks', remember=False)
            assert json.loads((disabled / 'request.json').read_text(encoding='utf-8'))['project_formats'] == []
            try:
                create_job(local_music=audio, language='en', parent=root / 'tasks', remember=False, midi_backend='v1')
            except ValueError as error:
                assert '音符提取' in str(error)
            else:
                raise AssertionError('English preparation unexpectedly allowed Vocal2Midi v1')

            assert asr_api.QWEN_ASR_LANGUAGE_NAMES['en'] == 'English'
            assert asr_api._filter_qwen_asr_text_for_lyric_flow('Don’t sing 42 中文 words.', 'en') == "Don't sing words"

            (job / 'audio').mkdir()
            sf.write(job / 'audio/vocals.wav', signal, sr)
            sf.write(job / 'audio/instrumental.wav', signal, sr)
            signature = inference_inputs(job, request, 'vocals')
            assert signature['lyric_mode'] == 'word' and 'asr_model' in signature['models']
            assert 'phoneme_asr_model' not in signature['models']
            assert signature['alignment'] == 'tifa' and 'tifa_model' in signature['models']
            assert 'hfa_model' not in signature['models']
            from inference.TiFA.g2p.preprocessors.simple import FilterPunctuation
            assert FilterPunctuation().process(["奧利佛‧薩克斯〈演講〉「是」", "don't"]) == [
                "奧利佛", "薩克斯", "演講", "是", "don't"]
            def check_tifa_config(cfg):
                assert Path(cfg.tifa_model_path) == V2 / 'models/tifa-1.0-onnx'
                assert Path(cfg.kashi_g2p_model_path) == V2 / 'models/kashi-g2p-onnx'
                raise StopIteration

            with (patch('vwa.formats.midi_bridge.configure', side_effect=partial(configure, pitch_only=True)),
                  patch('vwa.analysis.transcription_quality.install'),
                  patch.object(backend_pipeline, 'run_auto_lyric_job', side_effect=check_tifa_config) as run_tifa):
                try:
                    run(job, 'vocals')
                except StopIteration:
                    pass
                else:
                    raise AssertionError('The test must stop before running the models')
                run_tifa.assert_called_once()

            request_file = job / 'request.json'
            atomic_json(request_file, {**request, 'midi_backend': 'v1', 'alignment_engine': 'hfa'})
            historical_bytes = request_file.read_bytes()
            loaded = load_preparation_request(job)
            assert (loaded['midi_backend'], loaded['alignment_engine']) == ('v2', 'tifa')
            assert inference_inputs(job, loaded, 'vocals') == signature
            assert request_file.read_bytes() == historical_bytes

            chunks = [{'waveform': signal[:sr], 'offset': 0.0}, {'waveform': signal[sr:], 'offset': 1.0}]

            def fake_tifa(model, directory, language, **_kwargs):
                assert language == 'en'
                assert (directory / 'chunk_0.txt').read_text(encoding='utf-8') == "don't melody"
                assert (directory / 'chunk_1.txt').read_text(encoding='utf-8') == 'flimzork'
                words = [make_word("don't", 0, .22, [('d', 0), ('ow', .02), ('n', .16)]),
                         make_word('melody', .22, .90, [('m', .22), ('eh', .26), ('ax', .48), ('iy', .67)]),
                         make_word('SP', .90, 1.0, [])]
                # The second chunk has text but no acoustic alignment.
                return {'chunk_0': (None, 1., words)}, {}

            with (patch('vwa.formats.midi_bridge.configure', side_effect=partial(configure, pitch_only=True)),
                  patch.object(backend_pipeline, '_validate_model_paths'),
                  patch.object(hybrid, '_extract_pitch_curve', return_value=None),
                  patch.object(hybrid, '_slice_chunks', return_value=chunks),
                  patch.object(lyric_alignment, 'batch_transcribe_asr',
                               return_value=([{'text': "Don't melody"}, {'text': 'Flimzork'}], [0, 1])) as asr,
                  patch.object(lyric_alignment, 'load_tifa_model', return_value=object()),
                  patch.object(lyric_alignment, 'run_tifa_fa', side_effect=fake_tifa),
                  patch.object(hybrid, 'load_game_model', return_value=object()),
                  patch.object(game_api, '_run_game_inference_batch', side_effect=fake_game)):
                logging.basicConfig(level=logging.INFO)
                run(job, 'vocals')
                assert request_file.read_bytes() == historical_bytes
                assert asr.call_args.kwargs['language'] == 'en'
                assert Path(asr.call_args.kwargs['asr_model_path']).name == 'Qwen3-ASR-1.7B-dml'
                midi = job / 'midi/vocals.mid'
                markers = ["don't", '-', 'melody', '+', '+']
                assert midi_events(midi) == markers, midi_events(midi)
                report = json.loads((job / 'midi/report.json').read_text(encoding='utf-8'))
                alignment = report['alignment']
                assert alignment['state'] == 'partial' and alignment['word_events'] == 2, alignment
                assert alignment['fallback'] == [{'chunk': 1, 'start': 1.0, 'end': 2.0,
                                                 'reason': 'no_tifa_alignment'}]
                save_preparation_status(job, {'state': 'done', 'steps': {'midi': {'state': 'done'}}})
                assert progress_view(job)['lyric_notices'] == [{'voice': 'vocals', 'state': 'partial', 'chunks': 1}]
                assert [cue.text for cue in midi_cues(midi, reference_lines=["Don't melody"], language='en')] == ["don't melody"]
                # The default is SVP only. Exercise all three editor exports explicitly.
                request = dict(request, project_formats=['svp', 'ustx', 'vsqx'])
                projects = export_projects(job, request)
                project = read_ustx(job / 'exports/voices.ustx')
                notes = project['voice_parts'][0]['notes']
                assert [note['lyric'] for note in notes[:5]] == ["don't", '+~', 'melody', '+', '+']
                reference = project['wave_parts'][0]['relative_path']
                assert (job / 'exports' / reference).resolve() == job / 'audio/instrumental.wav'
                svp = json.loads((job / 'exports/voices.svp').read_bytes().rstrip(b'\x00'))
                assert svp['tracks'][0]['mainRef']['database']['languageOverride'] == 'english'
                assert svp['tracks'][0]['mainRef']['database']['phonesetOverride'] == 'arpabet'
                assert [note['lyrics'] for note in svp['tracks'][0]['mainGroup']['notes'][:5]] == markers
                vsqx = ET.parse(job / 'exports/voices.vsqx')
                assert vsqx.findtext('.//{*}vVoice/{*}bs') == vsqx.findtext('.//{*}singer/{*}bs') == '1'
                assert vsqx.findtext('.//{*}vVoice/{*}pc') == vsqx.findtext('.//{*}singer/{*}pc') == '4'
                assert [row.findtext('{*}y') for row in vsqx.findall('.//{*}note')[:5]] == markers
                assert [row.findtext('{*}p') for row in vsqx.findall('.//{*}note')[:5]] == [
                    'd @U', '- n t', 'm e', 'l0 @', 'd i:'
                ]
                score_path = job / 'exports/voices.vsqx'
                timeline = ProjectNotes.load(score_path)
                first, = timeline.matches("Don't")
                edited, changes = timeline.score_editor.materialize(
                    read_project(score_path), [{'note_id': first['id'], 'lyric': 'leave'}])
                elements = ET.fromstring(edited['xml']).findall('.//{*}note')
                assert [row.findtext('{*}p') for row in elements[:2]] == ['l0 i:', '- v']
                assert [row.findtext('{*}y') for row in elements[:2]] == ['leave', '-']
                assert changes[0]['native_fields']['continuation_phonemes'][0]['after'] == '- v'
                protected = root / 'locked.vsqx'
                vsqx.findall('.//{*}note')[1].find('{*}p').set('lock', '1')
                vsqx.write(protected, encoding='utf-8', xml_declaration=True)
                locked = ProjectNotes.load(protected)
                first, = locked.matches("Don't")
                try:
                    locked.score_editor.validate_lyric(first['id'], 'leave')
                except ValueError as error:
                    assert '保护' in str(error)
                else:
                    raise AssertionError('A locked English continuation was overwritten.')
                assert next(item for item in projects['outputs'] if item['file'].endswith('.vsqx'))['english_pronunciation']['notes'] == len(notes)
                native = job / 'midi/vocals.ustx'
                score = read_ustx(native)
                source_notes = score['voice_parts'][0]['notes']
                replacement = ["Don't", '+*', 'Flimzork', '+2', '+']
                for note, lyric in zip(source_notes, replacement):
                    note['lyric'] = lyric
                native.write_text(yaml.safe_dump(score, allow_unicode=True, sort_keys=False), encoding='utf-8')
                timeline = ProjectNotes.load(native)
                assert timeline.matches("don’t")[0]['lyric'] == "Don't"
                assert split_batch_lyrics("Don't, well‑known!") == ["Don't", 'well‑known']
                phrase = list(timeline.notes.values())[:5]
                rows, unused = timeline.lyric_batch(phrase[0]['trackId'], phrase[0]['start'], phrase[-1]['end'],
                                                   'Don’t well-known')
                assert not unused and [row['after'] for row in rows] == ['Don’t', '+*', 'well-known', '+2', '+']
                assert [row['preserved'] for row in rows] == [False, True, False, True, True]
                assert not any(row.get('blocked') for row in rows)
                candidate = export_projects(job, request)
                vsqx_result = next(item for item in candidate['outputs'] if item['file'].endswith('.vsqx'))
                reasons = [item['reason'] for item in vsqx_result['english_pronunciation']['reviews']]
                assert 'numbered_continuation' in reasons and 'unknown_word' in reasons
                assert read_ustx(job / 'exports/voices.ustx')['voice_parts'][0]['notes'][3]['lyric'] == '+2'
                save_preparation_status(job, {'state': 'done', 'steps': {'midi': {'state': 'done'}, 'exports': {'state': 'done'}}})
                assert progress_view(job)['vsqx_pronunciation_reviews'] == vsqx_result['english_pronunciation']['review_count']

                # A legacy + after a dictionary-attested monosyllable is a hold.
                # Best-effort recovery is local to VSQX; USTX keeps its original token.
                for note, lyric in zip(source_notes, ['saw', '+', 'melody', '+', '+']):
                    note['lyric'] = lyric
                native.write_text(yaml.safe_dump(score, allow_unicode=True, sort_keys=False), encoding='utf-8')
                export_projects(job, request)
                native_rows = ET.parse(score_path).findall('.//{*}note')
                assert [row.findtext('{*}y') for row in native_rows[:5]] == ['saw', '-', 'melody', '+', '+']
                assert [row.findtext('{*}p') for row in native_rows[:5]] == ['s O:', '-', 'm e', 'l0 @', 'd i:']
                assert read_ustx(job / 'exports/voices.ustx')['voice_parts'][0]['notes'][1]['lyric'] == '+'

                # Validation inspects the emitted phonemes, not merely note count or
                # converter-normalized lyrics. Neither a changed y nor p may commit.
                from vwa.formats import project_exports as exporter
                real_restore = exporter.restore_vsqx_lyrics
                good_bytes = score_path.read_bytes()
                for xml_field, bad_value in [('y', '+~'), ('p', '4 a')]:
                    def corrupt_during_write(path, project_model, language):
                        info = real_restore(path, project_model, language)
                        xml = ET.parse(path)
                        xml.findall('.//{*}note')[1].find('{*}' + xml_field).text = bad_value
                        xml.write(path, encoding='utf-8')
                        return info

                    source_notes[0]['lyric'] = 'go'
                    native.write_text(yaml.safe_dump(score, allow_unicode=True, sort_keys=False), encoding='utf-8')
                    with patch.object(exporter, 'restore_vsqx_lyrics', side_effect=corrupt_during_write):
                        try:
                            export_projects(job, request)
                        except ValueError as error:
                            assert 'VSQX 歌词或延音音素回读不一致' in str(error)
                        else:
                            raise AssertionError(f'VSQX accepted corrupt {xml_field}')
                    assert score_path.read_bytes() == good_bytes
                    assert not score_path.with_name('voices.pending.vsqx').exists()

                atomic_json(job / 'request.json', {**request, 'recognize_lyrics': False})
                asr.reset_mock()
                run(job, 'vocals')
                assert not asr.called and not midi_events(midi)
                assert json.loads((job / 'midi/report.json').read_text(encoding='utf-8'))['alignment']['state'] == 'disabled'
                atomic_json(job / 'request.json', request)
                asr.return_value = ([{'text': ''}, {'text': ''}], [0, 1])
                run(job, 'vocals')
                alignment = json.loads((job / 'midi/report.json').read_text(encoding='utf-8'))['alignment']
                assert alignment['state'] == 'unavailable' and alignment['pitch_only_chunks'] == 2
                assert all(item['reason'] == 'no_asr_text' for item in alignment['fallback'])


        print('PASS: English preparation, native lyrics and pitch, editing, unknown words, and three-format round trips')


if __name__ == '__main__':
    unittest.main()
