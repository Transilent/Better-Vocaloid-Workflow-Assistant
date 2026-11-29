"""Portable mixing plans preserve bindings and default to a limited scope."""
import copy
from pathlib import Path
import sys
import unittest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'src'))
from vwa.mixdown.mixdown_preset_documents import make_document, plan_application
from vwa.state.preset_store import builtin_documents, example_documents
from vwa.tuning.preset_documents import PresetError


def snapshot():
    payload = copy.deepcopy(builtin_documents()[0]['payload'])
    payload.pop('track_template')
    payload['width'] = .67
    payload['eq_enabled'] = False
    return {'processing': payload, 'tracks': [
        {'pan': -.31, 'reverb_send': .23}, {'pan': .42, 'reverb_send': .71}]}


class MixingPlans(unittest.TestCase):
    def test_saved_track_effects_roundtrip_and_old_presets_keep_overrides(self):
        from vwa.mixdown.mixdown_handoff_service import build_saved_preset_document
        from vwa.mixdown.mixdown_workspace_state import MixdownWorkspaceState

        source = MixdownWorkspaceState()
        source.set_track_effect('instrumental', 'wet', .23)
        source.set_track_effect('vocal-1', 'compression', True)
        source.set_track_effect('vocal-1', 'threshold', -22.)
        source.set_track('vocal-1', 'deess_enabled', True)
        source.set_track_band('vocal-1', 2, {'gain_db': 3.})
        document = build_saved_preset_document(source.preset_state(), 'Voice', include_width=False)
        target = MixdownWorkspaceState()
        plan = plan_application(document, target.preset_state(), include_tracks=True)
        target.write_preset_state(plan['after'])
        self.assertEqual(target.preset_state()['tracks'], source.preset_state()['tracks'])
        self.assertEqual(target.preset_state()['backing_fx'], source.preset_state()['backing_fx'])
        old = plan_application(builtin_documents()[0], target.preset_state())
        self.assertEqual(old['after']['tracks'], target.preset_state()['tracks'])

    def test_save_appends_identity_and_retains_bypassed_values(self):
        payload = snapshot()['processing']
        first = make_document(payload, 'My mix')
        second = make_document(payload, 'My mix')
        self.assertNotEqual(first['id'], second['id'])
        self.assertNotIn('width', first['payload'])
        self.assertFalse(first['payload']['eq_enabled'])
        self.assertEqual(first['payload']['eq_bands'], payload['eq_bands'])
        self.assertIn('width', make_document(payload, 'Wide', include_width=True)['payload'])
        with self.assertRaises(PresetError):
            make_document(dict(payload, source_path='private.wav'), 'Bad')

    def test_default_scope_keeps_width_and_every_track_and_does_not_mutate(self):
        before = snapshot()
        original = copy.deepcopy(before)
        plan = plan_application(builtin_documents()[4], before)
        self.assertEqual(before, original)
        self.assertEqual(plan['after']['tracks'], before['tracks'])
        self.assertEqual(plan['after']['processing']['width'], .67)
        self.assertFalse(plan['include_width'])
        self.assertFalse(plan['include_tracks'])
        self.assertTrue(plan['changes'])

    def test_explicit_scope_and_actual_gui_precision(self):
        doc = builtin_documents()[4]
        doc['payload'].update(width=1.234, compression_strength=.336,
                              reverb_mix=.215, reverb_predelay_ms=23.8)
        plan = plan_application(doc, snapshot(), sample_rate=16000,
                                include_width=True, include_tracks=True)
        payload = plan['after']['processing']
        self.assertEqual(payload['width'], 1.23)
        self.assertEqual(payload['compression_strength'], .34)
        self.assertEqual(payload['reverb_mix'], .22)
        self.assertEqual(payload['reverb_predelay_ms'], 24)
        self.assertLessEqual(max(b['freq_hz'] for b in payload['eq_bands']), 8000)
        self.assertNotEqual(plan['after']['tracks'], snapshot()['tracks'])
        self.assertTrue(plan['adjusted'])

    def test_refuse_unsupported_types_capabilities_and_scope(self):
        for doc in (example_documents()[0], example_documents()[2], example_documents()[3]):
            with self.assertRaises(PresetError):
                plan_application(doc, snapshot())
        doc = builtin_documents()[0]
        doc['requires']['capabilities'].append('mix.future_processor')
        with self.assertRaises(PresetError) as caught:
            plan_application(doc, snapshot())
        self.assertEqual(caught.exception.code, 'unsupported_capability')
        doc = make_document(snapshot()['processing'], 'No width')
        with self.assertRaises(PresetError):
            plan_application(doc, snapshot(), include_width=True)

    def test_deesser_is_opt_in_per_vocal_and_legacy_presets_keep_local_controls(self):
        before = snapshot()
        before['tracks'][0].update(deess_enabled=False, deess_strength=.45)
        before['tracks'][1].update(deess_enabled=True, deess_strength=.61)
        doc = make_document(dict(before['processing'], vocal_deess=[
            {'enabled': True, 'strength': .53},
        ]), 'De-ess')
        self.assertIn('mix.deess', doc['requires']['capabilities'])
        default = plan_application(doc, before)
        self.assertEqual(default['after']['tracks'], before['tracks'])
        applied = plan_application(doc, before, include_tracks=True)['after']['tracks']
        self.assertEqual(applied[0], dict(before['tracks'][0], deess_enabled=True, deess_strength=.53))
        self.assertEqual(applied[1], before['tracks'][1])
        legacy = plan_application(builtin_documents()[4], before, include_tracks=True)['after']['tracks']
        self.assertEqual(legacy[1]['deess_strength'], .61)
        self.assertTrue(legacy[1]['deess_enabled'])


if __name__ == '__main__':
    unittest.main()
