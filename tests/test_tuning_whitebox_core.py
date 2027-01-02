"""Tuning whitebox core regression tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
from vwa.analysis import score_matching, vocal_structure
from vwa.analysis.phrase_segmenter import (VocalPhrase, merge_confirmed_phrases, segment_vocal_phrases,
                                           tokenize_with_punctuation_map)
from vwa.analysis.transcription_quality import build_transcription_review_items
from vwa.formats.lyrics_io import Cue
from vwa.preparation import lyrics_sources
from vwa.preparation.score_vocal_injection import inject_reference_vocal_to_score
from vwa.state.project_state import load_confirmed_phrases, save_confirmed_phrases


def note(a, b, pitch=60, lyric=''):
    return SimpleNamespace(start=a, end=b, pitch=pitch, center_midi=pitch, lyric=lyric)


def pitch(values):
    return SimpleNamespace(midi_pitch=np.asarray(values, float), time_step_seconds=.01, voiced_mask=None)


class CoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_shared_kernels(self):
        from vwa.chorus import chorus_analysis, chorus_score_match
        self.assertIs(chorus_score_match.ScoreMatch, score_matching.ScoreMatch)
        self.assertIs(chorus_analysis._local_score_scale, vocal_structure.local_score_scale)
        notes = [note(t+i, t+i+.5, key+d) for t, d in ((0, 0), (50, 1))
                 for i, key in enumerate([60, 62, 64, 65, 67, 69, 71]*2)]
        scale = vocal_structure.local_score_scale
        self.assertNotEqual(scale(notes, 5, 6), scale(notes, 55, 56))
        midi = np.r_[[54.]*3, [60.]*24, [65.]*3]
        body = vocal_structure.note_body_median_pitch(midi, .01, 0, .3)
        self.assertEqual((body['median'], body['spread']), (60, 0))
        self.assertFalse(build_transcription_review_items([note(0, .3)], pitch_result=pitch(midi))['items'])

    def test_sources_and_draft(self):
        from vwa.preparation.preparation_commands import PreparationDraft
        raw = '[1000,800](1000,350,0)你，(1350,450,0)好！\n[2000,500](2000,500,0)啊'
        ref = lyrics_sources.fetch('12345', reader=lambda *_: {'yrc': {'lyric': raw}})
        self.assertEqual(ref.raw_lines, ('你，好！', '啊'))
        self.assertEqual(ref.cues[0].words[1].start, 1.35)
        self.assertEqual(ref.cues[0].words[1].end, 1.8)
        draft = PreparationDraft().apply_lyrics('lead', ref, display_raw=True)
        self.assertEqual(draft.fields['lyrics'], '你，好！\n啊')
        lyrics_sources.save_reference_lyrics(self.root, draft.lyric_reference)
        self.assertEqual(lyrics_sources.load_reference_lyrics(self.root), ref)
        self.assertIsNone(draft.edit('lyrics', 'edited').lyric_reference)
        path = self.root/'a.lrc'
        path.write_text('[00:01]First!\n[00:08]Last.', encoding='utf8')
        self.assertEqual(lyrics_sources.preparation_lrc(path).cues[1].start, 8.)

    def test_job_reference(self):
        from vwa.preparation.pipeline import create_job
        source = self.root/'input.wav'
        source.write_bytes(b'fixture')
        ref = lyrics_sources.fetch('12345', reader=lambda *_: {'lrc': {'lyric': '[00:00]你！\n[00:02]好。'}})
        with patch('vwa.preparation.pipeline.validate_job_root', return_value=self.root):
            job = create_job(local_music=source, lyrics=ref.text, backing_lyrics='和，声！', remember=False,
                             lyric_reference=ref)
        request = json.loads((job/'request.json').read_text(encoding='utf8'))
        self.assertEqual(request['lyrics_raw'], '你！\n好。')
        self.assertEqual(request['lyrics'], '你好')
        self.assertEqual(request['backing_lyrics_raw'], '和，声！')
        self.assertEqual(request['backing_lyrics'], '和声')
        self.assertEqual(lyrics_sources.load_reference_lyrics(job), ref)

    def test_phrases(self):
        text = '你，好！我\n们'
        tokens, marks = tokenize_with_punctuation_map(text)
        self.assertEqual(tokens, list('你好我们'))
        self.assertEqual([m['boundary'] for m in marks], ['soft_punct', 'strong_punct', 'newline', ''])
        notes = [note(i, i+.6, lyric=t) for i, t in enumerate(tokens)]
        phrases = segment_vocal_phrases(notes, raw_text=text)
        self.assertEqual([p.note_ids for p in phrases], [(0, 1), (2,), (3,)])
        self.assertEqual(phrases[0].source_tier, 'authoritative_text')
        timed = segment_vocal_phrases(notes, cues=[Cue(8, 10, '你好'), Cue(10, 35, '我们')], raw_text=text)
        self.assertEqual([p.start for p in timed], [0, 2])
        notes = [note(3, 3.4), note(3.5, 4), note(9, 9.4), note(9.5, 10)]
        calibrated = segment_vocal_phrases(notes, cues=[Cue(1, 7, 'One'), Cue(7, 35, 'Two')])
        self.assertEqual([(p.start, p.end) for p in calibrated], [(3, 4), (9, 10)])
        self.assertEqual(calibrated[0].source_tier, 'authoritative_timed')
        acoustic = segment_vocal_phrases(notes)
        self.assertEqual(len(acoustic), 2)
        self.assertEqual(acoustic[0].source_tier, 'acoustic_fallback')

    def test_legato_and_confirmed(self):
        energy = np.ones(1500)
        energy[825] = 0
        phrases = segment_vocal_phrases([note(0, 15)], cues=[Cue(0, 15, 'hello')], energy=energy)
        self.assertEqual(phrases[0].end, 8.25)
        self.assertTrue(all(p.is_sub_phrase for p in phrases))
        fixed = VocalPhrase('fixed', 3, 12, note_ids=('x',))
        self.assertFalse(load_confirmed_phrases(self.root))
        save_confirmed_phrases(self.root, [fixed])
        result = merge_confirmed_phrases(load_confirmed_phrases(self.root), phrases)
        self.assertEqual(result[1], fixed)
        self.assertEqual([(p.start, p.end) for p in result], [(0, 3), (3, 12), (12, 15)])

    def test_review_harmony_and_anomaly(self):
        lead = [note(i*.3, (i+1)*.3) for i in range(4)]
        backing = [note(n.start, n.end, 64) for n in lead]
        result = build_transcription_review_items(backing, pitch_result=pitch([60]*120),
                                                  harmony_reference_notes=lead)
        self.assertFalse(result['items'])
        result = build_transcription_review_items(lead+[note(1.2, 1.5, 90)])
        self.assertEqual(result['items'][0]['category'], 'score_anomaly')
        self.assertEqual(result['items'][0]['phrase_id'], result['phrases'][0]['phrase_id'])
        keys = [60, 62, 64, 65, 67, 69, 71]*2
        result = build_transcription_review_items([note(i*.3, (i+1)*.3, key) for i, key in enumerate(keys)],
                                                  pitch_result=pitch([63.3]*30))
        self.assertEqual(result['items'][0]['suggested_action']['pitch'], 64)

    def test_injection(self):
        from tests.factories import sample_svp_dict as _sample_svp_dict
        path, output = self.root/'a.svp', self.root/'b.svp'
        project = _sample_svp_dict()
        project['version'] = 203
        notes = project['tracks'][0]['mainGroup']['notes']
        notes.extend([dict(n, onset=n['onset']+6*705600000) for n in notes])
        path.write_text(json.dumps(project), encoding='utf8')
        melody = np.repeat([63., 65., 67., 70.], 50) + .12
        midi = np.r_[np.full(80, np.nan), melody, np.full(118, np.nan), melody]
        report = inject_reference_vocal_to_score(
            path, self.root/'lead.wav', output, pitch_provider=lambda _: (midi, .01),
            expression_analyzer=lambda *_: {'points': [(0, 0), (2, 2), (7, 0)]})
        self.assertTrue(report['notes_preserved_exact'])
        self.assertAlmostEqual(report['global_offset_s'], .8, delta=.19)
        self.assertEqual(report['transpose_semitones'], -3)
        self.assertEqual(len(report['phrase_alignments']), 2)
        self.assertTrue(any(abs(p['shift_s']) > .05 for p in report['phrase_alignments']))
        group = json.loads(output.read_text(encoding='utf8').rstrip('\0'))['tracks'][0]['mainGroup']
        self.assertEqual(group['notes'], notes)
        self.assertTrue(group['parameters']['pitchDelta']['points'])
        self.assertTrue(group['parameters']['loudness']['points'])
        receipt = json.loads((self.root/'injection_receipt.json').read_text(encoding='utf8'))
        self.assertNotEqual(receipt['source_score_sha256'], receipt['output_score_sha256'])
        with self.assertRaises(ValueError):
            inject_reference_vocal_to_score(path, None, path)

    def test_native_codecs(self):
        from zipfile import ZipFile
        from tests.factories import structural_note_fixture as fixture
        for fmt in ('ustx', 'acep', 'vpr', 'vprx', 'vsqx'):
            with self.subTest(fmt=fmt):
                kind = {'vprx': 'vpr', 'vsqx': 'vsqx4'}.get(fmt, fmt)
                source = fixture(self.root/f'in.{fmt}', kind, notes=[(480*i, 480, 60+i) for i in range(4)])
                if fmt == 'vprx':
                    with ZipFile(source) as archive:
                        data = json.loads(archive.read('Project/sequence.json'))
                    data['version']['major'] = 7
                    with ZipFile(source, 'w') as archive:
                        archive.writestr('Project/sequence.json', json.dumps(data))
                midi = np.r_[np.full(80, np.nan), np.repeat([63., 64., 65., 66.], 50)+.1]
                result = inject_reference_vocal_to_score(
                    source, self.root/'lead.wav', self.root/f'out.{fmt}', pitch_provider=lambda _: (midi, .01),
                    expression_analyzer=lambda *_: {'points': [(0, 0), (1, 1), (3, 0)]})
                self.assertAlmostEqual(result['global_offset_s'], .8)
                self.assertTrue(result['notes_preserved_exact'])

    def test_review_actions(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        try:
            from PySide6.QtGui import QGuiApplication
        except ImportError:
            self.skipTest('Qt runtime unavailable')
        from tests.qt_harness import make_tuning
        from tests.factories import sample_svp_dict as _sample_svp_dict
        from vwa.tuning.score_edit_engine import ScoreEditEngine
        from vwa.tuning.tuning_timeline import ProjectNotes
        app = QGuiApplication.instance() or QGuiApplication([])
        parent, lane, tuning = make_tuning(self.root)
        try:
            path = self.root/'native.svp'
            path.write_text(json.dumps(dict(_sample_svp_dict(), version=203)), encoding='utf8')
            tuning.project = ProjectNotes.load(path)
            tuning._active = next(iter(tuning.project.tracks))
            items = [dict(id=str(i), start=i*.5, end=(i+1)*.5, pitch=60+i*2, category='octave_or_pitch',
                          suggested_action=dict(type='set_pitch', pitch=65)) for i in range(2)]
            tuning._install_review({'review_items': items}, {})
            changes = []
            tuning.reviewFocusChanged.connect(lambda: changes.append(tuning.reviewNotice))
            for action in (lambda: tuning.applyReviewFix('missing'), lambda: tuning.applyReviewLyric('0', ''),
                           tuning.cleanAllHighConfidenceGhosts, lambda: tuning.dismissReviewItem('missing')):
                changes.clear()
                self.assertFalse(action())
                self.assertTrue(changes[-1])
            with patch.object(lane, '_job', SimpleNamespace(kind='busy')):
                tuning.focusReviewItem('0')
                self.assertEqual(tuning._pending_review_focus, '0')
                self.assertTrue(tuning.dismissReviewItem('1'))
            lane.changed.emit()
            self.assertEqual(tuning.reviewActiveId, '0')
            with (patch.object(tuning, '_score_block', return_value='legacy'),
                  patch.object(ScoreEditEngine, 'apply', wraps=ScoreEditEngine.apply) as apply):
                self.assertTrue(tuning.applyReviewFix('0'), tuning.reviewNotice)
                apply.assert_called_once()
            self.assertEqual(next(iter(tuning.project.notes.values()))['pitch'], 65)
            self.assertTrue(parent and app)
        finally:
            tuning.close()
            lane.close()


from xml.etree import ElementTree


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from vwa.analysis import vocal_render_diff as critic
from vwa.analysis.phrase_segmenter import format_note_lyrics, segment_vocal_phrases
from vwa.formats.edit_ir import QUARTER
from vwa.formats.vsqx_adapter import Layout
from vwa.preparation.score_vocal_injection import _alignment_warnings, _compile
from vwa.tuning import style_authoring as author


class PhraseTests(unittest.TestCase):
    def test_continuations_and_interlude(self):
        notes = [dict(start=t, end=t+.2, lyric=s) for t, s in
                 [(0, 'wo'), (.2, '-'), (.4, 'ai'), (.6, '+'), (.8, 'br'), (6, 'ni'), (6.2, 'hao')]]
        for text in ('我爱。\n你好', '哦我爱。\n你好', '我。\n你好', '我爱你好'):
            rows = segment_vocal_phrases(notes, raw_text=text)
            self.assertEqual([p.note_ids for p in rows], [(0, 1, 2, 3), (5, 6)])
            self.assertEqual(''.join(p.lyric_display for p in rows), text.replace('\n', ''))
        self.assertEqual(format_note_lyrics(['nü', 'br', 'hái', '+', 'ài', 'nihao']), 'nü hái ài nihao')

    def test_long_subphrases_preserve_punctuation(self):
        notes = [dict(start=i*.3, end=i*.3+.25, lyric='wo') for i in range(60)]
        text = '我' * 20 + '，' + '我' * 40 + '。'
        rows = segment_vocal_phrases(notes, raw_text=text)
        self.assertGreater(len(rows), 1)
        self.assertEqual(''.join(p.lyric_display for p in rows), text)


class InjectionTests(unittest.TestCase):
    def test_partial_reference_coverage(self):
        # Wave U3 (PF-5): low alignment confidence emits a prominent receipt warning instead of aborting.
        for confidence, duration in ((.584, 30), (.757, 1.5), (.599, 33)):
            self.assertTrue(_alignment_warnings(confidence, duration, 33))
        self.assertTrue(_alignment_warnings(.6, 33, 33))
        self.assertTrue(_alignment_warnings(.799, 3.3 + .001, 33))
        self.assertFalse(_alignment_warnings(.8, 1.5, 33))

    def test_sparse_budget_in_native_units(self):
        clock = SimpleNamespace(to_position=int)
        for fmt in ('acep', 'ustx', 'svp', 'vsqx', 'vpr'):
            for peak, count in ((14.9, 2), (15.1, 3)):
                placement = SimpleNamespace(placement_id='p', time_offset=0, pitch_offset=0)
                op = _compile(fmt, clock, QUARTER, placement,
                              SimpleNamespace(pitch_cents=6000), [0, 1, 2], 'pitchDelta',
                              np.array([0., peak, 0.]), 'editable')
                self.assertEqual(len(op.payload['anchors']), count)


class StyleTests(unittest.TestCase):
    def test_implicit_span_respects_both_limits(self):
        rows = [(author.ReferenceNote(None, i, i*1.1, i*1.1+.5, 60, 'a'), True) for i in range(430)]
        with patch.object(author, '_score', return_value=(None, None, None, None, 0)), \
                patch.object(author, '_notes', return_value=rows):
            span = author.project_card_span(SimpleNamespace(path='song'), 0)
        chosen, _ = author._selection(rows, span)
        self.assertLessEqual(span[1]-span[0], author.MAX_REFERENCE_SECONDS)
        self.assertTrue(100 <= len(chosen) <= author.MAX_REFERENCE_NOTES)

    def test_trailing_sensitivity_reset_is_read_only(self):
        layout = Layout.__new__(Layout)
        layout.version = '4'
        layout._runs = ()
        part = ElementTree.fromstring('<vsPart><cc><t>1</t><v id="S">6</v></cc>'
                                      '<cc><t>340</t><v id="S">2</v></cc></vsPart>')
        layout._native_parts = {(0, 0): (part, [])}
        locked = dict(name='pitchBendSens', events=None)
        layout.sequence = dict(tracks=[dict(parts=[dict(duration=100, controllers=[locked])])])
        self.assertEqual(layout.analysis_controllers(0, 0)[0]['events'], [dict(pos=1, value=6)])
        self.assertIsNone(locked['events'])


class CriticTests(unittest.TestCase):
    def test_batched_f0_and_trimmed_advance(self):
        sr = 16000
        x = np.sin(2*np.pi*440*np.arange(sr*6)/sr)
        _, midi, voiced = critic._estimate_f0_autocorr(x, sr)
        self.assertTrue(voiced[510:516].all())
        np.testing.assert_allclose(midi[510:516], 69., atol=.1)
        activity = np.random.default_rng(7).random(400)
        self.assertEqual(critic._estimate_local_shift_ms(activity, activity[18:], 0, 400, -18), 0.)

    def test_host_channels_and_vibrato_discontinuities(self):
        for fmt, channel in [('vsqx', 'PIT'), ('ustx', 'pitd'), ('vpr', 'pitchBend'), ('svp', 'pitchDelta')]:
            self.assertEqual(critic._channel_support(SimpleNamespace(format=fmt), 'pitch'), (True, channel))
        self.assertFalse(critic._channel_support(SimpleNamespace(format='acep', writable_container=False),
                                                 'pitch')[0])
        self.assertIsNone(critic._vibrato_depth_cents(np.repeat([60., 72.]*5, 20), np.ones(200, bool)))

    def test_transpose_residual_and_high_frequency_evidence(self):
        x = np.full(16000, .1)
        for residual, alert in ((np.tile([0., 0., -12., 0.], 25), False), (np.full(100, .45), True)):
            pitches = iter([np.full(100, 60.), 72. + residual])
            with patch.object(critic, '_load_mono_audio', return_value=(x, 16000)), \
                    patch.object(critic, '_frame_breathiness', side_effect=[np.zeros(100), np.full(100, .061)]):
                report = critic.analyze_vocal_render_diff(
                    'a', 'b', phrases=[dict(start=0., end=1.)], transpose_semitones=12,
                    pitch_extractor=lambda _: (.01, next(pitches), np.ones(100, bool)))
            categories = [row['category'] for row in report['top_issues']]
            self.assertEqual('pitch' in categories, alert)
            self.assertIn('breathiness', categories)


from vwa.formats.edit_ir import SplineAnchor
from vwa.tuning.curve_edit_engine import CurveEditEngine
from vwa.tuning.curve_evaluator import evaluate_anchors
from vwa.tuning.curve_fit import FIT_TOLERANCES, fit_editable_curve


class SparseTests(unittest.TestCase):
    def test_native_readback(self):
        x = np.arange(401)*.005
        spans = [(i/2, (i+1)/2) for i in range(4)]
        for channel, (peak, rms) in FIT_TOLERANCES.items():
            y = np.sin(2*np.pi*x)*peak*2/.12
            fit = fit_editable_curve(x, y, channel=channel, note_spans=spans,
                                     quantizer=round if channel == 'vocaloid_7bit' else None)
            error = evaluate_anchors(fit.anchors, x, mode=fit.target_mode)-y
            self.assertLessEqual(np.max(abs(error)), peak)
            self.assertLessEqual(np.sqrt(np.mean(error**2)), rms)
            if channel == 'loudness':
                self.assertTrue(.8 <= fit.reduction_ratio <= .98)
                self.assertTrue(2 <= fit.median_handles_per_note <= 6)

    def test_protected_vibrato(self):
        x = np.arange(401)
        y = 50*np.sin(2*np.pi*x/32)
        pin = SplineAnchor('artist', 29, y[29], pinned=True)
        fit = fit_editable_curve(x, y, channel='pitch', max_anchors=10, pinned_anchors=[pin],
                                 protected_times=[62, 63], note_spans=[(0, 201), (201, 400)])
        self.assertIn(pin, fit.anchors)
        self.assertTrue({8, 24, 62, 63, 201} <= {a.time for a in fit.anchors})
        self.assertTrue(fit.vibrato_budget_expanded and fit.receipt['reason'])

    def test_patch(self):
        for mode in ('linear', 'cubic'):
            lane = dict(mode=mode, points=[0, 0, 100, 1, 150, 0])
            before = lane.copy()
            receipt = CurveEditEngine.patch_region(lane, 20, 50, samples=[(20, 1), (49, 2)])
            self.assertEqual(lane['mode'], mode)
            # Wave T3 (B5): both linear and cubic patches apply cleanly with pinned exterior support knots.
            self.assertEqual(receipt.status, 'applied')
            if mode == 'linear':
                grid = np.r_[0:20, 50:151]
                np.testing.assert_allclose(*[np.interp(grid, p[::2], p[1::2])
                                             for p in (before['points'], lane['points'])])
            else:
                self.assertNotEqual(lane['points'], before['points'])
                anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(zip(lane['points'][::2], lane['points'][1::2]))]
                np.testing.assert_allclose(evaluate_anchors(anchors, [20, 49], mode='cubic'), [1.0, 2.0], atol=1e-3)

    def test_editable_fit_preserves_subtle_variation_and_resists_guard_starvation(self):
        from vwa.tuning.tuning_clock import SV_QUARTER
        from vwa.tuning.tuning_expression_helpers import finalize_expression
        from vwa.tuning.vocal_expression import curve_statistics

        # 1) Subtle voicing/tension/loudness below legacy 0.04 / 0.45 thresholds must never flatten.
        x = np.arange(0, 1200, dtype=np.float64) * 7056000.0
        notes = [{'onset': int(i * SV_QUARTER), 'duration': int(SV_QUARTER * 0.8), 'pitch': 60, 'lyrics': 'a'}
                 for i in range(6)]
        envelope = np.exp(-0.5 * ((np.arange(len(x)) - 600.0) / 45.0) ** 2)
        voicing_y = 1.0 - 0.025 * envelope
        tension_y = 0.022 * envelope
        loudness_y = -0.30 * envelope
        svp = {
            'version': 135,
            'time': {
                'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
                'tempo': [{'position': 0, 'bpm': 120.0}],
            },
            'library': [],
            'tracks': [{
                'name': 'Lead Vocal',
                'mainGroup': {
                    'name': 'main',
                    'notes': notes,
                    'parameters': {
                        'voicing': {'mode': 'linear', 'points': [v for pair in zip(x.astype(np.int64).tolist(), voicing_y.tolist()) for v in pair]},
                        'tension': {'mode': 'linear', 'points': [v for pair in zip(x.astype(np.int64).tolist(), tension_y.tolist()) for v in pair]},
                        'loudness': {'mode': 'linear', 'points': [v for pair in zip(x.astype(np.int64).tolist(), loudness_y.tolist()) for v in pair]},
                    },
                },
                'mainRef': {'isInstrumental': False, 'blickOffset': 0},
            }],
        }
        report = finalize_expression(svp, mode='editable')
        self.assertEqual(report['status'], 'editable')
        params = svp['tracks'][0]['mainGroup']['parameters']
        for name in ('voicing', 'tension', 'loudness'):
            stats = curve_statistics(params, name, require_variation=True)
            self.assertGreaterEqual(stats['point_count'], 3)
            self.assertTrue(all(type(pos) is int for pos in params[name]['points'][::2]))

        # 2) Excess neutral protected_times (e.g. sparse harmony rests) must not starve real peaks.
        dense_x = np.arange(0, 2000, dtype=np.float64)
        dense_y = np.ones_like(dense_x)
        dense_y[900:1100] = 1.0 - 0.14 * np.sin(np.linspace(0, np.pi, 200))
        many_neutral_guards = [float(i) for i in range(10, 850, 4)]
        fit = fit_editable_curve(
            dense_x, dense_y, channel='voicing', note_spans=[(900, 1000), (1000, 1100)],
            protected_times=many_neutral_guards, enforce_budget=True, max_anchors=32,
        )
        vals = [a.value for a in fit.anchors]
        self.assertGreater(max(vals) - min(vals), 0.10)
        self.assertLessEqual(len(fit.anchors), 32)


if __name__ == '__main__':
    unittest.main()
