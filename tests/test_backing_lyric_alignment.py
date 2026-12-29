"""Isolated tests for experimental lead-to-backing lyric alignment & prep wiring."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from vwa.tuning.backing_lyric_alignment import (
    build_lyric_groups,
    classify_interjection,
    estimate_backing_shift,
    fill_backing_lyrics_from_lead,
    reference_token_set,
)


def _note(onset, offset, pitch, lyric):
    return SimpleNamespace(onset=float(onset), offset=float(offset), pitch=int(pitch), lyric=str(lyric))


class BackingLyricAlignmentTests(unittest.TestCase):
    def test_interjection_whitelist_respects_reference_and_language(self):
        ref = reference_token_set('啊远方还有星光', language='zh')
        # '啊' appears in reference -> protected
        self.assertFalse(classify_interjection('啊', language='zh', reference_tokens=ref))
        # '呜' not in reference -> filler candidate
        self.assertTrue(classify_interjection('呜', language='zh', reference_tokens=ref))
        # Japanese / English words are never misclassified as Chinese interjections
        self.assertFalse(classify_interjection('あ', language='ja', reference_tokens=frozenset()))
        self.assertFalse(classify_interjection('oh', language='en', reference_tokens=frozenset()))

    def test_group_building_preserves_atomic_continuations_and_special_tokens(self):
        notes = [
            _note(1.0, 1.3, 60, '啊'),
            _note(1.3, 1.6, 62, '-'),
            _note(1.6, 1.9, 64, '-'),
            _note(2.0, 2.1, 60, 'br'),
            _note(2.2, 2.5, 65, 'a'),
            _note(3.0, 3.3, 67, '你'),
        ]
        groups = build_lyric_groups(notes, language='zh', reference_tokens=reference_token_set('你好', language='zh'))
        self.assertEqual([g.kind for g in groups], ['unmatched_interjection', 'breath', 'blank', 'lexical'])
        self.assertEqual(groups[0].note_indices, (0, 1, 2))
        self.assertEqual(groups[1].note_indices, (3,))

    def test_global_shift_recovery_and_fill_across_two_phrases(self):
        # Two phrases with irregular rhythms so shift = +0.32s is uniquely identifiable.
        lead_times = [1.0, 1.25, 1.7, 2.05, 2.6, 6.0, 6.3, 6.85, 7.15, 7.75]
        lead_chars = list('一二三四五六七八九十')
        lead = [_note(t, t + 0.2, 60 + i % 5, ch) for i, (t, ch) in enumerate(zip(lead_times, lead_chars))]

        # Backing is systematically 0.32s earlier than lead (so lead - backing = +0.32s),
        # contains blank 'a', unmatched '啊', an atomic '-' continuation, and one real lexical word.
        backing = [
            _note(lead_times[0] - 0.32, lead_times[0] - 0.12, 64, '啊'),
            _note(lead_times[0] - 0.12, lead_times[0] - 0.02, 64, '-'),
            _note(lead_times[1] - 0.32, lead_times[1] - 0.12, 65, 'a'),
            _note(lead_times[2] - 0.32, lead_times[2] - 0.12, 67, '自'),  # existing lexical -> keep!
            _note(lead_times[3] - 0.32, lead_times[3] - 0.12, 64, ''),
            _note(lead_times[4] - 0.32, lead_times[4] - 0.12, 65, '呜'),
            _note(lead_times[5] - 0.32, lead_times[5] - 0.12, 67, 'a'),
            _note(lead_times[6] - 0.32, lead_times[6] - 0.12, 64, 'a'),
            _note(lead_times[7] - 0.32, lead_times[7] - 0.12, 65, '啊'),
            _note(lead_times[8] - 0.32, lead_times[8] - 0.12, 67, 'a'),
            _note(lead_times[9] - 0.32, lead_times[9] - 0.12, 69, 'a'),
            # Unmatched solo backing ad-lib far from any lead note -> MUST NOT be deleted or overwritten
            _note(12.0, 12.6, 67, '呜'),
        ]
        orig_geom = [(n.onset, n.offset, n.pitch) for n in backing]
        updated, report = fill_backing_lyrics_from_lead(
            backing, lead, language='zh', lead_reference=''.join(lead_chars),
        )
        self.assertEqual(report['shift_status'], 'applied')
        self.assertAlmostEqual(report['shift_seconds'], 0.32, delta=0.03)
        self.assertEqual(len(updated), len(backing))
        self.assertEqual([(n.onset, n.offset, n.pitch) for n in updated], orig_geom)
        self.assertEqual(updated[0].lyric, '一')
        self.assertEqual(updated[1].lyric, '-')  # continuation preserved
        self.assertEqual(updated[2].lyric, '二')
        self.assertEqual(updated[3].lyric, '自')  # lexical anchor untouched
        self.assertEqual(updated[4].lyric, '四')
        self.assertEqual(updated[5].lyric, '五')
        self.assertEqual(updated[11].lyric, '呜')  # solo ad-lib untouched
        self.assertEqual(report['filled_count'], 9)
        self.assertEqual(report['skipped_lexical'], 1)
        self.assertEqual(report['unmatched_interjections'], 1)

    def test_equidistant_beats_guard_against_ambiguous_shift(self):
        # Strictly periodic 0.5s grid: 0s and +/-0.5s shifts produce nearly tied peaks.
        lead = [_note(1.0 + i * 0.5, 1.3 + i * 0.5, 60, ch) for i, ch in enumerate('甲乙丙丁戊己庚辛壬癸')]
        backing = [_note(1.0 + i * 0.5, 1.3 + i * 0.5, 64, 'a') for i in range(10)]
        lead_heads = build_lyric_groups(lead, language='zh')
        backing_heads = build_lyric_groups(backing, language='zh')
        shift, audit = estimate_backing_shift(lead_heads, backing_heads)
        self.assertEqual(shift, 0.0)
        self.assertIn(audit['status'], ('zero', 'ambiguous_shift'))

    def test_prep_options_request_and_cache_signature_isolation(self):
        from vwa.app.common import atomic_json, midi_signature
        from vwa.preparation.pipeline import create_job
        from vwa.preparation.preparation_commands import PreparationDraft
        from vwa.preparation.workflow import validate_options
        import numpy as np
        import soundfile as sf

        # Default workflow option is False
        opts = validate_options({})
        self.assertFalse(opts['backing_fill_from_lead'])
        opts_on = validate_options({'backing_fill_from_lead': True})
        self.assertTrue(opts_on['backing_fill_from_lead'])

        # Draft edit works cleanly
        draft = PreparationDraft()
        self.assertFalse(draft.view['backing_fill_from_lead'])
        draft_on = draft.edit('backing_fill_from_lead', True)
        self.assertTrue(draft_on.view['backing_fill_from_lead'])

        # Cache signature changes for backing ONLY when opt-in is enabled and backing_lyrics is empty
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(prefix='vwa-bfill-') as td:
            root = Path(td)
            src_wav = root / 'song.wav'
            sf.write(src_wav, np.zeros(4410, dtype=np.float32), 44100)
            jobs_root = root / 'jobs'
            jobs_root.mkdir()
            with patch('vwa.preparation.pipeline.validate_job_root', return_value=jobs_root):
                job = create_job(
                    local_music=src_wav, lyrics='星光', language='zh',
                    voice_mode='dual', parent=jobs_root, remember=False,
                    backing_fill_from_lead=False,
                )
            req = dict(__import__('json').loads((job / 'request.json').read_text(encoding='utf-8')))
            self.assertNotIn('backing_fill_from_lead', req)
            (job / 'audio').mkdir(exist_ok=True)
            sf.write(job / 'audio/lead.wav', np.zeros(4410, dtype=np.float32), 44100)
            sf.write(job / 'audio/backing.wav', np.zeros(4410, dtype=np.float32), 44100)
            sig_off_a = midi_signature(job, req, 'backing')
            sig_off_b = midi_signature(job, {**req, 'lyrics': '明月'}, 'backing')
            # When backing_fill_from_lead is off (and no lead pitch sidecar), changing lead lyrics
            # does not inject backing_fill_from_lead into signature inputs.
            req_on = {**req, 'backing_fill_from_lead': True}
            sig_on_a = midi_signature(job, req_on, 'backing')
            sig_on_b = midi_signature(job, {**req_on, 'lyrics': '明月'}, 'backing')
            self.assertNotEqual(sig_off_a, sig_on_a)
            self.assertNotEqual(sig_on_a, sig_on_b)
            # If user provides manual backing_lyrics, backing_fill_from_lead becomes inert
            req_manual = {**req_on, 'backing_lyrics': '手动和声'}
            sig_manual_a = midi_signature(job, req_manual, 'backing')
            sig_manual_b = midi_signature(job, {**req_manual, 'lyrics': '另一段主唱'}, 'backing')
            # Note: cross_voice may include lead_signature only when backend-version.json exists,
            # so test direct inference_inputs membership instead.
            from vwa.app.common import inference_inputs
            inp_on = inference_inputs(job, req_on, 'backing')
            inp_manual = inference_inputs(job, req_manual, 'backing')
            self.assertIn('backing_fill_from_lead', inp_on)
            self.assertNotIn('backing_fill_from_lead', inp_manual)


if __name__ == '__main__':
    unittest.main()
