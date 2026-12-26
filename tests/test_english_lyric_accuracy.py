"""English ASR-to-TiFA text and boundary regressions using fixed model evidence."""

import unittest
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace

APP = Path(__file__).resolve().parents[1]

class EnglishLyricAccuracyTests(unittest.TestCase):
    def test_asr_normalization_and_word_boundaries(self):
        runtime = str(APP / 'dependencies/vocal2midi2')
        sys.path.insert(0, runtime)
        self.addCleanup(sys.path.remove, runtime)
        from inference.API import asr_api, game_api, lfa_api
        from inference.LyricFA.tools import english_words
        from vwa.app import common


        def matcher(reference):
            return lfa_api.create_lyric_matcher('en', reference)


        def matched(reference, asr):
            aligner = matcher(reference)
            return aligner.align_lyric_with_asr(
                aligner.process_asr_content(asr)[1], aligner.lyric_text_list, aligner.lyric_phonetic_list)


        # Exact words share apostrophe/Unicode normalization between all inputs.


        assert asr_api._filter_qwen_asr_text_for_lyric_flow(
            "Ｄｏｎ’ｔ use well‑known words, 42 中文.", "en") == "Don't use well-known words"
        assert english_words("Don’t use well‐known words.") == ["Don't", "use", "well-known", "words"]
        assert matched("Don't join well-known words", "Don’t join well‑known words")[1] == "don't join well-known words"
        # Old lexical matching dropped an entirely omitted word and guessed a verse
        # with only a few common words. Correct only narrowly corroborated differences.
        assert matched("we can still find a way today", "we can still find way today")[1] == "we can still find a way today"
        assert matched("we can find a way today", "we can always find a way today")[1] == "we can find a way today"
        assert matched("we will find another way today", "we will find a way today")[1] == "we will find another way today"
        assert matched("we must hold onto never easy", "we must hold on to never easy")[1] == "we must hold onto never easy"
        assert not matched("then i looked far away so alone", "then we said good bye so alone")[1]
        assert not matched("we will sing a song again we will try a song again", "we will bring a song again")[1]
        assert not matched("the wrong song entirely", "different")[1]
        assert not matched("we will sing now", "we will bring now")[1]
        # Do not borrow an end/beginning word from an adjacent slice.
        assert matched("yesterday we will find another way today", "we will find another way")[1] == "we will find another way"

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            directory = Path(folder)
            chars, _ = lfa_api.process_asr_to_phonemes(
                [{'text': "we can still find way today"}, {'text': "you’re not in that song"}],
                [0, 1], directory, 'en',
                matcher("we can still find a way today"),
            )
            assert chars['chunk_0'] == "we can still find a way today".split()
            assert (directory / 'chunk_0.txt').read_text(encoding='utf-8') == "we can still find a way today"
            assert (directory / 'chunk_1.txt').read_text(encoding='utf-8') == "you're not in that song"
            assert (directory / 'chunk_1.lab').read_text(encoding='utf-8') == "you're not in that song"


        def word(text, start, end, phones):
            return SimpleNamespace(text=text, start=start, end=end,
                                   phonemes=[SimpleNamespace(text=p, start=t) for p, t in phones])


        # An overlapping/collapsed onset must keep the word on the first actual
        # positive span, not label it '+' and consume the word silently.
        words = [word("start", .0, .15, [('aa', .01)]),
                 word("echo", .12, .52, [('eh', .121), ('ow', .121)]),
                 word("SP", .52, .8, [])]
        durations, flags, lyrics = game_api.extract_vowel_boundaries(words, ['start', 'echo'], language='en')
        assert all(duration > 0 for duration in durations)
        assert abs(sum(durations) - .8) < 1e-8
        assert [lyric for flag, lyric in zip(flags, lyrics) if flag] == ['start', 'echo']

        # The native worker writes USTX; the product exporter, not the extraction
        # cache, owns final VSQX. Legacy per-voice VSQX previews aren't required.
        from unittest.mock import patch
        import numpy as np


        def render_slots(labels, notes, language):
            durations = np.full(len(labels), .1)
            flags = [int(bool(label)) for label in labels]
            with patch.object(game_api, 'extract_vowel_boundaries', return_value=(durations.tolist(), flags, labels)), \
                 patch.object(game_api, '_run_game_inference_batch', return_value=[
                     (durations, np.array([n != 'rest' for n in notes]), np.full(len(notes), 60.))]), \
                 patch.object(game_api, 'align_notes_to_words', return_value=(notes, durations, [0]*len(notes))):
                rendered, _ = game_api.extract_pitches_and_align(
                    [{'waveform': np.zeros(100), 'offset': 0.}], 100, {'chunk_0': (None, None, [1])},
                    {}, None, [], 0., 0., 0., language=language)
            return [n.lyric for n in rendered]


        assert render_slots(['echo','+','+'], ['rest','C4','C4'], 'en') == ['echo','+']
        assert render_slots(['echo','+'], ['C4','C4'], 'en') == ['echo','+']
        assert render_slots(['echo','','next'], ['rest','rest','C4'], 'en') == ['next']
        assert render_slots(['echo','+'], ['rest','rest'], 'en') == []
        for lang in ('zh','ja'):
            assert render_slots(['echo','+'], ['rest','C4'], lang) == ['+']

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            job = Path(folder)
            native = job / 'midi'
            native.mkdir()
            midi, ustx, vsqx = (native / ('vocals.' + suffix) for suffix in ('mid', 'ustx', 'vsqx'))
            midi.write_bytes(b'MIDI fixture')
            ustx.write_bytes(b'USTX fixture')
            common.atomic_json(native / 'report.json', {
                'cache_schema': 6, 'input_signature': 'fixture', 'midi_sha256': common.file_hash(midi),
                'native_sha256': {'ustx': common.file_hash(ustx)},
            })
            request = {'language': 'en', 'project_formats': ['ustx', 'vsqx', 'svp'], 'midi_backend': 'v2'}
            with patch.object(common, 'midi_signature', return_value='fixture'):
                for language in ('en', 'ja', 'zh'):
                    assert common.completed_voice(job, dict(request, language=language), 'vocals')
                vsqx.write_bytes(b'legacy preview')
                for language in ('en', 'ja', 'zh'):
                    assert common.completed_voice(job, dict(request, language=language), 'vocals')
                ustx.write_bytes(b'corrupted')
                assert not common.completed_voice(job, request, 'vocals')

        print('PASS: English source text, conservative reference matching, vowel boundaries and cache resume')


if __name__ == '__main__':
    unittest.main()
