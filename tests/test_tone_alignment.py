"""Unit and MCP contract tests for Mandarin & Cantonese tone-melody alignment (Phase 1)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vwa.analysis import tone_alignment as ta
from vwa.formats import project_io
from vwa.state.project_state import update_project
from vwa.state.song_whitebox_ops import audit_tone_alignment
from vwa.tuning.tuning_native_pitch import snapshot_tone_sampler


def _note(idx: int, start: float, end: float, pitch: int, lyric: str) -> dict:
    return {'id': f'0:main:{idx}', 'start': start, 'end': end, 'pitch': pitch, 'lyric': lyric}


def _write_svp(path: Path, notes: list[dict], *, pitch_points: list[float] | None = None) -> Path:
    blick = 705_600_000  # 1 quarter note at 120 BPM = 0.5s -> 1s = 1_411_200_000
    svp_notes = []
    for n in notes:
        onset = round(n['start'] * 2 * blick)
        dur = max(1, round((n['end'] - n['start']) * 2 * blick))
        svp_notes.append({
            'onset': onset,
            'duration': dur,
            'pitch': n['pitch'],
            'lyrics': n['lyric'],
            'phonemes': '',
        })
    params = {}
    if pitch_points:
        params['pitchDelta'] = {'mode': 'linear', 'points': pitch_points}
    doc = {
        'version': 135,
        'time': {
            'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
            'tempo': [{'position': 0, 'bpm': 120.0}],
        },
        'library': [],
        'tracks': [{
            'name': 'Lead',
            'dispColor': 'ff7db235',
            'dispOrder': 0,
            'renderEnabled': True,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {'name': 'main', 'uuid': 'main-group-0', 'parameters': params, 'notes': svp_notes},
            'mainRef': {'groupID': 'main-group-0', 'blickOffset': 0, 'pitchOffset': 0, 'isInstrumental': False},
            'groups': [],
        }],
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    return path


class MandarinToneAlignmentTests(unittest.TestCase):
    def test_mandarin_core_clashes_and_stepwise_tolerance(self):
        # Tone 3 high peak: 春(1) 60 -> 水(3) 64 (0.3s local peak) => high
        notes = [
            _note(0, 0.0, 0.3, 60, 'chun1'),
            _note(1, 0.3, 0.6, 64, 'shui3'),
            _note(2, 0.6, 0.9, 62, 'liu2'),
        ]
        res = ta.analyze_tone_alignment(notes, language='zh')
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(res['language'], 'zh')
        self.assertEqual(len(res['issues']), 1)
        issue = res['issues'][0]
        self.assertEqual(issue['category'], 'tone3_high_peak')
        self.assertEqual(issue['severity'], 'high')
        self.assertEqual(issue['note_id'], '0:main:1')
        self.assertNotIn(3, issue['candidate_tones'])
        self.assertIn('rescue_hint', issue)

        # Tone 4 steep rise (+4st, not dropping after) => high
        t4_notes = [
            _note(0, 0.0, 0.3, 60, 'lai2'),
            _note(1, 0.3, 0.6, 64, 'qu4'),
            _note(2, 0.6, 0.9, 65, 'ba1'),
        ]
        res4 = ta.analyze_tone_alignment(t4_notes, language='zh')
        self.assertEqual([(i['category'], i['severity']) for i in res4['issues']], [('tone4_steep_rise', 'high')])

        # Tone 2 steep drop (-4st mid-phrase) => high; phrase-final -5st => medium
        t2_mid = [
            _note(0, 0.0, 0.3, 67, 'tian1'),
            _note(1, 0.3, 0.6, 63, 'ren2'),
            _note(2, 0.6, 0.9, 64, 'xin1'),
        ]
        res2 = ta.analyze_tone_alignment(t2_mid, language='zh')
        self.assertEqual([(i['category'], i['severity']) for i in res2['issues']], [('tone2_steep_drop', 'high')])

        t2_end = [_note(0, 0.0, 0.3, 67, 'tian1'), _note(1, 0.3, 0.6, 62, 'ren2')]
        res2_end = ta.analyze_tone_alignment(t2_end, language='zh')
        self.assertEqual([(i['category'], i['severity']) for i in res2_end['issues']], [('tone2_steep_drop', 'medium')])

        # Stepwise ±1..2st pop melody must produce ZERO false alarms
        stepwise = [
            _note(0, 0.0, 0.3, 60, 'chun1'),
            _note(1, 0.3, 0.6, 62, 'shui3'),
            _note(2, 0.6, 0.9, 64, 'qu4'),
            _note(3, 0.9, 1.2, 62, 'ren2'),
        ]
        self.assertEqual(ta.analyze_tone_alignment(stepwise, language='zh')['issues'], [])

    def test_mandarin_sandhi_neutral_breath_and_sustain(self):
        # 3 + 3 sandhi: first 3 becomes 2, so +4st onto first does NOT trigger tone3_high_peak
        sandhi_33 = [
            _note(0, 0.0, 0.3, 60, 'wo1'),
            _note(1, 0.3, 0.6, 64, 'ni3'),
            _note(2, 0.6, 0.9, 62, 'hao3'),
        ]
        self.assertEqual(ta.analyze_tone_alignment(sandhi_33, language='zh')['issues'], [])

        # 一/不 sandhi: 不(4) before 4 becomes 2 -> steep drop -4st flags tone2_steep_drop
        sandhi_bu = [
            _note(0, 0.0, 0.3, 67, '天'),
            _note(1, 0.3, 0.6, 63, '不'),
            _note(2, 0.6, 0.9, 64, '去'),
        ]
        res_bu = ta.analyze_tone_alignment(
            sandhi_bu, language='zh',
            tone_overrides={'天': 'tian1', '不': 'bu4', '去': 'qu4'},
        )
        self.assertEqual(len(res_bu['issues']), 1)
        self.assertEqual(res_bu['issues'][0]['category'], 'tone2_steep_drop')
        self.assertEqual(res_bu['issues'][0]['tone'], 2)

        # Particle exemption: 的(5) at +6st does not clash
        particle = [
            _note(0, 0.0, 0.3, 60, '天'),
            _note(1, 0.3, 0.6, 66, '的'),
        ]
        res_p = ta.analyze_tone_alignment(particle, language='zh', tone_overrides={'天': 'tian1', '的': 'de4'})
        self.assertEqual(res_p['issues'], [])

        # Breath/rest >= 0.22s resets comparison
        breath = [
            _note(0, 0.0, 0.3, 60, 'chun1'),
            _note(1, 0.55, 0.9, 65, 'shui3'),
        ]
        self.assertEqual(ta.analyze_tone_alignment(breath, language='zh')['issues'], [])

        # Sustain '-' merges held duration (0.10s + 0.20s = 0.30s >= 0.18s)
        sustain = [
            _note(0, 0.0, 0.3, 60, 'chun1'),
            _note(1, 0.3, 0.4, 64, 'shui3'),
            _note(2, 0.4, 0.6, 64, '-'),
        ]
        res_s = ta.analyze_tone_alignment(sustain, language='zh')
        self.assertEqual(len(res_s['issues']), 1)
        self.assertEqual(res_s['issues'][0]['category'], 'tone3_high_peak')


class CantoneseToneAlignmentTests(unittest.TestCase):
    def test_cantonese_0243_jyutfit_and_entering_tones(self):
        # Tone 4 (rung 0) -> Tone 1 (rung 3) dropping -2st => high clash
        # Tone 4 low-register guard: Tone 4 -> Tone 6 holding 0st => high clash
        clash_notes = [
            _note(0, 0.0, 0.3, 64, 'loi4'),
            _note(1, 0.3, 0.6, 62, 'tin1'),
        ]
        res = ta.analyze_tone_alignment(clash_notes, language='auto')
        self.assertEqual(res['language'], 'yue')
        self.assertEqual(res['issues'][0]['category'], 'cantonese_tone_clash')
        self.assertEqual(res['issues'][0]['severity'], 'high')
        self.assertIn(4, res['issues'][0]['candidate_tones'])

        low_guard = [_note(0, 0.0, 0.3, 60, 'loi4'), _note(1, 0.3, 0.6, 60, 'nim6')]
        res_low = ta.analyze_tone_alignment(low_guard, language='yue')
        self.assertEqual(res_low['issues'][0]['severity'], 'high')

        # JyutFit same-rung tolerance: top-rung 1->1 falling -2st & bottom-rung 4->4 rising +2st => 0 issues
        jyutfit_ok = [
            _note(0, 0.0, 0.3, 67, 'tin1'),
            _note(1, 0.3, 0.6, 65, 'hung1'),
            _note(2, 1.0, 1.3, 60, 'jan4'),
            _note(3, 1.3, 1.6, 62, 'loi4'),
        ]
        self.assertEqual(ta.analyze_tone_alignment(jyutfit_ok, language='yue')['issues'], [])

        # Same-rung extreme leap >= 5st => medium
        extreme_same = [_note(0, 0.0, 0.3, 60, 'tin1'), _note(1, 0.3, 0.6, 66, 'hung1')]
        res_ex = ta.analyze_tone_alignment(extreme_same, language='yue')
        self.assertEqual(res_ex['issues'][0]['category'], 'cantonese_tone_mild')

        # Checked entering tone (-p/-t/-k) held > 450ms => checked_tone_too_long
        checked = [_note(0, 0.0, 0.6, 64, 'jat1')]
        res_chk = ta.analyze_tone_alignment(checked, language='yue')
        self.assertEqual(res_chk['issues'][0]['category'], 'checked_tone_too_long')
        self.assertEqual(res_chk['issues'][0]['tone'], 7)

    def test_cantonese_polyphone_override_table_simplified_and_traditional(self):
        # 音乐 -> jam1 ngok6 (tone 9, rung 1), 银行 -> ngan4 hong4, 不会 -> bat1 wui5, 长大 -> zoeng2 daai6
        for text, expected in (
            ('音乐', ['jam1', 'ngok6']),
            ('音樂', ['jam1', 'ngok6']),
            ('银行', ['ngan4', 'hong4']),
            ('銀行', ['ngan4', 'hong4']),
            ('不会', ['bat1', 'wui5']),
            ('不會', ['bat1', 'wui5']),
            ('长大', ['zoeng2', 'daai6']),
            ('長大', ['zoeng2', 'daai6']),
        ):
            with self.subTest(text=text):
                self.assertEqual(ta._readings(text, 'yue'), expected)


class PitchRescuePinyinAndMcpTests(unittest.TestCase):
    def test_pitch_curve_rescue_hides_compensated_notes(self):
        notes = [
            _note(0, 0.0, 0.3, 60, 'chun1'),
            _note(1, 0.3, 0.6, 64, 'shui3'),
        ]
        contours = {'0:main:1': {'onset_min_cents': -100.0, 'onset_max_cents': 0.0, 'body_cents': 0.0, 'tail_cents': 0.0}}
        hidden = ta.analyze_tone_alignment(notes, language='zh', pitch_contours=contours, include_rescued=False)
        self.assertEqual(hidden['issues'], [])
        self.assertEqual(hidden['rescued_count'], 1)

        shown = ta.analyze_tone_alignment(notes, language='zh', pitch_contours=contours, include_rescued=True)
        self.assertEqual(len(shown['issues']), 1)
        self.assertTrue(shown['issues'][0]['rescued_by_pitch'])

    def test_pinyin_attached_hanzi_vs_needs_reference_vs_english(self):
        pinyin = [_note(0, 0.0, 0.3, 60, 'chun'), _note(1, 0.3, 0.6, 64, 'shui')]
        no_ref = ta.analyze_tone_alignment(pinyin, language='auto')
        self.assertEqual(no_ref['status'], 'needs_hanzi_reference')
        self.assertEqual(no_ref['issues'], [])

        with_ref = ta.analyze_tone_alignment(
            pinyin, language='zh', attached_hanzi='春水',
            tone_overrides={'春': 'chun1', '水': 'shui3'},
        )
        self.assertEqual(with_ref['status'], 'ok')
        self.assertEqual(with_ref['issues'][0]['category'], 'tone3_high_peak')

        english = [_note(0, 0.0, 0.3, 60, 'hello'), _note(1, 0.3, 0.6, 65, 'world')]
        en_res = ta.analyze_tone_alignment(english, language='auto')
        self.assertEqual(en_res['status'], 'unsupported_language')
        self.assertEqual(en_res['issues'], [])

    def test_bundled_pypinyin_and_jyutping_live(self):
        if ta._provider('pypinyin') is None or ta._provider('jyutping') is None:
            self.skipTest('Bundled export runtime with pypinyin/jyutping not installed in this environment')
        zh_notes = [_note(0, 0.0, 0.3, 60, '春'), _note(1, 0.3, 0.6, 64, '水')]
        res_zh = ta.analyze_tone_alignment(zh_notes, language='zh')
        self.assertEqual(res_zh['status'], 'ok')
        self.assertEqual(res_zh['issues'][0]['category'], 'tone3_high_peak')

        yue_notes = [_note(0, 0.0, 0.3, 64, '來'), _note(1, 0.3, 0.6, 62, '天')]
        res_yue = ta.analyze_tone_alignment(yue_notes, language='yue')
        self.assertEqual(res_yue['status'], 'ok')
        self.assertEqual(res_yue['issues'][0]['category'], 'cantonese_tone_clash')

    def test_svp_native_pitch_rescue_and_mcp_audit_tone_alignment(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            blick = 705_600_000
            # Note 1 starts at 0.3s (0.6 quarter = 0.6*blick), ends at 0.6s (1.2*blick)
            # Add a clear onset dip (-120¢) returning to 0¢ by body -> rescues Tone 3 clash!
            n1_start = round(0.3 * 2 * blick)
            n1_body = round(0.465 * 2 * blick)
            raw_notes = [
                {'start': 0.0, 'end': 0.3, 'pitch': 60, 'lyric': 'chun1'},
                {'start': 0.3, 'end': 0.6, 'pitch': 64, 'lyric': 'shui3'},
            ]
            unrescued = _write_svp(job / 'unrescued.svp', raw_notes)
            rescued = _write_svp(job / 'rescued.svp', raw_notes, pitch_points=[n1_start, -120.0, n1_body, 0.0])
            update_project(job, {'tuning': {'active_project_path': str(unrescued)}})

            # 1. Unrescued SVP flags Tone 3 high peak via MCP audit_tone_alignment
            rep = audit_tone_alignment(job, source=str(unrescued), language='zh')
            self.assertEqual(rep['status'], 'ok')
            self.assertEqual(rep['issue_count'], 1)
            self.assertEqual(rep['issues'][0]['category'], 'tone3_high_peak')

            # 2. Rescued SVP detects native pitch scoop via snapshot_tone_sampler
            snap = project_io.read_source(rescued)
            sampler = snapshot_tone_sampler(snap, 0)
            sample = sampler({'id': '0:main:1', 'start': 0.3, 'end': 0.6, 'pitch': 64})
            self.assertLessEqual(sample['onset_min_cents'], -60.0)

            rep_rescued = audit_tone_alignment(job, source=str(rescued), language='zh', include_rescued=False)
            self.assertEqual(rep_rescued['issue_count'], 0)
            self.assertEqual(rep_rescued['rescued_count'], 1)

            rep_all = audit_tone_alignment(job, source=str(rescued), language='zh', include_rescued=True)
            self.assertEqual(rep_all['issue_count'], 1)
            self.assertTrue(rep_all['issues'][0]['rescued_by_pitch'])


if __name__ == '__main__':
    unittest.main()
