"""Phase C1 tests: shared phoneme alignment primitive, vocal render diff engine, and inline critic UI."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic
import unittest

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None


def _synth_vocal_phrase(rate, segments, *, total_sec=5.0, offset_s=0.0, gain=0.25, noise_gain=0.0):
    """Synthesize a clean multi-harmonic vocal-like signal with controllable pitch/timing/loudness/breathiness."""
    n = int(round(total_sec * rate))
    out = np.zeros(n, dtype=np.float32)
    rng = np.random.default_rng(42)
    for start, end, midi, amp_scale in segments:
        s = max(0, int(round((start + offset_s) * rate)))
        e = min(n, int(round((end + offset_s) * rate)))
        if e <= s + 16:
            continue
        t = np.arange(e - s, dtype=np.float64) / rate
        freq = 440.0 * (2.0 ** ((midi - 69.0) / 12.0))
        wave = (
            np.sin(2.0 * np.pi * freq * t)
            + 0.45 * np.sin(2.0 * np.pi * 2.0 * freq * t)
            + 0.20 * np.sin(2.0 * np.pi * 3.0 * freq * t)
        )
        # Smooth 15ms fade edges.
        fade = min(len(t) // 4, int(round(0.015 * rate)))
        if fade > 1:
            ramp = np.linspace(0.0, 1.0, fade)
            wave[:fade] *= ramp
            wave[-fade:] *= ramp[::-1]
        if noise_gain > 0.0:
            # High-frequency breathy hiss (first-difference emphasizes >3.5 kHz).
            raw = rng.standard_normal(len(t) + 2)
            hf = np.diff(raw, n=2)
            hf = hf / (np.std(hf) + 1e-8)
            wave = wave + noise_gain * hf
        out[s:e] += (gain * amp_scale * wave).astype(np.float32)
    return np.clip(out, -0.95, 0.95)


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
        from test_wave4_3_piano_roll_ux import _sample_svp_dict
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
                window.findChild(QObject, 'tuningTabs').activated.emit(1)
                QTest.qWait(80)
                window.findChild(QObject, 'tuningOpenRenderDiff').clicked.emit()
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


if __name__ == '__main__':
    unittest.main()
