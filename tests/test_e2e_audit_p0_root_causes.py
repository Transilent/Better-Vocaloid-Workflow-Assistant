"""Regression tests for P0 root causes discovered in the v4.2 E2E real-material audit."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))


class TestE2EAuditP0RootCauses(unittest.TestCase):
    def test_render_diff_handles_large_offset_manual_corr_and_input_health(self):
        from vwa.analysis import vocal_render_diff as vrd

        sr = 16000
        step = vrd.FRAME_STEP
        # Build a 25s reference vocal with active bursts at 12..16s and 18..22s,
        # and a no-intro rendered vocal shifted by -10.26s (bursts at 1.74..5.74s and 7.74..11.74s).
        n_ref = int(25.0 * sr)
        n_ren = int(15.0 * sr)
        t_ref = np.arange(n_ref, dtype=np.float32) / sr
        t_ren = np.arange(n_ren, dtype=np.float32) / sr
        ref_wav = np.zeros(n_ref, dtype=np.float32)
        ren_wav = np.zeros(n_ren, dtype=np.float32)
        for a, b in ((12.0, 14.5), (16.0, 18.5), (20.0, 22.0)):
            m_ref = (t_ref >= a) & (t_ref < b)
            ref_wav[m_ref] = 0.25 * np.sin(2.0 * np.pi * 440.0 * t_ref[m_ref])
            m_ren = (t_ren >= a - 10.26) & (t_ren < b - 10.26)
            ren_wav[m_ren] = 0.25 * np.sin(2.0 * np.pi * 440.0 * t_ren[m_ren])

        ref_db = vrd._frame_rms_db(ref_wav, sr, step=step)
        ren_db = vrd._frame_rms_db(ren_wav, sr, step=step)
        offset_s, corr = vrd.estimate_global_offset(ref_db, ren_db, step=step)
        self.assertAlmostEqual(offset_s, -10.26, delta=0.05)
        self.assertGreater(corr, 0.85)

        # Manual wrong-sign offset (+10.26s) must report true low correlation, NOT 1.0,
        # and trigger a low-alignment-confidence warning.
        def fake_load(path, target_sr=sr):
            return (ref_wav, sr) if str(path) == 'ref.wav' else (ren_wav, sr)

        def fake_pitch(path):
            n = int(round((len(ref_wav) if str(path) == 'ref.wav' else len(ren_wav)) / sr / step))
            return step, np.full(n, 69.0, dtype=np.float32), np.ones(n, dtype=bool)

        with patch.object(vrd, '_load_mono_audio', side_effect=fake_load):
            bad_sign = vrd.analyze_vocal_render_diff(
                'ref.wav', 'ren.wav', global_offset_s=+10.26, pitch_extractor=fake_pitch,
            )
        self.assertLess(bad_sign['offset_correlation'], 0.3)
        self.assertTrue(bad_sign['input_health']['low_alignment_confidence'])
        self.assertTrue(any('对齐置信度偏低' in w for w in bad_sign['warnings']))

        # Clipped full-mix style audio (continuous loud bed + peak > 0 dBFS) must trigger
        # both clipping and suspected_full_mix warnings.
        clipped_fullmix = np.full(int(12.0 * sr), 0.18, dtype=np.float32) * np.sin(
            2.0 * np.pi * 220.0 * (np.arange(int(12.0 * sr), dtype=np.float32) / sr)
        )
        clipped_fullmix[100:120] = 1.6  # +4.08 dBFS float32 overs

        def fake_load_mix(path, target_sr=sr):
            return (ref_wav, sr) if str(path) == 'ref.wav' else (clipped_fullmix, sr)

        with patch.object(vrd, '_load_mono_audio', side_effect=fake_load_mix):
            mix_rep = vrd.analyze_vocal_render_diff('ref.wav', 'mix.wav', pitch_extractor=fake_pitch)
        self.assertGreater(mix_rep['input_health']['rendered_peak_dbfs'], 0.0)
        self.assertGreater(mix_rep['input_health']['rendered_clipped_samples'], 0)
        self.assertTrue(mix_rep['input_health']['suspected_full_mix'])
        self.assertTrue(any('削波' in w for w in mix_rep['warnings']))
        self.assertTrue(any('完整混音' in w for w in mix_rep['warnings']))

    def test_vsqx_add_hold_dash_note_succeeds(self):
        from vwa.formats.edit_bindings import extract_editable_score
        from vwa.tuning.edit_plan import EditOperation, EditPlan
        from vwa.tuning.score_edit_engine import ScoreEditEngine

        vsqx_data = {
            'tempos': [{'position': 0, 'bpm': 120.0}],
            'tracks': [{
                'name': 'Lead',
                'parts': [{
                    'pos': 0,
                    'duration': 3840,
                    'styleName': 'Chinese',
                    'notes': [{
                        'pos': 480,
                        'duration': 480,
                        'number': 64,
                        'lyric': 'ni',
                        'phoneme': 'n i',
                        'langID': 4,
                    }],
                }],
            }],
        }
        pid = next(iter(extract_editable_score(vsqx_data, 'vsqx').placements))
        plan = EditPlan(
            operations=(
                EditOperation('add', {
                    'placement_id': pid,
                    'note': {'onset': 960, 'duration': 480, 'pitch': 64, 'lyric': '-'},
                }),
            ),
            timebase='native_ticks',
        )
        res = ScoreEditEngine.apply(vsqx_data, 'vsqx', plan)
        self.assertTrue(res.ok, res.preview.conflicts)
        notes = res.output_data['tracks'][0]['parts'][0]['notes']
        self.assertEqual(len(notes), 2)
        added = [n for n in notes if n['lyric'] == '-'][0]
        self.assertEqual(added['phoneme'], '-')

    def test_export_runtime_discovers_components_root(self):
        from vwa.formats.conversion_registry import export_runtime

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / 'app'
            comp = Path(tmp) / 'components'
            (root / 'src').mkdir(parents=True)
            lib = comp / 'dependencies' / 'export' / 'libresvip'
            lib.mkdir(parents=True)
            (lib / '__init__.py').write_text('# stub\n', encoding='utf-8')
            pyd = comp / 'dependencies' / 'export' / 'pydantic'
            pyd.mkdir(parents=True)
            (pyd / '__init__.py').write_text('# stub\n', encoding='utf-8')
            with patch.dict(os.environ, {'VWA_COMPONENTS_DIR': str(comp)}, clear=False):
                os.environ.pop('VWA_EXPORT_RUNTIME', None)
                found = export_runtime(root)
            self.assertEqual(found, comp / 'dependencies' / 'export')

    def test_setup_agent_mcp_ps1_has_utf8_bom_and_checks_python(self):
        script = ROOT / 'tools' / 'Setup-AgentMCP.ps1'
        raw = script.read_bytes()
        self.assertEqual(raw[:3], b'\xef\xbb\xbf', 'Setup-AgentMCP.ps1 must have UTF-8 BOM for PowerShell 5.1')
        text = raw.decode('utf-8-sig')
        self.assertIn('Find-VwaPython', text)
        self.assertIn('New-Item -ItemType Directory -Force -Path $ExchangeRoot', text)
        self.assertIn('New-Item -ItemType Directory -Force -Path $JobsDir', text)

    def test_mcp_p0_contracts_jobs_dir_policy_mixdown_and_discovery(self):
        from vwa.mcp import server
        from vwa.preparation.separation_artifacts import normalize_partition_policy
        from vwa.state.project_state import update_project
        from vwa.state.song_edit_contract import normalize

        # 5b: partition_policy accepts both MCP aliases and canonical names
        self.assertEqual(normalize_partition_policy('light_repair'), 'repair')
        self.assertEqual(normalize_partition_policy('strong_repair'), 'limited')
        self.assertEqual(normalize_partition_policy('preserve_unison'), 'keep_unison')
        self.assertEqual(normalize_partition_policy('repair'), 'repair')

        # 5d: unsupported op error lists valid operations
        with self.assertRaises(ValueError) as ctx:
            normalize('edit_notes', operations=[{'op': 'shift_pitch'}])
        self.assertIn('transpose', str(ctx.exception))
        self.assertIn('Supported operations:', str(ctx.exception))

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            jobs_dir = base / 'isolated-jobs'
            jobs_dir.mkdir()
            exchange = base / 'exchange'
            exchange.mkdir()
            (exchange / 'song.wav').write_bytes(b'RIFF')
            job = jobs_dir / 'demo'
            update_project(job, {'title': 'Demo'})

            scope = server.Scope(exchange, jobs_dir)
            scope.tier = 'desktop_full'

            def call(name, **args):
                req = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}}
                out = io.StringIO()
                server.serve(scope, io.BytesIO(json.dumps(req).encode('utf-8') + b'\n'), out)
                return json.loads(out.getvalue())['result']

            # 5d: describe_capabilities works WITHOUT dummy project and advertises note/curve ops
            caps = call('song_ops', action='describe_capabilities')
            self.assertFalse(caps['isError'], caps)
            self.assertIn('transpose', caps['structuredContent']['edit_note_ops'])
            self.assertIn('set_anchors', caps['structuredContent']['edit_curve_ops'])
            # Other song_ops actions still require project
            no_proj = call('song_ops', action='inspect_song')
            self.assertTrue(no_proj['isError'])
            self.assertEqual(no_proj['structuredContent']['code'], 'invalid_input')

            # 5a: run_preparation passes parent=scope.jobs_dir
            with (patch('vwa.preparation.pipeline.create_job', return_value=job) as mock_create,
                  patch('vwa.preparation.pipeline.run'),
                  patch('vwa.state.project_state.read_preparation_status', return_value={'state': 'done'})):
                prep = call('run_preparation', source='song.wav', partition_policy='light_repair')
            self.assertFalse(prep['isError'], prep)
            self.assertEqual(mock_create.call_args.kwargs['parent'], jobs_dir.resolve())

            # 5c: export_mixdown rejects unknown key 'instrumental' loudly with hint,
            # and fills safe DSP defaults when only output_path + vocals + instrumental_path are passed.
            bad_mix = call('export_mixdown', request={
                'output_path': 'out.wav',
                'instrumental': 'song.wav',
                'vocals': [{'path': 'song.wav'}],
            })
            self.assertTrue(bad_mix['isError'])
            self.assertIn('instrumental_path', bad_mix['structuredContent']['message'])

            with patch('vwa.mixdown.mixdown_export.render_wav', return_value={'ok': True}) as mock_render:
                good_mix = call('export_mixdown', request={
                    'output_path': 'out.wav',
                    'instrumental_path': 'song.wav',
                    'vocals': [{'path': 'song.wav'}],
                })
            self.assertFalse(good_mix['isError'], good_mix)
            rendered_req = mock_render.call_args.args[0]
            self.assertEqual(rendered_req['instrumental_db'], 0.0)
            self.assertEqual(rendered_req['eq_low_cut_hz'], 80.0)
            self.assertEqual(rendered_req['vocals'][0]['gain_db'], 0.0)
            self.assertEqual(rendered_req['vocals'][0]['offset_seconds'], 0.0)

    def test_inject_reference_on_precurved_svp_and_short_option_keys(self):
        from vwa.preparation.score_vocal_injection import (
            _normalize_expression_options,
            inject_reference_vocal_to_score,
        )

        # Short aliases map cleanly without overriding explicit canonical keys
        opts = _normalize_expression_options({
            'pitch': True, 'loudness': True, 'tension': True, 'breathiness': True, 'voicing': True,
        })
        self.assertTrue(opts['export_pitch'])
        self.assertTrue(opts['reference_dynamics'])
        self.assertTrue(opts['reference_tension'])
        self.assertTrue(opts['reference_breathiness'])
        self.assertTrue(opts['reference_voicing'])
        opts_override = _normalize_expression_options({'loudness': False, 'reference_dynamics': True})
        self.assertTrue(opts_override['reference_dynamics'])

        # Build a pre-curved SVP (already containing cubic pitchDelta and loudness points extending
        # outside the injected note range) and verify re-injection succeeds cleanly.
        blick = 705_600_000
        svp = {
            'version': 152,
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
                        'pitchDelta': {
                            'mode': 'cubic',
                            'points': [0, 0.0, int(blick * 0.2), 35.0, int(blick * 4.5), -25.0, int(blick * 6.0), 0.0],
                        },
                        'loudness': {
                            'mode': 'cubic',
                            'points': [0, 0.0, int(blick * 0.1), -2.0, int(blick * 5.0), 1.5],
                        },
                        'tension': {'mode': 'cubic', 'points': []},
                        'breathiness': {'mode': 'cubic', 'points': []},
                        'voicing': {'mode': 'cubic', 'points': []},
                        'gender': {'mode': 'cubic', 'points': []},
                        'vibratoEnv': {'mode': 'cubic', 'points': []},
                    },
                    'notes': [
                        {'onset': int(blick * 1.0), 'duration': int(blick * 1.0), 'pitch': 60, 'lyrics': 'wo', 'phonemes': '', 'attributes': {}},
                        {'onset': int(blick * 2.0), 'duration': int(blick * 1.0), 'pitch': 62, 'lyrics': 'ai', 'phonemes': '', 'attributes': {}},
                        {'onset': int(blick * 3.0), 'duration': int(blick * 1.0), 'pitch': 64, 'lyrics': 'ni', 'phonemes': '', 'attributes': {}},
                    ],
                },
                'mainRef': {
                    'groupID': '00000000-0000-0000-0000-000000000001',
                    'blickOffset': 0,
                    'pitchOffset': 0,
                    'isInstrumental': False,
                    'systemPitchDelta': {'mode': 'cubic', 'points': []},
                    'database': {'name': '', 'language': 'mandarin', 'phoneset': ''},
                    'dictionary': '',
                    'voice': {},
                },
                'groups': [],
            }],
            'renderConfig': {},
        }
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            src = Path(tmp) / 'precurved.svp'
            out = Path(tmp) / 'injected.svp'
            audio = Path(tmp) / 'lead.wav'
            src.write_text(json.dumps(svp), encoding='utf-8')
            audio.write_bytes(b'stub')

            step = 0.01
            n_frames = 400  # 4.0 seconds
            midi = np.full(n_frames, np.nan, dtype=float)
            midi[50:100] = 60.15
            midi[100:150] = 62.10
            midi[150:200] = 64.05

            def fake_expr(path, intervals, strength):
                pts = [(0.5 + 0.05 * i, 0.25) for i in range(30)]
                return {
                    'dynamics': {'points': pts},
                    'tension': {'points': pts},
                    'breathiness': {'points': pts},
                    'voicing': {'points': [(t, 0.9) for t, _ in pts]},
                }

            receipt = inject_reference_vocal_to_score(
                src, audio_path=audio, output_path=out,
                strength=0.8,
                expression_options={'pitch': True, 'loudness': True, 'tension': True, 'breathiness': True, 'voicing': True},
                pitch_provider=lambda _p: (midi, step),
                expression_analyzer=fake_expr,
            )
            self.assertTrue(out.is_file())
            self.assertTrue(receipt['notes_preserved_exact'])
            self.assertTrue(receipt['pitch_written'])
            out_data = json.loads(out.read_text(encoding='utf-8'))
            params = out_data['tracks'][0]['mainGroup']['parameters']
            self.assertGreater(len(params['pitchDelta']['points']), 0)
            self.assertGreater(len(params['loudness']['points']), 0)
            self.assertGreater(len(params['tension']['points']), 0)
            self.assertGreater(len(params['breathiness']['points']), 0)
            self.assertGreater(len(params['voicing']['points']), 0)


if __name__ == '__main__':
    unittest.main()
