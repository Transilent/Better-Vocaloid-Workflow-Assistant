"""Signal and project regression tests for the offline precision tools."""
from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

from vwa.chorus import chorus_audio as audio
from vwa.chorus.chorus_agent_ops import dispatch_op
from vwa.chorus.chorus_pitch_dsp import render_continuous_pitch
from vwa.chorus.chorus_project import ChorusProject, Edit, Recording
from vwa.chorus.chorus_restoration import plateaus, repair


def no_cancel():
    return None


def tone(rate, freq, duration=1.):
    t = np.arange(round(rate * duration)) / rate
    return (.22 * np.sin(2 * np.pi * freq * t) + .08 * np.sin(4 * np.pi * freq * t)).astype('f')


def hz(x, rate):
    return np.argmax(abs(np.fft.rfft(x * np.hanning(len(x)), n=rate * 4))) * .25


class PrecisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        env = patch.dict('os.environ', VWA_CAS_CACHE_DIR=str(self.folder / 'cache'))
        env.start()
        self.addCleanup(env.stop)
        self.rate = 24000
        self.target = self.folder / 't.vwachorus'

    def record(self, name, x, role='vocal'):
        path = self.folder / (name + '.wav')
        sf.write(path, x, self.rate, subtype='FLOAT')
        return Recording.read(path, role, identity=name)

    def op(self, action, **kwargs):
        return dispatch_op(self.target, action, kwargs)

    def test_cycle_accuracy_isolation_and_multichannel(self):
        for rate in (16000, 44100, 48000, 96000):
            sig = tone(rate, 174)
            x = np.stack([sig, -sig])
            delta = np.zeros(rate)
            a, b = rate // 6, 5 * rate // 6
            delta[a:b] = .6
            out = render_continuous_pitch(x, rate, delta, no_cancel, engine='cycle')
            np.testing.assert_array_equal(out[:, :a], x[:, :a])
            np.testing.assert_array_equal(out[:, b:], x[:, b:])
            np.testing.assert_array_equal(out[0], -out[1])
            self.assertAlmostEqual(hz(out[0, rate // 3:rate * 2 // 3], rate), 174 * 2 ** (.6 / 12), delta=.25)
            unchanged = render_continuous_pitch(x, rate, delta, no_cancel, engine='cycle', f0_hz=delta * 0.)
            np.testing.assert_array_equal(unchanged, x)
            silent = render_continuous_pitch(x * 0, rate, delta, no_cancel, engine='cycle')
            self.assertFalse(np.any(silent))

    def test_split_lock_cache_and_local_render(self):
        rate = self.rate
        main = self.record('v', np.r_[tone(rate, 220), np.zeros(rate), tone(rate, 175)])
        main = replace(main, offset=-.125)
        e = Edit('v', 'pitch', .1, .9, 40.)
        e2 = Edit('v', 'pitch', 2.1, 2.85, -65.)
        gain = Edit('v', 'gain', .05, .68, -1.)
        p = replace(ChorusProject.fresh().add((main,)), pitch_engine='cycle', edits=(e, e2, gain))
        src = audio.render_track(p, main, 'processed')
        split = replace(p, edits=(replace(e, end=.5), replace(e, start=.5, manual=True), e2, gain))
        np.testing.assert_array_equal(src, audio.render_track(split, main, 'processed'))
        with patch('vwa.chorus.chorus_pitch_dsp.render_continuous_pitch', wraps=render_continuous_pitch) as render:
            q = replace(p, edits=(replace(e, value=48.), e2, gain))
            segment = audio.render_region(q, main, 'processed', 1200, 10000)
            self.assertEqual(render.call_count, 1)
        full = audio.render_track(q, main, 'processed')
        np.testing.assert_array_equal(segment, full[4200:13000])
        np.testing.assert_array_equal(src[rate * 2:], full[rate * 2:])
        p.save(self.target)
        self.op('protect_region', track='v', start=.22, end=.33)
        self.op('nudge_pitch', track='v', time=.24, width_ms=40, offset_cents=23.)
        edited = ChorusProject.open(self.target)
        out = audio.render_region(edited, main, 'pitch', 5280, 7920)
        dry = audio.render_region(edited, main, 'original', 5280, 7920)
        np.testing.assert_array_equal(out, dry)

    def test_comp_matches_monitor_and_undo(self):
        rate = self.rate
        lead = tone(rate, 220)
        main = self.record('v', np.stack([lead, lead], axis=1))
        alt = self.record('alt', tone(rate, 330), 'take')
        ChorusProject.fresh().add((main, alt)).save(self.target)
        revision = self.op('status')['revision']
        edit = dict(track='v', take='alt', start=.2, end=.8, source_start=.1, search_ms=0, refine=False)
        self.op('select_take', if_revision=revision, **edit)
        with self.assertRaises(ValueError):
            self.op('select_take', if_revision=revision, **edit)
        def infer(path, *_):
            x = sf.read(path, always_2d=True)[0][:, 0]
            f = hz(x[len(x) // 3:len(x) * 2 // 3], rate)
            return SimpleNamespace(midi_pitch=np.full(100, 69. + 12. * np.log2(f / 440.)), time_step_seconds=.01)
        with patch('vwa.chorus.chorus_agent_ops.infer_pitch', infer):
            row = self.op('inspect_window', track='v', start=.3, end=.7, include_f0=True)
            self.assertAlmostEqual(row['f0_points'][0][1], 64.02, delta=.02)
            report = self.op('measure_rendered', track='v', start=.3, end=.7)
            self.assertAlmostEqual(report['median_midi'], 64.02, delta=.02)
        q = ChorusProject.open(self.target)
        self.assertEqual(q.edits[0].source_start, .1)
        self.assertEqual(hz(audio.render_region(q, main, 'original', 7900, 16900)[:, 0], rate), 330.)
        self.assertEqual(self.op('get_changes')['changes'][-1]['action'], 'select_take')
        self.op('undo')
        self.assertEqual(self.op('status')['revision'], revision)

    def test_search_join_and_ab_preview(self):
        rate = self.rate
        ref = tone(rate, 176)
        ref[:12000] = tone(rate, 221, .5)
        x = self.record('voice', ref)
        y = self.record('match', np.r_[np.zeros(6000), ref, np.zeros(3000)], 'take')
        z = self.record('other', tone(rate, 165, 1.3), 'take')
        project = ChorusProject.fresh().add((x, y, z))
        project.save(self.target)
        proposal = self.op('find_takes', track='voice', start=.1, end=.9)['candidates'][0]
        self.assertEqual(proposal['take'], 'match')
        self.assertAlmostEqual(proposal['seam']['source_start'] - proposal['seam']['start'], .25, delta=1/rate)
        n = self.op('status')['revision']
        ab = self.op('render_ab_matrix', output_dir=str(self.folder), start=.15, end=.85, match_rms_db=-20,
                     candidates=[dict(label='keep', variant='raw'), dict(label='trial', engine='cycle', ops=[
                         dict(action='select_take', **proposal['select']),
                         dict(action='nudge_pitch', track='voice', time=.3, offset_cents=42)])])
        self.assertEqual(n, self.op('status')['revision'])
        self.assertEqual([r['rms_db'] for r in ab['candidates']], [-20., -20.])
        # A rejected spike at the boundary must not leak through two consecutive fades.
        lead = self.record('lead', np.eye(1, rate, rate // 2, dtype='f').ravel())
        edits = tuple(Edit('lead', 'take', a, b, 0., source='match', source_start=a + .25)
                      for a, b in ((.1, .5), (.5, .9)))
        p = replace(ChorusProject.fresh().add((lead, y)), edits=edits)
        out = audio.render_track(p, lead, 'original')[:, 0]
        np.testing.assert_allclose(out[11500:12500], ref[11500:12500], atol=1.e-6)

    def test_no_handles_and_retrieval_after_missing_words(self):
        rate = self.rate
        lead = self.record('a', np.r_[np.zeros(rate), tone(rate, 290), tone(rate, 391)])
        take = self.record('b', np.r_[tone(rate, 212), tone(rate, 290), tone(rate, 391)], 'take')
        p = ChorusProject.fresh().add((lead, take))
        p.save(self.target)
        plan = self.op('find_takes', track='a', start=0., end=1., context_s=2., search_ms=0)['candidates'][0]
        self.assertTrue(plan['seam']['empty_reference'])
        self.assertTrue(plan['review'])
        self.assertEqual(plan['take'], 'b')
        self.op('select_take', **plan['select'])
        self.assertAlmostEqual(self.op('get_changes')['changes'][-1]['end'], 1.)
        backing = self.record('c', np.ones(2 * rate, dtype='f') * .8)
        isolated = self.record('d', tone(rate, 275), 'take')
        edits = tuple(Edit('c', 'take', i, i + 1, 0., source='d', source_start=0.) for i in (0, 1))
        song = replace(ChorusProject.fresh().add((backing, isolated)), edits=edits)
        out = audio.render_track(song, backing, 'original')
        self.assertLess(np.max(abs(out[rate-300:rate+300])), .32)
        self.assertEqual(out[rate, 0], 0.)

    def test_loudness_normalization_and_mapped_edits(self):
        main = self.record('v', tone(self.rate, 235))
        track = replace(main, offset=.5)
        p = replace(ChorusProject.fresh().add((track,)), pitch_engine='cycle',
                    edits=(Edit('v', 'timing', .72, 1.4, .05),))
        p.save(self.target)
        self.assertAlmostEqual(self.op('nudge_pitch', track='v', time=1., offset_cents=-24)['center'], .45)
        self.op('repair_region', track='v', start=.85, end=.9, kind='depop')
        loaded = ChorusProject.open(self.target)
        self.assertAlmostEqual(loaded.edits_for('v', 'repair')[0].start, .80)
        result = self.op('render_ab_matrix', start=.6, end=1.42, output_dir=str(self.folder), match_lufs=-20,
                         candidates=[dict(variant='original'), dict(variant='processed')])
        from vwa.mixdown.mixdown_metering import StreamingMeter
        for row in result['candidates']:
            meter = StreamingMeter(self.rate, channels=2, measure_peak=False)
            meter.observe(sf.read(row['file'], dtype='float32')[0], 0)
            self.assertAlmostEqual(meter.report()['integrated_lufs'], -20., delta=.01)

    def test_source_repairs_below_full_scale(self):
        rate = self.rate
        orig = tone(rate, 520)
        x = np.clip(orig, -.22, .22)
        previous = x.copy()
        self.assertTrue(plateaus(x).any())
        repair(x[:, None], rate, [Edit('v', 'repair', .22, .76, 1., basis='declip')], 0, no_cancel)
        self.assertLess(np.linalg.norm(orig - x), np.linalg.norm(orig - previous))
        np.testing.assert_array_equal(x[:5000], previous[:5000])
        z = orig.copy()
        z[9000] = 1.
        repair(z[:, None], rate, [Edit('v', 'repair', 9000/rate, 9001/rate, 1., basis='declick')], 0, no_cancel)
        self.assertAlmostEqual(float(z[9000]), float(orig[9000]), delta=.01)
        low = tone(rate, 42)
        copy = low.copy()
        repair(copy[:, None], rate, [Edit('v', 'repair', .1, .8, .95, basis='depop')], 0, no_cancel)
        self.assertLess(np.std(copy[8000:12000]), .16 * np.std(low[8000:12000]))

    def test_p0_p1_regressions_metadata_dither_restore_and_cycles(self):
        from vwa.chorus.chorus_comp import rank_takes
        from vwa.chorus.chorus_cycles import suitable
        rate = self.rate
        # 1. analysis_recording must preserve score_octave, muted, phrase_reference_only
        main = replace(self.record('v', tone(rate, 165)),
                       score_lane='0', score_octave=-12, muted=True, phrase_reference_only=True)
        alt = self.record('alt', tone(rate, 165), 'take')
        proj = replace(ChorusProject.fresh().add((main, alt)),
                       edits=(Edit('v', 'repair', .1, .6, .95, basis='depop'),))
        eff = audio.effective_recording(proj, main)
        self.assertEqual(eff.score_octave, -12)
        self.assertTrue(eff.muted)
        self.assertTrue(eff.phrase_reference_only)
        # 2. rank_takes with quiet dithered silent reference + context must not raise IndexError
        rng = np.random.default_rng(7)
        ref = (rng.standard_normal((round(rate * .5), 1)) * 1e-7).astype('f')
        ctx = np.vstack([ref, tone(rate, 220, 1.0)[:, None]])
        lib_take = self.record('lib', np.r_[np.zeros(rate // 2, dtype='f'), tone(rate, 220, 1.5), np.zeros(rate // 2, dtype='f')], 'take')
        hits = rank_takes(ref, rate, (lib_take,), no_cancel, 2, context=ctx)
        self.assertTrue(hits)
        self.assertIsNotNone(hits[0]['context_similarity'])
        # 3. cycle suitable() caps sustained shifts at 2.0 st / transient peaks at 2.5 st
        self.assertTrue(suitable(np.full(1000, 1.9)))
        self.assertFalse(suitable(np.full(1000, 2.6)))
        # 4. checkpoint restore must push current state to .history so it is undoable
        proj.save(self.target)
        self.op('checkpoint', label='base')
        rev_before = self.op('set_pitch_engine', engine='cycle')['revision']
        self.op('restore', label='base')
        self.assertEqual(ChorusProject.open(self.target).pitch_engine, 'auto')
        self.op('undo')
        self.assertEqual(self.op('status')['revision'], rev_before)


if __name__ == '__main__':
    unittest.main()
