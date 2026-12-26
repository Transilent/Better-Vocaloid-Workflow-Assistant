"""Isolated tests for GAME tuning, N-stem vocal roles, and banded-DP lyric diff/replace.

Credit: @茉茶旷世奇才 for the multi-track and lyric-comparison design insights.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np
import soundfile as sf

from vwa.analysis.transcription_quality import (
    build_transcription_review_items,
    detect_rearticulation_splits,
    refine_notes,
    trim_unvoiced_tail,
)
from vwa.analysis.voice_roles import (
    audio_peak_ratio_check,
    classify_voice_roles,
    default_voice_title,
    imported_vocal_keys,
    is_valid_voice_id,
)
from vwa.app.vwa_schemas import build_create_job_spec
from vwa.formats.midi_bridge import resolve_game_thresholds
from vwa.formats.project_io import voices_for
from vwa.preparation import preparation_commands as prep_cmd
from vwa.preparation.workflow import DEFAULT_OPTIONS
from vwa.tuning.lyric_alignment_diff import (
    compare_score_lyrics,
    export_lyric_diff_csv,
)
from vwa.tuning.tuning_timeline import ProjectNotes


def _write_wav(path: Path, samples: np.ndarray, sr: int = 44100) -> Path:
    sf.write(str(path), samples.astype(np.float32), sr, subtype='PCM_16')
    return path


def _make_note(onset: float, offset: float, pitch: float, lyric: str = 'a'):
    return SimpleNamespace(onset=float(onset), offset=float(offset), pitch=float(pitch), lyric=lyric)


def _sample_svp(notes: list[tuple[int, int, int, str]]) -> dict:
    return {
        'version': 135,
        'time': {
            'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
            'tempo': [{'position': 0, 'bpm': 120.0}],
        },
        'library': [],
        'tracks': [{
            'name': 'Lead Vocal',
            'dispColor': 'ff7db235',
            'dispOrder': 0,
            'renderEnabled': True,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {
                'name': 'main',
                'uuid': 'main-uuid',
                'parameters': {
                    'pitchDelta': {'mode': 'cubic', 'points': []},
                    'vibratoEnv': {'mode': 'cubic', 'points': []},
                    'loudness': {'mode': 'cubic', 'points': []},
                    'tension': {'mode': 'cubic', 'points': []},
                    'breathiness': {'mode': 'cubic', 'points': []},
                    'voicing': {'mode': 'cubic', 'points': []},
                    'gender': {'mode': 'cubic', 'points': []},
                },
                'notes': [
                    {'onset': o, 'duration': d, 'pitch': p, 'lyrics': lyr, 'phonemes': '', 'attributes': {}}
                    for o, d, p, lyr in notes
                ],
            },
            'mainRef': {'groupID': 'main-uuid', 'blickOffset': 0, 'pitchOffset': 0, 'isInstrumental': False},
            'groups': [],
        }],
    }


class TestModuleATranscriptionTuning(unittest.TestCase):
    def test_default_midi_steps_is_8(self):
        import inspect
        from vwa.preparation.pipeline import create_job
        self.assertEqual(DEFAULT_OPTIONS['midi_steps'], 8)
        self.assertEqual(inspect.signature(create_job).parameters['midi_steps'].default, 8)
        try:
            spec = build_create_job_spec(source='BV1xx411c7mD')
        except (ImportError, RuntimeError):
            # Pure-Python CI sandbox does not bundle optional pydantic
            return
        self.assertEqual(spec.midi_steps, 8)

    def test_mode_adaptive_game_thresholds(self):
        self.assertEqual(resolve_game_thresholds(True), (0.2, 0.2, 'aligned'))
        self.assertEqual(resolve_game_thresholds(False), (0.10, 0.15, 'pitch_only'))
        # Default INI 0.2/0.2 still adapts to pitch-only when recognize_lyrics=False
        self.assertEqual(
            resolve_game_thresholds(False, seg_setting=0.2, est_setting=0.2),
            (0.10, 0.15, 'pitch_only'),
        )
        # Explicit non-default user INI override is preserved
        self.assertEqual(
            resolve_game_thresholds(False, seg_setting=0.12, est_setting=0.18),
            (0.12, 0.18, 'pitch_only'),
        )

    def test_trim_unvoiced_tail_respects_unvoiced_guard(self):
        step = 0.01
        midi_pitch = np.full(100, 60.0, dtype=np.float32)
        voiced = np.zeros(100, dtype=bool)
        voiced[10:45] = True  # voiced ends at 0.45s
        pitch_res = SimpleNamespace(time_step_seconds=step, midi_pitch=midi_pitch, voiced_mask=voiced)
        note = _make_note(0.10, 0.80, 60.0, 'a')

        trimmed = trim_unvoiced_tail(note, pitch_res)
        self.assertIsNotNone(trimmed)
        self.assertAlmostEqual(trimmed, 0.49, places=2)

        # Protected when an aligned unvoiced consonant sits in the tail region
        guarded = trim_unvoiced_tail(note, pitch_res, unvoiced=[{'start': 0.50, 'end': 0.72}])
        self.assertIsNone(guarded)

    def test_detect_rearticulation_splits_and_pitch_only_refine(self):
        times = np.arange(0.0, 1.4, 0.01)
        db = np.full_like(times, -12.0)
        # Quiet background outside note
        db[:10] = -50.0
        db[120:] = -50.0
        # Deep 12 dB energy dip around 0.65s inside [0.10, 1.15]
        db[62:69] = -26.0
        pitch_arr = np.full(len(times), 64.0, dtype=np.float32)
        pitch_arr[65:] = 66.0
        voiced = (times >= 0.10) & (times <= 1.15)
        pitch_res = SimpleNamespace(time_step_seconds=0.01, midi_pitch=pitch_arr, voiced_mask=voiced)
        note = _make_note(0.10, 1.15, 64.0, 'a')

        splits = detect_rearticulation_splits(note, (times, db), pitch_res)
        self.assertEqual(len(splits), 1)
        self.assertAlmostEqual(splits[0], 0.65, delta=0.04)

        # Smooth sustained note must NOT false-trigger
        flat_db = np.where((times >= 0.10) & (times <= 1.15), -12.0, -50.0)
        self.assertEqual(detect_rearticulation_splits(note, (times, flat_db), pitch_res), [])

        # Pitch-only refine_notes splits at dip, repitches second piece only, preserves first piece
        pitch_same = SimpleNamespace(time_step_seconds=0.01, midi_pitch=np.full(len(times), 64.0, dtype=np.float32), voiced_mask=voiced)
        refined, report = refine_notes([note], pitch_same, syllables=(), energy=(times, db))
        self.assertEqual(len(refined), 2)
        self.assertEqual(len(report['rearticulation_splits']), 1)
        self.assertEqual(refined[0].pitch, 64.0)

    def test_review_items_flags_energy_dip_under_segmented_note(self):
        sr = 44100
        t = np.arange(int(sr * 1.4)) / sr
        env = np.where((t >= 0.10) & (t <= 1.15), 0.35, 0.002)
        env = np.where((t >= 0.58) & (t <= 0.68), 0.02, env)
        wav = env * np.sin(2 * np.pi * 440.0 * t)
        with TemporaryDirectory(ignore_cleanup_errors=True) as td:
            wav_p = _write_wav(Path(td) / 'dip.wav', wav, sr)
            times = np.arange(0.0, 1.4, 0.01)
            pitch_res = SimpleNamespace(
                time_step_seconds=0.01,
                midi_pitch=np.full(len(times), 69.0, dtype=np.float32),
                voiced_mask=(times >= 0.10) & (times <= 1.15),
            )
            review = build_transcription_review_items(
                [{'start': 0.10, 'end': 1.15, 'pitch': 69, 'lyric': 'la'}],
                voice='lead', pitch_result=pitch_res, audio_path=str(wav_p),
            )
        cats = [item['category'] for item in review['items']]
        self.assertIn('under_segmented', cats)


class TestModuleBNStemAndVoiceRoles(unittest.TestCase):
    def test_voice_id_validation_and_voices_for(self):
        self.assertTrue(is_valid_voice_id('lead'))
        self.assertTrue(is_valid_voice_id('backing'))
        self.assertTrue(is_valid_voice_id('vocal_1'))
        self.assertTrue(is_valid_voice_id('vocal_12'))
        self.assertFalse(is_valid_voice_id('vocal_0'))
        self.assertFalse(is_valid_voice_id('../evil'))
        self.assertFalse(is_valid_voice_id('instrumental'))

        req_single = {'voice_mode': 'single'}
        self.assertEqual(voices_for(req_single), ('vocals',))
        req_dual = {'voice_mode': 'dual'}
        self.assertEqual(voices_for(req_dual), ('lead', 'backing'))
        req_n = {
            'voice_mode': 'import',
            'imported_stems': {
                'lead': 'a.wav', 'vocal_2': 'd.wav', 'backing': 'b.wav',
                'vocal_1': 'c.wav', 'instrumental': 'inst.wav',
            },
        }
        self.assertEqual(voices_for(req_n), ('lead', 'backing', 'vocal_1', 'vocal_2'))
        self.assertEqual(imported_vocal_keys(req_n['imported_stems']), ('lead', 'backing', 'vocal_1', 'vocal_2'))

    def test_classify_voice_roles_and_titles(self):
        lead = [_make_note(0.0, 0.5, 60, '你'), _make_note(0.5, 1.0, 62, '好'), _make_note(1.0, 1.5, 64, '呀')]
        up = [_make_note(0.0, 0.5, 64, '你'), _make_note(0.5, 1.0, 65, '好'), _make_note(1.0, 1.5, 67, '呀')]
        low = [_make_note(0.0, 0.5, 55, '你'), _make_note(0.5, 1.0, 57, '好'), _make_note(1.0, 1.5, 59, '呀')]
        octv = [_make_note(0.0, 0.5, 72, '你'), _make_note(0.5, 1.0, 74, '好')]
        dbl = [_make_note(0.0, 0.5, 60, '你'), _make_note(0.5, 1.0, 62, '好')]

        roles = classify_voice_roles({
            'lead': lead, 'backing': up, 'vocal_1': low, 'vocal_2': octv, 'vocal_3': dbl, 'vocal_4': [],
        })
        self.assertEqual(roles['lead'], 'lead')
        self.assertEqual(roles['generated_notes'], 0)
        self.assertEqual(roles['tracks']['lead']['role'], 'lead')
        self.assertEqual(roles['tracks']['backing']['role'], 'harmony_up')
        self.assertEqual(roles['tracks']['vocal_1']['role'], 'harmony_low')
        self.assertEqual(roles['tracks']['vocal_2']['role'], 'octave')
        self.assertEqual(roles['tracks']['vocal_3']['role'], 'double')
        self.assertEqual(roles['tracks']['vocal_4']['role'], 'instrument')

        self.assertEqual(default_voice_title('lead', roles=roles['tracks']), 'Lead Vocal')
        self.assertIn('和声 · 下声部', default_voice_title('vocal_1', roles=roles['tracks']))
        self.assertIn('合唱女高', default_voice_title('vocal_2', labels={'vocal_2': '合唱女高'}, roles=roles['tracks']))

    def test_preparation_draft_accepts_extra_vocal_stems(self):
        with TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            sig = np.sin(2 * np.pi * 220 * np.arange(4410) / 44100.0)
            w1 = _write_wav(td_p / 'lead.wav', sig)
            w2 = _write_wav(td_p / 'harm_up.wav', sig * 0.8)
            w3 = _write_wav(td_p / 'harm_low.wav', sig * 0.6)
            draft = prep_cmd.PreparationDraft().edit('voice_mode', 'import')
            draft = draft.set_stem('lead', str(w1)).set_stem('backing', str(w2)).set_stem('vocal_1', str(w3))
            validated = prep_cmd.validate_imported_stems(draft)
            self.assertEqual(set(validated), {'lead', 'backing', 'vocal_1'})

            # Clearing an extra stem removes it cleanly
            draft2 = draft.set_stem('vocal_1', '')
            self.assertNotIn('vocal_1', draft2.view['imported_stems'])

            # Invalid stem key rejected
            with self.assertRaises(ValueError):
                draft.set_stem('bad_key', str(w1))

    def test_audio_peak_ratio_check(self):
        with TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            orig = _write_wav(td_p / 'orig.wav', np.full(4410, 0.5))
            weak = _write_wav(td_p / 'weak.wav', np.full(4410, 0.002))
            good = _write_wav(td_p / 'good.wav', np.full(4410, 0.2))
            self.assertFalse(audio_peak_ratio_check(weak, orig)['use_extracted'])
            self.assertTrue(audio_peak_ratio_check(good, orig)['use_extracted'])


class TestModuleCLyricDiffAndReplace(unittest.TestCase):
    def test_banded_dp_cross_script_pinyin_and_no_blind_shift(self):
        from unittest.mock import patch
        from vwa.tuning import lyric_alignment_diff as lad

        notes = [
            {'id': 'n0', 'start': 0.0, 'lyric': 'ni'},
            {'id': 'n1', 'start': 0.5, 'lyric': 'hao'},
            {'id': 'n2', 'start': 1.0, 'lyric': '-'},      # filler skipped
            {'id': 'n3', 'start': 1.5, 'lyric': 'shi'},
            {'id': 'n4', 'start': 2.0, 'lyric': 'ji'},     # wrong (jie -> ji)
            {'id': 'n5', 'start': 2.5, 'lyric': 'a'},      # extra note in score
        ]
        # Verify cross-script pinyin mode deterministically even in pure-Python CI without bundled pypinyin
        fake_map = {'你': 'ni', '好': 'hao', '世': 'shi', '界': 'jie'}
        with patch.object(lad, 'hanzi_tokens_to_pinyin', side_effect=lambda toks: [fake_map.get(t, t) for t in toks]):
            res = compare_score_lyrics(notes, '[00:00.10]你好，世界！')
        stats = res['stats']
        self.assertEqual(stats['mode'], 'pinyin')
        self.assertTrue(stats['converted'])
        self.assertEqual(stats['matched'], 3)
        self.assertEqual(stats['wrong'], 1)
        self.assertEqual(stats['missing'], 0)
        self.assertEqual(stats['extra'], 1)
        self.assertEqual(res['suggested_edits'], {'n4': '界'})

        # If bundled pypinyin is available locally, verify the real converter too
        if lad.hanzi_tokens_to_pinyin(['你', '好']) is not None:
            real_res = compare_score_lyrics(notes, '[00:00.10]你好，世界！')
            self.assertEqual(real_res['stats']['mode'], 'pinyin')
            self.assertEqual(real_res['suggested_edits'], {'n4': '界'})

        # Missing note in score must NOT shift subsequent matched syllables
        notes_missing = [
            {'id': 'a0', 'start': 0.0, 'lyric': '春'},
            {'id': 'a1', 'start': 0.5, 'lyric': '眠'},
            {'id': 'a2', 'start': 1.5, 'lyric': '觉'},  # '不' missing
            {'id': 'a3', 'start': 2.0, 'lyric': '晓'},
        ]
        res_miss = compare_score_lyrics(notes_missing, '春眠不觉晓')
        self.assertEqual(res_miss['stats']['matched'], 4)
        self.assertEqual(res_miss['stats']['missing'], 1)
        self.assertEqual(res_miss['stats']['wrong'], 0)
        self.assertEqual(res_miss['suggested_edits'], {})

    def test_timeline_in_place_overflow_extend_and_tail_blank(self):
        q = 705_600_000
        svp = _sample_svp([
            (0, q, 60, '旧'),
            (q, q, 62, '词'),
            (2 * q, q, 64, '-'),
            (3 * q, q, 65, '尾'),
        ])
        with TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            svp_path = td_p / 'base.svp'
            svp_path.write_text(json.dumps(svp, ensure_ascii=False), encoding='utf-8')
            project = ProjectNotes.load(svp_path, allow_curve_edits=True)
            track = next(iter(project.tracks))

            # overflow='extend' places extra char onto trailing '-' note without changing geometry
            svp_ext = _sample_svp([
                (0, q, 60, '旧'),
                (q, q, 62, '词'),
                (2 * q, q, 64, '-'),
            ])
            ext_path = td_p / 'ext.svp'
            ext_path.write_text(json.dumps(svp_ext, ensure_ascii=False), encoding='utf-8')
            proj_ext = ProjectNotes.load(ext_path, allow_curve_edits=True)
            rows_ext, extra_ext = proj_ext.lyric_batch(
                next(iter(proj_ext.tracks)), 0, 0, '新填词', overflow='extend', tail='keep'
            )
            self.assertEqual(extra_ext, [])
            self.assertEqual([r['after'] for r in rows_ext], ['新', '填', '词'])
            self.assertEqual(rows_ext[2]['statusLabel'], '扩展到延音位')

            # tail='blank' clears leftover lyric slots to '-'
            rows_blank, _ = project.lyric_batch(track, 0, 0, '新', overflow='truncate', tail='blank')
            self.assertEqual([r['after'] for r in rows_blank], ['新', '-', '-', '-'])
            self.assertEqual(rows_blank[1]['statusLabel'], '清空')

            # lyric_compare integrates cleanly with ProjectNotes
            cmp_rows, cmp_stats = project.lyric_compare(track, 0, 0, '旧词新')
            self.assertEqual(cmp_stats['matched'], 2)
            self.assertEqual(cmp_stats['wrong'], 1)
            wrong_rows = [r for r in cmp_rows if r['status'] == 'wrong']
            self.assertEqual(len(wrong_rows), 1)
            self.assertEqual(wrong_rows[0]['after'], '新')

    def test_export_csv_and_mcp_song_ops_compare_lyrics(self):
        from vwa.mcp import server as mcp_server
        from vwa.state.project_state import update_project

        q = 705_600_000
        svp = _sample_svp([(0, q, 60, '风'), (q, q, 62, '起'), (2 * q, q, 64, '了')])
        with TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            job = root / 'song_demo'
            (job / 'exports').mkdir(parents=True)
            svp_path = job / 'exports' / 'voices.svp'
            svp_path.write_text(json.dumps(svp, ensure_ascii=False), encoding='utf-8')
            update_project(job, {'tuning': {'active_project_path': str(svp_path)}})

            # CSV export test
            diff = compare_score_lyrics(
                [{'id': '0', 'start': 0.0, 'lyric': '风'}, {'id': '1', 'start': 0.5, 'lyric': '其'}],
                '风起',
            )
            csv_path = export_lyric_diff_csv(diff['rows'], root / 'diff.csv')
            with csv_path.open('r', encoding='utf-8-sig', newline='') as f:
                rows = list(csv.reader(f))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[2][5], '错字')

            # MCP song_ops compare_lyrics test
            from unittest.mock import patch
            scope = mcp_server.Scope(root)
            with patch.object(mcp_server.Scope, 'jobs', return_value=[job.resolve()]):
                res = mcp_server.song_ops(
                    scope, project='song_demo', action='compare_lyrics',
                    args={'reference_text': '风吹了'},
                )
            self.assertEqual(res['stats']['matched'], 2)
            self.assertEqual(res['stats']['wrong'], 1)
            self.assertEqual(res['suggested_edits'], {'0:1': '吹'})

            # Invariant guard: 10 top-level MCP tools & <= 500 lines
            self.assertEqual(len(mcp_server.TOOLS), 10)
            mcp_lines = sum(
                len(p.read_text(encoding='utf-8').splitlines())
                for p in Path(mcp_server.__file__).parent.glob('*.py')
            )
            self.assertLessEqual(mcp_lines, 500)


if __name__ == '__main__':
    unittest.main()
