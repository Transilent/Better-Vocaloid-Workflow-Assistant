"""Phase C2 tests: white-box vocal MCP actions (inspect_phrases, arrange_phrase_styles,
distill_style_card, inject_reference_to_score, diff_rendered_vocal) and guardrails.
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT), str(ROOT / 'tests')]


def _pinyin_svp_dict():
    step = 705600000 // 2
    phrases = [
        ('wo', 'lian', 'ai', 'de'),
        ('suo', 'yi', 'shen', 'shou'),
        ('yu', 'luo', 'zheng', 'ye'),
    ]
    notes = []
    cursor = 705600000  # 0.5s
    for pi, syls in enumerate(phrases):
        for si, sy in enumerate(syls):
            notes.append({
                'onset': cursor,
                'duration': int(step * 0.85),
                'pitch': 62 + si * 2 + (pi % 2),
                'lyrics': sy,
                'phonemes': '',
                'attributes': {},
            })
            cursor += step
        cursor += 705600000 * 2  # 1.0s gap
    return {
        'version': 150,
        'time': {
            'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
            'tempo': [{'position': 0, 'bpm': 120.0}],
        },
        'library': [],
        'tracks': [{
            'name': 'Lead',
            'dispColor': 'ff7db235',
            'dispOrder': 0,
            'renderEnabled': False,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {
                'name': 'main',
                'uuid': '00000000-0000-0000-0000-000000000001',
                'parameters': {
                    'pitchDelta': {'mode': 'cubic', 'points': []},
                    'vibratoEnv': {'mode': 'cubic', 'points': []},
                    'loudness': {'mode': 'cubic', 'points': []},
                    'tension': {'mode': 'cubic', 'points': []},
                    'breathiness': {'mode': 'cubic', 'points': []},
                    'voicing': {'mode': 'cubic', 'points': []},
                    'gender': {'mode': 'cubic', 'points': []},
                },
                'notes': notes,
            },
            'mainRef': {
                'groupID': '00000000-0000-0000-0000-000000000001',
                'blickOffset': 0,
                'pitchOffset': 0,
                'isInstrumental': False,
                'database': {'name': '', 'language': '', 'phoneset': ''},
                'dictionary': '',
                'voice': {},
            },
            'groups': [],
        }],
    }


class WhiteBoxMcpTests(unittest.TestCase):
    def test_mcp_hard_guardrails(self):
        from vwa.mcp import server
        from vwa.state import mcp_runtime_tier as tier

        self.assertEqual(len(server.TOOLS), 10)
        total_lines = sum(
            len(p.read_text(encoding='utf-8').splitlines())
            for p in (ROOT / 'src/vwa/mcp').glob('*.py')
        )
        self.assertLessEqual(total_lines, 500, f'src/vwa/mcp/*.py exceeded 500 lines: {total_lines}')
        for action in ('inspect_phrases', 'arrange_phrase_styles', 'distill_style_card',
                       'inject_reference_to_score', 'diff_rendered_vocal'):
            self.assertIn(action, server.SONG_ACTIONS)
        # Score-only white-box actions are available in lightweight_score; audio actions require desktop_full.
        self.assertNotIn('inspect_phrases', tier.DESKTOP_ACTIONS)
        self.assertNotIn('arrange_phrase_styles', tier.DESKTOP_ACTIONS)
        for heavy in ('distill_style_card', 'inject_reference_to_score', 'diff_rendered_vocal'):
            self.assertIn(heavy, tier.DESKTOP_ACTIONS)

    def test_inspect_phrases_and_hanzi_attachment_preserves_pinyin(self):
        from vwa.mcp import server
        from vwa.state.project_state import update_project

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'jobs' / 'song_py'
            job.mkdir(parents=True)
            update_project(job, {'title': 'PinyinSong'})
            score = job / 'pinyin.svp'
            raw_bytes = json.dumps(_pinyin_svp_dict(), ensure_ascii=False).encode('utf-8')
            score.write_bytes(raw_bytes)

            scope = server.Scope(exchange_root=root, jobs_dir=root / 'jobs')
            scope.tier = 'desktop_full'

            res1 = server.invoke(scope, {'name': 'song_ops', 'arguments': {
                'project': 'song_py', 'action': 'inspect_phrases', 'args': {'source': 'pinyin.svp'},
            }})
            self.assertFalse(res1['isError'], res1)
            data1 = res1['structuredContent']
            self.assertTrue(data1['pinyin_dominant'])
            self.assertEqual(data1['total_phrases'], 3)
            self.assertEqual(data1['phrases'][0]['score_lyrics'], 'wo lian ai de')

            # Attach punctuated Hanzi reference without mutating a single byte of the score file.
            res2 = server.invoke(scope, {'name': 'song_ops', 'arguments': {
                'project': 'song_py', 'action': 'inspect_phrases',
                'args': {
                    'source': 'pinyin.svp',
                    'attach_reference_lyrics': '我恋爱的。\n所以我伸手。\n雨落整夜。',
                    'command_id': 'attach-hanzi-1',
                },
            }})
            self.assertFalse(res2['isError'], res2)
            data2 = res2['structuredContent']
            self.assertTrue(data2['attached_reference_lyrics'])
            self.assertTrue(data2['notes_untouched'])
            self.assertEqual([p['lyric_display'] for p in data2['phrases']], ['我恋爱的。', '所以我伸手。', '雨落整夜。'])
            self.assertEqual(data2['phrases'][0]['score_lyrics'], 'wo lian ai de')
            self.assertEqual(score.read_bytes(), raw_bytes)

    def test_distill_arrange_inject_and_render_diff_end_to_end(self):
        from test_phase_c1_vocal_render_diff import _synth_vocal_phrase
        from vwa.analysis.vocal_render_diff import _estimate_f0_autocorr
        from vwa.mcp import server
        from vwa.state import song_whitebox_ops as wb
        from vwa.state.project_state import update_project

        sr = 16000
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'jobs' / 'song_wb'
            (job / 'audio').mkdir(parents=True)
            update_project(job, {'title': 'WhiteBoxDemo'})
            score = job / 'pinyin.svp'
            score.write_text(json.dumps(_pinyin_svp_dict(), ensure_ascii=False), encoding='utf-8')
            presets_root = root / 'user-presets'

            # Synthesize aligned reference vocal + slightly sharp/delayed rendered vocal.
            ref_segs = [
                (0.50, 0.71, 62.0, 1.0), (0.75, 0.96, 64.0, 1.0), (1.00, 1.21, 66.0, 1.0), (1.25, 1.46, 68.0, 1.0),
                (2.50, 2.71, 63.0, 1.0), (2.75, 2.96, 65.0, 1.0), (3.00, 3.21, 67.0, 1.0), (3.25, 3.46, 69.0, 1.0),
                (4.50, 4.71, 62.0, 1.0), (4.75, 4.96, 64.0, 1.0), (5.00, 5.21, 66.0, 1.0), (5.25, 5.46, 68.0, 1.0),
            ]
            ren_segs = [
                *ref_segs[:4],
                (2.50, 2.71, 63.55, 0.35), (2.75, 2.96, 65.55, 0.35), (3.00, 3.21, 67.55, 0.35), (3.25, 3.46, 69.55, 0.35),
                (4.58, 4.79, 62.0, 1.0), (4.83, 5.04, 64.0, 1.0), (5.08, 5.29, 66.0, 1.0), (5.33, 5.54, 68.0, 1.0),
            ]
            ref_wav = job / 'audio' / 'lead.wav'
            ren_wav = job / 'exports' / 'synthv_render.wav'
            ren_wav.parent.mkdir(parents=True, exist_ok=True)
            sf.write(ref_wav, _synth_vocal_phrase(sr, ref_segs, total_sec=6.5, gain=0.35), sr)
            sf.write(ren_wav, _synth_vocal_phrase(sr, ren_segs, total_sec=6.5, offset_s=0.05, gain=0.35), sr)

            # 1) Attach Hanzi reference first so downstream actions carry dual Hanzi/pinyin layers.
            wb.inspect_phrases(job, source=score, attach_reference_lyrics='我恋爱的。\n所以我伸手。\n雨落整夜。')

            # 2) Batch-distill non-contiguous phrases [0, 2] into a reusable style card saved to library + JSON.
            card_json = job / 'exports' / 'distilled_card.json'
            distilled = wb.distill_style_card(
                job,
                name='Agent Chorus Card',
                source=score,
                phrase_indices=[0, 2],
                tags=['chorus', 'whitebox'],
                output_json=card_json,
                save_to_library=True,
                _presets_root=presets_root,
            )
            self.assertTrue(distilled['saved_to_library'])
            self.assertTrue(card_json.is_file())
            self.assertEqual(len(distilled['extracted_spans']), 2)
            self.assertIn('onset_cents', distilled['features'])

            # 3) Declaratively arrange multi-phrase styles using built-in + distilled card with editable sparse density.
            arranged = wb.arrange_phrase_styles(
                job,
                source=score,
                default_style='gentle',
                assignments=[
                    {'phrase_indices': [0, 2], 'source': 'style', 'card': distilled['card_id'], 'strength': 0.7},
                    {'phrase_indices': [1], 'source': 'style', 'card': 'bold', 'strength': 0.8, 'transition_ms': 120},
                ],
                expression_density='editable',
                command_id='arrange-1',
                _presets_root=presets_root,
            )
            self.assertTrue(Path(arranged['file']).is_file())
            self.assertGreaterEqual(arranged['applied_regions'], 3)
            self.assertEqual(arranged['expression_density'], 'editable')

            # 4) Inject reference vocal into existing clean score with 100% note/lyric preservation.
            injected = wb.inject_reference_to_score(
                job,
                source=score,
                audio_path=ref_wav,
                strength=0.65,
                expression_density='editable',
                command_id='inject-1',
                _pitch_provider=lambda p: (
                    _estimate_f0_autocorr(sf.read(p, dtype='float32')[0], sr)[1],
                    0.01,
                ),
                _expression_analyzer=lambda _p, intervals, _s: {
                    'dynamics': {'points': [[a, 0.0] for a, _b in intervals]},
                },
            )
            self.assertTrue(injected['notes_preserved_exact'])
            self.assertTrue(Path(injected['file']).is_file())
            self.assertTrue(Path(injected['receipt_path']).is_file())

            # 5) Run Render QA acoustic diff through MCP dispatch & verify natural actionable host fixes.
            diff_report = wb.diff_rendered_vocal(
                job,
                rendered_audio=ren_wav,
                reference_audio=ref_wav,
                source=score,
                _pitch_extractor=lambda p: _estimate_f0_autocorr(sf.read(p, dtype='float32')[0], sr),
            )
            self.assertTrue(Path(diff_report['report_path']).is_file())
            self.assertEqual(len(diff_report['phrases']), 3)
            self.assertEqual(diff_report['phrases'][1]['lyric_display'], '所以我伸手。')
            self.assertEqual(diff_report['phrases'][1]['score_lyrics'], 'suo yi shen shou')
            self.assertIn('pitch', {i['category'] for i in diff_report['phrases'][1]['issues']})
            self.assertTrue(any('SynthV' in s['action_zh'] for s in diff_report['phrases'][1]['suggestions']))

            # Also verify server.invoke routes diff_rendered_vocal & returns structured JSON in desktop_full.
            scope = server.Scope(exchange_root=root, jobs_dir=root / 'jobs')
            scope.tier = 'desktop_full'
            caps_reply = server.invoke(scope, {'name': 'song_ops', 'arguments': {
                'project': 'song_wb', 'action': 'describe_capabilities',
            }})
            self.assertFalse(caps_reply['isError'], caps_reply)
            self.assertIn('diff_rendered_vocal', caps_reply['structuredContent']['actions'])


if __name__ == '__main__':
    unittest.main()
