"""Tuning expression regression tests."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from vwa.formats.host_capabilities import FEATURES, inspect_project_capabilities, negotiate_expression
from vwa.formats.project_exports import REFERENCE_FORMAT_NOTICE, _project_report
from vwa.tuning import tuning_sources, vocal_expression
from vwa.tuning.tuning_plan_core import _has_incomplete
from vwa.tuning.expression_proposal import (
    ExpressionProposal, ProposalCurve, build_track_expression_proposal,
    normalize_loudness_compensation_mode, resolve_loudness_compensation,
)

TEMPO = [{'position': 0, 'bpm': 120}]
SOURCE = {'voice': 'lead', 'path': Path('fixture.wav')}


def measured():
    return {'status': 'applied', 'points': [[0., 0.], [.25, 2.], [.5, 0.]], 'gain_min_db': 0., 'gain_max_db': 2.}


class ProposalTests(unittest.TestCase):
    def test_compact(self):
        track = build_track_expression_proposal(3, 'solo', SOURCE['path'], .5,
            {'dynamics': {'points': [(i / 100, i) for i in range(10000)]}},
            events={'auto_breath': [{'start': 1}]}, metadata={'voice': 'lead'})
        proposal = ExpressionProposal('fixture.wav', .5, [track])
        self.assertEqual(len(proposal.to_dict()['tracks'][0]['curves']['loudness']['times']), 10000)
        summary = proposal.summary()
        self.assertLess(len(json.dumps(summary, allow_nan=False)), 700)
        row = summary['tracks'][0]
        self.assertEqual(row['event_counts'], {'auto_breath': 1})
        self.assertEqual(row['metadata']['voice'], 'lead')
        curve = row['curves']['loudness']
        self.assertEqual([curve[k] for k in ('point_count', 'min', 'max', 'mean')], [10000, 0, 9999, 4999.5])
        self.assertEqual(negotiate_expression(proposal, inspect_project_capabilities(None, 'svp'))
                         ['summary']['direct'], ['loudness', 'auto_breath'])
        with self.assertRaises(ValueError):
            ProposalCurve('tension', [0], [])

    def test_compensation(self):
        self.assertEqual(normalize_loudness_compensation_mode(' INVALID '), 'auto')
        self.assertEqual(normalize_loudness_compensation_mode(' Enabled '), 'enabled')
        for mode in ('auto', 'enabled', 'disabled'):
            for calibrated in (True, False):
                for tension, breath in ((True, False), (False, True), (False, False)):
                    decision = resolve_loudness_compensation(mode, calibration_applied=calibrated,
                                                             has_tension=tension, has_breathiness=breath)
                    self.assertEqual(decision['apply'], mode != 'disabled' and not calibrated and (tension or breath))
                    if mode == 'auto' and calibrated:
                        self.assertEqual(decision['reason'], 'calibration_active')


class CapabilityTests(unittest.TestCase):
    def test_svp_scope(self):
        project = {'tracks': [{'mainRef': {'voice': {'vocalModeParams': {'Mode-A': 0}}},
                               'mainGroup': {'parameters': {'vocalMode_Mode-B': {}}},
                               'groups': [{'groupID': 'a'}]}, {}],
                   'library': [{'uuid': 'a', 'parameters': {'vocalMode_Mode-C': {}}},
                               {'uuid': 'unused', 'parameters': {'vocalMode_Other': {}}}]}
        caps = inspect_project_capabilities(project, 'svp', track_index=0)
        self.assertEqual(caps.declared_vocal_modes, ('Mode-A', 'Mode-B', 'Mode-C'))
        self.assertEqual(caps.features['vocal_modes'].status, 'direct')
        self.assertEqual(caps.features['mouthOpening'].reason, 'requires_sv2')
        second = inspect_project_capabilities(project, 'svp', track_index=1)
        self.assertFalse(second.declared_vocal_modes)
        self.assertEqual(second.features['vocal_modes'].reason, 'no_declared_vocal_modes')
        for data, hint in (({'version': 200}, None), (None, True), ({'tracks': [{'mainGroup': {'pitchControls': []}}]}, None)):
            caps = inspect_project_capabilities(data, 'svp', sv2_native=hint)
            self.assertEqual(caps.features['mouthOpening'].status, 'direct')
            self.assertEqual(caps.features['vocal_modes'].status, 'unsupported')

    def test_host_matrix(self):
        data = {'expressions': {'clr': {'options': ['', 'A', 'B']}, 'custom': {}}}
        caps = inspect_project_capabilities(data, 'ustx')
        self.assertEqual(caps.declared_expressions, ('clr', 'custom'))
        self.assertEqual(caps.declared_voice_colors, ('A', 'B'))
        self.assertEqual([caps.features[k].target_channel for k in FEATURES[:4]], ['dyn', 'tenc', 'brec', 'voic'])
        vpr = {'tracks': [{'type': 0}, {'type': 2}, {'type': 1}]}
        for index, variant, status in ((0, 'standard', 'direct'), (1, 'ai', 'unsupported'), (None, 'mixed', 'unsupported')):
            caps = inspect_project_capabilities(vpr, 'vpr', track_index=index)
            self.assertEqual(caps.host_variant, variant)
            self.assertEqual(caps.features['breathiness'].status, status)
        for fmt, direct in [('vprx', ['loudness']), ('vsqx', ['loudness', 'breathiness']),
                            ('acep', ['loudness', 'tension', 'breathiness', 'falsetto'])]:
            receipt = negotiate_expression(FEATURES, inspect_project_capabilities(None, fmt))
            self.assertEqual(receipt['summary']['direct'], direct)
            self.assertIn('phoneme_timing', receipt['summary']['unsupported'])
            self.assertIn('auto_breath', receipt['summary']['unsupported'])
        for fmt in ('tlpx', 'midi', 'ufdata', 'ust', 'svip', 'ccs', 'ds', 'dspx', 'musicxml'):
            self.assertEqual(negotiate_expression(FEATURES, inspect_project_capabilities(None, fmt))
                             ['summary']['unsupported_count'], len(FEATURES))

    def test_negotiation(self):
        receipt = negotiate_expression([], inspect_project_capabilities(None, 'ustx'),
            requested=['loudness', 'voicing', 'phoneme_timing', 'auto_breath', 'falsetto', 'mouthOpening'],
            written=['loudness', 'phoneme_timing'])
        self.assertEqual(receipt['summary']['skipped'], ['voicing'])
        self.assertEqual(receipt['summary']['approximated'], ['phoneme_timing'])
        self.assertEqual(receipt['summary']['direct_count'], 1)
        self.assertEqual(receipt['summary']['unsupported_count'], 3)
        self.assertIn('tension', receipt['summary']['disabled'])
        self.assertTrue(receipt['notice'])
        self.assertFalse(_has_incomplete({'capability_negotiation': receipt}))
        self.assertTrue(_has_incomplete({'tracks': [{'status': 'skipped', 'reason': 'no_result'}]}))
        json.dumps(receipt, allow_nan=False)
        svp = negotiate_expression(FEATURES, inspect_project_capabilities(None, 'svp'))
        self.assertIn('falsetto', svp['summary']['approximated'])
        self.assertIn('auto_breath', svp['summary']['direct'])
        self.assertIn('phoneme_timing', svp['summary']['direct'])


class IntegrationTests(unittest.TestCase):
    def test_unsupported_export(self):
        item = {'file': 'voices.tlpx'}
        report = _project_report(None, {'expression_tier': 'full_reference', 'reference_dynamics': True},
                                 [item], [], None)
        self.assertEqual(report['capability_negotiation']['tlpx']['summary']['unsupported'], ['loudness'])
        self.assertFalse(report['expression_proposal']['tlpx']['tracks'])
        self.assertEqual(item, {'file': 'voices.tlpx'})

    def test_svp(self):
        project = {'version': 200, 'time': {'tempo': TEMPO}, 'tracks': [{'name': 'test', 'mainGroup': {'notes': []}}]}
        timbre = {'parameters': {'breathiness': {'status': 'applied', 'points': [[0., 0.], [.25, .2], [.5, 0.]]}}}
        for mode, calibrated, apply in [('auto', False, True), ('auto', True, False), ('disabled', False, False)]:
            with patch.object(vocal_expression, 'analyze', return_value=measured()), \
                 patch.object(vocal_expression, 'load_job_phonemes', return_value=None), \
                 patch('vwa.tuning.vocal_timbre.analyze', return_value=deepcopy(timbre)), \
                 patch.object(vocal_expression, '_compensate_loudness', wraps=vocal_expression._compensate_loudness) as fn:
                output, report = vocal_expression.apply_project(project, [SOURCE], timbre=('breathiness',),
                    finalize=False, loudness_compensation=mode, calibration_applied=calibrated)
            self.assertEqual(fn.called, apply)
            self.assertNotEqual(output, project)
            self.assertEqual(report['parameters'], ['loudness', 'breathiness'])
            self.assertEqual(report['capability_negotiation']['host_variant'], 'sv2')
            track = report['expression_proposal']['tracks'][0]
            self.assertEqual(track['metadata']['loudness_compensation']['apply'], apply)
            self.assertEqual(track['curves']['loudness']['max'], 2.)
            self.assertEqual(report['tracks'][0]['parameter_status']['loudness']['status'], 'applied')
        self.check_export('svp', 'reference_dynamics', report)

    def test_native(self):
        data = {'voice_parts': [{}], 'expressions': {'clr': {'options': ['A']}}}
        output = deepcopy(data)
        note = SimpleNamespace(start=0, end=vocal_expression.SV_QUARTER, pitch=60, data={'lyrics': 'la'})
        part = SimpleNamespace(track_index=0, index=0, offset=0, notes=[note], key='p')
        layout = SimpleNamespace(tracks=[SimpleNamespace(style_placements=[part])], clock=vocal_expression.TempoMap(TEMPO))
        options = dict(dynamics_strength=.6, reference_dynamics=True, reference_phoneme_timing=True,
                       reference_auto_breath=True, reference_falsetto=True, reference_mouth_opening=True,
                       reference_vocal_modes=True)
        with patch.object(tuning_sources, 'sources_for', return_value=[SOURCE]), \
             patch.object(vocal_expression, 'load_job_phonemes', return_value=None), \
             patch.object(vocal_expression, 'analyze', return_value=measured()):
            changes, _, report = tuning_sources._reference(data, output, 'ustx', layout, [0], options,
                cancel=lambda: None, progress=lambda msg: None, cache=None, pitch_bindings=None)
        self.assertEqual({row['parameter'] for row in changes}, {'dyn', 'ene'})
        self.assertEqual(report['tracks'][0]['parameters']['dynamics']['written_parts'], 1)
        self.assertEqual(report['expression_proposal']['tracks'][0]['curves']['loudness']['point_count'], 3)
        summary = report['capability_negotiation']['summary']
        self.assertEqual(summary['direct'], ['loudness'])
        self.assertEqual(summary['skipped'], ['phoneme_timing'])
        self.assertEqual(set(summary['unsupported']), {'falsetto', 'mouthOpening', 'auto_breath', 'vocal_modes'})
        self.check_export('ustx', 'native_reference', report)

    def check_export(self, fmt, key, report):
        item = {'file': 'voices.' + fmt, 'reference_track_indices': [0], key: report}
        result = _project_report(None, {'expression_tier': 'full_reference'}, [item], [{'voice': 'lead'}], None)
        self.assertEqual(result['reference_notice'], '' if fmt == 'svp' else REFERENCE_FORMAT_NOTICE)
        for field in ('expression_proposal', 'capability_negotiation'):
            self.assertEqual(result[field][fmt], report[field])
            self.assertEqual(result['outputs'][0][field], report[field])
        json.dumps(result, allow_nan=False)


from tempfile import TemporaryDirectory


import numpy as np
from scipy.signal import butter, sosfiltfilt
import soundfile as sf

from vwa.analysis.vocal_analyzer import PitchResult
from vwa.tuning.mimicry_ablation import classify_phone, overlap_f1, run_ablation
from vwa.tuning.vocal_expression import detect_breaths, estimate_phoneme_timing
from vwa.tuning.vocal_timbre import detect_falsetto


class M6BDspRefinementTests(unittest.TestCase):
    def test_breath_between_tail_and_attack_with_and_without_alignment(self):
        from vwa.analysis.vocal_analyzer import _wetness
        rate = 24000
        t = np.arange(rate * 2) / rate
        rng = np.random.default_rng(750)
        noise = rng.standard_normal(len(t))

        def burst(low, high, start, stop):
            band = butter(6, [low, high], btype='bandpass', fs=rate, output='sos')
            return sosfiltfilt(band, noise) * np.sin(np.pi * np.clip((t - start) / (stop - start), 0, 1)) ** 2

        tone = np.sin(2 * np.pi * 220 * t)
        tail = .3 * tone * np.exp(-np.maximum(0, t - .4) * 30)
        breath = .035 * burst(950, 4300, .58, .87)
        hiss = .4 * burst(4800, 9800, .90, 1.02)
        attack = .35 * tone * (t >= .94)
        notes = [(0., .40), (1., 1.7)]
        voiced = (np.arange(200) < 48) | (np.arange(200) >= 94)
        pitch = PitchResult(.01, np.where(voiced, 57., 0.), voiced)
        with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            path = Path(tmp) / 'test.wav'
            for edge in (hiss, attack):
                dry = tail + breath + edge
                side = .55 * np.roll(dry, 540)
                stereo = np.column_stack((dry + side, dry - side))
                self.assertGreater(_wetness(stereo), -12.)
                sf.write(path, stereo, rate)
                for measure in (None, pitch):
                    events = detect_breaths(path, notes, rmvpe_pitch=measure)
                    self.assertEqual(len(events), 1, events)
                    self.assertTrue(.55 < events[0]['start'] < .70, events)
                    self.assertTrue(.76 < events[0]['end'] < .90, events)
            for label, signal in {
                'silence': t * 0, 'decay': tail, 'onset': attack, 'hiss': hiss,
                'sibilant': burst(4500, 10000, .55, .89),
                'fricative': burst(2900, 7500, .69, 1.01),
                'plosive': burst(900, 4500, .62, .67),
                'voiced': tone * np.sin(np.pi * t) ** 2,
                'diffuse decay': noise * np.exp(-np.maximum(0, t - .4) * 12) * .10,
            }.items():
                sf.write(path, signal, rate)
                self.assertEqual(detect_breaths(path, notes), [], label)
            sf.write(path, burst(1200, 4400, .65, .94) * .1, rate)
            phones = [{'phone': 'f', 'kind': 'unvoiced_consonant', 'start': .64, 'end': 1.}]
            self.assertEqual(detect_breaths(path, notes, phonemes=phones), [])

    def test_breath_tolerates_minor_edge_bleed_but_rejects_voiced_and_constant_noise(self):
        rate = 24000
        t = np.arange(3 * rate) / rate
        rng = np.random.default_rng(612)
        sos = butter(6, [1500, 5600], btype='bandpass', fs=rate, output='sos')
        noise = sosfiltfilt(sos, rng.standard_normal(len(t)))
        # Wide 0.50s studio inhalation sitting before note at 1.40s
        breath = (t >= 0.85) & (t < 1.35)
        wave = np.zeros(len(t))
        wave[breath] = 0.08 * noise[breath] * np.hanning(breath.sum())
        notes = [(0.05, 0.72), (1.40, 2.20)]
        for a, b in notes:
            m = (t >= a) & (t < b)
            wave[m] = 0.14 * np.sin(2 * np.pi * 220 * t[m])
        with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            wav = Path(tmp) / 'wide_breath.wav'
            sf.write(wav, wave, rate)
            # 2 frames (20ms) of RMVPE voiced edge bleed at breath boundary must still pass
            voiced_edge = np.zeros(300, dtype=bool)
            voiced_edge[85:87] = True
            voiced_edge[134:136] = True
            pitch_edge = PitchResult(0.01, np.where(voiced_edge, 64.0, 0.0), voiced_edge)
            events = detect_breaths(wav, notes, rmvpe_pitch=pitch_edge)
            self.assertEqual(len(events), 1, events)
            self.assertLessEqual(events[0]['end'] - events[0]['start'], 0.45 + 1e-6)
            self.assertGreaterEqual(events[0]['end'] - events[0]['start'], 0.15 - 1e-6)
            # Heavily voiced interior (>30%) must still be rejected
            voiced_heavy = np.zeros(300, dtype=bool)
            voiced_heavy[95:125] = True
            pitch_heavy = PitchResult(0.01, np.where(voiced_heavy, 64.0, 0.0), voiced_heavy)
            self.assertEqual(detect_breaths(wav, notes, rmvpe_pitch=pitch_heavy), [])
            # Constant noise must still be rejected
            const = Path(tmp) / 'const.wav'
            sf.write(const, 0.06 * noise, rate)
            self.assertEqual(detect_breaths(const, notes), [])

    def test_phoneme_timing_song_anchored_reduces_ballad_saturation_while_keeping_short_clips_exact(self):
        # Short 2-note clip (< 6 consonants) keeps exact fixed reference behavior
        short_phones = [
            {'start': 0.40, 'end': 0.62, 'phone': 's', 'kind': 'unvoiced_consonant'},
            {'start': 0.62, 'end': 0.94, 'phone': 'a', 'kind': 'vowel'},
            {'start': 1.00, 'end': 1.02, 'phone': 'n', 'kind': 'voiced_consonant'},
            {'start': 1.02, 'end': 1.35, 'phone': 'e', 'kind': 'vowel'},
        ]
        short_out = estimate_phoneme_timing([(0.62, 0.94), (1.02, 1.35)], short_phones, strength=1.0)
        self.assertEqual([r['phonemeDuration'][0] for r in short_out['notes']], [1.45, 0.65])

        # Slow ballad with 8 elongated voiced consonants (110ms..190ms): song-anchored ref preserves contrast
        ballad_phones, ballad_notes = [], []
        t = 0.20
        for d in (0.10, 0.12, 0.14, 0.15, 0.16, 0.18, 0.19, 0.21):
            ballad_phones.append({'start': t, 'end': t + d, 'phone': 'n', 'kind': 'voiced_consonant'})
            ballad_phones.append({'start': t + d, 'end': t + d + 0.35, 'phone': 'a', 'kind': 'vowel'})
            ballad_notes.append((t + d, t + d + 0.35, 62))
            t += d + 0.50
        ballad_out = estimate_phoneme_timing(ballad_notes, ballad_phones, strength=0.6)
        durs = [r['phonemeDuration'][0] for r in ballad_out['notes']]
        self.assertEqual(len(durs), 8)
        self.assertLess(sum(1 for v in durs if v == 1.45), 2, durs)
        self.assertGreater(float(np.std(durs)), 0.10, durs)

    def test_falsetto_rejects_short_micro_blips_under_120ms_and_keeps_sustained_flips(self):
        t = np.arange(300) * 0.01
        blip = (t >= 0.90) & (t < 0.99)      # 90ms micro-blip -> must be rejected
        sustained = (t >= 1.50) & (t < 1.85)  # 350ms real falsetto -> must be kept
        shape = {
            'h1_h2': np.where(blip | sustained, 20.0, 2.0),
            'rolloff': np.where(blip | sustained, -30.0, -9.0),
        }
        frames = np.column_stack((
            t,
            np.where(sustained, -4.0, 0.0),
            np.where(sustained, -15.0, -30.0),
            np.full(len(t), 0.93),
            np.full(len(t), -24.0),
            np.where(t >= 0.80, 74.0, 62.0),
            np.ones(len(t), dtype=bool),
        ))
        prob, rep = detect_falsetto(frames, shape)
        self.assertEqual(rep['status'], 'detected')
        self.assertEqual(len(rep['events']), 1, rep['events'])
        self.assertGreaterEqual(rep['events'][0]['start'], 1.45)
        self.assertFalse(prob[blip].any())

    def test_ablation_helpers_and_synthetic_smoke(self):
        self.assertEqual(classify_phone('AA1'), 'vowel')
        self.assertEqual(classify_phone('SH'), 'unvoiced_consonant')
        self.assertEqual(classify_phone('m'), 'voiced_consonant')
        sc = overlap_f1([(1.0, 1.4), (3.0, 3.3)], [(1.05, 1.45)])
        self.assertEqual((sc['tp'], sc['fp'], sc['fn']), (1, 1, 0))
        with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            out = Path(tmp) / 'm6b'
            payload = run_ablation(synthetic_smoke=True, output_dir=out, strength=0.6)
            self.assertEqual(payload['mode'], 'synthetic_smoke')
            self.assertEqual(len(payload['tracks']), 1)
            row = payload['tracks'][0]
            self.assertEqual(row['auto_breath']['count_with_rmvpe'], 1)
            self.assertTrue(row['loudness_compensation']['applied'])
            self.assertGreaterEqual(row['phoneme_timing']['matched_notes'], 2)
            self.assertTrue((out / 'ablation_metrics.json').is_file())
            self.assertTrue((out / 'ablation_report.md').is_file())


import subprocess
import sys


from vwa.analysis.alignment_benchmark import (
    alignment_metrics, parse_gtsinger_gold, parse_textgrid, run_benchmark,
)

SHORT = '''File type = "ooTextFile short"
"TextGrid"
0 1 <exists> 3
"TextTier" "marks" 0 1 1
0.5 "marker"
"IntervalTier" "words" 0 1 1
0 1 "say ""hi"""
"IntervalTier" "phones" 0 1 2
0 .2 "M"
.2 1 "IY1"
'''
LONG = '''File type = "ooTextFile"
Object class = "TextGrid"
xmin = 0
xmax = 1
tiers? <exists>
size = 1
item []:
    item [1]:
        class = "IntervalTier"
        name = "phone"
        xmin = 0
        xmax = 1
        intervals: size = 2
        intervals [1]:
            xmin = 0
            xmax = 2e-1
            text = "M"
        intervals [2]:
            xmin = .2
            xmax = 1
            text = "IY1"
'''


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        rows = [dict(word='me', start_time=0, end_time=1, ph=['M', 'IY1'], ph_start=[0, .2],
                     ph_end=[.2, 1], note=[60], note_start=[0], note_end=[1])]
        for i, label in enumerate(['<AP>', '<SP>'], 1):
            rows.append(dict(word=label, start_time=i, end_time=i+1, ph=[label], ph_start=[i],
                             ph_end=[i+1], note=[0], note_start=[i], note_end=[i+1]))
        self.path = self.root / 'gold.json'
        self.path.write_text(json.dumps(rows), encoding='utf-8')
        self.gold = parse_gtsinger_gold(self.path)

    def test_gold_and_grid(self):
        self.assertEqual(self.gold['notes'], [(0, 1, 60)])
        self.assertEqual(self.gold['words'][1:], [(1, 2, '<AP>'), (2, 3, '<SP>')])
        self.assertEqual(self.gold['phonemes'][2:], self.gold['words'][1:])
        path = self.root / 'sample.TextGrid'
        for source in (SHORT, LONG):
            path.write_text(source, encoding='utf-8')
            grid = parse_textgrid(path)
            self.assertEqual(grid['phonemes'], self.gold['phonemes'][:2])
            if source == SHORT:
                self.assertEqual(grid['words'][0][2], 'say "hi"')
        path.write_text(LONG[:-15], encoding='utf-8')
        with self.assertRaises(ValueError):
            parse_textgrid(path)

    def test_exact_and_shifted(self):
        exact = alignment_metrics([(self.gold, self.gold)])
        self.assertEqual(exact['phonemes']['gold'], 2)
        self.assertEqual(exact['notes']['conp_f1'], 1)
        self.assertEqual(exact['words']['median_ms'], 0)
        # Space adjacent onsets beyond twice the largest matching window.
        self.gold['phonemes'][:2] = [(0, .4, 'M'), (.4, 1, 'IY1')]
        for ms in (20, 50, 100, 101):
            pred = {k: [(a + ms / 1000, b, v) for a, b, v in spans] for k, spans in self.gold.items()}
            scores = alignment_metrics([(self.gold, pred)])
            for key in ('words', 'phonemes'):
                self.assertAlmostEqual(scores[key]['mae_ms'], ms)
                for limit in (20, 50, 100):
                    self.assertEqual(scores[key][f'hit_{limit}ms'], int(ms <= limit))
            for limit in (20, 50):
                self.assertEqual(scores['phonemes'][f'f1_{limit}ms'], int(ms <= limit))
            self.assertEqual(scores['notes']['con_f1'], int(ms <= 50))

    def test_mismatched_inventory_and_empty(self):
        pred = dict(phonemes=[(.2, 1, 'i')], words=[], notes=[(.05, .9, 60.51)])
        scores = alignment_metrics([(self.gold, pred)])
        self.assertAlmostEqual(scores['phonemes']['f1_20ms'], 2/3)
        self.assertEqual(scores['phonemes']['p90_ms'], 0)
        self.assertEqual(scores['phonemes']['hit_100ms'], .5)
        self.assertIsNone(scores['words']['median_ms'])
        self.assertEqual(scores['notes']['con_f1'], 1)
        self.assertEqual(scores['notes']['conp_f1'], 0)
        self.assertAlmostEqual(scores['notes']['offset_mae_ms'], 100)
        json.dumps(scores, allow_nan=False)

    def test_maximum_matching_and_clip_isolation(self):
        a = {'notes': [(0, .1, 60), (.06, .2, 61)]}
        b = {'notes': [(.04, .1, 60.5), (.1, .2, 61)]}
        self.assertEqual(alignment_metrics([(a, b)])['notes']['conp_f1'], 1)
        empty = {'notes': []}
        self.assertEqual(alignment_metrics([(a, empty), (empty, a)])['notes']['con_f1'], 0)

    def test_external_comparison(self):
        import soundfile as sf
        import numpy as np

        sf.write(self.root / 'test.wav', np.zeros(24000), 8000)
        (self.root / 'a.TextGrid').write_text(SHORT, encoding='utf-8')
        (self.root / 'b.TextGrid').write_text(LONG.replace('xmin = .2', 'xmin = .3'), encoding='utf-8')
        clip = dict(audio='test.wav', gold='gold.json', textgrid='a.TextGrid', sofa_textgrid='b.TextGrid')
        config = dict(backends=['textgrid', 'sofa_textgrid', 'sofa_onnx'],
                      clips=[dict(clip, id=lang, language=lang) for lang in ['ja', 'en']])
        path = self.root / 'manifest.json'
        path.write_text(json.dumps(config), encoding='utf-8')
        result = run_benchmark(output_dir=self.root, manifest=path)
        self.assertEqual(len(result['languages']), 4)
        a, b = result['overall']
        self.assertIsNone(a['rtf'])
        self.assertEqual(a['phonemes']['f1_50ms'], 1)
        self.assertEqual(b['phonemes']['f1_50ms'], .5)
        self.assertNotIn('words', b)
        self.assertIn('config.yaml', result['unavailable'][0]['reason'])

    def test_cli_smoke(self):
        tool = Path(__file__).resolve().parents[1] / 'tools/benchmark_alignment_gold.py'
        subprocess.run([sys.executable, '-B', str(tool), '--synthetic-smoke', '--output-dir', str(self.root)],
                       check=True)
        result = json.loads((self.root / 'alignment_metrics.json').read_bytes())
        self.assertEqual(result['overall'][0]['phonemes']['f1_20ms'], .5)
        self.assertIn('## Languages', (self.root / 'alignment_report.md').read_text(encoding='utf-8'))


from dataclasses import FrozenInstanceError
import hashlib

import os


import tempfile


APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'src'))


from vwa.analysis import vocal_analyzer
from vwa.tuning.tuning_expression_helpers import CONTROL_SPECS, STYLE_CONTROL_NAMES, control_limits, neutral_values
from vwa.tuning import vocal_timbre


class ExpressionBoundaryTests(unittest.TestCase):
    def test_consumers_keep_existing_units_and_neutrals(self):
        from vwa.tuning import style_presets
        from vwa.tuning import vocal_expression
        legacy = {
            'loudness': (-48., 12., 0.), 'tension': (-1., 1., 0.),
            'breathiness': (-1., 1., 0.), 'voicing': (0., 1., 1.),
            'gender': (-1., 1., 0.), 'toneShift': (-800., 800., 0.),
            'mouthOpening': (-0.35, 0.35, 0.0),
        }
        self.assertEqual(control_limits(), legacy)
        self.assertEqual(style_presets.CONTROLS, {name: legacy[name] for name in STYLE_CONTROL_NAMES})
        self.assertEqual(tuple(vocal_expression.CONTROL_NAMES), (*STYLE_CONTROL_NAMES, 'mouthOpening'))
        self.assertEqual(vocal_timbre.NEUTRAL, {'tension': 0., 'breathiness': 0., 'voicing': 1., 'mouthOpening': 0.})
        for name, spec in CONTROL_SPECS.items():
            self.assertEqual((spec.minimum, spec.maximum, spec.neutral), legacy[name])
            self.assertLessEqual(spec.minimum, spec.neutral)
            self.assertLessEqual(spec.neutral, spec.maximum)

    def test_canonical_specs_are_immutable(self):
        self.assertEqual(neutral_values(('voicing',)), {'voicing': 1.})
        with self.assertRaises(TypeError):
            CONTROL_SPECS['voicing'] = CONTROL_SPECS['tension']
        with self.assertRaises(FrozenInstanceError):
            CONTROL_SPECS['voicing'].neutral = 0.

    def test_registry_import_does_not_load_gui_or_acoustic_engines(self):
        code = ('import sys;sys.path.insert(0,sys.argv[1]);from vwa.tuning import tuning_expression_helpers;assert not any(x in sys.modules for x in ("numpy","PyQt5","style_presets","vocal_expression"))')
        result = subprocess.run([sys.executable, '-B', '-c', code, str(APP / 'src')],
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))


class ChannelCacheTests(unittest.TestCase):
    def setUp(self):
        (APP / 'work').mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=APP / 'work', prefix='channel-cache-', ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.audio = self.root / 'reference.wav'
        self.audio.write_bytes(b'owned reference identity; extractor is replaced')
        self.cache = self.root / 'features.npz'
        self.notes = [(0., 1., 60.)]
        self.frames = np.zeros((3, 7), dtype=np.float64)
        self.frames[:, 0] = (0., .02, .04)

    def test_explicit_layouts_never_reuse_other_layout_features(self):
        calls = []

        def extract(path, notes, cancel, *, channel_mode='standard'):
            calls.append(channel_mode)
            data = self.frames.copy()
            data[:, 1] = {'standard': 1., 'sv-extra': 2., 'sv-isolated': 3.}[channel_mode]
            return data, {'analyzer': 'fixture'}

        with patch.object(vocal_timbre, 'feature_frames', side_effect=extract):
            for mode, expected in (('standard', 1.), ('sv-extra', 2.), ('sv-isolated', 3.)):
                cold, metadata = vocal_timbre.cached_features(self.audio, self.notes, self.cache,
                                                             channel_mode=mode)
                self.assertFalse(metadata['cache_hit'])
                self.assertEqual(metadata['channel_mode'], mode)
                self.assertTrue(np.all(cold[:, 1] == expected))
                warm, metadata = vocal_timbre.cached_features(self.audio, self.notes, self.cache,
                                                             channel_mode=mode)
                self.assertTrue(metadata['cache_hit'])
                np.testing.assert_array_equal(warm, cold)
        self.assertEqual(calls, ['standard', 'sv-extra', 'sv-isolated'])

    def test_schema_two_cache_is_replaced_and_schema_three_stays_warm(self):
        from vwa.app.common import file_hash
        from vwa.analysis.expression_component import SPEC, __file__ as loader_file
        # Frozen schema-2 layout from the pre-registry implementation. It had
        # no channel field because its public cache only analyzed standard WAV.
        legacy_identity = {
            'schema': 2, 'audio': file_hash(self.audio), 'analyzer': SPEC['sha256'],
            'extractor': vocal_timbre._feature_code_signature(),
            'loader': file_hash(Path(loader_file)),
            'notes': [[float(a), float(b), float(p)] for a, b, p in self.notes],
        }
        signature = hashlib.sha256(json.dumps(legacy_identity, sort_keys=True,
                                              allow_nan=False).encode()).hexdigest()
        np.savez_compressed(self.cache, signature=signature, frames=self.frames,
                            metadata=json.dumps({'analyzer': 'legacy fixture'}))
        current = self.frames.copy()
        current[:, 0] = (0., .01, .02)
        with patch.object(vocal_timbre, 'feature_frames', return_value=(current, {})) as extract:
            frames, metadata = vocal_timbre.cached_features(self.audio, self.notes, self.cache)
        self.assertFalse(metadata['cache_hit'])
        self.assertEqual(extract.call_count, 1)
        np.testing.assert_array_equal(frames, current)
        with patch.object(vocal_timbre, 'feature_frames', side_effect=AssertionError('schema three cache reran')):
            _, metadata = vocal_timbre.cached_features(self.audio, self.notes, self.cache)
        self.assertTrue(metadata['cache_hit'])
        self.assertEqual(metadata['channel_mode'], 'standard')
        with patch.object(vocal_timbre, 'feature_frames', return_value=(self.frames, {})) as extract:
            _, metadata = vocal_timbre.cached_features(self.audio, self.notes, self.cache,
                                                       channel_mode='sv-extra')
        self.assertFalse(metadata['cache_hit'])
        self.assertEqual(extract.call_args.kwargs['channel_mode'], 'sv-extra')

    def test_invalid_mode_and_cancelled_analysis_preserve_readable_cache(self):
        with patch.object(vocal_timbre, 'feature_frames', return_value=(self.frames, {})):
            vocal_timbre.cached_features(self.audio, self.notes, self.cache)
        saved = self.cache.read_bytes()
        with self.assertRaises(ValueError):
            vocal_timbre.cached_features(self.audio, self.notes, self.cache, channel_mode='guess')
        with patch.object(vocal_timbre, 'feature_frames', side_effect=InterruptedError('cancelled')):
            with self.assertRaises(InterruptedError):
                vocal_timbre.cached_features(self.audio, self.notes, self.cache, channel_mode='sv-extra')
        self.assertEqual(self.cache.read_bytes(), saved)
        self.assertEqual(list(self.root.glob('*.pending')), [])

    def test_rmvpe_read_only_lookup_and_feature_cache_refresh(self):
        sf.write(self.audio, np.zeros(8000), 8000)
        settings = {'VWA_CAS_CACHE_DIR': str(self.root / 'shared')}
        dio = (self.frames, {'f0_source': 'world_dio'})
        rmvpe = (self.frames, {'f0_source': 'rmvpe'})
        with patch.dict(os.environ, settings), patch.object(vocal_timbre, 'feature_frames', side_effect=[dio, rmvpe]) as extract:
            self.assertIsNone(vocal_analyzer.cached_rmvpe_pitch(self.audio))
            self.assertEqual(vocal_timbre.cached_features(self.audio, self.notes, self.cache)[1]['f0_source'], 'world_dio')
            identity = vocal_analyzer._identity(self.audio, lambda: None)
            target = vocal_analyzer._target(identity, None)
            midi = 60. + np.sin(np.arange(100) / 10)
            pitch = vocal_analyzer.PitchResult(.01, midi, np.ones(100, dtype=bool))
            vocal_analyzer._save_pitch(target, identity, 'fixture model', pitch, lambda: None)
            snapshot = target.read_bytes()
            directory_snapshot = sorted(target.parent.iterdir())
            with patch.object(vocal_analyzer, '_estimate', side_effect=AssertionError('unexpected model run')):
                retrieved = vocal_analyzer.cached_rmvpe_pitch(self.audio)
                self.assertEqual(retrieved.time_step_seconds, .01)
                np.testing.assert_array_equal(retrieved.midi_pitch, midi)
                first = vocal_timbre.cached_features(self.audio, self.notes, self.cache)[1]
                second = vocal_timbre.cached_features(self.audio, self.notes, self.cache)[1]
            self.assertEqual(target.read_bytes(), snapshot)
            self.assertEqual(sorted(target.parent.iterdir()), directory_snapshot)
            self.assertEqual(first['f0_source'], 'rmvpe')
            self.assertFalse(first['cache_hit'])
            self.assertTrue(second['cache_hit'])
            np.testing.assert_array_equal(extract.call_args.kwargs['rmvpe_pitch'].midi_pitch, midi)
            self.assertEqual(extract.call_count, 2)
            sf.write(self.audio, np.full(8000, .1), 8000)
            self.assertIsNone(vocal_analyzer.cached_rmvpe_pitch(self.audio))


import copy


sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from vwa.tuning.tuning_expression_helpers import finalize_expression,finalize_svp,density_settings
from vwa.tuning.vocal_expression import TempoMap,SV_QUARTER,apply_project
from vwa.preparation.workflow import validate_options,export_preferences,request_options


class DensityTests(unittest.TestCase):
    def project(self):
        return {'time':{'tempo':[{'position':0,'bpm':120},{'position':SV_QUARTER,'bpm':83}]},
            'tracks':[{'mainRef':{'blickOffset':SV_QUARTER//3,'database':{'name':'keep'}},
                'mainGroup':{'notes':[{'onset':0,'duration':2*SV_QUARTER,'pitch':60,'lyrics':'hold'}],
                    'parameters':{'tension':{'mode':'linear','points':[0,0.,SV_QUARTER,.15,2*SV_QUARTER,-.1,2000*SV_QUARTER,-.1]},
                        'voicing':{'mode':'linear','points':[0,1.,2*SV_QUARTER,1.]},
                        'pitchDelta':{'mode':'linear','points':[0,-50,SV_QUARTER,30]},
                        'unknown':{'mode':'cubic','points':[0,.3,SV_QUARTER,.6]},
                        'breathiness':{'mode':'linear','points':[]}}},'retakes':{'keep':True}}]}

    def test_linear_function_and_flat_sustain(self):
        obj=self.project();prior=copy.deepcopy(obj)
        report=finalize_expression(obj,mode='dense')
        self.assertEqual(report['status'],'densified')
        params=obj['tracks'][0]['mainGroup']['parameters'];old=prior['tracks'][0]['mainGroup']['parameters']
        for name in ('tension','voicing'):
            x,y=np.array(params[name]['points'][::2]),np.array(params[name]['points'][1::2])
            ox,oy=np.array(old[name]['points'][::2]),np.array(old[name]['points'][1::2])
            self.assertTrue(np.array_equal(np.interp(ox,x,y),oy))
            probes=(x[:-1]+x[1:])/2
            np.testing.assert_allclose(np.interp(probes,x,y),np.interp(probes,ox,oy),rtol=0,atol=1e-15)
            state=report['tracks'][0]['controls'][name]
            self.assertLessEqual(state['max_sampled_gap_ms'],5.00001)
            self.assertLess(state['points_after'],1000) # no ten-minute flat rest padding
        self.assertGreater(len(params['voicing']['points']),100)
        self.assertTrue(all(v==1 for v in params['voicing']['points'][1::2]))
        for name in ('tension','voicing'):params[name]=old[name]
        self.assertEqual(obj,prior)

    def test_original_serialized_bytes_and_idempotence(self):
        obj=self.project()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            path=Path(temp)/'test.svp';raw=json.dumps(obj).encode()+b'\0';path.write_bytes(raw)
            self.assertFalse(finalize_svp(path,mode='original')['changed'])
            self.assertEqual(path.read_bytes(),raw)
            self.assertTrue(finalize_svp(path,mode='dense')['changed'])
            once=path.read_bytes()
            self.assertFalse(finalize_svp(path,mode='dense')['changed'])
            self.assertEqual(path.read_bytes(),once)

    def test_no_silent_nonlinear_or_empty_success(self):
        obj=self.project();obj['tracks'][0]['mainGroup']['parameters']={'tension':{'mode':'cubic','points':[0,0,SV_QUARTER,.1]}}
        before=copy.deepcopy(obj);report=finalize_expression(obj,mode='dense')
        self.assertEqual(report['status'],'partial_unsupported')
        self.assertEqual(report['unsupported_nonlinear_controls'],1)
        self.assertEqual(obj,before)
        obj['tracks'][0]['mainGroup']['parameters']={'tension':{'mode':'linear','points':[]}}
        self.assertEqual(finalize_expression(obj,mode='dense')['status'],'no_curves')

    def test_preference_validation_and_restore(self):
        self.assertEqual(density_settings({}),'editable')
        for mode in ('editable', 'dense', 'original'):
            prefs = export_preferences(validate_options({'expression_density': mode}))
            self.assertEqual(request_options({'export_preferences': prefs})['expression_density'], mode)
        values=validate_options({'expression_density':'original'})
        prefs=export_preferences(values)
        self.assertEqual(prefs['expression_density'],'original')
        self.assertEqual(request_options({'export_preferences':prefs})['expression_density'],'original')
        for bad in ('enabled',None,False,[],{}):
            with self.assertRaises(ValueError):validate_options({'expression_density':bad})

    def test_editable_native_readback(self):
        from vwa.formats.edit_ir import SplineAnchor
        from vwa.tuning.curve_evaluator import evaluate_anchors

        obj = self.project()
        lane = obj['tracks'][0]['mainGroup']['parameters']['tension']
        original = lane['points']
        report = finalize_expression(obj)
        state = report['tracks'][0]['controls']['tension']
        self.assertEqual(lane['mode'], 'cubic')
        self.assertLessEqual(state['max_error'], .012)
        self.assertLessEqual(state['rms_error'], .005)
        points = lane['points']
        anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(zip(points[::2], points[1::2]))]
        grid = np.r_[np.linspace(0, 2*SV_QUARTER, 401), np.linspace(2*SV_QUARTER, original[-2], 100)]
        error = evaluate_anchors(anchors, grid, mode=lane['mode']) - np.interp(grid, original[::2], original[1::2])
        self.assertLessEqual(np.max(abs(error)), .012)
        self.assertLessEqual(np.sqrt(np.mean(error**2)), .005)

    def test_only_svp_signature_depends_on_setting(self):
        from vwa.formats.project_exports import project_signatures
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            root=Path(temp)
            for voice in ('lead','backing'):
                p=root/'midi'/voice/(voice+'.ustx');p.parent.mkdir(parents=True);p.write_text('test')
            options={'language':'zh','project_formats':['svp','ustx','vsqx']}
            dense=project_signatures(root,options)
            original=project_signatures(root,{**options,'expression_density':'original'})
            self.assertNotEqual(dense['svp'],original['svp'])
            self.assertEqual(dense['ustx'],original['ustx'])
            self.assertEqual(dense['vsqx'],original['vsqx'])

    def test_single_knot_is_sampled_on_notes_without_motion(self):
        obj=self.project()
        obj['tracks'][0]['mainGroup']['parameters']={'tension':{'mode':'linear','points':[0,.25]}}
        report=finalize_expression(obj,mode='dense')
        self.assertEqual(report['status'],'densified')
        points=obj['tracks'][0]['mainGroup']['parameters']['tension']['points']
        self.assertGreater(len(points),100)
        self.assertTrue(all(v==.25 for v in points[1::2]))
        self.assertEqual(dict(zip(points[::2],points[1::2]))[0],.25)
        once=copy.deepcopy(obj)
        self.assertEqual(finalize_expression(obj,mode='dense')['added_points'],0)
        self.assertEqual(obj,once)
        obj=self.project();obj['tracks'][0]['mainGroup']['notes']=[]
        obj['tracks'][0]['mainGroup']['parameters']={'tension':{'mode':'linear','points':[0,.25]}}
        self.assertEqual(finalize_expression(obj,mode='dense')['status'],'no_sampling_span')

    def test_finite_source_values_are_not_solver_range_validated(self):
        for curve_mode in ('linear','cubic'):
            obj=self.project()
            obj['tracks'][0]['mainGroup']['parameters']={'tension':{'mode':curve_mode,'points':[0,-2.,SV_QUARTER,2.]}}
            before=copy.deepcopy(obj)
            self.assertEqual(finalize_expression(obj,mode='original')['status'],'preserved_original')
            self.assertEqual(obj,before)
            report=finalize_expression(obj,mode='dense')
            state=report['tracks'][0]['controls']['tension']
            self.assertTrue(state['outside_nominal_solver_range'])
            if curve_mode=='cubic':
                self.assertEqual(report['status'],'partial_unsupported')
                self.assertEqual(obj,before)
            else:
                values=obj['tracks'][0]['mainGroup']['parameters']['tension']['points'][1::2]
                self.assertEqual((min(values),max(values)),(-2.,2.))

    def test_original_mode_does_not_parse_unused_note_durations(self):
        obj=self.project();obj['tracks'][0]['mainGroup']['notes'][0]['duration']=0
        before=copy.deepcopy(obj)
        self.assertEqual(finalize_expression(obj,mode='original')['status'],'preserved_original')
        self.assertEqual(obj,before)

    def test_coupled_loudness_and_boundary_samples_reach_group_local_curve(self):
        obj = self.project()
        obj['tracks'][0]['name'] = 'Lead'
        clock = TempoMap(obj['time']['tempo'])
        offset = obj['tracks'][0]['mainRef']['blickOffset']
        start = clock.to_seconds(offset)
        end = clock.to_seconds(offset + 2 * SV_QUARTER)
        times = [round(t, 6) for t in (start - .05, start - .025, start + .2, end - .2, end + .05, end + .12)]
        measurements = [[t, v] for t, v in zip(times, [0., -.5, 2., -2., -.5, 0.])]
        dynamics = {'status': 'applied', 'points': measurements, 'gain_min_db': -2., 'gain_max_db': 2.}
        timbre = {'parameters': {
            'tension': {'status': 'applied', 'points': [[t, v] for t, v in zip(times, [0., 0., .8, 0., 0., 0.])]},
            'breathiness': {'status': 'applied', 'points': [[t, v] for t, v in zip(times, [0., 0., 0., .7, 0., 0.])]},
        }}
        with (patch('vwa.tuning.vocal_expression.analyze', return_value=dynamics),
              patch('vwa.tuning.vocal_timbre.analyze', return_value=timbre)):
            output, report = apply_project(obj, [{'voice': 'lead', 'path': 'synthetic'}], strength=.6,
                                           timbre=('tension', 'breathiness'), density_mode='dense')
        result = report['tracks'][0]
        self.assertEqual(result['coupling_compensation'],
                         {'applied': True, 'sample_count': 2, 'min_db': -.9, 'max_db': .6})
        loudness = output['tracks'][0]['mainGroup']['parameters']['loudness']['points']
        positions = loudness[::2]
        self.assertLess(positions[0], 0)
        self.assertGreater(positions[-1], 2 * SV_QUARTER)
        expected = [0., -.5, 1.1, -1.4, -.5, 0.]
        np.testing.assert_allclose(np.interp([clock.to_position(t) - offset for t in times],
                                             positions, loudness[1::2]), expected, atol=1e-10)
        self.assertLessEqual(report['expression_density']['tracks'][0]['controls']['loudness']['max_changing_gap_ms'],
                             5.00001)


from vwa.state import song_commands as commands
from vwa.state.project_state import read_project, update_project


class TransactionTests(unittest.TestCase):
    def test_assets_and_replay(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            job = Path(root)
            update_project(job, {'title': 'before'})
            score, output = job / 'a.svp', job / 'b.svp'
            score.write_bytes(b'old')
            args = dict(asset_paths=[score, output])
            checkpoint = commands.create_checkpoint(job, **args)

            def publish(doc):
                score.write_bytes(b'new')
                output.write_bytes(b'copy')
                doc['title'] = 'after'

            commit = dict(action='publish', command_id='unique', mutate_fn=publish, **args)
            row = commands.commit_song_mutation(job, request_payload={'track': 0}, **commit)
            self.assertEqual(row['created_assets'], ['b.svp'])
            with self.assertRaises(commands.CommandIdReuseError):
                commands.commit_song_mutation(job, request_payload={'track': 1}, **commit)
            commands.restore_checkpoint(job, checkpoint['checkpoint_id'])
            self.assertEqual(score.read_bytes(), b'old')
            self.assertFalse(output.exists())
            commands.undo_last_command(job)
            self.assertEqual(score.read_bytes(), b'new')
            self.assertEqual(output.read_bytes(), b'copy')
            self.assertEqual(read_project(job)['title'], 'after')
            commands.undo_last_command(job)
            self.assertEqual(score.read_bytes(), b'old')
            self.assertFalse(output.exists())
            self.assertEqual(read_project(job)['title'], 'before')
            self.assertEqual(len(list((job / 'state/assets').iterdir())), 3)
            commands.undo_last_command(job, undo_previous_undo=True)
            self.assertEqual(score.read_bytes(), b'new')
            self.assertEqual(output.read_bytes(), b'copy')
            commands.undo_last_command(job)
            self.assertEqual(read_project(job)['title'], 'before')

            def fail(doc):
                publish(doc)
                raise RuntimeError('aborted')

            with self.assertRaises(RuntimeError):
                commands.commit_song_mutation(job, action='fail', mutate_fn=fail, **args)
            self.assertEqual(score.read_bytes(), b'old')
            self.assertFalse(output.exists())
            with self.assertRaises(ValueError):
                commands.create_checkpoint(job, asset_paths=['../outside'])


class EditableTests(unittest.TestCase):
    def project(self):
        from vwa.tuning.tuning_clock import SV_QUARTER as q
        return dict(time=dict(tempo=[dict(position=0, bpm=120)]), tracks=[
            dict(name='Lead', mainRef=dict(blickOffset=0), mainGroup=dict(
                notes=[dict(onset=0, duration=q, pitch=60, lyrics='a')],
                parameters=dict(loudness=dict(mode='linear', points=[0, 0, q, 1]))))])

    def test_modes(self):
        from vwa.tuning.tuning_engine import process_project, settings
        from vwa.tuning.tuning_expression_helpers import finalize_expression
        from vwa.tuning.vocal_expression import apply_project
        from unittest.mock import patch
        from copy import deepcopy

        self.assertEqual(settings({'schema_version': 1})['expression_density'], 'dense')
        self.assertEqual(settings({'schema': 1, 'options': {}})['expression_density'], 'dense')
        self.assertEqual(settings({})['expression_density'], 'editable')
        for mode in ('original', 'dense', 'editable'):
            data = self.project()
            out, report = process_project(data, dict(expression_density=mode))
            self.assertEqual(report['expression_density']['mode'], mode)
            if mode == 'original':
                self.assertEqual(out, data)
            with patch('vwa.tuning.vocal_expression.analyze', return_value=dict(
                    status='applied', points=[[0., 0.], [.25, 2.], [.5, 0.]], gain_min_db=0., gain_max_db=2.)):
                out, report = apply_project(data, [dict(voice='lead', path='synthetic')], strength=.6,
                                            density_mode=mode)
            curve = out['tracks'][0]['mainGroup']['parameters']['loudness']
            self.assertEqual(curve['mode'], 'cubic' if mode == 'editable' else 'linear')
            self.assertEqual(len(curve['points']) > 100, mode == 'dense')
            before = deepcopy(out)
            finalize_expression(out, mode=mode)
            self.assertEqual(out, before)

    def test_paint(self):
        from vwa.tuning.tuning_workflow import paint_studio_expression
        receipts = []
        paint_studio_expression(self.project(), 'svp', [
            dict(track=i, channel='loudness', tool='paint', points=[[.1, .1], [.2, .3]])
            for i in (0, 1)], receipts=receipts)
        self.assertEqual([r['status'] for r in receipts], ['applied', 'skipped'])


sys.path[:0] = [str(APP), str(APP / 'src')]

try:
    import numpy as np
except ImportError:  # pragma: no cover - numpy is part of the shipped runtime
    np = None

from vwa.tuning.vocal_expression import _automation_anchors


class LegacyExpressionNumpyAnchorTests(unittest.TestCase):
    @unittest.skipUnless(np is not None, "numpy required")
    def test_numpy_scalar_anchors_normalize(self):
        self.assertEqual(
            _automation_anchors([[np.float64(8.0), 0.0]]),
            [{'seconds': 8.0, 'value': 0.0, 'sample_index': 0}],
        )
        self.assertEqual(_automation_anchors([[8.0, np.float32(0.0)]])[0]['value'], 0.0)

    def test_non_real_or_non_finite_values_still_rejected(self):
        for bad in ([["8.0", 0.0]], [[True, 0.0]], [[float("nan"), 0.0]],
                    [[float("inf"), 0.0]], [[0.0, float("nan")]]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                _automation_anchors(bad)

    def test_duplicate_and_out_of_order_still_rejected(self):
        with self.assertRaises(ValueError):
            _automation_anchors([[1.0, 0.0], [1.0, 0.1]])
        with self.assertRaises(ValueError):
            _automation_anchors([[2.0, 0.0], [1.0, 0.1]])


from vwa.tuning.tuning_expression_helpers import finalize_expression
from vwa.tuning.vocal_expression import TempoMap, automation
from vwa.tuning.vocal_timbre import _SPECTRAL_CUE_SCHEMA, map_features


def _make_frames(duration_s: float = 4.0, hop: float = 0.01, pitch_midi: float = 60.0):
    t = np.arange(0.0, duration_s, hop)
    n = len(t)
    frames = np.zeros((n, 7), dtype=np.float64)
    frames[:, 0] = t
    frames[:, 1] = -8.0   # tilt
    frames[:, 2] = -25.0  # breath
    frames[:, 3] = 0.92   # periodicity
    frames[:, 4] = -18.0  # level dB
    frames[:, 5] = pitch_midi
    frames[:, 6] = 1.0    # voiced
    return t, frames


class MouthOpeningRefactorTests(unittest.TestCase):
    def test_spectral_cue_schema_bumped_to_invalidate_inverted_cache(self):
        self.assertGreaterEqual(_SPECTRAL_CUE_SCHEMA, 2)

    def test_open_positive_polarity_conservative_cap_and_sparse_knots(self):
        t, frames = _make_frames(duration_s=4.0, pitch_midi=60.0)
        intervals = [(0.1, 1.8), (2.0, 3.8)]
        pitches = [60.0, 60.0]
        # Second phrase has clearly wider F1 openness (+12 dB equivalent) than first (-6 dB)
        f1 = np.where(t < 1.9, -6.0, 12.0)
        res = map_features(
            frames, intervals, 1.0, ('mouthOpening',),
            pitches=pitches, preserve_samples=True, f1_ratio=f1,
        )['mouthOpening']
        self.assertEqual(res['status'], 'applied')
        pts = np.asarray(res['points'])
        # Sparse cubic knots even when preserve_samples=True (far fewer than 400 raw frames)
        self.assertLess(len(pts), 80)
        self.assertFalse(res['samples_preserved'])
        # Conservative safe bounds within [-0.24, +0.24]
        self.assertGreaterEqual(float(pts[:, 1].min()), -0.2401)
        self.assertLessEqual(float(pts[:, 1].max()), 0.2401)
        # Positive polarity: second (wider) phrase > first (narrower) phrase
        v1 = float(np.interp(0.95, pts[:, 0], pts[:, 1]))
        v2 = float(np.interp(2.90, pts[:, 0], pts[:, 1]))
        self.assertGreater(v2, v1 + 0.15)

    def test_vowel_conditioning_removes_intrinsic_vowel_difference(self):
        # 4 alternating phrases of /a/ (intrinsic +6) vs /i/ (intrinsic -6),
        # with one expressive belted /a/ at the end (+14 -> +8 above /a/ baseline).
        t, frames = _make_frames(duration_s=8.0, pitch_midi=60.0)
        intervals = [
            (0.2, 0.9), (1.1, 1.8),
            (2.2, 2.9), (3.1, 3.8),
            (4.2, 4.9), (5.1, 5.8),
            (6.2, 6.9), (7.1, 7.8),
        ]
        pitches = [60.0] * 8
        nuclei = ['mandarin:a', 'mandarin:i'] * 4
        f1 = np.zeros(len(t))
        for idx, (a, b) in enumerate(intervals):
            mask = (t >= a) & (t <= b)
            if idx == 6:
                f1[mask] = 14.0  # Expressively wide /a/ (+8 above normal /a/)
            else:
                f1[mask] = 6.0 if (idx % 2 == 0) else -6.0
        res = map_features(
            frames, intervals, 1.0, ('mouthOpening',),
            nuclei=nuclei, pitches=pitches, preserve_samples=True, f1_ratio=f1,
        )['mouthOpening']
        self.assertEqual(res['status'], 'applied')
        self.assertEqual(res['vowel_conditioning']['status'], 'applied')
        pts = np.asarray(res['points'])
        # Normal /a/ vs /i/ in earlier phrases should be heavily flattened near 0,
        # while the expressively wide /a/ in [6.2, 6.9] stands out cleanly positive.
        early_a = np.interp(0.55, pts[:, 0], pts[:, 1])
        early_i = np.interp(1.45, pts[:, 0], pts[:, 1])
        belted_a = np.interp(6.55, pts[:, 0], pts[:, 1])
        self.assertLess(abs(early_a - early_i), 0.12)
        self.assertGreater(belted_a, early_a + 0.08)

    def test_high_f0_damping_prevents_wild_swings_on_high_notes(self):
        t_lo, frames_lo = _make_frames(duration_s=4.0, pitch_midi=60.0)   # C4 = 261.6 Hz
        t_hi, frames_hi = _make_frames(duration_s=4.0, pitch_midi=78.0)   # F#5 = 740.0 Hz
        intervals = [(0.1, 1.2), (1.4, 2.5), (2.7, 3.8)]
        f1 = np.where(t_lo < 1.3, -4.5, np.where(t_lo < 2.6, 0.0, 4.5))
        lo = map_features(frames_lo, intervals, 1.0, ('mouthOpening',), pitches=[60.0, 60.0, 60.0], f1_ratio=f1)['mouthOpening']
        hi = map_features(frames_hi, intervals, 1.0, ('mouthOpening',), pitches=[78.0, 78.0, 78.0], f1_ratio=f1)['mouthOpening']
        lo_span = float(lo['value_max'] - lo['value_min'])
        hi_span = float(hi['value_max'] - hi['value_min'])
        self.assertGreater(lo_span, hi_span * 2.5)

    def test_cubic_mode_is_preserved_by_finalize_expression(self):
        clock = TempoMap([{'position': 0, 'bpm': 120.0}])
        pts = [[0.5, 0.0], [1.0, 0.16], [1.5, -0.08], [2.0, 0.0]]
        curve = automation(pts, clock, 0, mode='cubic')
        self.assertEqual(curve['mode'], 'cubic')
        self.assertEqual(len(curve['points']), 8)
        svp = {
            'version': 204,
            'time': {'tempo': [{'position': 0, 'bpm': 120.0}]},
            'tracks': [{
                'name': 'Lead',
                'mainRef': {'blickOffset': 0, 'isInstrumental': False},
                'mainGroup': {
                    'notes': [{'onset': 0, 'duration': 2822400000, 'pitch': 60, 'lyrics': '啊'}],
                    'parameters': {'mouthOpening': curve},
                },
            }],
        }
        receipt = finalize_expression(svp, mode='dense')
        self.assertEqual(svp['tracks'][0]['mainGroup']['parameters']['mouthOpening']['mode'], 'cubic')
        self.assertEqual(len(svp['tracks'][0]['mainGroup']['parameters']['mouthOpening']['points']), 8)
        self.assertEqual(receipt['tracks'][0]['controls']['mouthOpening']['status'], 'preserved_nonlinear')


if __name__ == '__main__':
    unittest.main()
