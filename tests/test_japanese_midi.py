"""Japanese alignment failures must not shift lyrics or break a whole MIDI job."""
import sys
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(APP), os.environ.get('VWA_TEST_V2M_ROOT', str(APP / 'dependencies/vocal2midi2'))]
from vwa.app.common import native_path
os.environ['NUMBA_CACHE_DIR'] = native_path(APP / 'work/test-numba-cache')
from inference.TiFA.aligner import run_tifa_fa
from inference.API import game_api
from vwa.analysis.transcription_quality import japanese_boundaries
from inference.TiFA.align_word import Word, _repair_short_word_boundaries
from vwa.formats.midi_io import merge_voices
from vwa.formats.midi_io import inspect_midi
import mido
import numpy as np


def word(start, end, text):
    return Word(start, end, text, init_phoneme=True)


class JapaneseMidiTests(unittest.TestCase):
    def test_short_word_does_not_bridge_long_silence(self):
        words = [word(0, .8, 'a'), word(.8, .81, 'i'),
                 word(.81, 5, 'SP'), word(5, 5.8, 'u')]
        _repair_short_word_boundaries(words, max_gap_sec=.15)
        self.assertEqual(words[1].end, .81)
        self.assertEqual(len(words), 4)

    def test_short_gap_can_still_be_repaired(self):
        words = [word(0, .8, 'a'), word(.8, .81, 'i'),
                 word(.81, .9, 'SP'), word(.9, 1.7, 'u')]
        logs = _repair_short_word_boundaries(words, max_gap_sec=.15)
        self.assertTrue(logs)
        self.assertEqual(words[1].end, .9)
        self.assertEqual(len(words), 3)

    def test_alignment_cancellation_is_not_swallowed(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as temp:
            (Path(temp) / 'chunk_0.wav').touch()
            with self.assertRaises(InterruptedError):
                run_tifa_fa(SimpleNamespace(timestep=.01), temp, language='ja',
                            g2p_pipeline=object(), cancel_checker=lambda: True)

    def test_invalid_text_is_skipped_without_losing_adjacent_chunks(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            for index in range(3):
                (root / f'chunk_{index}.wav').touch()
                (root / f'chunk_{index}.txt').write_text('bad' if index == 1 else 'valid', encoding='utf-8')

            def convert(text, **kwargs):
                if text == 'bad':
                    raise ValueError('Invalid pronunciation')
                return ['word']

            # Stop healthy chunks at the audio boundary, proving both reach it.
            with patch('inference.TiFA.aligner.encode_paths', return_value=(
                    {'paths': np.ones((1, 1)), 'words': np.ones((1, 1)), 'groups': np.ones((1, 1)),
                     'candidates': np.ones((1, 1))}, [], [])), patch(
                    'inference.TiFA.aligner._load_chunk_waveform', return_value=np.zeros(16)) as wave:
                model = SimpleNamespace(timestep=.01, samplerate=100, hop_size=4, win_size=8,
                                        vocabulary={}, run=lambda *_: {'spectrogram': None, 'maskT': np.zeros(1)})
                run_tifa_fa(model, root, language='ja', g2p_pipeline=SimpleNamespace(convert=convert))
            self.assertEqual([call.args[0].stem for call in wave.call_args_list], ['chunk_0', 'chunk_2'])

    def test_kana_after_unvoiced_mora_stays_on_correct_word(self):
        words = [word(0, .1, 'cl'), word(.1, .5, 'a'), word(.5, .9, 'i')]
        _, voiced, lyrics = japanese_boundaries(words, ['っ', 'あ', 'い'], game_api)
        self.assertEqual([text for text, flag in zip(lyrics, voiced) if flag], ['あ', 'い'])

    def test_pipeline_distinguishes_empty_asr_and_failed_alignment(self):
        from application.config import PipelineConfig
        from inference.pipeline import auto_lyric_hybrid as hybrid, lyric_alignment
        from inference.io.note_io import NoteInfo
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            chunks = [{'waveform': np.zeros(44100, dtype=np.float32), 'offset': float(i)} for i in range(3)]
            cfg = PipelineConfig(audio_path='fixture.wav', output_filename='lead.wav', output_dir=root,
                                 game_model_dir='fixture', tifa_model_path='fixture', asr_model_path='fixture',
                                 device='cpu', language='ja', ts=[0.0], quantization_step=0,
                                 output_formats=['mid'], phoneme_asr_model_path='fixture')
            with patch.object(lyric_alignment.tempfile, 'tempdir', str(root)), \
                 patch.object(hybrid, 'load_audio', return_value=(np.zeros(44100), 44100)), \
                 patch.object(hybrid, '_slice_chunks', return_value=chunks), \
                 patch.object(lyric_alignment, 'run_romaji_asr', return_value=({'chunk_0': ['a'], 'chunk_2': ['i']}, [])) as asr, \
                 patch.object(lyric_alignment, 'run_qwen_asr_and_fa', side_effect=AssertionError('Japanese weights must be retained')), \
                 patch.object(lyric_alignment, 'load_tifa_model', return_value=object()), \
                 patch.object(lyric_alignment, 'run_tifa_fa', return_value=({'chunk_0': ('fixture', 1, [])}, {})), \
                 patch.object(hybrid, 'load_game_model', return_value=object()), \
                 patch.object(hybrid, 'extract_pitches_and_align', return_value=([NoteInfo(.2, .4, 60, 'a')], {0})), \
                 patch.object(hybrid, 'extract_pitches_only', return_value=[NoteInfo(1.2, 1.4, 62), NoteInfo(2.2, 2.4, 64)]) as fallback:
                hybrid.auto_lyric_hybrid_pipeline(**cfg.to_kwargs())
            self.assertEqual(asr.call_args.kwargs['language'], 'ja')
            self.assertEqual([c['offset'] for c in fallback.call_args.args[0]], [1.0, 2.0])
            self.assertEqual(inspect_midi(root / 'lead.mid')['notes'], 3)

    def test_incomplete_midi_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as temp:
            path = Path(temp) / 'incomplete.mid'
            path.write_bytes(b'MThd\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0'
                             b'MTrk\x00\x00\x00\x09\x00\x90\x3c\x64\x83\x60\x80\x3c\x00')
            with self.assertRaisesRegex(ValueError, '结束'):
                inspect_midi(path)

    def test_merged_midi_is_valid_and_has_full_length_tempo_track(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            paths = []
            for voice, pitch, lyric in [('lead', 60, 'あ'), ('backing', 67, 'い')]:
                midi = mido.MidiFile(type=0, charset='utf8')
                midi.tracks.append(mido.MidiTrack([
                    mido.MetaMessage('set_tempo', tempo=500000),
                    mido.MetaMessage('lyrics', text=lyric, time=960),
                    mido.Message('note_on', note=pitch, velocity=100),
                    mido.Message('note_off', note=pitch, time=480)]))
                path = root / (voice + '.mid')
                midi.save(path)
                paths.append((voice, path))
            destination = root / 'voices.mid'
            merge_voices(paths, destination)
            midi = mido.MidiFile(destination, charset='utf8')
            self.assertEqual(len(midi.tracks), 3)
            self.assertEqual([sum(m.time for m in t) for t in midi.tracks], [1440, 1440, 1440])
            self.assertEqual(inspect_midi(destination)['notes'], 2)
            self.assertFalse(any(m.type == 'sysex' for t in midi.tracks for m in t))
            before = destination.read_bytes()
            with patch('vwa.formats.midi_io.inspect_midi', side_effect=ValueError('Invalid MIDI')):
                with self.assertRaises(ValueError):
                    merge_voices(paths, destination)
            self.assertEqual(destination.read_bytes(), before)
            self.assertFalse(destination.with_name(destination.name + '.bvwa-partial').exists())


if __name__ == '__main__':
    (APP / 'work').mkdir(exist_ok=True)
    unittest.main()
