"""Tuning review and diff regression tests."""
from __future__ import annotations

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


import importlib.util

import os


from time import monotonic


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None


class PhraseWorkspaceTests(unittest.TestCase):
    def test_audition(self):
        from vwa.tuning.review_audio_preview import ReviewAudioPreview, extract_audition_slice_wav
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            voice = Path(tmp) / 'dry.wav'
            rate = 24000
            sf.write(voice, .25 * np.sin(2*np.pi*231*np.arange(rate*2)/rate), rate)
            notes = [dict(start=.75, end=1.25, pitch=69)]

            def render(mode, gain=.25):
                path, duration = extract_audition_slice_wav(
                    voice if mode != 'piano' else None, .5, 1.5, out_dir=tmp,
                    pad_sec=0, notes=notes, balance=gain, mode=mode)
                samples, hz = sf.read(path)
                self.assertEqual(duration, 1.)
                self.assertEqual(len(samples), hz)
                self.assertGreater(np.max(abs(samples)), .05)
                return samples

            dry = render('vocal')
            mix = render('both')
            piano = render('piano')
            np.testing.assert_array_equal(render('both', 0), dry)
            np.testing.assert_array_equal(mix[:6000], dry[:6000])
            np.testing.assert_array_equal(mix[18000:], dry[18000:])
            self.assertGreater(np.max(abs(mix - dry)), .04)
            self.assertEqual(np.argmax(abs(np.fft.rfft(mix))), 231)
            self.assertEqual(np.argmax(abs(np.fft.rfft(piano))), 440)
            preview = ReviewAudioPreview(hardware_playback=False)
            self.assertTrue(preview.play(None, .5, 1.5, mode='piano', loop=True, notes=notes, out_dir=tmp))
            self.assertTrue(preview.playing)
            preview.stop()
            self.assertFalse(preview.last_slice_info['path'].exists())

    def test_crossfade_and_reference(self):
        from tests.factories import sample_svp_dict as _sample_svp_dict
        from vwa.tuning.style_helpers import _range_gate
        from vwa.tuning.tuning_engine import process_project
        from vwa.tuning.style_presets import region_settings

        times = np.linspace(.95, 1.05, 21)
        left = _range_gate(times, (0., 1.05), (.02, .1))
        right = _range_gate(times, (.95, 2.), (.1, .02))
        np.testing.assert_allclose(left + right, 1.)
        self.assertAlmostEqual(left[10], .5)
        data = _sample_svp_dict()
        curve = data['tracks'][0]['mainGroup']['parameters']['pitchDelta']
        curve.update(mode='linear', points=[0, 40, 705600000 * 4, 40])
        regions = region_settings([dict(start=i, end=i+1, source=mode, preset=card, pitch=True,
                                        pitch_amount=.5, transition_ms=100, track_index=0)
                                   for i, (mode, card) in enumerate([('reference', 'none'), ('style', 'bold')])])
        result, _ = process_project(data, {'track_indices': [0], 'style_regions': regions}, finalize=False)
        points = result['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points']
        levels = np.interp([705600000, 1411200000, 2116800000], points[::2], points[1::2])
        np.testing.assert_allclose(levels, [20., 10., 0.], atol=.5)
        self.assertEqual(curve['points'][1], 40)

    def test_format_note_lyrics_pinyin_spacing(self):
        from vwa.analysis.phrase_segmenter import format_note_lyrics

        self.assertEqual(
            format_note_lyrics(['wo', 'lian', 'ai', '-', 'de', 'gun', 'tang', '+', 'suan', 'se']),
            'wo lian ai de gun tang suan se',
        )
        self.assertEqual(format_note_lyrics(['我', '恋', '-', '爱', '了']), '我恋爱了')

    @classmethod
    def setUpClass(cls):
        if HAS_PYSIDE6:
            from PySide6.QtGui import QGuiApplication
            import gc
            # Release the preceding workspace on the GUI thread before starting new workers.
            gc.collect()
            cls._app = QGuiApplication.instance() or QGuiApplication([])

    @unittest.skipUnless(HAS_PYSIDE6, 'PySide6 not installed')
    def test_workspace(self):
        from PySide6.QtCore import QObject, qInstallMessageHandler
        from PySide6.QtTest import QTest
        from tests.factories import sample_svp_dict as _sample_svp_dict
        from vwa.preparation.lyrics_sources import save_reference_lyrics
        from vwa.state.project_state import load_confirmed_phrases, update_project
        from vwa.ui.quick_app import create_workspace

        def wait(condition):
            deadline = monotonic() + 15
            while not condition() and monotonic() < deadline:
                QTest.qWait(25)
            self.assertTrue(condition())

        app = self._app
        warnings = []
        old = qInstallMessageHandler(lambda kind, context, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, old)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root_tmp = Path(tmp)
            pinyin_job = root_tmp / 'pinyin_job'
            pinyin_job.mkdir()
            pinyin_source = pinyin_job / 'pinyin.svp'
            pdata = _sample_svp_dict()
            step = 705600000 // 2
            pinyin = ['wo', 'lian', 'ai', 'de', 'suo', 'yi', 'shen', 'shou']
            pdata['tracks'][0]['mainGroup']['notes'] = [
                {'onset': i * step + (step * 4 if i >= 4 else 0), 'duration': step - 20000000,
                 'pitch': 60 + (i % 4), 'lyrics': syl}
                for i, syl in enumerate(pinyin)
            ]
            pinyin_source.write_text(json.dumps(pdata), encoding='utf-8')
            update_project(pinyin_job, {'title': 'Pinyin'})

            job = root_tmp / 'main_job'
            job.mkdir()
            source = job / 'test.svp'
            data = _sample_svp_dict()
            notes = data['tracks'][0]['mainGroup']['notes']
            notes.extend([{**n, 'onset': n['onset'] + 705600000 * 6} for n in notes])
            source.write_text(json.dumps(data), encoding='utf-8')
            update_project(job, {'title': 'B2'})
            save_reference_lyrics(job, None, raw_text='你好！\n世界。\n你好世界。')
            engine, window, bridge, _ = create_workspace(app, root=ROOT, show=True, viewport=(1280, 800), scale=100)
            try:
                bridge.navigate('tuning', skip_song_apply=True)
                t = bridge.tuning
                # Part 1: B2-R / B3 Chinese-pinyin workflow, Hanzi attachment, batch apply/distill & live curve refresh.
                t.load_song_project(str(pinyin_source), str(pinyin_job))
                wait(lambda: t.project is not None and not t.worker.kind and window.findChild(QObject, 'tuningTabs'))
                wait(lambda: window.findChild(QObject, 'tuningPage').isVisible())
                directory = t.phrases
                self.assertTrue(directory.pinyinDominant)
                self.assertEqual(directory.rows[0]['score'], 'wo lian ai de')
                self.assertFalse(directory.hasReferenceAudio)
                caps = directory.hostCapabilities
                self.assertTrue(caps['available'])
                self.assertIn('响度/力度', caps['direct'])
                self.assertTrue(directory.attachReferenceLyrics('我恋爱的。\n所以伸手。'))
                wait(lambda: not t.worker.kind)
                self.assertEqual([n['lyric'] for n in directory.notes()], pinyin)
                self.assertEqual(directory.rows[0]['lyric'], '我恋爱的。')
                self.assertEqual(directory.rows[0]['score'], 'wo lian ai de')
                self.assertTrue(directory.rows[0]['hasReferenceLyric'])
                t.auditionPhrase('both', .25, False)
                self.assertIn('轻钢琴', t.reviewNotice)
                t.stopReviewAudio()
                window.findChild(QObject, 'tuningTabs').activated.emit(1)
                QTest.qWait(80)
                toggle = window.findChild(QObject, 'tuningManualDrawToggle')
                self.assertIsNotNone(toggle)
                self.assertFalse(bool(toggle.property('selected')))
                directory.selectBatch('all')
                self.assertEqual(directory.selected, {0, 1})
                directory.selectBatch('only_active')
                self.assertEqual(len(directory.selected), 1)
                directory.selectBatch('invert')
                self.assertEqual(len(directory.selected), 1)
                directory.toggleSelect(0)
                directory.toggleSelect(1)
                directory.selectIndices([0, 1])
                self.assertEqual(directory.selected, {0, 1})
                window.findChild(QObject, 'phraseSource').activated.emit(1)
                prev_rev = t.gpuCurveRevision
                window.findChild(QObject, 'applyPhraseStyle').clicked.emit()
                self.assertEqual(len(t.regions), 2, t.reviewNotice)
                wait(lambda: not t._curve_worker.kind and directory.curvePreviewStatus['hasStylePitch'])
                self.assertGreater(t.gpuCurveRevision, prev_rev)
                board = t.styleBoard
                with patch.object(board, 'learn_phrases') as learn:
                    directory.distillIndices([0, 1], 'Batch Style')
                    self.assertTrue(learn.called)
                    self.assertEqual(learn.call_args.args[1], 'Batch Style')
                    self.assertEqual(len(learn.call_args.args[0]), 1)
                    QTest.qWait(80)
                    self.assertEqual(bridge.tuningTab, 0)
                    self.assertTrue(window.findChild(QObject, 'tuningInlineDistillCard').isVisible())
                window.findChild(QObject, 'tuningCloseInlineDistill').clicked.emit()
                window.findChild(QObject, 'tuningTabs').activated.emit(0)
                QTest.qWait(60)

                # Part 2: Core B2 phrase boundary, style arrangement, snap/split/insert/prevent-overlap & handoff.
                t.load_song_project(str(source), str(job))
                wait(lambda: t.project is not None and not t.worker.kind and t.view['source'] == str(source))
                directory = t.phrases
                self.assertEqual([r['lyric'] for r in directory.rows], ['你好！', '世界。', '你好世界。'])
                directory.boundary('split', .5)
                wait(lambda: not t.worker.kind)
                self.assertEqual(len(load_confirmed_phrases(job)), 4)
                directory.boundary('merge', -1)
                wait(lambda: not t.worker.kind)
                self.assertEqual(load_confirmed_phrases(job)[0].lyric_display, '你好！')
                directory.select(0, False, False)
                directory.select(1, True, False)
                QTest.qWait(100)
                tabs = window.findChild(QObject, 'tuningTabs')
                strip = window.findChild(QObject, 'tuningViewportStrip')
                self.assertEqual(len(strip.property('markers').toVariant()), 3)
                roll = window.findChild(QObject, 'tuningTimelineCanvas')
                t.setViewport(1., 2.)
                roll.viewportWheel(dict(pixelDelta=dict(x=0, y=0), angleDelta=dict(x=0, y=-120), modifiers=0), 50, 20)
                self.assertGreater(t.viewportStart, 1.)
                self.assertEqual(t.viewportSpan, 2.)
                tabs.activated.emit(1)
                QTest.qWait(100)
                page = window.findChild(QObject, 'tuningPage')
                self.assertTrue(window.findChild(QObject, 'applyPhraseStyle').isVisible(),
                                (bridge.route, page.property('workspaceTab'),
                                 page.property('hasProject'), page.isVisible(), warnings[:5]))
                self.assertEqual(directory.selected, {0, 1})
                for mode in ('style', 'blend', 'reference'):
                    directory.apply('selected', dict(source=mode, card='gentle', pitch=.8, adherence=.92,
                                                     dynamics=.7, strength=.65, transition=100))
                    regions = t._studio_options()['style_regions']
                    self.assertEqual(len(regions), 2, t.reviewNotice)
                    self.assertEqual([r['source'] for r in regions], [mode, mode])
                    self.assertEqual(regions[0]['transition_ms'], 100)
                    self.assertEqual(regions[0]['end'], regions[1]['start'])
                    self.assertEqual(regions[0]['preset'], 'none' if mode == 'reference' else 'gentle')
                    t.undoRegions()
                    self.assertFalse(t.regions)
                window.findChild(QObject, 'phraseSource').activated.emit(1)
                prev_rev = t.gpuCurveRevision
                window.findChild(QObject, 'applyPhraseStyle').clicked.emit()
                self.assertEqual(len(t.regions), 2, t.reviewNotice)
                wait(lambda: not t._curve_worker.kind and directory.curvePreviewStatus['hasStylePitch'])
                self.assertGreater(t.gpuCurveRevision, prev_rev)
                self.assertTrue(directory.curvePreviewStatus['hasStylePitch'])
                directory.apply('copy', {})
                directory.select(2, False, False)
                directory.apply('paste', {})
                self.assertEqual(len(t.regions), 3)
                self.assertEqual(directory.settings['source'], 'style')
                t.undoRegions()
                t.undoRegions()
                directory.select(0, False, False)
                directory.select(1, True, False)
                board = t.styleBoard
                with patch.object(board, '_extract_single_source', wraps=board._extract_single_source) as measure:
                    directory.distill()
                    wait(lambda: not board.worker.kind)
                    self.assertEqual(measure.call_args.args[4], (0., 2.))
                    self.assertEqual(len(board.board['sources']), 1, board.board['notice'])
                bridge.setTuningTab(0)
                tabs.activated.emit(0)
                QTest.qWait(100)
                self.assertEqual(directory.selected, {0, 1})
                first, second = directory.notes()[:2]
                t._reference_step = .01
                t._reference_points = [(i / 100, 65.) for i in range(500)]
                t.selectNote(first['id'])
                self.assertTrue(directory.action('snap'), t.reviewNotice)
                self.assertEqual(t.project.notes[first['id']]['pitch'], 65)
                t.undoRegions()
                self.assertEqual(t.project.notes[first['id']]['pitch'], 60)
                self.assertTrue(t.splitNoteAt(first['id'], .25), t.message)
                self.assertEqual(directory.notes()[1]['pitch'], 65)
                t.undoRegions()
                self.assertTrue(t.insertNoteAt(2.1, 3.2, 72), t.message)
                inserted = t.currentSelectionNote()
                self.assertEqual(inserted['pitch'], 65)
                self.assertLessEqual(inserted['end'], 3.)
                t.undoRegions()
                t.selectNote(first['id'])
                # Wave T2 (A9): moving past a neighbor re-sorts cleanly; resizing into a neighbor auto-trims.
                preview_move = t.previewNoteGeometry(first['id'], 'move', 2., first['pitch'], True, False)
                self.assertTrue(preview_move.get('notes'), preview_move)
                self.assertTrue(t.editNoteGeometry(first['id'], 'move', 2., first['pitch'], True, False))
                self.assertAlmostEqual(t.project.notes[first['id']]['start'], 2., places=3)
                t.undoRegions()
                preview_resize = t.previewNoteGeometry(first['id'], 'resize', .75, first['pitch'], True, False)
                self.assertTrue(preview_resize.get('notes'), preview_resize)
                self.assertTrue(t.editNoteGeometry(first['id'], 'resize', .75, first['pitch'], True, False))
                self.assertLessEqual(t.project.notes[first['id']]['end'], t.project.notes[second['id']]['start'])
                t.undoRegions()
                directory.select(0, False, False)
                directory.apply('lead', dict(source='style', card='bold', pitch=1., dynamics=.6,
                                             strength=.5, transition=100, adherence=1.))
                self.assertEqual(directory.defaults['lead'], 'bold')
                t.selectNote(first['id'])
                self.assertTrue(t.deleteSelectedNotes(), t.message)
                self.assertEqual(t.regions[0]['start'], second['start'])
                t.undoRegions()
                t.undoRegions()
                t.clearSelection()
                t.previewLyricBatch('春风。\n明月！\n夜色如水。', 'auto')
                self.assertTrue(t.applyLyricBatch(), t.lyricBatch)
                wait(lambda: not t.worker.kind)
                self.assertEqual(directory.rows[0]['lyric'], '春风。')
                self.assertEqual(directory.rows[0]['score'], '春风')
                self.assertFalse(load_confirmed_phrases(job))
                t.previewLyricBatch('春风明月！\n夜色如水。', 'auto')
                self.assertTrue(t.applyLyricBatch(), t.lyricBatch)
                wait(lambda: not t.worker.kind)
                self.assertEqual(directory.rows[0]['lyric'], '春风明月！')
                with patch.object(directory, '_open') as handoff:
                    directory.handoff('svp')
                    wait(lambda: not t.worker.kind)
                    self.assertTrue(handoff.called, t.studioNotice)
                    self.assertTrue(handoff.call_args.args[1].is_file())
                self.assertFalse(warnings, warnings[:5])
            finally:
                QTest.qWait(100)
                bridge.close()
                window.hide()
                engine.deleteLater()
                QTest.qWait(100)
                app.processEvents()


from tests.factories import synth_vocal_phrase as _synth_vocal_phrase


class VocalRenderDiffTests(unittest.TestCase):
    def test_ordered_phone_matches_shared_primitive(self):
        from vwa.analysis.vocal_render_diff import ordered_phone_matches
        from vwa.chorus import chorus_precision

        self.assertIs(chorus_precision.ordered_phone_matches, ordered_phone_matches)
        left = [('a', 0.10, 0.20), ('i', 0.30, 0.40), ('u', 0.50, 0.60)]
        right = [('a', 0.14, 0.24), ('i', 0.34, 0.44), ('u', 0.55, 0.65)]
        matches, ambiguous = ordered_phone_matches(left, right, 0.30)
        self.assertEqual(len(matches), 3)
        self.assertFalse(ambiguous)

    def test_render_diff_detects_offset_loudness_pitch_timing_and_breathiness(self):
        from vwa.analysis.vocal_render_diff import analyze_vocal_render_diff
        from vwa.formats.host_capabilities import inspect_project_capabilities

        sr = 16000
        # 3 phrases:
        # Phrase 0 (0.4-1.6s): clean match (only global +100ms offset and -6 dB overall gain)
        # Phrase 1 (2.2-3.4s): +55 cents sharp & -6 dB loudness collapse
        # Phrase 2 (4.0-5.2s): +80 ms late drag + heavy breathiness
        ref_segs = [
            (0.40, 0.95, 64.0, 1.0), (1.00, 1.55, 66.0, 1.0),
            (2.20, 2.75, 67.0, 1.0), (2.80, 3.35, 69.0, 1.0),
            (4.00, 4.55, 64.0, 1.0), (4.60, 5.15, 62.0, 1.0),
        ]
        ren_segs = [
            (0.40, 0.95, 64.0, 0.5), (1.00, 1.55, 66.0, 0.5),
            (2.20, 2.75, 67.55, 0.22), (2.80, 3.35, 69.55, 0.22),
            (4.08, 4.63, 64.0, 0.5), (4.68, 5.23, 62.0, 0.5),
        ]
        phrases = [
            {'phrase_id': 'p0', 'start': 0.35, 'end': 1.60, 'lyric_display': '我恋爱的。', 'score_lyrics': 'wo lian ai de', 'note_ids': ['n0', 'n1']},
            {'phrase_id': 'p1', 'start': 2.15, 'end': 3.40, 'lyric_display': '所以我伸手。', 'score_lyrics': 'suo yi shen shou', 'note_ids': ['n2', 'n3']},
            {'phrase_id': 'p2', 'start': 3.95, 'end': 5.25, 'lyric_display': '雨落整夜。', 'score_lyrics': 'yu luo zheng ye', 'note_ids': ['n4', 'n5']},
        ]
        notes = [
            {'id': 'n0', 'start': 0.40, 'end': 0.95, 'pitch': 64, 'lyric': 'wo'},
            {'id': 'n1', 'start': 1.00, 'end': 1.55, 'pitch': 66, 'lyric': 'ai'},
            {'id': 'n2', 'start': 2.20, 'end': 2.75, 'pitch': 67, 'lyric': 'suo'},
            {'id': 'n3', 'start': 2.80, 'end': 3.35, 'pitch': 69, 'lyric': 'shou'},
            {'id': 'n4', 'start': 4.00, 'end': 4.55, 'pitch': 64, 'lyric': 'yu'},
            {'id': 'n5', 'start': 4.60, 'end': 5.15, 'pitch': 62, 'lyric': 'ye'},
        ]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            ref_wav = Path(tmp) / 'ref.wav'
            ren_wav = Path(tmp) / 'ren.wav'
            ref_sig = _synth_vocal_phrase(sr, ref_segs, total_sec=6.0, offset_s=0.0, gain=0.35)
            ren_sig = _synth_vocal_phrase(sr, ren_segs[:4], total_sec=6.0, offset_s=0.10, gain=0.35)
            ren_sig += _synth_vocal_phrase(sr, ren_segs[4:], total_sec=6.0, offset_s=0.10, gain=0.35, noise_gain=1.4)
            sf.write(ref_wav, ref_sig, sr)
            sf.write(ren_wav, np.clip(ren_sig, -0.95, 0.95), sr)

            caps_svp = inspect_project_capabilities({'version': 150, 'tracks': []}, 'svp')
            report = analyze_vocal_render_diff(
                ref_wav, ren_wav, phrases=phrases, notes=notes, host_capabilities=caps_svp,
                pitch_extractor=lambda p: __import__('vwa.analysis.vocal_render_diff', fromlist=['_estimate_f0_autocorr'])
                ._estimate_f0_autocorr(sf.read(p, dtype='float32')[0], sr),
            )
            self.assertEqual(report['schema_version'], 1)
            self.assertAlmostEqual(report['global_offset_ms'], 100.0, delta=25.0)
            self.assertGreater(report['loudness_match_gain_db'], 4.0)
            self.assertEqual(len(report['phrases']), 3)
            p0, p1, p2 = report['phrases']
            # Phrase 0 preserves both Hanzi and spaced pinyin, clean match.
            self.assertEqual(p0['lyric_display'], '我恋爱的。')
            self.assertEqual(p0['score_lyrics'], 'wo lian ai de')
            self.assertLess(abs(p0['pitch_bias_cents']), 15.0)
            # Phrase 1 detects +55 cents sharp & loudness drop.
            self.assertAlmostEqual(p1['pitch_bias_cents'], 55.0, delta=15.0)
            self.assertLess(p1['loudness_diff_db'], -3.5)
            p1_cats = {i['category'] for i in p1['issues']}
            self.assertIn('pitch', p1_cats)
            self.assertIn('loudness', p1_cats)
            self.assertTrue(all(s['host_supported'] for s in p1['suggestions'] if s['feature'] in ('pitch', 'loudness')))
            # Phrase 2 detects +80 ms late drag & breathiness spike.
            self.assertGreater(p2['timing_shift_ms'], 45.0)
            p2_cats = {i['category'] for i in p2['issues']}
            self.assertIn('timing', p2_cats)
            self.assertIn('breathiness', p2_cats)

    @unittest.skipUnless(HAS_PYSIDE6, 'PySide6 not installed')
    def test_inline_render_diff_card_quick_integration(self):
        from PySide6.QtCore import QObject, QUrl, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest
        from tests.factories import sample_svp_dict as _sample_svp_dict
        from vwa.state.project_state import update_project
        from vwa.ui.quick_app import create_workspace

        def wait(condition, timeout=15.0):
            deadline = monotonic() + timeout
            while not condition() and monotonic() < deadline:
                QTest.qWait(30)
            self.assertTrue(condition())

        self._app = QGuiApplication.instance() or QGuiApplication([])
        app = self._app
        warnings = []
        old = qInstallMessageHandler(lambda kind, ctx, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, old)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            source = job / 'diff_demo.svp'
            data = _sample_svp_dict()
            source.write_text(json.dumps(data), encoding='utf-8')
            update_project(job, {'title': 'DiffDemo'})
            sr = 16000
            ref_wav = job / 'ref.wav'
            ren_wav = job / 'ren.wav'
            sf.write(ref_wav, _synth_vocal_phrase(sr, [(0.05, 0.95, 60.0, 1.0), (1.05, 1.95, 62.0, 1.0)], total_sec=2.5), sr)
            sf.write(ren_wav, _synth_vocal_phrase(sr, [(0.05, 0.95, 60.6, 0.8), (1.05, 1.95, 62.0, 0.8)], total_sec=2.5), sr)

            engine, window, bridge, _ = create_workspace(app, root=ROOT, show=True, viewport=(1280, 800), scale=100)
            try:
                bridge.navigate('tuning', skip_song_apply=True)
                t = bridge.tuning
                t.load_song_project(str(source), str(job))
                wait(lambda: t.project is not None and not t.worker.kind and window.findChild(QObject, 'tuningTabs'))
                wait(lambda: window.findChild(QObject, 'tuningPage').isVisible())
                window.findChild(QObject, 'tuningTabs').activated.emit(2)
                wait(lambda: window.findChild(QObject, 'tuningRenderDiffCard').isVisible())

                diff_ctrl = t._phrases.renderDiff
                diff_ctrl.setReferenceAudio(QUrl.fromLocalFile(str(ref_wav)))
                diff_ctrl.setRenderedAudio(QUrl.fromLocalFile(str(ren_wav)))
                self.assertTrue(diff_ctrl.runDiff(), diff_ctrl.notice)
                wait(lambda: not diff_ctrl.busy)
                self.assertTrue(bool(diff_ctrl.report), diff_ctrl.notice)
                self.assertTrue((job / 'tuning' / 'render_diff_report.json').is_file())
                self.assertGreater(len(diff_ctrl.rankedPhrases), 0)

                # Test loudness-matched A/B audition (offscreen hardware_playback=False).
                diff_ctrl.auditionAB(0, 'reference')
                self.assertEqual(diff_ctrl.playingKey, '0:reference')
                diff_ctrl.auditionAB(0, 'rendered')
                self.assertEqual(diff_ctrl.playingKey, '0:rendered')
                diff_ctrl.stopAudition()
                self.assertEqual(diff_ctrl.playingKey, '')

                exported = job / 'exported_diff.json'
                diff_ctrl.exportReportJson(QUrl.fromLocalFile(str(exported)))
                self.assertTrue(exported.is_file())
                self.assertFalse(warnings, warnings[:5])
            finally:
                diff_ctrl.stopAudition()
                QTest.qWait(50)
                bridge.close()
                window.hide()
                window.close()
                engine.deleteLater()
                QTest.qWait(50)
                app.processEvents()


import re


sys.path.insert(0, str(ROOT / 'src'))


class InlineStyleTests(unittest.TestCase):
    def test_registry_and_shell(self):
        from vwa.state.workspace_routes import ROUTE_SPECS, canonical_route, resolve_route

        qml = ROOT / 'src/quick_ui'
        shell = (qml / 'Main.qml').read_text('utf8')
        loaders = set(re.findall(r'PageLoader [{][^}]*route: "([a-z_]+)"', shell))
        self.assertEqual(loaders, {s.section for s in ROUTE_SPECS})
        self.assertEqual(canonical_route('tuning_workshop'), 'tuning')
        self.assertIn('tuning_workshop', resolve_route('tuning').aliases)
        self.assertFalse((qml / 'StyleWorkshop.qml').exists())
        manifest = (ROOT / 'packaging/portable-files.json').read_text('utf8')
        self.assertNotIn('StyleWorkshop.qml', manifest)
        self.assertIn('TuningInlineDistillCard.qml', manifest)
        for path in qml.rglob('*.qml'):
            self.assertNotIn('StyleWorkshop', path.read_text('utf8'), path)

    @unittest.skipUnless(HAS_PYSIDE6, 'PySide6 not installed')
    def test_cold_alias_launcher_and_empty_diff(self):
        from PySide6.QtCore import QObject, QUrl, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        previous = qInstallMessageHandler(lambda k, c, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, previous)
        engine, window, bridge, _ = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)

        def item(name):
            return window.findChild(QObject, name)

        def wait(predicate):
            deadline = monotonic() + 15
            while not predicate() and monotonic() < deadline:
                QTest.qWait(20)
            self.assertTrue(predicate(), warnings[:5])

        try:
            bridge.navigate('tuning_workshop', skip_song_apply=True)
            self.assertEqual(bridge.route, 'tuning')
            name = 'tuningInlineDistillCard'
            wait(lambda: item(name) and item(name).isVisible())
            self.assertFalse(item('tuningPage').property('hasProject'))
            for action in (lambda: item('launcherStyleLibrary').clicked.emit(),
                           lambda: bridge.navigate('tuning_workshop'),
                           lambda: bridge.restore_shell('tuning_workshop', defer_song_apply=True)):
                item('tuningCloseInlineDistill').clicked.emit()
                wait(lambda: item('launcherStyleLibrary').isVisible())
                action()
                wait(lambda: item(name).isVisible())
                self.assertEqual(item('tuningPage').property('workspaceTab'), 1)
                self.assertFalse(item('tuningStyleCurvePreview').isVisible())
                self.assertFalse(item('inlineDistillSaveAndPick').isVisible())
                self.assertTrue(item('inlineDistillSaveOnly').isVisible())

            diff = bridge.tuning.phrases.renderDiff
            diff._report = {'phrases': [{'number': 1, 'issues': [1, 2], 'severity_score': 3},
                                        {'number': 2, 'issues': [1], 'severity_score': 90}]}
            self.assertEqual(diff.rankedPhrases[0]['number'], 2)
            with patch('vwa.ui.quick_render_diff.analyze_vocal_render_diff', return_value={'phrases': []}):
                diff.setReferenceAudio(QUrl.fromLocalFile(__file__))
                diff.setRenderedAudio(QUrl.fromLocalFile(__file__))
                self.assertTrue(diff.runDiff())
                wait(lambda: not diff.busy)
            self.assertFalse(diff.report)
            self.assertTrue(diff.notice)
            self.assertNotIn('100/100', diff.notice)
        finally:
            bridge.close()
            window.hide()
            engine.deleteLater()
            QTest.qWait(100)
        self.assertFalse(warnings, warnings[:5])


from zipfile import ZipFile

from tests.factories import structural_note_fixture as fixture
from vwa.formats.edit_bindings import extract_editable_score
from vwa.tuning import tuning_workflow as workflow
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.edit_policy import EditPolicy, explicit_lock_violated
from vwa.tuning.score_edit_engine import ScoreEditEngine
from vwa.tuning.tuning_timeline import ProjectNotes


class FieldLockSemanticsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_explicit_lock_matrix(self):
        self.assertTrue(explicit_lock_violated({'locked': True}, ['pitch']))
        self.assertTrue(explicit_lock_violated({'isLocked': True}, ['pitch']))

        # isProtected is a phoneme lock: blocks lyric/pronunciation/phonemes only (in modern mode).
        phoneme_lock = {'isProtected': True}
        self.assertFalse(explicit_lock_violated(phoneme_lock, ['pitch']))
        self.assertFalse(explicit_lock_violated(phoneme_lock, ['onset', 'duration']))
        self.assertFalse(explicit_lock_violated(phoneme_lock, (), structural=True, legacy_protection=False))
        self.assertTrue(explicit_lock_violated(phoneme_lock, ['lyric']))
        self.assertTrue(explicit_lock_violated(phoneme_lock, ['pronunciation']))
        self.assertTrue(explicit_lock_violated(phoneme_lock, (), structural=True, legacy_protection=True))

        # timingProtected blocks onset/duration/structural ops, never pitch-only edits.
        timing_lock = {'timingProtected': True}
        self.assertFalse(explicit_lock_violated(timing_lock, ['pitch']))
        self.assertFalse(explicit_lock_violated(timing_lock, ['lyric']))
        self.assertTrue(explicit_lock_violated(timing_lock, ['onset']))
        self.assertTrue(explicit_lock_violated(timing_lock, ['duration']))
        self.assertTrue(explicit_lock_violated(timing_lock, (), structural=True))

        # lockedFields blocks only matching fields.
        field_lock = {'lockedFields': ['pitch']}
        self.assertTrue(explicit_lock_violated(field_lock, ['pitch']))
        self.assertFalse(explicit_lock_violated(field_lock, ['lyric']))

    def test_vsqx_phoneme_lock_and_sctrl_allow_pitch_edit_and_export(self):
        for fmt in ('vsqx3', 'vsqx4'):
            with self.subTest(format=fmt):
                src = fixture(self.root / f'locked-{fmt}.vsqx', fmt, protected=True)
                src.write_text(
                    src.read_text('utf-8').replace('<note ', '<sCtrl><posTick>0</posTick></sCtrl><note ', 1)
                    if fmt == 'vsqx3'
                    else src.read_text('utf-8').replace('<note ', '<sCtrl><t>0</t></sCtrl><note ', 1),
                    encoding='utf-8',
                )
                project = ProjectNotes.load(src, allow_curve_edits=True)
                first_id = next(iter(project.notes))
                self.assertEqual(project.notes[first_id]['pitchReason'], '')
                self.assertTrue(project.notes[first_id]['timingReason'])
                self.assertTrue(project.notes[first_id]['lyricReason'])

                # ScoreEdits allows pitch-only update and round-trips to native XML.
                edits = project.score_editor.update(project.note_edits, first_id, {'pitch': 64})
                updated = project.with_note_edits(edits)
                self.assertEqual(updated.notes[first_id]['pitch'], 64)

                # ScoreEditEngine also allows pitch update while still blocking structural delete on timingProtected.
                data = workflow.read_project(src)
                key = next(iter(extract_editable_score(data, 'vsqx').notes))
                pitch_receipt = ScoreEditEngine.apply(
                    data, 'vsqx', EditPlan((EditOperation('update', dict(note_id=key, patch=dict(pitch=64))),))
                )
                self.assertTrue(pitch_receipt.ok, pitch_receipt.preview.conflicts)
                self.assertEqual(extract_editable_score(pitch_receipt.output_data, 'vsqx').notes[key].pitch_cents, 6400)

                del_receipt = ScoreEditEngine.preview(
                    data, 'vsqx', EditPlan((EditOperation('delete', dict(note_id=key)),))
                )
                self.assertFalse(del_receipt.ok)
                self.assertEqual(del_receipt.conflicts[0].code, 'EXPLICIT_LOCK')

                # Lyric edit remains protected by phoneme lock.
                lyric_receipt = ScoreEditEngine.preview(
                    data, 'vsqx', EditPlan((EditOperation('update', dict(note_id=key, patch=dict(lyric='b'))),))
                )
                self.assertFalse(lyric_receipt.ok)
                self.assertEqual(lyric_receipt.conflicts[0].code, 'EXPLICIT_LOCK')

                # Native export preserves phoneme lock while writing the updated pitch.
                dest = self.root / f'exported-{fmt}.vsqx'
                workflow.export_current_project(
                    src, project.sha256, {'note_edits': edits, 'allow_curve_edits': True}, dest, {}
                )
                reloaded = ProjectNotes.load(dest, allow_curve_edits=True)
                self.assertEqual(next(iter(reloaded.notes.values()))['pitch'], 64)

    def test_vpr_phoneme_lock_allows_pitch_while_hard_lock_blocks(self):
        src = fixture(self.root / 'locked.vpr', 'vpr', protected=True)
        project = ProjectNotes.load(src, allow_curve_edits=True)
        first_id = next(iter(project.notes))
        edits = project.score_editor.update(project.note_edits, first_id, {'pitch': 65})
        self.assertEqual(project.with_note_edits(edits).notes[first_id]['pitch'], 65)

        data = workflow.read_project(src)
        key = next(iter(extract_editable_score(data, 'vpr').notes))
        ok = ScoreEditEngine.apply(
            data, 'vpr', EditPlan((EditOperation('update', dict(note_id=key, patch=dict(pitch=65))),))
        )
        self.assertTrue(ok.ok, ok.preview.conflicts)

        # Hard lock (`locked=True`) blocks pitch too.
        hard = self.root / 'hard.vpr'
        with ZipFile(src) as archive:
            seq = json.loads(archive.read('Project/sequence.json').decode('utf-8'))
            extra = archive.read('Project/Additional/opaque.bin')
        seq['tracks'][0]['parts'][0]['notes'][0]['locked'] = True
        with ZipFile(hard, 'w') as archive:
            archive.writestr('Project/sequence.json', json.dumps(seq))
            archive.writestr('Project/Additional/opaque.bin', extra)
        hard_data = workflow.read_project(hard)
        hard_key = next(iter(extract_editable_score(hard_data, 'vpr').notes))
        blocked = ScoreEditEngine.preview(
            hard_data, 'vpr', EditPlan((EditOperation('update', dict(note_id=hard_key, patch=dict(pitch=65))),))
        )
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.conflicts[0].code, 'EXPLICIT_LOCK')
        self.assertEqual(EditPolicy().legacy_protection, False)


if __name__ == '__main__':
    unittest.main()
