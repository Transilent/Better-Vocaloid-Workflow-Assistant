"""Measured dynamics, timeline conversion and real SVP export/cache integration."""
import unittest
import json
import math
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
import numpy as np
import soundfile as sf
from vwa.analysis import vocal_analyzer
from vwa.tuning.vocal_expression import analyze, apply_svp, energy_frames, settings, simplify, TempoMap, SV_QUARTER
from vwa.tuning.vocal_expression import _automation_anchors


def raises(exception, function, *args, **kwargs):
    try:
        function(*args, **kwargs)
    except exception:
        return
    raise AssertionError(f'Expected {exception.__name__}')


def value_at(report, seconds):
    points = np.asarray(report['points'])
    return float(np.interp(seconds, points[:, 0], points[:, 1]))


class VocalExpressionTests(unittest.TestCase):
    def test_quiet_backing_copy_does_not_double_a_lead_inhalation(self):
        from vwa.tuning.vocal_expression import apply_project
        from scipy.signal import butter, sosfiltfilt

        rate = 24000
        clock = TempoMap([{'position': 0, 'bpm': 120}])
        t = np.arange(rate * 4) / rate
        noise = sosfiltfilt(butter(6, [1200, 4400], fs=rate, btype='bandpass', output='sos'),
                            np.random.default_rng(11).standard_normal(len(t)))
        data = {'version': 135, 'time': {'tempo': [{'position': 0, 'bpm': 120}]}, 'tracks': []}
        sources = []
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            for voice in ('backing', 'lead'):
                signal = np.zeros_like(t)
                notes = []
                for onset in (1., 3.):
                    mask = (t >= onset) & (t < onset + .5)
                    signal[mask] = .2 * np.sin(2 * np.pi * 220 * t[mask])
                    notes.append(dict(onset=clock.to_position(onset), duration=SV_QUARTER, pitch=64, lyrics='a'))
                    if onset == 1. or voice == 'backing':
                        mask = (t >= onset - .45) & (t < onset - .12)
                        gain = .008 if voice == 'backing' and onset == 1. else .05
                        signal[mask] = gain * noise[mask] * np.hanning(mask.sum())
                path = Path(temp) / (voice + '.wav')
                sf.write(path, signal, rate)
                sources.append(dict(voice=voice, path=path))
                data['tracks'].append(dict(name=voice, mainGroup=dict(notes=notes, parameters={})))
            output, report = apply_project(data, sources, dynamics=False, auto_breath=True)
            self.assertEqual([len(row['inserted_breath_notes']) for row in report['tracks']], [1, 1])
            self.assertEqual([n['lyrics'] for n in output['tracks'][0]['mainGroup']['notes']], ['a', 'br', 'a'])
            self.assertEqual([n['lyrics'] for n in output['tracks'][1]['mainGroup']['notes']], ['br', 'a', 'a'])

    def test_breath_group_offset_and_existing_breath(self):
        from vwa.tuning.vocal_expression import insert_svp_breath_notes
        clock = TempoMap([{'position': 0, 'bpm': 120}])
        notes = [{'onset': SV_QUARTER, 'duration': SV_QUARTER, 'lyrics': 'a', 'pitch': 67}]
        events = [{'start': .3, 'end': .48}, {'start': .6, 'end': .85}]
        result = insert_svp_breath_notes(notes, events, clock, offset=SV_QUARTER)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0], {'onset': clock.to_position(.1), 'duration': clock.to_position(.25),
                                     'lyrics': 'br', 'pitch': 67})
        self.assertEqual(insert_svp_breath_notes(result, events, clock, offset=SV_QUARTER), result)
        self.assertEqual(result[1:], notes)

    def test_nus_phrase_gaps_when_fixture_available(self):
        from vwa.tuning.vocal_expression import detect_breaths
        folder = APP.parents[1] / 'work/fixtures/harness-e2e/en_lead/fallback_nus48e'
        path = folder / 'NUS48E_ADIZ_sing_01_63.6s.wav'
        if not path.is_file():
            self.skipTest('Optional NUS48E recording unavailable')
        rows = (folder / 'ADIZ_sing_01.txt').read_text(encoding='utf-8').splitlines()
        spans = [(float(a), float(b)) for a, b, label in map(str.split, rows) if label != 'sil']
        events = detect_breaths(path, spans)
        self.assertTrue(any(33.11 < event['start'] < event['end'] < 33.68 for event in events), events)
        self.assertFalse(any(a < event['end'] and b > event['start'] for event in events for a, b in spans))

    def test_measured_dynamics_timeline_mapping_and_svp_cache(self):
        assert settings({}) == (False, .6)
        for strength in (True, float('nan'), float('inf'), -.1, 1.1, '0.6'):
            raises(ValueError, settings, {'dynamics_strength': strength})
        raises(ValueError, settings, {'reference_dynamics': 'true'})
        # Regression: measured SVP automation anchors can contain numpy scalars (legacy reference
        # expression path rounds np.float64 values); they must normalize, not raise.
        assert _automation_anchors([[np.float64(8.0), 0.0]])[0] == {'seconds': 8.0, 'value': 0.0, 'sample_index': 0}
        assert _automation_anchors([[8.0, np.float32(0.0)]])[0]['value'] == 0.0
        raises(ValueError, _automation_anchors, [['8.0', 0.0]])
        raises(ValueError, _automation_anchors, [[True, 0.0]])
        raises(ValueError, _automation_anchors, [[float('nan'), 0.0]])
        clock = TempoMap([{'position': 0, 'bpm': 120}, {'position': 4 * SV_QUARTER, 'bpm': 60}])
        assert clock.to_seconds(4 * SV_QUARTER) == 2
        assert clock.to_seconds(6 * SV_QUARTER) == 4
        for seconds in np.linspace(0, 12, 125):
            assert abs(clock.to_seconds(clock.to_position(float(seconds))) - seconds) < 1e-8
        for tempos in ([], [{'position': 1, 'bpm': 120}], [{'position': 0, 'bpm': 0}],
                       [{'position': 0, 'bpm': 120}, {'position': 0, 'bpm': 60}]):
            raises(ValueError, TempoMap, tempos)

        phone_times = np.arange(160) * .01
        vowels_db = np.where(phone_times < .75, -29., -20.)
        bursty_db = vowels_db.copy()
        bursty_db[11:91] = -4.
        burst = [{'start': .10, 'end': .92, 'phone': 's', 'kind': 'unvoiced_consonant'}]
        phoneme_meta = {'hop_seconds': .01, 'duration_seconds': 1.6}
        with patch('vwa.tuning.vocal_expression.perceptual_loudness_frames',
                   return_value=(phone_times, bursty_db, phoneme_meta)):
            untreated = analyze('unused.wav', [(0., 1.6)])
            treated = analyze('unused.wav', [(0., 1.6)], phonemes=burst)
        assert untreated['baseline_db'] > -20.
        assert treated['baseline_db'] == -20. and value_at(treated, .5) == 0.
        assert treated['phoneme_purification'] == {'applied': True, 'unvoiced_seconds': .80, 'consonant_count': 1}

        short_burst = [{'start': .48, 'end': .58, 'phone': 'f'}]
        bursty_db = vowels_db.copy()
        bursty_db[49:57] = -4.
        with patch('vwa.tuning.vocal_expression.perceptual_loudness_frames',
                   return_value=(phone_times, bursty_db, phoneme_meta)):
            bridged = analyze('unused.wav', [(0., 1.6)], phonemes=short_burst)
        assert abs(value_at(bridged, .53) - value_at(bridged, .45)) < .001

        with tempfile.TemporaryDirectory(dir=APP, prefix='reference-dynamics-', ignore_cleanup_errors=True) as folder:
            job = Path(folder)
            rate = 44100
            times = np.arange(rate * 12) / rate
            amplitude_db = np.full(len(times), -120.)
            for start, end, low, high in [(1., 4., -23., -11.), (4.5, 7., -16., -20.), (9., 11., -13., -29.)]:
                selected = (times >= start) & (times < end)
                amplitude_db[selected] = np.linspace(low, high, selected.sum())
            wave = (10 ** (amplitude_db / 20) * np.sin(times * 2 * np.pi * 220)).astype('float32')
            source = job / '参考人声.wav'
            sf.write(source, wave, rate, subtype='FLOAT')
            intervals = [(1., 4.), (4.5, 7.), (9., 11.)]
            result = analyze(source, intervals)
            assert result['status'] == 'applied' and result['reliable_fraction'] > .95
            assert result['point_count'] < result['frames_analyzed'] / 4, result['point_count']
            assert value_at(result, 3.5) - value_at(result, 1.5) > 4
            assert value_at(result, 9.5) - value_at(result, 10.7) > 4
            assert abs(value_at(result, 8.)) < .001, 'No neutral reset in the phrase gap'
            assert -.001 <= result['points'][0][0] < 1
            assert -.001 <= result['points'][-1][1] <= .001
            assert all(a[0] < b[0] for a, b in zip(result['points'], result['points'][1:]))
            assert min(row[1] for row in result['points']) >= -7.201
            assert max(row[1] for row in result['points']) <= 3.601

            # Gain and DC offsets must not turn into a different expression envelope;
            # averaging opposite-polarity channels must not erase a valid vocal.
            stereo = job / 'anti-phase.wav'
            sf.write(stereo, np.column_stack([wave * 3 + .02, -wave * 3 - .04]), rate, subtype='FLOAT')
            other = analyze(stereo, intervals)
            assert other['status'] == 'applied'
            assert abs(other['baseline_db'] - result['baseline_db'] - 20 * math.log10(3)) < .01
            for seconds in np.linspace(1.2, 10.8, 70):
                assert abs(value_at(result, seconds) - value_at(other, seconds)) < .02

            # Check the streaming batch boundary against independent sample-domain RMS.
            frame_times, db, info = energy_frames(source)
            half = round(rate * .06 / 2)
            for seconds in (1.5, 6., 9.94, 9.98, 10., 10.02, 10.08):
                index = int(np.argmin(abs(frame_times - seconds)))
                center = round(frame_times[index] * rate)
                samples = wave[max(0, center - half):min(len(wave), center + half + 1)].astype('float64')
                expected = 10 * np.log10(np.mean((samples - samples.mean()) ** 2))
                assert abs(expected - db[index]) < 1e-6, (seconds, expected, db[index])

            pure = job / 'constant.wav'
            sf.write(pure, .2 * np.sin(times * 2 * np.pi * 220), rate, subtype='FLOAT')
            assert analyze(pure, intervals)['reason'] == 'constant_level'
            silent = job / 'silent.wav'
            sf.write(silent, np.zeros(rate), rate)
            assert analyze(silent, [(0, 1)])['reason'] == 'insufficient_signal'
            assert analyze(silent, [(2, 3)])['reason'] == 'notes_outside_audio'
            with patch('vwa.tuning.vocal_expression.perceptual_loudness_frames', side_effect=AssertionError('Disabled analysis ran')):
                assert analyze(source, [])['reason'] == 'no_notes'
                assert analyze(source, intervals, 0)['reason'] == 'zero_strength'
            invalid = job / 'invalid.wav'
            bad = np.zeros(rate, dtype='float32'); bad[123] = float('nan')
            sf.write(invalid, bad, rate, subtype='FLOAT')
            raises(ValueError, analyze, invalid, [(0, 1)])
            raises(InterruptedError, energy_frames, source, lambda: (_ for _ in ()).throw(InterruptedError()))
            dense = [(float(t), float(np.sin(t) + .05 * np.sin(t * 30))) for t in np.linspace(0, 4, 500)]
            reduced = np.asarray(simplify(dense))
            error = abs(np.asarray(dense)[:, 1] - np.interp(np.asarray(dense)[:, 0], reduced[:, 0], reduced[:, 1]))
            assert error.max() <= .120001 and len(reduced) < len(dense) / 10

            # The two BS.1770 stages agree with the published 48 kHz coefficients.
            np.testing.assert_allclose(vocal_analyzer._k_weighting(48000), [
                [1.53512485958697, -2.69169618940638, 1.19839281085285, 1., -1.69065929318241, .73248077421585],
                [1., -2., 1., 1., -1.99004745483398, .99007225036621],
            ], atol=1e-13, rtol=0.)
            acoustic_time = np.arange(3 * rate) / rate
            presence = np.sin(2 * np.pi * 2800 * acoustic_time)
            amplitude = np.clip((acoustic_time - .9) / .55, 0, 1) * np.clip((2.11 - acoustic_time) / .24, 0, 1)
            dry_signal = .16 * presence * amplitude * (acoustic_time >= .955)
            rumble = .04 * np.sin(2 * np.pi * 40 * acoustic_time)
            for name, pcm in [('presence', .04 * presence), ('rumble', rumble), ('dry', dry_signal),
                              ('dry-with-rumble', dry_signal + rumble)]:
                sf.write(job / (name + '.wav'), pcm, rate, subtype='FLOAT')
            _, high_db, meta = vocal_analyzer.perceptual_loudness_frames(job / 'presence.wav')
            _, low_db, _ = vocal_analyzer.perceptual_loudness_frames(job / 'rumble.wav')
            assert meta['hop_seconds'] == .01 and meta['window_seconds'] == .03
            assert np.median(high_db[50:250] - low_db[50:250]) > 9.
            dry_report = analyze(job / 'dry.wav', [(1., 2.)], preserve_samples=True)
            rumble_report = analyze(job / 'dry-with-rumble.wav', [(1., 2.)])
            assert value_at(rumble_report, 1.6) - value_at(rumble_report, 1.15) > 4.
            assert abs(value_at(rumble_report, 1.6) - value_at(dry_report, 1.6)) < .5
            assert dry_report['boundary_extension_seconds'] >= .10
            assert abs(value_at(dry_report, .98)) > .2 and abs(value_at(dry_report, 2.07)) > .2
            assert value_at(dry_report, .95) == value_at(dry_report, 2.12) == 0.

            # Adjacent written notes bound the tails even if only one note is audible.
            dense_time, levels, meta = vocal_analyzer.perceptual_loudness_frames(job / 'dry.wav')
            scored = [(1., 2.), (2.06, 2.12)]
            _, support, anchors = vocal_analyzer.expression_boundaries(dense_time, levels, scored, -85., .01,
                                                                        accepted=scored[:1])
            assert not support[dense_time >= 2.03].any()
            assert any(abs(edge - 2.03) < 1e-9 for edge in anchors)
            rebound = np.full(len(dense_time), -20.)
            rebound[(dense_time >= 2.) & (dense_time < 2.04)] = -34.
            _, support, _ = vocal_analyzer.expression_boundaries(dense_time, rebound, scored[:1], -85., .01)
            assert support[np.argmin(abs(dense_time - 2.01))] > 0.
            assert not support[dense_time >= 2.04].any()

            # The side channel supplies a late diffuse noise floor for feature extraction.
            from scipy.signal import fftconvolve
            rng = np.random.default_rng(463)
            decay_time = np.arange(rate // 3) / rate
            decay = .025 * np.exp(-10 * decay_time) * (decay_time > .035)
            reverb = [fftconvolve(dry_signal, decay * rng.normal(size=len(decay)))[:len(dry_signal)] for _ in range(2)]
            wet_pcm = np.column_stack([dry_signal + channel for channel in reverb])
            wet_path = job / 'wet.wav'
            sf.write(wet_path, wet_pcm, rate, subtype='FLOAT')
            original_wet = wet_path.read_bytes()
            wet_time, wet_db, wet_meta = vocal_analyzer.perceptual_loudness_frames(wet_path)
            with patch.object(vocal_analyzer, 'expression_signal', return_value=(wet_pcm, wet_meta['side_mid_db'], False)):
                _, bypassed_db, _ = vocal_analyzer.perceptual_loudness_frames(wet_path)
            tail = (wet_time > 2.15) & (wet_time < 2.23)
            assert wet_meta['side_mid_db'] > -14. and wet_meta['dereverb_bypass_applied']
            assert np.median(bypassed_db[tail] - wet_db[tail]) > 5.
            assert not dry_report['dereverb_bypass_applied']
            assert wet_path.read_bytes() == original_wet

            # A group offset and a tempo change must still sample the original audio at
            # its absolute timestamps, while writing group-local control positions.
            offset = SV_QUARTER
            test_svp = {'time': {'tempo': [{'position': 0, 'bpm': 120}, {'position': 4 * SV_QUARTER, 'bpm': 60}]},
                'tracks': [{'name': 'Lead', 'mainRef': {'blickOffset': offset},
                            'mainGroup': {'notes': [{'onset': SV_QUARTER, 'duration': 4 * SV_QUARTER}], 'parameters': {}}}]}
            svp = job / 'offset.svp'
            svp.write_bytes(json.dumps(test_svp).encode() + b'\x00')
            mapped = apply_svp(svp, [{'voice': 'lead', 'path': source}], density_mode='dense')
            assert mapped['tracks'][0]['samples_preserved']
            data = json.loads(svp.read_bytes().removesuffix(b'\x00'))
            points = np.asarray(data['tracks'][0]['mainGroup']['parameters']['loudness']['points']).reshape(-1, 2)
            for second in (1.4, 1.8, 2., 2.4, 2.8):
                actual = np.interp(clock.to_position(second) - offset, points[:, 0], points[:, 1])
                assert abs(actual - value_at(mapped['tracks'][0], second)) < .13
            assert svp.read_bytes().endswith(b'\x00')
            original = svp.read_bytes()
            raises(InterruptedError, apply_svp, svp, [{'voice': 'lead', 'path': source}], .6,
                   lambda: (_ for _ in ()).throw(InterruptedError()))
            assert svp.read_bytes() == original

            from vwa.app.v2m_runtime import configure
            configure(os.environ.get('VWA_TEST_V2M_ROOT', APP / 'dependencies/vocal2midi2'))
            from inference.API.ustx_api import save_ustx
            from inference.API.rmvpe_api import RmvpeResult
            from vwa.formats.project_exports import export_job, outputs_intact
            from vwa.app.common import load_config
            (job / 'audio').mkdir()
            sf.write(job / 'audio/lead.wav', wave, rate, subtype='FLOAT')
            sf.write(job / 'audio/backing.wav', np.zeros_like(wave), rate, subtype='FLOAT')
            sf.write(job / 'audio/instrumental.wav', wave * .2, rate, subtype='FLOAT')
            notes = [SimpleNamespace(onset=a, offset=b, pitch=60 + i, lyric=lyric)
                     for i, ((a, b), lyric) in enumerate(zip(intervals, ['你', '好', '呀']))]
            midi = job / 'midi/lead'; midi.mkdir(parents=True)
            pitch = np.zeros(1200, dtype='float32')
            for i, (start, end) in enumerate(intervals):
                left, right = round(start * 100), round(end * 100)
                pitch[left:right] = 60 + i + .2 * np.sin(np.arange(right - left) * .3)
            save_ustx(notes, midi / 'lead.ustx', tempo=120, rmvpe_result=RmvpeResult(.01, pitch, pitch > 0))
            (job / 'midi/backing').mkdir()
            save_ustx([], job / 'midi/backing/backing.ustx', tempo=120)
            request = {'voice_mode': 'dual', 'language': 'zh', 'project_formats': ['ustx', 'vsqx', 'svp'],
                       'audio_formats': ['wav'], 'export_pitch': True, 'tools': load_config(False)}
            _baseline = export_job(job, request)
            plain = json.loads((job / 'exports/voices.svp').read_bytes().removesuffix(b'\x00'))
            native_stamps = {file: file.stat().st_mtime_ns for file in (job / 'midi').rglob('*.ustx')}
            other_stamps = {fmt: (job / f'exports/voices.{fmt}').stat().st_mtime_ns for fmt in ('ustx', 'vsqx')}
            request.update(reference_dynamics=True, dynamics_strength=.6)
            assert not outputs_intact(job, request)
            enriched = export_job(job, request)
            svp_result = enriched['projects']['outputs'][-1]
            expression = svp_result['reference_dynamics']
            assert [(row['voice'], row['status']) for row in expression['tracks']] == [('lead', 'applied')]
            assert svp_result['tuning_transaction']['skipped_empty_tracks'] == [1]
            data = json.loads((job / 'exports/voices.svp').read_bytes().removesuffix(b'\x00'))
            for old, new in zip(plain['tracks'], data['tracks']):
                assert old['mainGroup']['parameters'].get('pitchDelta') == new['mainGroup']['parameters'].get('pitchDelta')
                assert [{key: val for key, val in note.items() if key != 'uuid'} for note in old['mainGroup']['notes']] == [
                       {key: val for key, val in note.items() if key != 'uuid'} for note in new['mainGroup']['notes']]
            assert data['tracks'][0]['mainGroup']['parameters']['loudness']['points']
            assert not data['tracks'][1]['mainGroup']['parameters']['loudness']['points']
            assert any(track['mainRef'].get('isInstrumental') for track in data['tracks'])
            assert all((job / f'exports/voices.{fmt}').stat().st_mtime_ns == stamp for fmt, stamp in other_stamps.items())
            assert outputs_intact(job, request)
            stamp = (job / 'exports/voices.svp').stat().st_mtime_ns
            with patch('vwa.formats.project_exports.library', side_effect=AssertionError('Intact expression export recomputed')):
                export_job(job, request)
            assert (job / 'exports/voices.svp').stat().st_mtime_ns == stamp
            request['dynamics_strength'] = .3
            assert not outputs_intact(job, request)
            softer = export_job(job, request)['projects']['outputs'][-1]['reference_dynamics']['tracks'][0]
            assert abs(value_at(softer, 3.5) / value_at(expression['tracks'][0], 3.5) - .5) < .03
            # Disabling reference dynamics removes generated Loudness while retaining F0.
            request['reference_dynamics'] = False
            export_job(job, request)
            restored = json.loads((job / 'exports/voices.svp').read_bytes().removesuffix(b'\x00'))
            assert not restored['tracks'][0]['mainGroup']['parameters']['loudness']['points']
            assert restored['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points']
            assert all(file.stat().st_mtime_ns == modified for file, modified in native_stamps.items())
            assert all((job / f'exports/voices.{fmt}').stat().st_mtime_ns == modified for fmt, modified in other_stamps.items())
            # Exporting dynamics with pitch disabled must not restore any pitch presets.
            request.update(reference_dynamics=True, export_pitch=False, dynamics_strength=.6)
            export_job(job, request)
            no_pitch = json.loads((job / 'exports/voices.svp').read_bytes().removesuffix(b'\x00'))
            parameters = no_pitch['tracks'][0]['mainGroup']['parameters']
            assert 'pitchDelta' not in parameters and 'vibratoEnv' not in parameters
            assert parameters['loudness']['points']
            before = (job / 'exports/voices.svp').stat().st_mtime_ns
            # A changed reference audio invalidates the expression output even when the
            # native score is identical. An absolute gain shift remains expression-neutral.
            sf.write(job / 'audio/lead.wav', wave * .5, rate, subtype='FLOAT')
            assert not outputs_intact(job, request)
            export_job(job, request)
            assert (job / 'exports/voices.svp').stat().st_mtime_ns != before
            assert outputs_intact(job, request)
            from vwa.preparation.pipeline import create_job
            raises(ValueError, create_job, local_music=source, reference_dynamics=True, remember=False)
            created = create_job(local_music=source, parent=job / 'requests', reference_dynamics=True,
                                 dynamics_strength=.45, project_formats=['svp'], remember=False)
            recorded = json.loads((created / 'request.json').read_text(encoding='utf-8'))
            assert recorded['reference_dynamics'] and recorded['dynamics_strength'] == .45
            # Combined-vocal mode uses a different native path and must map its single
            # voice to the correct audio, without assuming a lead/backing pair exists.
            single = job / 'single'
            (single / 'audio').mkdir(parents=True)
            (single / 'midi').mkdir()
            sf.write(single / 'audio/vocals.wav', wave, rate, subtype='FLOAT')
            sf.write(single / 'audio/instrumental.wav', wave * .1, rate, subtype='FLOAT')
            save_ustx(notes, single / 'midi/vocals.ustx', tempo=120)
            single_request = dict(request, voice_mode='single', project_formats=['svp'], export_pitch=False)
            single_report = export_job(single, single_request)['projects']['outputs'][0]['reference_dynamics']
            assert [track['voice'] for track in single_report['tracks']] == ['vocals']
            assert single_report['tracks'][0]['status'] == 'applied'
            assert outputs_intact(single, single_request)
            # Timbre options are independently cached and do not affect MIDI or the
            # other project formats. Exercise the complete converter/receipt path.
            from vwa.formats.project_exports import project_signatures
            for name in ('tension', 'breathiness', 'voicing'):
                altered = dict(request, **{'reference_'+name: True})
                base_signatures = project_signatures(job, request)
                new_signatures = project_signatures(job, altered)
                assert new_signatures['svp'] != base_signatures['svp']
                assert new_signatures['ustx'] == base_signatures['ustx']
                assert new_signatures['vsqx'] == base_signatures['vsqx']
            request.update(reference_dynamics=False, reference_tension=True)
            synthetic = np.column_stack([np.arange(600)*.02, 5*np.sin(np.arange(600)*.03),
                            np.full(600,-20), np.full(600,.95), np.full(600,-10), np.full(600,60), np.ones(600)])
            with patch('vwa.tuning.vocal_timbre.feature_frames', return_value=(synthetic, {'analyzer':'test'})):
                _rich = export_job(job, request)
            richer = json.loads((job / 'exports/voices.svp').read_bytes().removesuffix(b'\x00'))
            assert richer['tracks'][0]['mainGroup']['parameters']['tension']['points']
            assert not richer['tracks'][0]['mainGroup']['parameters']['loudness']['points']
            assert 'pitchDelta' not in richer['tracks'][0]['mainGroup']['parameters']
            assert outputs_intact(job, request)
            stamp = (job / 'exports/voices.svp').stat().st_mtime_ns
            with patch('vwa.tuning.vocal_timbre.feature_frames', side_effect=AssertionError('Cached timbre reran')):
                export_job(job, request)
            assert (job / 'exports/voices.svp').stat().st_mtime_ns == stamp
            request['dynamics_strength'] = .3
            with patch('vwa.tuning.vocal_timbre.feature_frames', side_effect=AssertionError('Changing strength reran WORLD')):
                remapped = export_job(job, request)
            output = next(item for item in remapped['projects']['outputs'] if item['file'].endswith('.svp'))
            assert output['reference_dynamics']['tracks'][0]['timbre']['cache_hit']
            aligned = [{'start': 1.5, 'end': 1.6, 'phone': 'sh', 'kind': 'unvoiced_consonant'}]
            (midi / 'report.json').write_text(json.dumps({'aligned_phonemes': aligned}), encoding='utf-8')
            assert not outputs_intact(job, request)
            with patch('vwa.tuning.vocal_timbre.feature_frames', side_effect=AssertionError('Alignment reran WORLD')):
                purified = export_job(job, request)
            output = next(item for item in purified['projects']['outputs'] if item['file'].endswith('.svp'))
            timbre_receipt = output['reference_dynamics']['tracks'][0]['timbre']
            assert timbre_receipt['cache_hit'] and timbre_receipt['phoneme_purification']['applied']
            request['reference_tension'] = False
            export_job(job, request)
            reset = json.loads((job / 'exports/voices.svp').read_bytes().removesuffix(b'\x00'))
            assert not reset['tracks'][0]['mainGroup']['parameters']['tension']['points']

            # Complete combinations must survive the converter, request switches and
            # receipt path in BOTH supported languages. This complements the isolated
            # control test above and rejects a missing/flat timbre curve in the result.
            from vwa.tuning.vocal_expression import curve_statistics
            grid=np.arange(600)*.02
            combination_frames=np.column_stack([grid,4*np.sin(grid),-16+6*np.sin(grid*1.4),
                .86-.12*np.sin(grid*1.4),np.full(600,-10),np.full(600,60),np.ones(600)])
            for language,syllables in (('ja',['ka','ki','ku']),('zh',['你','好','呀'])):
                native=[SimpleNamespace(onset=a,offset=b,pitch=60+i,lyric=lyric)
                        for i,((a,b),lyric) in enumerate(zip(intervals,syllables))]
                save_ustx(native,single/'midi/vocals.ustx',tempo=120)
                combination=dict(single_request,language=language,reference_dynamics=True,
                    reference_tension=True,reference_breathiness=True,reference_voicing=True,dynamics_strength=.6)
                with patch('vwa.tuning.vocal_timbre.feature_frames',return_value=(combination_frames,{'analyzer':'test'})):
                    combined=export_job(single,combination)
                generated=combined['projects']['outputs'][0]['reference_dynamics']
                density=combined['projects']['outputs'][0]['expression_density']
                for row in density['tracks']:
                    assert all(c.get('max_changing_gap_ms',0)<=5.00001 for c in row['controls'].values())
                assert generated['expression_density']['step_seconds']==.005
                assert generated['parameters']==['loudness','tension','breathiness','voicing']
                assert generated['tracks'][0]['samples_preserved']
                assert generated['tracks'][0]['timbre']['parameters']['tension']['samples_preserved']
                statuses=generated['tracks'][0]['parameter_status']
                assert all(state['requested'] and state['status']=='applied' and state['has_variation'] for state in statuses.values())
                actual=json.loads((single/'exports/voices.svp').read_bytes().removesuffix(b'\x00'))
                params=actual['tracks'][0]['mainGroup']['parameters']
                for name in ('loudness','tension','breathiness','voicing'):
                    assert curve_statistics(params,name,require_variation=True)['point_count']>=2
                assert generated['tracks'][0]['timbre']['parameters']['tension']['pitch_context']=='score'
                assert outputs_intact(single,combination)

        print('PASS: bounded RMS, gain/DC/stereo invariance, releases, gaps, sparse curves, SVP time/offsets, cancellation and export cache isolation')


if __name__ == '__main__':
    unittest.main()
