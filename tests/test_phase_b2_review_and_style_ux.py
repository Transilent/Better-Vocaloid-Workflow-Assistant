"""Phase B2 score, arrangement, audition and live Quick integration checks."""
import json
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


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
        from test_wave4_3_piano_roll_ux import _sample_svp_dict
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

    def test_pinyin_formatting_and_hanzi_attachment_and_capabilities(self):
        from PySide6.QtCore import QObject
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest
        from test_wave4_3_piano_roll_ux import _sample_svp_dict
        from vwa.analysis.phrase_segmenter import format_note_lyrics
        from vwa.state.project_state import update_project
        from vwa.ui.quick_app import create_workspace

        self.assertEqual(
            format_note_lyrics(['wo', 'lian', 'ai', '-', 'de', 'gun', 'tang', '+', 'suan', 'se']),
            'wo lian ai de gun tang suan se',
        )
        self.assertEqual(format_note_lyrics(['我', '恋', '-', '爱', '了']), '我恋爱了')

        def wait(condition):
            deadline = monotonic() + 15
            while not condition() and monotonic() < deadline:
                QTest.qWait(25)
            self.assertTrue(condition())

        app = QGuiApplication.instance() or QGuiApplication([])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            source = job / 'pinyin.svp'
            data = _sample_svp_dict()
            step = 705600000 // 2
            pinyin = ['wo', 'lian', 'ai', 'de', 'suo', 'yi', 'shen', 'shou']
            data['tracks'][0]['mainGroup']['notes'] = [
                {'onset': i * step + (step * 4 if i >= 4 else 0), 'duration': step - 20000000,
                 'pitch': 60 + (i % 4), 'lyrics': syl}
                for i, syl in enumerate(pinyin)
            ]
            source.write_text(json.dumps(data), encoding='utf-8')
            update_project(job, {'title': 'Pinyin'})
            engine, window, bridge, _ = create_workspace(app, root=ROOT, show=True, viewport=(1280, 800), scale=100)
            try:
                bridge.navigate('tuning', skip_song_apply=True)
                t = bridge.tuning
                t.load_song_project(str(source), str(job))
                wait(lambda: t.project is not None and not t.worker.kind and window.findChild(QObject, 'tuningTabs'))
                wait(lambda: window.findChild(QObject, 'tuningPage').isVisible())
                directory = t.phrases
                self.assertTrue(directory.pinyinDominant)
                self.assertEqual(directory.rows[0]['score'], 'wo lian ai de')
                self.assertFalse(directory.hasReferenceAudio)
                # Direct SVP capability must include loudness/dynamics accurately.
                caps = directory.hostCapabilities
                self.assertTrue(caps['available'])
                self.assertIn('响度/力度', caps['direct'])
                # Attaching Hanzi lyrics keeps every note's pinyin untouched.
                self.assertTrue(directory.attachReferenceLyrics('我恋爱的。\n所以伸手。'))
                wait(lambda: not t.worker.kind)
                self.assertEqual([n['lyric'] for n in directory.notes()], pinyin)
                self.assertEqual(directory.rows[0]['lyric'], '我恋爱的。')
                self.assertEqual(directory.rows[0]['score'], 'wo lian ai de')
                self.assertTrue(directory.rows[0]['hasReferenceLyric'])
                # Soft-piano fallback when auditioning without reference audio.
                t.auditionPhrase('both', .25, False)
                self.assertIn('轻钢琴', t.reviewNotice)
                t.stopReviewAudio()
                # Tab 2 curve preview defaults to read-only (manualDraw == False) + multi-phrase batch select.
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
                self.assertTrue(directory.curvePreviewStatus['hasStylePitch'])
                # Batch distill non-contiguous/multi-phrase selection stays inline in Tab 2 (no tuningTab=1 jump)
                board = t.styleBoard
                with patch.object(board, 'learn_phrases') as learn:
                    directory.distillIndices([0, 1], 'Batch Style')
                    self.assertTrue(learn.called)
                    self.assertEqual(learn.call_args.args[1], 'Batch Style')
                    self.assertEqual(len(learn.call_args.args[0]), 1)
                    QTest.qWait(80)
                    self.assertEqual(bridge.tuningTab, 0)
                    self.assertTrue(window.findChild(QObject, 'tuningInlineDistillCard').isVisible())
            finally:
                QTest.qWait(50)
                bridge.close()
                window.hide()
                window.close()
                engine.deleteLater()
                QTest.qWait(50)
                app.processEvents()

    def test_workspace(self):
        from PySide6.QtCore import QObject, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest
        from test_wave4_3_piano_roll_ux import _sample_svp_dict
        from vwa.preparation.lyrics_sources import save_reference_lyrics
        from vwa.state.project_state import load_confirmed_phrases, update_project
        from vwa.ui.quick_app import create_workspace

        def wait(condition):
            deadline = monotonic() + 15
            while not condition() and monotonic() < deadline:
                QTest.qWait(25)
            self.assertTrue(condition())

        app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        old = qInstallMessageHandler(lambda kind, context, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, old)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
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
                t.load_song_project(str(source), str(job))
                wait(lambda: t.project is not None and not t.worker.kind and window.findChild(QObject, 'tuningTabs'))
                wait(lambda: window.findChild(QObject, 'tuningPage').isVisible())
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
                                (bridge.route, page.property('workspaceTab'), page.property('tab'),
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
                for gesture in ('move', 'resize'):
                    preview = t.previewNoteGeometry(first['id'], gesture, 2., first['pitch'], True, False)
                    self.assertTrue(preview.get('notes'), preview)
                    for row in preview['notes']:
                        self.assertLessEqual(row['end'], second['start'])
                    t.editNoteGeometry(first['id'], gesture, 2., first['pitch'], True, False)
                    self.assertLessEqual(t.project.notes[first['id']]['end'], second['start'])
                    self.assertEqual(t.project.notes[second['id']]['start'], second['start'])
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
                QTest.qWait(50)
                bridge.close()
                window.hide()
                window.close()
                engine.deleteLater()
                QTest.qWait(50)
                app.processEvents()


if __name__ == '__main__':
    unittest.main()
