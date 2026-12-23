"""Small reproductions of failures observed on long scores and real vocal stems."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

import numpy as np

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
        for confidence, duration in ((.584, 30), (.757, 1.5), (.599, 33)):
            with self.assertRaisesRegex(ValueError, 'Low confidence'):
                _alignment_warnings(confidence, duration, 33)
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


if __name__ == '__main__':
    unittest.main()
