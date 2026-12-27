"""Audit regressions regression tests."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from vwa.analysis.tempo_estimator import estimate_tempo
from vwa.analysis.transcription_quality import build_transcription_review_items
from vwa.formats.midi_bridge import _write_empty_midi
from vwa.formats.midi_io import inspect_midi
from vwa.preparation.lyrics_sources import is_credit
from vwa.preparation.pipeline import _silent_backing
from vwa.preparation.score_vocal_injection import _alignment_warnings
from vwa.preparation.workflow import REFERENCE_FLAGS, requires_world
from vwa.state.song_whitebox_ops import _validate_reference_alignment


class WaveOneTests(unittest.TestCase):
    def test_four_thirds_alias(self):
        # Isolate lag scoring. The 21-frame alias wins the single-lag comparison.
        def correlation(onset, reverse, mode):
            result = np.zeros(2 * len(onset) - 1)
            positive = result[len(onset) - 1:]
            positive[[0, 21, 28, 56, 112]] = [1., .55, .51, .49, .46]
            positive[27] = .33
            return result

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = Path(folder) / 'beats.wav'
            samples = np.zeros(11025 * 6)
            samples[1000:1100] = .5
            sf.write(path, samples, 11025)
            with patch('scipy.signal.fftconvolve', correlation):
                self.assertAlmostEqual(estimate_tempo(path)['effective_bpm'], 93., delta=.5)

    def splits(self, values, key):
        result = SimpleNamespace(midi_pitch=np.asarray(values), voiced_mask=None, time_step_seconds=.01)
        review = build_transcription_review_items(
            [dict(start=0., end=len(values) * .01, pitch=key)], pitch_result=result,
            pitch_spike_hints=[dict(reason='sustained_large_offset_review', note_index=0, seconds=.1)])
        return [item['suggested_action'] for item in review['items'] if item['category'] == 'under_segmented']

    def test_scoops_and_redundant_splits(self):
        self.assertFalse(self.splits([57.] * 10 + [60.6] * 21, 60))
        self.assertFalse(self.splits([63.] * 22 + [60.] * 28, 60))
        self.assertFalse(self.splits([60.] * 15 + [61.] * 16, 60))
        self.assertFalse(self.splits([57.] * 14 + [60.] * 8, 57))

    def test_off_center_step(self):
        action, = self.splits([57.] * 11 + [60.] * 20, 57)
        self.assertAlmostEqual(action['split_time'], .11)
        self.assertEqual(action['second_pitch'], 60)

    def test_d_major_tail(self):
        notes = [dict(start=i, end=i + .4, pitch=p)
                 for i, p in enumerate([66, 62, 64, 66, 67, 69, 71, 73, 74, 76, 78])]
        result = SimpleNamespace(midi_pitch=np.array([66.] * 20 + [69.6] * 20),
                                 voiced_mask=None, time_step_seconds=.01)
        items = build_transcription_review_items(notes, pitch_result=result)['items']
        action, = [item['suggested_action'] for item in items if item['category'] == 'under_segmented']
        self.assertEqual(action['second_pitch'], 69)

    def test_world_requirements(self):
        project = {'project_formats': ['svp']}
        for tier in ('notes_only', 'pitch_only'):
            self.assertFalse(requires_world(dict(project, expression_tier=tier)))
        self.assertTrue(requires_world(dict(project, expression_tier='full_reference')))
        for flag in (*REFERENCE_FLAGS, 'reference_mouth_opening'):
            self.assertTrue(requires_world({**project, flag: True}))
            self.assertFalse(requires_world({flag: True}))
            self.assertFalse(requires_world({**project, flag: True, 'target': 'separation'}))

    def test_silent_backing_and_sustained_exception(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            job = Path(folder)
            (job / 'audio').mkdir()
            backing = job / 'audio/backing.wav'
            tone = np.sin(2 * np.pi * 440 * np.arange(16000) / 16000)
            sf.write(backing, tone * .002, 16000)
            self.assertTrue(_silent_backing(job))
            _write_empty_midi(job / 'backing.mid', 93.)
            self.assertEqual(inspect_midi(job / 'backing.mid', allow_empty=True)['notes'], 0)
            sf.write(job / 'audio/lead.wav', tone * .8, 16000)
            sf.write(backing, tone * .01 * (np.arange(16000) < 3200), 16000)
            self.assertTrue(_silent_backing(job))
            sf.write(backing, tone * .01, 16000)
            self.assertFalse(_silent_backing(job))

    def test_disclaimers(self):
        for line in ('版权声明', '未经授权请勿转载', '著作权人保留权利', '禁止用于人工智能', '禁止AI模型训练'):
            self.assertTrue(is_credit(line))
        self.assertFalse(is_credit('我在风中等你'))

    def test_score_coverage_boundaries(self):
        self.assertIn('score coverage', _alignment_warnings(.99, 100, 100, .349)[0])
        self.assertFalse(_alignment_warnings(.99, 100, 100, .35))
        good = dict(confidence=.99, score_coverage=.1)
        _validate_reference_alignment([good])
        with self.assertRaisesRegex(ValueError, 'score coverage'):
            _validate_reference_alignment([good, dict(good, score_coverage=.099)])


import json
import math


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


import os

import ast
import re


from unittest import mock


SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


class WaveBPitchAndFormatTests(unittest.TestCase):
    def test_sv2_pitch_controls_split_per_item_no_cross_note_ramp(self):
        from vwa.tuning import tuning_native_pitch

        part = {
            'pitchControls': [
                {'type': 'point', 'pos': 480, 'pitch': 60.0},
                {'type': 'curve', 'pos': 2400, 'pitch': 64.0, 'points': [0, 0.0, 240, 1.0]},
            ]
        }
        curves = tuning_native_pitch._collect({}, 'svp', part)
        self.assertEqual(len(curves), 2)
        self.assertEqual(curves[0].mode, 'absolute_anchors')
        self.assertEqual(curves[1].mode, 'absolute_anchors')
        # Point at 480 and curve at 2400..2640 must NOT be merged into one curve across the 1920-tick gap.
        self.assertEqual(len(curves[0].positions), 1)
        self.assertEqual(len(curves[1].positions), 2)

    def test_acep2_anchors_mute_unvoiced_points_vuv_no_spike(self):
        from vwa.tuning import tuning_native_pitch

        part = {
            'parameters': {
                'pitchDelta': [
                    {
                        'type': 'anchor',
                        'points': [[0, 60.0], [120, 60.5], [240, 0.0], [360, 62.0]],
                    }
                ],
                'pointsVUV': [[0, 1.0], [200, 0.0], [320, 1.0]],
            }
        }
        curves = tuning_native_pitch._collect({}, 'acep', part)
        self.assertEqual(len(curves), 2)
        # All emitted anchor values should be valid MIDI-semitone * 100 values (> 5000), never 0 / -6000 spikes.
        for curve in curves:
            self.assertTrue(all(v > 5000.0 for v in curve.values), f'Unexpected low pitch value: {curve.values}')

    def test_project_convert_worker_guards_ustx_track_no_and_empty_acep2(self):
        worker_src = (ROOT / 'src/vwa/formats/project_convert_worker.py').read_text(encoding='utf-8')
        # Guard present before indexing track_list in _write_ustx_expressions
        self.assertIn('if not isinstance(track_no, int) or not 0 <= track_no < len(project.track_list):', worker_src)
        # SV1 multi-tempo normalization present
        self.assertIn('skip_tempo_list', worker_src)


class WaveBAceBridgeTests(unittest.TestCase):
    def test_ace_bridge_response_skips_banner_lines(self):
        from vwa.formats import ace_bridge

        payload = 'ACE Studio CLI v1.2\n[warn] loading bridge...\n{"ok": true, "state": "bridge-ready"}\n'
        parsed = ace_bridge._response(payload)
        self.assertEqual(parsed.get('state'), 'bridge-ready')

    def test_ace_bridge_probe_kwarg_prevents_help_flag_injection(self):
        from vwa.formats import ace_bridge

        captured = []

        class _FakeProc:
            returncode = 0

            def __init__(self, cmd, **kwargs):
                captured.append(cmd)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def communicate(self, timeout=None):
                if '--help' in captured[-1] and '--json' not in captured[-1]:
                    return b'Usage: --track-index --with-tempo --with-time-signatures --pos', b''
                return b'{"ok": true}', b''

        with mock.patch.object(ace_bridge, 'find_cli', return_value=Path('C:/fake/acestudio-cli.exe')), \
                mock.patch('subprocess.Popen', side_effect=_FakeProc):
            call = ace_bridge._client(lambda: False)
            # Passing '--help' as a user argument WITHOUT probe=True MUST still append '--json'
            call('track', 'create', '--name', '--help')
            self.assertIn('--json', captured[-1])
            # Passing probe=True omits '--json' and returns raw help text
            text = call('import', 'file', '--help', probe=True)
            self.assertNotIn('--json', captured[-1])
            self.assertIn('--track-index', text)

    def test_ace_bridge_geometry_rejects_malformed_notes(self):
        from vwa.formats import ace_bridge

        with self.assertRaises(RuntimeError):
            ace_bridge._geometry([{'pos': 'bad', 'dur': 100}], {'pos': 0, 'dur': 480}, {'notes': []})


class WaveBMixdownAndVideoTests(unittest.TestCase):
    def test_mixdown_auto_falls_back_to_scientific_on_dll_error(self):
        from vwa.mixdown import mixdown_native_core

        with mock.patch.dict(os.environ, {'VWA_MIXDOWN_ENGINE': 'auto'}), \
                mock.patch.object(mixdown_native_core, 'NativeEffects', side_effect=OSError('missing dll')):
            effects, backend_name = mixdown_native_core.resolve_mixdown_backend(root=ROOT)
            self.assertEqual(backend_name, 'scipy')
            self.assertEqual(type(effects).__name__, 'ScientificEffects')

    def test_preview_alignment_still_image_uses_loop_and_even_scale(self):
        from vwa.delivery import video_mixdown

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            img = root / 'cover.png'
            img.write_bytes(b'\x89PNG\r\n\x1a\n' + b'\x00' * 16)
            mix = root / 'mix.wav'
            mix.write_bytes(b'RIFF' + b'\x00' * 40)
            out_path = root / 'preview.mp4'

            recorded_cmds = []

            class _FakeProc:
                returncode = 0

                def __init__(self, cmd, **kwargs):
                    recorded_cmds.append(cmd)
                    Path(cmd[-1]).write_bytes(b'\x00' * 128)

                def poll(self):
                    return 0

                def communicate(self, timeout=None):
                    return b'', b''

            with mock.patch.object(video_mixdown, 'load_config', return_value={'ffmpeg': 'ffmpeg.exe'}), \
                    mock.patch('subprocess.Popen', side_effect=_FakeProc):
                result = video_mixdown.preview_alignment(str(img), str(mix), 0.0, out_path, lambda: False)
                self.assertTrue(Path(result).is_file())
                self.assertTrue(recorded_cmds)
                cmd = recorded_cmds[0]
                self.assertIn('-loop', cmd)
                self.assertIn('1', cmd)
                self.assertTrue(any('trunc(iw/2)*2' in str(arg) for arg in cmd), f'Missing even-dim scale in {cmd}')


class WaveBConfigRecommendationAndMirrorTests(unittest.TestCase):
    def test_config_canonical_preserves_beta_channel_when_omitted(self):
        from vwa.app import vwa_config

        with mock.patch.object(
            vwa_config,
            'installation_version_data',
            return_value={'version': '4.0.0-beta.5', 'channel': 'beta'},
        ):
            canon = vwa_config._canonical({'schema_version': 4, 'updates': {}})
            self.assertEqual(canon['updates']['channel'], 'beta')

    def test_recommendation_prefers_duality_kara2(self):
        from vwa.preparation import preparation_recommendation

        resources = SimpleNamespace(preference='auto')
        choice = preparation_recommendation._preferred_roformer_candidate(resources)
        self.assertEqual(choice[0], 'duality_kara2')
        self.assertEqual(choice[1], 'webgpu')

        cpu_choice = preparation_recommendation._preferred_roformer_candidate(SimpleNamespace(preference='cpu'))
        self.assertEqual(cpu_choice[0], 'duality_kara2')
        self.assertEqual(cpu_choice[1], 'cpu')

    def test_qwen_runtime_pack_and_mirrors_pinned_to_modelscope_commit(self):
        from vwa.app import feature_components
        from vwa.preparation import dereverb_analysis, download_sources

        _spec, _items, rt_items = feature_components._validated('chinese', ROOT)
        self.assertEqual(len(rt_items), 19)
        asset = feature_components._runtime_archive_asset('chinese', ROOT, rt_items)
        self.assertIsNotNone(asset)
        self.assertIn('Transilent/vwa-release-mirror/resolve/6b98eb7f4fdebbe4e04f18cbcefe14083286fd22', asset['url'])

        for item in (dereverb_analysis.MODEL_SPEC, dereverb_analysis.META_SPEC):
            urls = download_sources.component_download_urls(item, 'auto')
            self.assertIn('Transilent/vwa-release-mirror/resolve/6b98eb7f4fdebbe4e04f18cbcefe14083286fd22', urls[0])
            self.assertTrue(any('pengzhendong' in u for u in urls[1:]), f'Missing fallback mirror in {urls}')

        # Verify UVR MDX entries in runtime-features.json put Transilent mirror at priority 1
        rf = json.loads((ROOT / 'components/runtime-features.json').read_text(encoding='utf-8'))
        by_sha = {row['sha256']: row['mirrors'] for row in rf['component_mirrors']}
        for sha in (
            'bf32e15105a09c0f7dddd2b67346146334d6f3ecb399ed7638eba2ab07cbf5f4',
            '317554b07fe1ea5279a77f2b1520a41ea4b93432560c4ffd08792c30fddf9adc',
        ):
            mirrors = by_sha[sha]
            self.assertEqual(mirrors[0]['priority'], 1)
            self.assertIn('Transilent/vwa-release-mirror/resolve/6b98eb7f4fdebbe4e04f18cbcefe14083286fd22', mirrors[0]['url'])
            self.assertGreaterEqual(len(mirrors), 2)


class WaveBUiContractTests(unittest.TestCase):
    def test_qml_liquid_glass_and_switch_width_hygiene(self):
        toast_qml = (ROOT / 'src/quick_ui/UiToastStack.qml').read_text(encoding='utf-8')
        # Keep no-op property Item blurSource for call-site compatibility, but never bind blurSource inside UiGlassSurface
        glass_block = re.search(r'UiGlassSurface\s*\{[^}]*\}', toast_qml)
        self.assertIsNotNone(glass_block)
        self.assertNotIn('blurSource', glass_block.group(0))

        seg_qml = (ROOT / 'src/quick_ui/core/UiSegmentedControl.qml').read_text(encoding='utf-8')
        self.assertIn('segments.visible', seg_qml)

        for rel in (
            *(path.relative_to(ROOT).as_posix() for family in ('Preparation', 'ProjectConvert', 'Settings')
              for path in (ROOT / 'src/quick_ui').glob(f'{family}*.qml')),
        ):
            text = (ROOT / rel).read_text(encoding='utf-8')
            self.assertIsNone(
                re.search(r'UiCheckBox\s*\{[^}]*implicitWidth\s*:\s*(?:35|40|45)\b', text),
                f'Found hardcoded switch implicitWidth in {rel}',
            )

        support_py = (ROOT / 'src/vwa/ui/quick_support.py').read_text(encoding='utf-8')
        self.assertIn('copyDiagnosticsWhenReady', {n.name for n in ast.walk(ast.parse(support_py))
                                                   if isinstance(n, ast.FunctionDef)})


class WaveBPostDshRegressionTests(unittest.TestCase):
    def test_foxjoy_install_and_component_lock_no_cancelled_collision(self):
        from vwa.preparation import dereverb_analysis

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            owned = Path(tmp) / 'dereverb-foxjoy'
            # Must expose _component_lock for component_operations uninstall
            with dereverb_analysis._component_lock(owned) as locked:
                self.assertEqual(locked, owned)

            # Fake download writes exact expected sizes so install() runs end-to-end with callable check
            def _fake_download(item, folder, update, check, source='auto'):
                folder = Path(folder)
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / item['name']
                # Create sparse/sized dummy file matching expected byte size for metadata check
                with target.open('wb') as f:
                    f.seek(item['bytes'] - 1)
                    f.write(b'\x00')
                return target

            with mock.patch.object(dereverb_analysis, 'download', side_effect=_fake_download):
                st = dereverb_analysis.install(
                    progress=lambda *_a: None,
                    check=lambda: False,
                    root=owned,
                )
                self.assertTrue(st['ready'])

            # Cancellation callable must raise InterruptedError (not TypeError: Path(function))
            with self.assertRaises(InterruptedError):
                dereverb_analysis.install(
                    progress=lambda *_a: None,
                    check=lambda: True,
                    root=owned,
                    force=True,
                )

    def test_curve_statistics_accepts_numpy_scalars(self):
        import numpy as np
        from vwa.tuning.vocal_expression import curve_statistics

        params = {'loudness': {'points': [np.int64(0), np.float64(0.0), np.int64(480), np.float32(1.5)]}}
        stats = curve_statistics(params, 'loudness', require_variation=True)
        self.assertEqual(stats['point_count'], 2)
        self.assertTrue(stats['has_variation'])

    def test_installer_prewarm_and_retired_pedalboard_contracts(self):
        dl_cs = (ROOT / 'packaging/online-installer/DownloadEngine.cs').read_text(encoding='utf-8')
        self.assertIn('sys.pycache_prefix = sys.argv[1]', dl_cs)
        mig_cs = (ROOT / 'packaging/online-installer/MigrationEngine.cs').read_text(encoding='utf-8')
        self.assertIn('IsRetiredOptionalSubdir', mig_cs)
        self.assertLess(mig_cs.index('result.ReceiptPath = WriteReceipt('), mig_cs.index('result.CleanedOldApp = CleanupOldAppBody('))

    def test_shell_accelerator_reports_amd_intel_nvidia_and_cpu_honestly(self):
        from vwa.app import gpu_backend

        amd = [{'name': 'AMD Radeon RX 7800 XT', 'vendor': 'AMD', 'dedicated_vram_bytes': 16 << 30, 'shared_vram_bytes': 0, 'is_software': False}]
        intel = [{'name': 'Intel Arc A770', 'vendor': 'Intel', 'dedicated_vram_bytes': 16 << 30, 'shared_vram_bytes': 0, 'is_software': False}]
        nv = [{'name': 'NVIDIA GeForce RTX 4070', 'vendor': 'NVIDIA', 'dedicated_vram_bytes': 12 << 30, 'shared_vram_bytes': 0, 'is_software': False}]

        # AMD GPU with auto / webgpu / dml must never falsely report CPU
        res_amd_webgpu = gpu_backend.describe_shell_accelerator('webgpu', cuda_ready=False, adapters=amd, webgpu_runtime_ready=True)
        self.assertEqual(res_amd_webgpu['label'], 'AMD WebGPU / DirectML')
        self.assertEqual(res_amd_webgpu['badge'], 'WebGPU')
        self.assertTrue(res_amd_webgpu['gpu_active'])
        self.assertEqual(res_amd_webgpu['gpu_name'], 'AMD Radeon RX 7800 XT')

        res_amd_auto_dml = gpu_backend.describe_shell_accelerator('auto', cuda_ready=False, adapters=amd, webgpu_runtime_ready=False)
        self.assertEqual(res_amd_auto_dml['label'], 'AMD DirectML')
        self.assertEqual(res_amd_auto_dml['badge'], 'DirectML')
        self.assertTrue(res_amd_auto_dml['gpu_active'])

        res_intel_auto = gpu_backend.describe_shell_accelerator('auto', cuda_ready=False, adapters=intel, webgpu_runtime_ready=True)
        self.assertEqual(res_intel_auto['label'], 'Intel WebGPU / DirectML')
        self.assertEqual(res_intel_auto['badge'], 'WebGPU')
        self.assertTrue(res_intel_auto['gpu_active'])

        res_nv_cuda = gpu_backend.describe_shell_accelerator('auto', cuda_ready=True, adapters=nv, webgpu_runtime_ready=False)
        self.assertEqual(res_nv_cuda['label'], 'NVIDIA CUDA')
        self.assertEqual(res_nv_cuda['badge'], 'CUDA')
        self.assertTrue(res_nv_cuda['gpu_active'])

        # Explicit CPU or no hardware GPU reports CPU with gpu_active=False
        res_forced_cpu = gpu_backend.describe_shell_accelerator('cpu', cuda_ready=True, adapters=amd, webgpu_runtime_ready=True)
        self.assertEqual(res_forced_cpu['label'], 'CPU')
        self.assertEqual(res_forced_cpu['badge'], 'CPU')
        self.assertFalse(res_forced_cpu['gpu_active'])

        res_no_gpu = gpu_backend.describe_shell_accelerator('auto', cuda_ready=False, adapters=[], webgpu_runtime_ready=False)
        self.assertEqual(res_no_gpu['label'], 'CPU')
        self.assertFalse(res_no_gpu['gpu_active'])

    def test_transcription_quality_never_shuts_down_cached_game_model(self):
        import ast

        tq_src = (ROOT / 'src/vwa/analysis/transcription_quality.py').read_text(encoding='utf-8')
        tree = ast.parse(tq_src)
        shutdown_calls = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == 'shutdown'
        ]
        self.assertEqual(shutdown_calls, [], f'Found unexpected .shutdown() call(s) on lines {shutdown_calls}')
        self.assertIn('def load_game_safe(', tq_src)

    def test_retry_with_cpu_preserves_completed_separation_devices(self):
        from vwa.app import error_recovery

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            req = {
                'voice_mode': 'duality',
                'roformer_device': 'webgpu',
                'tools': {'separation_device': 'dml', 'midi_device': 'dml'},
            }
            (job / 'request.json').write_text(json.dumps(req), encoding='utf-8')
            status = {
                'state': 'failed',
                'current_step': 'midi',
                'steps': {'separation': {'state': 'done'}, 'midi': {'state': 'failed'}},
            }
            (job / 'status.json').write_text(json.dumps(status), encoding='utf-8')

            error_recovery.retry_with_cpu(job)
            updated = json.loads((job / 'request.json').read_text(encoding='utf-8'))
            self.assertEqual(updated['tools']['midi_device'], 'cpu')
            self.assertEqual(updated['tools']['separation_device'], 'dml')
            self.assertEqual(updated['roformer_device'], 'webgpu')

            # When separation itself failed, all separation devices must switch to cpu
            status['current_step'] = 'separation'
            status['steps']['separation']['state'] = 'failed'
            (job / 'status.json').write_text(json.dumps(status), encoding='utf-8')
            error_recovery.retry_with_cpu(job)
            updated2 = json.loads((job / 'request.json').read_text(encoding='utf-8'))
            self.assertEqual(updated2['tools']['separation_device'], 'cpu')
            self.assertEqual(updated2['roformer_device'], 'cpu')

    def test_diagnostic_bundle_includes_redacted_failed_job_trace_without_lyrics(self):
        import zipfile
        from vwa.app import operation_diagnostics as diag

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'jobs' / 'Local_PrivateSongTitle_20261214'
            job.mkdir(parents=True)
            (job / 'status.json').write_text(json.dumps({
                'state': 'failed',
                'current_step': 'midi',
                'planned_steps': ['audio', 'separation', 'midi'],
                'elapsed_seconds': 1521,
                'steps': {'separation': {'state': 'done'}, 'midi': {'state': 'failed'}},
                'error': 'midi_voices 失败（退出码 1）；详情见 midi_voices.log。',
            }, ensure_ascii=False), encoding='utf-8')
            (job / 'midi_voices.log').write_text(
                '[VWA Voice] backing\n'
                '  Waiting for ASR batch 1/2...\n'
                'PRIVATE_LYRIC_LINE_MUST_NOT_LEAK\n'
                '  ASR batch 1/2 done in 11.20s\n'
                '--- Stage 3/3: Loading GAME model ---\n'
                f'Reusing cached GAME model from {job}\\models\\GAME\n'
                'Traceback (most recent call last):\n'
                '  File "onnx_runtime.py", line 76, in infer_batch\n'
                '    enc_out = self._sessions["encoder"].run()\n'
                "KeyError: 'encoder'\n",
                encoding='utf-8',
            )
            bundle = root / 'diag.zip'
            receipt = diag.export_diagnostic_bundle(bundle, 'VWA: 4.0.0', root=root)
            self.assertIn('last-failed-job/status.json', receipt['files'])
            self.assertIn('last-failed-job/failure-trace.txt', receipt['files'])
            with zipfile.ZipFile(bundle) as zf:
                trace = zf.read('last-failed-job/failure-trace.txt').decode('utf-8')
                status_text = zf.read('last-failed-job/status.json').decode('utf-8')
            self.assertIn("KeyError: 'encoder'", trace)
            self.assertIn('--- Stage 3/3: Loading GAME model ---', trace)
            self.assertNotIn('PRIVATE_LYRIC_LINE_MUST_NOT_LEAK', trace)
            self.assertNotIn('Local_PrivateSongTitle_20261214', trace)
            self.assertNotIn('Local_PrivateSongTitle_20261214', status_text)


if __name__ == '__main__':
    unittest.main()
