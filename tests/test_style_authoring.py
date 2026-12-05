"""Prepared style extraction with isolated pitch and WORLD frame inputs."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from vwa.analysis import vocal_analyzer
from vwa.tuning import style_authoring as authoring, vocal_expression, vocal_timbre
from vwa.tuning.preset_documents import STYLE_STRUCTURE_CONTRACT, decode_document, encode_document, validate_document
from vwa.tuning.style_patch import REFERENCE_MEASUREMENT, read_style_sources, reference_measurement


def prepared_reference(root, *, wet=False):
    rate, duration = 16000, 9.5
    time = np.arange(round(rate * duration)) / rate
    grid = np.arange(round(duration * 100)) / 100.
    midi = np.full(len(grid), np.nan)
    frames = np.column_stack((grid, np.zeros((len(grid), 6))))
    frames[:, 4:6] = [-100., -1.]
    waveform = np.zeros(len(time))
    notes = []
    q = vocal_expression.SV_QUARTER
    for phrase in range(2):
        for index, key in enumerate((60, 62, 62, 59)):
            start = .1 + 5 * phrase + index * 1.02
            local = time - start
            inside = (local >= 0.) & (local < .98)
            phase = local[inside] / .98
            f0 = 440 * 2 ** ((key - 69) / 12)
            waveform[inside] = (.035 + .16 * np.sin(np.pi * phase)) * np.sin(2 * np.pi * f0 * time[inside])
            local = grid - start
            indices = np.flatnonzero((local >= 0.) & (local < .98))
            phase = local[indices] / .98
            bend = .65 if index == 3 else -.65
            onset = bend * np.exp(-((phase - .052) / .041) ** 2)
            release = -.55 * np.exp(-((phase - .925) / .070) ** 2)
            vibrato = .21 * np.sin(2 * np.pi * 5.2 * local[indices]) * (phase > .38) * (phase < .89)
            midi[indices] = key + onset + release + vibrato
            gesture = np.exp(-((phase - .14) / .12) ** 2) + .8 * np.exp(-((phase - .84) / .12) ** 2)
            frames[indices, 1] = (index - 1) * 1.15 + 5.5 * gesture
            frames[indices, 2] = -52 + index * 2 + 17 * gesture
            sustained = np.exp(-((phase - .52) / .26) ** 2)
            frames[indices, 3] = .985 - .31 * gesture - index * (.02 + .065 * sustained)
            frames[indices, 4:7] = np.column_stack((-18 + np.sin(np.pi * phase) * 6, midi[indices], np.ones(len(indices))))
            notes.append({'onset': round(start * 2 * q), 'duration': round(.98 * 2 * q), 'pitch': key,
                          'lyrics': 'la', 'attributes': {'dF0Vbr': 0}})
    project = {'version': 125, 'time': {'tempo': [{'position': 0, 'bpm': 120.}], 'meter': []}, 'library': [],
               'tracks': [{'name': 'Lead', 'mainRef': {'blickOffset': 0, 'isInstrumental': False},
                           'mainGroup': {'uuid': 'lead', 'name': 'Lead', 'notes': notes, 'parameters': {}}}]}
    audio = root / 'lead.wav'
    if wet:
        side = .045 * np.sin(2 * np.pi * 523 * time)
        waveform = np.column_stack((waveform + side, waveform - side))
    sf.write(audio, waveform, rate)
    source = root / 'reference.svp'
    source.write_bytes(json.dumps(project).encode() + b'\x00')
    return source, audio, project, vocal_analyzer.PitchResult(.01, midi, np.isfinite(midi)), frames


class PreparedStyleTests(unittest.TestCase):
    def test_selector_prefers_expressive_core_and_keeps_phrase_boundaries(self):
        def note(index, start, duration=.72, singing=True):
            return authoring.ReferenceNote(None, index, start, start + duration, 60, 'la'), singing

        intro = [note(i, i * 2.) for i in range(17)]
        core = [note(100 + 10 * phrase + j, 40 + 8 * phrase + j * .8)
                for phrase in range(5) for j in range(9)]
        rap = [note(500 + i, 82 + i * 1.2, singing=False) for i in range(24)]
        extras = [note(801, 90., .08), note(802, 110.), note(803, 110.22)]
        rows = intro + core + rap + extras
        grid = np.arange(11300) / 100
        midi = np.full_like(grid, np.nan)
        db = np.full_like(grid, -120.)
        timbre = np.column_stack((grid, np.zeros((len(grid), 6))))
        for n, _ in intro + core:
            inside = (grid >= n.start) & (grid < n.end)
            phase = (grid[inside] - n.start) / n.duration
            color = np.sin(2 * np.pi * phase) if n.source_index >= 100 else np.zeros(len(phase))
            midi[inside] = n.key + .42 * color
            db[inside] = -20. + 5. * color
            timbre[inside, 1:4] = np.column_stack((5. * color, 7. * color, .9 + .12 * color))
            timbre[inside, 6] = 1
        loudness = grid, db, {'duration_seconds': 113., 'side_mid_db': -120.}
        pitch = vocal_analyzer.PitchResult(.01, midi, np.isfinite(midi))
        with patch.object(authoring, '_reference_loudness', return_value=loudness), patch.object(
                authoring, '_reference_timbre', return_value=(timbre, {})):
            selected = authoring.select_core_span(reversed(rows), 'lead.wav', pitch_result=pitch)
        self.assertEqual(selected['method'], 'auto_core_span')
        start, end = selected['span']
        self.assertIn(start, [row[0].start for row in core[::9]])
        self.assertIn(end, [row[0].end for row in core[8::9]])
        self.assertGreaterEqual(end - start, 30.)
        self.assertLessEqual(end - start, 60.)
        self.assertEqual(selected['note_count'], selected['phrase_count'] * 9)
        self.assertEqual(selected['quality_tier'], 'high')
        self.assertEqual(authoring._eligible_notes(authoring._ordered_rows(rows))[1],
                         {'overlap': 2, 'short': 1, 'non_vocal': 24, 'cut': 0})

    def test_selector_caps_oversized_phrase_and_uses_full_short_clip(self):
        notes = [authoring.ReferenceNote(None, i, i * .15, (i + 1) * .15, 60, 'la') for i in range(160)]
        notes.append(authoring.ReferenceNote(None, 200, 40., 161., 60, 'la'))
        grid = np.arange(16200) / 100
        loudness = grid, np.full_like(grid, -20.), {'duration_seconds': 162., 'side_mid_db': -120.}
        pitch = vocal_analyzer.PitchResult(.01, np.full_like(grid, 60.), np.ones(len(grid), dtype=bool))
        with patch.object(authoring, '_reference_loudness', return_value=loudness), patch.object(
                authoring, '_reference_timbre', return_value=(None, {})):
            short = authoring.select_core_span([(n, True) for n in notes[:6]], 'lead.wav', pitch_result=pitch)
            capped = authoring.select_core_span([(n, True) for n in notes], 'lead.wav', pitch_result=pitch)
        self.assertEqual(short['span'], [0., notes[5].end])
        self.assertEqual(short['method'], 'full_short_clip')
        self.assertEqual(capped['note_count'], authoring.MAX_REFERENCE_NOTES)
        self.assertLessEqual(capped['span'][1] - capped['span'][0], authoring.MAX_REFERENCE_SECONDS)
        self.assertIn('phrase_split', capped['warnings'])

    def test_extracts_and_validates_all_controls_from_preparation_cache(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            source, audio, project, pitch, frames = prepared_reference(root)
            cache = root / 'temp/reference-features'
            with patch.object(vocal_analyzer, 'cached_rmvpe_pitch', return_value=pitch), patch.object(
                    vocal_analyzer, 'infer_pitch', side_effect=AssertionError('Expected cached pitch')), patch.object(
                    vocal_timbre, 'feature_frames', return_value=(frames, {'f0_source': 'rmvpe'})) as world:
                vocal_expression.apply_project(project, [{'path': audio, 'voice': 'lead'}], dynamics=False,
                                               timbre=authoring.TIMBRE_CHANNELS, feature_cache=cache, finalize=False)
                first = authoring.extract_prepared_style(source, audio, feature_cache=cache, name='Five channels')
                second = authoring.extract_prepared_style(source, audio, feature_cache=cache)
            self.assertEqual(world.call_count, 1)
            self.assertEqual(first['status'], 'ready')
            self.assertTrue(first['timbre_cache_hit'] and second['timbre_cache_hit'])
            self.assertEqual(first['evidence'], second['evidence'])
            self.assertEqual(first['channels'], ['pitch', 'loudness', 'tension', 'breathiness', 'voicing'])
            self.assertEqual(first['method'], 'full_short_clip')
            self.assertEqual(first['source_purity'], 'independent_lead')
            self.assertEqual(first['note_count'], 8)
            self.assertEqual(first['phrase_count'], 2)
            document = validate_document(first['recipe'])
            self.assertEqual(document['requires']['engine_contract'], STYLE_STRUCTURE_CONTRACT)
            self.assertEqual(document['payload']['coordinate_system'], 'note_and_phrase')
            self.assertTrue(set(authoring._EMPTY_ACTIONS).issubset(document['payload']['pitch']))
            for row in document['payload']['controls'][1:]:
                low, high = authoring.TIMBRE_BOUNDS[row['channel']]
                self.assertTrue(any(row['phrase'].values()), row)
                self.assertTrue(all(low <= value <= high for value in (*row['note'].values(), *row['phrase'].values())))
                self.assertEqual(len(first['evidence'][row['channel']]), 9)
            json.dumps(first, allow_nan=False)

    def test_sparse_world_frames_still_allow_a_prepared_style_snapshot(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            source, audio, _project, pitch, frames = prepared_reference(Path(tmp))
            frames[:, 6] = 0
            with patch.object(vocal_analyzer, 'cached_rmvpe_pitch', return_value=pitch), patch.object(
                    vocal_timbre, 'feature_frames', return_value=(frames, {'f0_source': 'rmvpe'})):
                profile = authoring.extract_prepared_style(source, audio)
            self.assertEqual(profile['status'], 'ready')
            self.assertEqual(profile['channels'], ['pitch', 'loudness'])

    def test_mixed_wet_vocal_and_unavailable_world(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            source, audio, _, pitch, _ = prepared_reference(Path(tmp), wet=True)
            with patch.object(vocal_analyzer, 'cached_rmvpe_pitch', return_value=pitch), patch.object(
                    vocal_timbre, 'feature_frames', side_effect=FileNotFoundError('WORLD unavailable')):
                profile = authoring.extract_prepared_style(source, audio, voice_mode='single')
        self.assertEqual(profile['status'], 'ready')
        self.assertEqual(profile['source_purity'], 'mixed_vocal')
        self.assertGreater(profile['wetness_db'], -14.)
        self.assertTrue(profile['summary']['dereverb_bypass_applied'])
        self.assertTrue({'mixed_vocal', 'wet_vocal', 'timbre_unavailable'}.issubset(profile['warnings']))
        self.assertEqual(profile['channels'], ['pitch', 'loudness'])

    def test_standalone_clip_reuses_full_recording_pitch_and_reports_wetness(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            _, audio, _, pitch, _ = prepared_reference(Path(tmp), wet=True)
            with patch.object(vocal_analyzer, 'cached_rmvpe_pitch', return_value=pitch) as lookup, patch.object(
                    vocal_analyzer, 'infer_pitch', side_effect=AssertionError('Expected cached pitch')):
                measured = authoring.analyze_dry_vocal(audio, span=(4.95, 9.25))
            self.assertEqual(lookup.call_args.args[0], audio.resolve())
        self.assertGreaterEqual(measured['report']['notes'], 4)
        self.assertGreater(measured['report']['side_mid_db'], -14.)
        self.assertTrue(measured['report']['dereverb_bypass_applied'])

    def test_single_phrase_has_neutral_phrase_envelopes_and_flat_timbre_is_skipped(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            source, audio, project, pitch, frames = prepared_reference(Path(tmp))
            group = project['tracks'][0]['mainGroup']
            group['notes'] = group['notes'][:4]
            source.write_bytes(json.dumps(project).encode() + b'\x00')
            frames[:, 3] = .98
            with patch.object(vocal_analyzer, 'cached_rmvpe_pitch', return_value=pitch), patch.object(
                    vocal_timbre, 'feature_frames', return_value=(frames, {})):
                measured = authoring.analyze_reference(source, audio=audio, pitch=True, timbre=True)
                draft = authoring.structure_draft()
                authoring.adopt_reference_part(draft, measured, 'tension')
                self.assertTrue(any(draft['controls']['tension']['note'].values()))
                self.assertFalse(any(draft['controls']['breathiness']['note'].values()))
                authoring.adopt_reference_part(draft, measured, 'timbre')
                self.assertTrue(any(draft['controls']['breathiness']['note'].values()))
                self.assertNotIn('voicing', measured['timbre'])
                for channel in authoring.TIMBRE_CHANNELS:
                    self.assertFalse(any(draft['controls'][channel]['phrase'].values()))

    def test_non_singing_notes_skip_before_pitch_or_timbre_analysis(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            source, audio, project, _, _ = prepared_reference(Path(tmp))
            notes = project['tracks'][0]['mainGroup']['notes'][:3]
            notes[0]['musicalType'] = 'rap'
            notes[1]['attributes']['muted'] = True
            notes[2]['lyrics'] = 'br2'
            project['tracks'][0]['mainGroup']['notes'] = notes
            source.write_bytes(json.dumps(project).encode() + b'\x00')
            with patch.object(vocal_analyzer, 'cached_rmvpe_pitch', side_effect=AssertionError), patch.object(
                    vocal_timbre, 'feature_frames', side_effect=AssertionError):
                profile = authoring.extract_prepared_style(source, audio)
        self.assertEqual((profile['status'], profile['reason']), ('skipped', 'no_eligible_notes'))
        self.assertEqual(profile['note_count'], 0)
        self.assertIsNone(profile['recipe'])

    def test_reference_evidence_round_trips_optional_and_legacy_channels(self):
        document = authoring.make_recipe('Evidence', [[0., 0.], [1., 1.]])
        curves = {'pitch': [[i / 20, i] for i in range(21)], 'loudness': [[i / 8, .5] for i in range(9)]}
        counts = {'notes': 2, 'pitch_notes': 1, 'loudness_notes': 2}
        evidence = {'kind': REFERENCE_MEASUREMENT, 'counts': counts}
        for channels in (curves, {**curves, **{name: [[i / 8, -.08] for i in range(9)]
                                               for name in authoring.TIMBRE_CHANNELS}}):
            encoded = encode_document(document, style_patch=True, style_sources=[{**evidence, 'curves': channels}])
            self.assertEqual(decode_document(encoded), document)
            self.assertEqual(reference_measurement(read_style_sources(encoded)), (channels, counts, False))
        self.assertEqual(reference_measurement(read_style_sources(encode_document(document))), ({}, {}, False))
        malformed = dict(curves, tension=[[i / 8, 1.1] for i in range(9)], voicing=[[0., 0.]] * 9)
        self.assertEqual(reference_measurement([{**evidence, 'curves': malformed}]), (curves, counts, False))


if __name__ == '__main__':
    unittest.main()
