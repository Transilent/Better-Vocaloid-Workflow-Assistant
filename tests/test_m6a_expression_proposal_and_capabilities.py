"""Isolated reference proposal, native mapping and export receipt checks."""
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
