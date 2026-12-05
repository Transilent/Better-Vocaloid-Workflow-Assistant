"""Synthetic coverage for the initial automatic-tempo implementation."""
from pathlib import Path
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import json

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from vwa.analysis.tempo_estimator import estimate_tempo
from vwa.formats.music_timing import effective_bpm, resolve_tempo
from vwa.analysis.transcription_quality import build_transcription_review_items
from vwa.analysis.vocal_analyzer import analyze_dry_vocal_health
from vwa.formats.midi_io import write_review_csv


class TempoTests(unittest.TestCase):
    def test_click_tracks_and_fallback(self):
        rate = 11025
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            path = Path(directory) / 'test.wav'
            for bpm in (96, 128, 131.8, 150):
                samples = np.zeros(30 * rate)
                pulse = np.exp(-np.arange(1000) / 150) * np.sin(2 * np.pi * 100 * np.arange(1000) / rate)
                for time in np.arange(0, 29.8, 60 / bpm):
                    start = int(time * rate)
                    samples[start:start + len(pulse)] += pulse
                sf.write(str(path), samples, rate)
                result = estimate_tempo(path)
                self.assertEqual(result['status'], 'estimated')
                self.assertAlmostEqual(result['effective_bpm'], bpm, delta=.5)
                if bpm == 131.8:
                    self.assertEqual(result['effective_bpm'], 132.)
            for samples in (np.zeros(30 * rate), np.random.default_rng(7).normal(0, .05, 30 * rate)):
                sf.write(str(path), samples, rate)
                self.assertEqual(estimate_tempo(path)['tempo_source'], 'fallback_default')

    def test_manual_override(self):
        analysis = {'estimated_bpm': 132., 'tempo_source': 'auto_estimated', 'confidence': .9}
        self.assertEqual(effective_bpm({'bpm': 90, 'tempo_analysis': analysis}), 90.)
        self.assertEqual(effective_bpm({'bpm': None, 'tempo_analysis': analysis}), 132.)
        self.assertEqual(resolve_tempo({})['tempo_source'], 'fallback_default')

    def test_four_minute_runtime(self):
        rate = 11025
        samples = np.zeros(rate * 240, dtype=np.float32)
        pulse = np.exp(-np.arange(1000) / 150) * np.sin(2 * np.pi * 100 * np.arange(1000) / rate)
        for moment in np.arange(0, 239.8, 60 / 128):
            start = int(moment * rate)
            samples[start:start + len(pulse)] += pulse
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            path = Path(directory) / 'long.wav'
            sf.write(str(path), samples, rate)
            started = time.perf_counter()
            result = estimate_tempo(path)
            self.assertLess(time.perf_counter() - started, 2.)
            self.assertEqual(result['effective_bpm'], 128.)


class ReviewTests(unittest.TestCase):
    def test_categories_dedup_and_cap(self):
        def result(values):
            values = np.asarray(values, dtype=float)
            return SimpleNamespace(midi_pitch=values, voiced_mask=np.isfinite(values), time_step_seconds=.01)
        def categories(notes, values, **kwargs):
            return build_transcription_review_items(notes, pitch_result=result(values), **kwargs)
        note = {'start': 0., 'end': .3, 'pitch': 72, 'lyric': 'a'}
        review = categories([note], [60.] * 30, reference_lyrics='你好')
        self.assertEqual(review['items'][0]['category'], 'octave_or_pitch')
        self.assertIn('lyric_suspect', review['items'][0]['secondary_tags'])
        self.assertEqual(review['items'][0]['suggested_action']['delta'], -12)
        self.assertEqual(categories([{'start': 0, 'end': .05, 'pitch': 60}], [np.nan] * 5)['items'][0]['category'], 'ghost_note')
        self.assertEqual(categories([{'start': 0, 'end': .05, 'pitch': 60}], [60.] * 5)['items'][0]['category'], 'short_ornament')
        self.assertEqual(categories([{'start': 0, 'end': .3, 'pitch': 60}], [61.5] * 30)['items'][0]['category'], 'mild_pitch_offset')
        self.assertEqual(categories([{'start': 0, 'end': .4, 'pitch': 60}], [60.] * 20 + [63.] * 20)['items'][0]['category'], 'under_segmented')
        notes = [{'start': 0, 'end': .12, 'pitch': 60, 'lyric': 'a'}, {'start': .12, 'end': .3, 'pitch': 60, 'lyric': '-'}]
        self.assertEqual(categories(notes, [60.] * 30)['items'][0]['category'], 'over_segmented')
        gap = {'start': 1., 'end': 1.2, 'status': 'voiced_uncovered', 'pitch_evidence': {'median': 65}, 'lyric': '你'}
        self.assertEqual(categories([], [], coverage_gaps=[gap])['items'][0]['category'], 'missed_syllable')
        self.assertEqual(categories([{'start': 0, 'end': .3, 'pitch': 60, 'lyric': '你'}], [60.] * 30, falsetto_series=[{'time': .15, 'confidence': .9}])['items'][0]['category'], 'falsetto_flip')
        many = [{'start': i, 'end': i + .2, 'pitch': 60, 'lyric': ''} for i in range(70)]
        capped = build_transcription_review_items(many, reference_lyrics='你好')
        self.assertEqual(len(capped['items']), 60)
        self.assertTrue(capped['summary']['truncated'])
        self.assertEqual([item['start'] for item in capped['items']], list(range(60)))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            path = Path(directory) / 'review.csv'
            write_review_csv(path, review['items'])
            self.assertEqual(path.read_text(encoding='utf-8-sig').splitlines()[0], '声部,开始秒数,结束秒数,MIDI音高,原因')

    def test_vocal_health(self):
        from scipy.signal import fftconvolve
        rate = 16000
        times = np.arange(rate * 6) / rate
        clean = .15 * np.sin(2 * np.pi * 180 * times) * ((times % 1) < .35)
        impulse = np.exp(-np.arange(rate) / (.22 * rate)) * np.random.default_rng(2).normal(0, .04, rate)
        impulse[0] = 1
        wet = fftconvolve(clean, impulse)[:len(clean)]
        samples = [('clean', clean), ('heavy_reverb', wet),
                   ('heavy_reverb', np.stack([clean + .4 * wet, clean - .4 * wet], axis=1)),
                   ('weak_signal', clean * 0)]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            for expected, audio in samples:
                path = Path(directory) / 'voice.wav'
                sf.write(str(path), audio, rate)
                self.assertEqual(analyze_dry_vocal_health(path)['clarity'], expected)

    def test_dual_report_and_csv(self):
        from vwa.preparation import pipeline
        from vwa.formats import midi_io
        from vwa.state import task_contract
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            job = Path(directory)
            for voice in ('lead', 'backing'):
                folder = job / 'midi' / voice
                folder.mkdir(parents=True)
                item = {'start': 1., 'end': 1.2, 'pitch': 60, 'reason': 'review',
                        'tier': 'high', 'severity': 'high', 'category': 'ghost_note',
                        'suggested_action': {'high_confidence': True}}
                (folder / 'report.json').write_text(json.dumps({'review_items': [item]}), encoding='utf-8')
            (job / 'separation-report.json').write_text(json.dumps({'tempo_analysis': {'effective_bpm': 128}, 'dry_vocal_health': {'clarity': 'clean'}}), encoding='utf-8')
            (job / 'midi' / 'voices.mid').write_bytes(b'mock')
            with patch.object(pipeline, 'resolve_tools', return_value={'midi_device': 'cpu'}), \
                 patch.object(pipeline, 'completed_voice', return_value=True), \
                 patch.object(task_contract, 'index_voice'), \
                 patch.object(midi_io, 'merge_voices', return_value={}):
                pipeline.midi(job, {'tools': {}, 'voice_mode': 'dual'})
            report = json.loads((job / 'midi' / 'report.json').read_text(encoding='utf-8'))
            self.assertEqual(report['review_summary']['total'], 2)
            self.assertEqual(report['dry_vocal_health']['clarity'], 'clean')
            self.assertEqual(report['tempo_analysis']['effective_bpm'], 128)
            self.assertEqual(len((job / 'midi' / '需要核对的音符.csv').read_text(encoding='utf-8-sig').splitlines()), 3)


if __name__ == '__main__':
    unittest.main()
