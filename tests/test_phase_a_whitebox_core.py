"""Deterministic phrase, review and existing-score integration tests."""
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
        from tests.test_wave4_3_piano_roll_ux import _sample_svp_dict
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
        from tests.test_p0_structural_note_edits import fixture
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
        from tests.test_wave4_3_piano_roll_ux import TuningPianoRollEditingTests, _sample_svp_dict
        from vwa.tuning.score_edit_engine import ScoreEditEngine
        from vwa.tuning.tuning_timeline import ProjectNotes
        app = QGuiApplication.instance() or QGuiApplication([])
        parent, lane, tuning = TuningPianoRollEditingTests()._make_tuning(self.root)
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


if __name__ == '__main__':
    unittest.main()
