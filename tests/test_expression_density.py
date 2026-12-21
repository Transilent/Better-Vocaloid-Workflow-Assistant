"""Sampling settings must preserve the continuous curve and reach real export."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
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


if __name__=='__main__':unittest.main()
