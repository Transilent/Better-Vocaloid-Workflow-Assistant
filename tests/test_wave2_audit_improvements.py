"""Pure-Python CI-L0 regression tests for Wave 2 (WS-3 & WS-4) improvements."""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))


def _sample_svp(*, with_dense_curves: bool = False, curve_mode: str = 'cubic') -> dict:
    blick = 705_600_000
    notes = [
        {'onset': int(blick * (1.0 + i * 0.5)), 'duration': int(blick * 0.45),
         'pitch': 60 + (i % 5), 'lyrics': ch, 'phonemes': '', 'attributes': {}}
        for i, ch in enumerate(('wo', 'ai', 'ni', 'de', 'xing', 'kong', 'ye', 'wan'))
    ]
    pitch_pts = []
    loud_pts = []
    if with_dense_curves:
        # 5 ms dense pitchDelta & loudness wall over 1.0..5.0s (~800 pts each)
        for k in range(800):
            t = int(blick * (1.0 + k * 0.005))
            pitch_pts.extend([t, round(18.0 * math.sin(k * 0.15), 2)])
            loud_pts.extend([t, round(1.8 * math.sin(k * 0.12), 3)])
    return {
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
                    'pitchDelta': {'mode': curve_mode, 'points': pitch_pts},
                    'loudness': {'mode': curve_mode, 'points': loud_pts},
                    'tension': {'mode': 'cubic', 'points': []},
                    'breathiness': {'mode': 'cubic', 'points': []},
                    'voicing': {'mode': 'cubic', 'points': []},
                    'gender': {'mode': 'cubic', 'points': []},
                    'vibratoEnv': {'mode': 'cubic', 'points': []},
                },
                'notes': notes,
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


class TestWave2AuditImprovements(unittest.TestCase):
    def test_curve_fit_editable_budget_cap_and_unit_tolerances(self):
        from vwa.tuning.curve_fit import editable_tolerance, fit_editable_curve

        self.assertGreaterEqual(editable_tolerance('pitchDelta', 'svp'), 10.0)
        self.assertGreaterEqual(editable_tolerance('loudness', 'svp'), 0.35)
        self.assertGreaterEqual(editable_tolerance('dynamics', 'vsqx'), 2.0)
        self.assertGreaterEqual(editable_tolerance('tension', 'svp'), 0.03)

        # Oscillatory dense 5ms signal over 4 notes: enforced budget must cap gracefully without throwing.
        times = np.arange(0, 400, 1, dtype=float)
        values = 35.0 * np.sin(times * 0.25) + 10.0 * np.cos(times * 0.63)
        spans = [(0.0, 100.0), (100.0, 200.0), (200.0, 300.0), (300.0, 400.0)]
        fit = fit_editable_curve(
            times, values, channel='pitchDelta', mode='cubic',
            note_spans=spans, max_points_per_note=5, enforce_budget=True,
        )
        self.assertLessEqual(len(fit.anchors), 25)
        self.assertIn('budget_capped', fit.receipt)
        self.assertIn('median_handles_per_note', fit.receipt)

    def test_decimate_curve_op_reduces_dense_svp_lane(self):
        from vwa.formats.edit_bindings import extract_editable_score
        from vwa.tuning.edit_plan import EditOperation, EditPlan
        from vwa.tuning.score_edit_engine import CURVES, ScoreEditEngine

        self.assertIn('decimate_curve', CURVES)
        data = _sample_svp(with_dense_curves=True)
        score = extract_editable_score(data, 'svp')
        pid = next(iter(score.placements))
        before_pts = len(data['tracks'][0]['mainGroup']['parameters']['loudness']['points']) // 2
        self.assertEqual(before_pts, 800)

        plan = EditPlan(
            operations=(
                EditOperation('decimate_curve', {
                    'placement_id': pid,
                    'channel': 'loudness',
                    'max_points_per_note': 6,
                }),
            ),
            timebase='native_ticks',
        )
        res = ScoreEditEngine.apply(data, 'svp', plan)
        self.assertTrue(res.ok, res.preview.conflicts)
        after_pts = len(res.output_data['tracks'][0]['mainGroup']['parameters']['loudness']['points']) // 2
        self.assertLess(after_pts, before_pts // 4)

    def test_arrange_phrase_styles_sparse_non_doubling_and_summary(self):
        from vwa.state.project_state import update_project
        from vwa.state.song_whitebox_ops import arrange_phrase_styles

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'song'
            update_project(job, {'title': 'SparseTest'})
            src = job / 'exports' / 'precurved.svp'
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_text(json.dumps(_sample_svp(with_dense_curves=True, curve_mode='linear')), encoding='utf-8')

            res = arrange_phrase_styles(
                job,
                source=str(src),
                default_style={'source': 'style', 'card': 'gentle', 'pitch': True, 'strength': 0.7},
                expression_density='editable',
                command_id='sparse-1',
            )
            self.assertIn('curve_summary', res)
            self.assertIn('applied_phrase_summary', res)
            self.assertIn('pitchDelta', res['curve_summary'])
            # Must NOT double the pre-existing 800 dense pitchDelta points; should sparsify drastically!
            pitch_after = res['curve_summary']['pitchDelta']['points_after']
            self.assertLess(pitch_after, 200, res['curve_summary'])

    def test_score_vocal_injection_sparse_loudness_density(self):
        from vwa.preparation.score_vocal_injection import inject_reference_vocal_to_score

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            src = root / 'clean.svp'
            out = root / 'injected.svp'
            audio = root / 'lead.wav'
            src.write_text(json.dumps(_sample_svp(with_dense_curves=False)), encoding='utf-8')
            audio.write_bytes(b'stub')

            step = 0.01
            n = 600  # 6.0s
            midi = np.full(n, np.nan, dtype=float)
            for i in range(8):
                a = int(round((1.0 + i * 0.5) / step))
                b = int(round((1.45 + i * 0.5) / step))
                midi[a:b] = 60 + (i % 5) + 0.1 * np.sin(np.linspace(0, 3.14, b - a))

            def dense_expr(path, intervals, strength):
                # 10 ms loudness with gentle 0.15 dB ripple that should simplify well under 0.45 dB tolerance.
                pts = [(1.0 + 0.01 * k, 1.5 * math.sin(k * 0.04) + 0.1 * math.sin(k * 0.9)) for k in range(400)]
                return {'dynamics': {'points': pts}}

            receipt = inject_reference_vocal_to_score(
                src, audio_path=audio, output_path=out,
                strength=0.8, expression_density='editable',
                pitch_provider=lambda _p: (midi, step),
                expression_analyzer=dense_expr,
            )
            self.assertTrue(receipt['notes_preserved_exact'])
            out_data = json.loads(out.read_text(encoding='utf-8'))
            loud_pts = len(out_data['tracks'][0]['mainGroup']['parameters']['loudness']['points']) // 2
            self.assertGreater(loud_pts, 0)
            self.assertLess(loud_pts, 80, f'Expected sparse loudness, got {loud_pts} pts for 8 notes')

    def test_reference_analysis_cache_and_phrase_crop(self):
        import soundfile as sf
        from vwa.analysis import vocal_analyzer
        from vwa.tuning.style_authoring import phrase_recording

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'job'
            job.mkdir()
            wav = root / 'long_vocal.wav'
            sr = 16000
            # 20-second synthetic mono vocal
            t = np.arange(sr * 20, dtype=np.float32) / sr
            samples = 0.2 * np.sin(2.0 * np.pi * 261.63 * t)
            sf.write(str(wav), samples, sr, subtype='PCM_16')

            # 1) perceptual_loudness_frames caches in memory & disk under reference_analysis(job)
            calls = {'n': 0}
            orig = vocal_analyzer._loudness_frames

            def counting_loudness(p, cancel):
                calls['n'] += 1
                return orig(p, cancel)

            with patch.object(vocal_analyzer, '_loudness_frames', side_effect=counting_loudness):
                with vocal_analyzer.reference_analysis(job):
                    a = vocal_analyzer.perceptual_loudness_frames(wav)
                    b = vocal_analyzer.perceptual_loudness_frames(wav)
            self.assertEqual(calls['n'], 1)
            self.assertEqual(len(a[0]), len(b[0]))
            self.assertTrue(any((job / 'tuning' / '.ref_analysis_cache').glob('*.loudness.npz')))

            # 2) phrase_recording crops a 2s selection out of a 20s recording when no full RMVPE cache exists
            svp = root / 'demo.svp'
            svp.write_text(json.dumps(_sample_svp(with_dense_curves=False)), encoding='utf-8')
            with (patch('vwa.tuning.style_authoring._align_audio', return_value=0.0),
                  patch.object(vocal_analyzer, 'cached_rmvpe_pitch', return_value=None)):
                with phrase_recording(svp, 0, wav, [(1.0, 3.0)], job, lambda: None) as (rec, offset, crop_start):
                    self.assertNotEqual(Path(rec), wav)
                    info = sf.info(str(rec))
                    self.assertLess(info.duration, 5.0)
                    self.assertGreater(crop_start, 0.0)

    def test_render_diff_midpoint_ownership_labels_and_custom_report_path(self):
        from types import SimpleNamespace
        from vwa.analysis import vocal_render_diff as vrd
        from vwa.state.project_state import update_project
        from vwa.state.song_whitebox_ops import diff_rendered_vocal

        # Adjacent phrases [0.0, 1.0] and [1.0, 2.0]: note [1.0, 1.5] ('变') must ONLY belong to phrase 1!
        phrases = [
            {'phrase_id': 'p0', 'start': 0.0, 'end': 1.0, 'lyric_display': '我还是梦不清'},
            {'phrase_id': 'p1', 'start': 1.0, 'end': 2.0, 'lyric_display': '你变成夜空'},
        ]
        notes = [
            {'id': 'n0', 'start': 0.0, 'end': 0.99, 'lyric': '清'},
            {'id': 'n1', 'start': 1.0, 'end': 1.5, 'lyric': '变'},
        ]
        norm = vrd._normalize_phrases(phrases, notes, np.full(200, -20.0, dtype=np.float32), 0.01)
        self.assertEqual([n['lyric'] for n in norm[0]['notes']], ['清'])
        self.assertEqual([n['lyric'] for n in norm[1]['notes']], ['变'])

        # Human-readable channel labels for SVP & VSQX (preserving 'PIT' for VSQX)
        self.assertIn('PIT', vrd._channel_label('PIT'))
        self.assertNotEqual(vrd._channel_label('pitchDelta'), 'pitchDelta')

        # Custom save_report path saves cleanly without overwriting default render_diff_report.json
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'song'
            update_project(job, {'title': 'DiffPath'})
            (job / 'ref.wav').write_bytes(b'a')
            (job / 'ren.wav').write_bytes(b'b')
            fake_report = {'overall_similarity_score': 88.0, 'phrases': [], 'top_issues': [], 'summary': {}}
            with patch('vwa.analysis.vocal_render_diff.analyze_vocal_render_diff', return_value=fake_report):
                r1 = diff_rendered_vocal(job, rendered_audio=str(job / 'ren.wav'),
                                         reference_audio=str(job / 'ref.wav'),
                                         save_report='tuning/qa_run_a.json')
                r2 = diff_rendered_vocal(job, rendered_audio=str(job / 'ren.wav'),
                                         reference_audio=str(job / 'ref.wav'),
                                         save_report='tuning/qa_run_b.json')
            self.assertTrue(Path(r1['report_path']).is_file())
            self.assertTrue(Path(r2['report_path']).is_file())
            self.assertNotEqual(r1['report_path'], r2['report_path'])
            self.assertFalse((job / 'tuning' / 'render_diff_report.json').exists())

    def test_mixdown_true_peak_guard_and_mcp_state_sync(self):
        import soundfile as sf
        from scipy.signal import resample_poly
        from vwa.mixdown.mixdown_export import _guard_true_peak
        from vwa.mixdown.mixdown_request import mixdown_export_state

        # Construct a hot stereo signal with inter-sample peaks exceeding -1.0 dBTP (e.g. fs/4 alternation near 0 dBFS)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            wav = Path(tmp) / 'hot.wav'
            sr = 48000
            n = sr // 2
            # Alternating +/-0.95 at fs/4 creates ~+2.5 dB inter-sample overshoot (peak ~1.34 linear -> +2.5 dBTP!)
            phase = np.arange(n) % 4
            sig = np.where(phase < 2, 0.95, -0.95).astype(np.float32)
            stereo = np.column_stack([sig, sig])
            sf.write(str(wav), stereo, sr, subtype='PCM_24')

            gain = _guard_true_peak(wav, None, None)
            self.assertLess(gain, 1.0)
            after, _ = sf.read(str(wav), dtype='float32', always_2d=True)
            tp = float(np.max(np.abs(resample_poly(after, 4, 1, axis=0))))
            tp_db = 20.0 * math.log10(max(tp, 1e-9))
            self.assertLessEqual(tp_db, -0.98, f'Expected <= -1.0 dBTP, got {tp_db:+.2f} dBTP')

        state = mixdown_export_state({
            'output_path': 'C:/tmp/mix.wav',
            'instrumental_path': 'C:/tmp/inst.wav',
            'instrumental_db': -3.0,
            'vocals': [{'path': 'C:/tmp/lead.wav', 'gain_db': -6.0, 'offset_seconds': 10.256}],
            'eq_low_cut_hz': 80.0,
            'eq_presence_db': 0.0,
            'compression_strength': 0.0,
            'reverb_mix': 0.0,
        })
        self.assertEqual(state['last_export_path'], 'C:/tmp/mix.wav')
        self.assertEqual(len(state['tracks']), 2)
        self.assertEqual(state['tracks'][0]['offset'], 10.256)
        self.assertEqual(state['tracks'][1]['id'], 'instrumental')


if __name__ == '__main__':
    unittest.main()
