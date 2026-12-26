"""Stage 2 synthetic DSP and reuse of pre-existing WORLD feature caches."""
import unittest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]

import numpy as np
from scipy.signal import butter, sosfiltfilt
import soundfile as sf

from vwa.analysis.expression_component import status
from vwa.analysis.pitch_accuracy import stabilize_note_intonation
from vwa.analysis.transcription_quality import load_job_phonemes
from vwa.analysis.vocal_analyzer import PitchResult
from vwa.tuning.vocal_expression import TempoMap, detect_breaths, estimate_phoneme_timing, insert_svp_breath_notes
from vwa.tuning.vocal_timbre import analyze, cached_features, detect_falsetto, map_features, settings


def check_intonation():
    step = .01
    time = np.arange(400) * step
    pitch = np.full(len(time), np.nan)
    note = (time >= .30) & (time < 1.70)
    pitch[note] = 60.25 + .36 * np.sin(2 * np.pi * 5.5 * time[note] + .6)
    scoop = (time >= .30) & (time <= .38)
    fall = (time >= 1.61) & (time < 1.70)
    pitch[scoop] -= np.linspace(1.3, .4, scoop.sum())
    pitch[fall] -= np.linspace(.42, 1.25, fall.sum())
    pitch[185:265] = 63.
    pitch[285:345] = 67.05
    pitch[360:375] = 68.35
    notes = [(.30, 1.70, 60), (1.85, 2.65, 62), (2.85, 3.45, 67), (3.60, 3.75, 68)]
    voiced = np.isfinite(pitch)
    output, receipt = stabilize_note_intonation(pitch, voiced, step, notes)
    assert receipt['status'] == 'applied' and receipt['corrected_notes'] == 1, receipt
    assert abs(receipt['max_correction_cents'] - 25.) < .1, receipt
    plateau = (time >= .62) & (time <= 1.39)
    assert abs(np.mean(output[plateau]) - 60.) < .025
    assert np.ptp(output[plateau]) >= .999 * np.ptp(pitch[plateau])
    np.testing.assert_array_equal(output[scoop | fall | ~note], pitch[scoop | fall | ~note])
    bypass, metadata = stabilize_note_intonation(pitch, voiced, step, notes, enabled=False)
    assert metadata['status'] == 'disabled' and bypass is pitch
    output, receipt = stabilize_note_intonation(np.full(100, 60.80), np.ones(100, bool), step, [(0., 1., 60)])
    assert receipt['max_correction_cents'] == 65. and abs(output[50] - 60.15) < 1e-7
    deadzone = np.full(100, 60.06, dtype='float32')
    output, receipt = stabilize_note_intonation(deadzone, np.ones(100, bool), step, [(0., 1., 60)])
    assert receipt['corrected_notes'] == 0 and np.array_equal(output, deadzone)
    slide = np.linspace(59.9, 60.7, 100)
    output, receipt = stabilize_note_intonation(slide, np.ones(100, bool), step, [(0., 1., 60)])
    assert receipt['corrected_notes'] == 0 and np.array_equal(output, slide)


def check_falsetto():
    t = np.arange(280) * .01
    high = (t >= .9) & (t < 2.5)
    flip = (t >= 1.45) & (t < 2.28)
    whisper = t >= 2.5
    blip = (t >= .99) & (t < 1.05)
    shape = {'h1_h2': np.where(flip | whisper | blip, 20., 2.),
             'rolloff': np.where(flip | whisper | blip, -30., -9.)}
    frames = np.column_stack((t, np.where(flip, -4., 0.), np.where(flip, -15., -30.),
                              np.where(whisper, .16, .93), np.full(len(t), -24.),
                              np.where(high | whisper, 74., 63.), ~whisper))
    probability, receipt = detect_falsetto(frames, shape)
    assert receipt['status'] == 'detected' and len(receipt['events']) == 1, receipt['events']
    assert np.all((0 <= probability) & (probability <= 1))
    assert np.median(probability[flip]) >= .75 and probability[~flip].max() < .5
    assert not probability[whisper | blip].any()
    chosen = ('tension', 'breathiness')
    notes = [(0., 2.5)]
    plain = map_features(frames, notes, .8, chosen, preserve_samples=True)
    rich = map_features(frames, notes, .8, chosen, preserve_samples=True, falsetto=probability)
    for name, bound, direction in (('tension', .08, -1.), ('breathiness', .06, 1.)):
        delta = direction * (np.asarray(rich[name]['points'])[:, 1] - np.asarray(plain[name]['points'])[:, 1])
        assert rich[name]['falsetto_synergy_applied'] and .02 < delta.max() <= .8 * bound + .0002
        assert delta.min() >= 0
    assert settings({}) == () and 'mouthOpening' not in rich
    mouth = map_features(frames, notes, 1., ('mouthOpening',), f1_ratio=16 * np.sin(t * 5))['mouthOpening']
    assert mouth['status'] == 'applied' and not mouth['falsetto_synergy_applied']
    values = np.array(mouth['points'])[:, 1]
    assert values.min() >= -.35 and values.max() <= .35 and np.ptp(values) > .2


def check_phoneme_timing():
    phones = [
        {'start': .40, 'end': .62, 'phone': 's', 'kind': 'unvoiced_consonant'},
        {'start': .62, 'end': .94, 'phone': 'a', 'kind': 'vowel'},
        {'start': 1., 'end': 1.02, 'phone': 'n', 'kind': 'voiced_consonant'},
        {'start': 1.02, 'end': 1.35, 'phone': 'e', 'kind': 'vowel'},
        {'start': 1.50, 'end': 1.59, 'phone': 'f', 'kind': 'unvoiced_consonant'},
        {'start': 1.59, 'end': 1.69, 'phone': 'e', 'kind': 'vowel'},
        {'start': 1.69, 'end': 1.85, 'phone': 'i', 'kind': 'vowel'},
    ]
    notes = [(.62, .94, 65), (1.02, 1.35, 65), (1.59, 1.85, 65)]
    timing = estimate_phoneme_timing(notes, phones, strength=1.)
    assert [row['note_index'] for row in timing['notes']] == [0, 1]
    assert [row['phonemeDuration'][0] for row in timing['notes']] == [1.45, .65]
    assert [row['phonemeStrength'][0] for row in timing['notes']] == [1.30, .70]
    assert sorted({value for _, value in timing['velc']}) == [-50, 0, 50]
    assert estimate_phoneme_timing(notes, phones, strength=0.) == {'notes': [], 'velc': []}
    assert estimate_phoneme_timing([(.62, .78), (.73, .94)], phones)['notes'] == []


def check_breath(folder):
    rate = 24000
    t = np.arange(2 * rate) / rate
    rng = np.random.default_rng(390)
    spectrum = butter(6, [1600, 5400], btype='bandpass', fs=rate, output='sos')
    noise = sosfiltfilt(spectrum, rng.standard_normal(len(t)))
    breath = (t >= .75) & (t < 1.07)
    wave = np.zeros(len(t))
    wave[breath] = .08 * noise[breath] * np.hanning(breath.sum())
    notes = [(0., .62), (1.14, 1.85)]
    for start, end in notes:
        sung = (t >= start) & (t < end)
        wave[sung] = .12 * np.sin(2 * np.pi * 220 * t[sung])
    source = folder / 'breath.wav'
    sf.write(source, wave, rate)
    events = detect_breaths(source, notes)
    assert len(events) == 1 and .70 < events[0]['start'] < .85, events
    assert .15 <= events[0]['end'] - events[0]['start'] <= .45 and events[0]['end'] < 1.14
    assert detect_breaths(source, notes, side_mid_db=-11.99) == []
    assert detect_breaths(source, [(0., 1.00), notes[1]]) == []
    pitch = PitchResult(.01, np.full(200, 65.), np.ones(200, bool))
    assert detect_breaths(source, notes, rmvpe_pitch=pitch) == []
    constant = folder / 'constant-noise.wav'
    sf.write(constant, .07 * noise, rate)
    assert detect_breaths(constant, notes) == []
    wet = folder / 'wet-noise.wav'
    sf.write(wet, np.column_stack((wave + .1 * noise, wave - .1 * noise)), rate)
    assert detect_breaths(wet, notes) == []

    clock = TempoMap([{'position': 0, 'bpm': 120}])
    written = [{'onset': clock.to_position(a), 'duration': clock.to_position(b) - clock.to_position(a),
                'pitch': 60, 'lyrics': 'a'} for a, b in notes]
    output = insert_svp_breath_notes(written, events * 2 + [{'start': .4, 'end': .6}], clock)
    assert [note['lyrics'] for note in output] == ['a', 'br', 'a']
    assert [output[0], output[2]] == written and len(written) == 2
    output[0]['lyrics'] = 'changed'
    assert written[0]['lyrics'] == 'a'


def check_world_and_legacy_cache(folder):
    if not status()['ready']:
        print('SKIP synthetic WORLD: component unavailable')
        return
    rate = 24000
    t = np.arange(3 * rate) / rate
    pcm = np.zeros(len(t))
    midi = np.zeros(300)
    notes = [(0., .9, 62), (.9, 1.65, 74), (1.65, 2.55, 74)]
    chest = (1., .9, .7, .7, .6, .5, .45, .4)
    head = (1., .10, .035, .02, .012, .01, .007, .005)
    for (start, end, pitch), weights in zip(notes, (chest, chest, head)):
        chosen = (t >= start) & (t < end)
        hz = 440 * 2 ** ((pitch - 69) / 12)
        pcm[chosen] = .12 * sum(amp * np.sin(2 * np.pi * h * hz * t[chosen])
                                for h, amp in enumerate(weights, 1))
        midi[round(start * 100):round(end * 100)] = pitch
    source = folder / 'register.wav'
    sf.write(source, pcm, rate, subtype='FLOAT')
    cache = folder / 'temp/reference-features/lead.timbre.npz'
    rmvpe = PitchResult(.01, midi, midi > 0)
    with patch('vwa.analysis.vocal_analyzer.cached_rmvpe_pitch', return_value=rmvpe):
        old_frames, old_receipt = cached_features(source, notes, cache)
        assert not old_receipt['cache_hit'] and old_frames.shape == (300, 7)
        with np.load(cache) as stored:
            signature = str(stored['signature'])
        with patch('vwa.tuning.vocal_timbre.feature_frames', side_effect=AssertionError('WORLD cache was invalidated')):
            actual = analyze(source, notes, .6, ('tension', 'breathiness'), cache=cache)
            mouth = analyze(source, notes, .6, ('mouthOpening',), cache=cache)
            with patch('vwa.tuning.vocal_timbre._spectral_cues', side_effect=AssertionError('Supplement not cached')):
                reused = analyze(source, notes, .4, ('mouthOpening',), cache=cache)
        assert actual['cache_hit'] and mouth['cache_hit'] and reused['cache_hit']
        assert actual['falsetto']['status'] == 'detected', actual['falsetto']['events']
        p = np.asarray(actual['falsetto']['points'])
        assert p[(p[:, 0] >= 1.8) & (p[:, 0] < 2.4), 1].mean() > .5
        assert p[(p[:, 0] < 1.55) | (p[:, 0] >= 2.55), 1].max() < .05
        assert 'mouthOpening' not in actual['parameters']
        assert mouth['parameters']['mouthOpening']['status'] == 'applied'
        with np.load(cache) as stored:
            assert str(stored['signature']) == signature
            np.testing.assert_array_equal(stored['frames'], old_frames)


class Stage2ReferenceDspTests(unittest.TestCase):
    def test_intonation(self):
        check_intonation()

    def test_falsetto(self):
        check_falsetto()

    def test_phoneme_timing(self):
        check_phoneme_timing()

    def test_job_phonemes_breath_and_world_cache(self):
        with TemporaryDirectory(dir=ROOT / 'work', prefix='reference-dsp-', ignore_cleanup_errors=True) as directory:
            folder = Path(directory)
            midi = folder / 'midi/lead'
            midi.mkdir(parents=True)
            (folder / 'audio').mkdir()
            assert load_job_phonemes(folder, 'lead') is None
            legacy = [{'start': .42, 'end': .5, 'phone': 's'}]
            (midi / 'lead.quality.json').write_text(json.dumps({'unvoiced_phonemes': legacy}), encoding='utf-8')
            assert load_job_phonemes(folder / 'audio/lead.wav', 'lead') == [{**legacy[0], 'kind': 'unvoiced_consonant'}]
            aligned = [{'start': .50, 'end': .90, 'phone': 'a', 'kind': 'vowel'}]
            (folder / 'midi/report.json').write_text(json.dumps({'voices': {'lead': {'aligned_phonemes': aligned}}}),
                                                  encoding='utf-8')
            assert load_job_phonemes(folder, 'lead') == aligned and load_job_phonemes(folder, 'backing') is None
            check_breath(folder)
            check_world_and_legacy_cache(folder)
        print('PASS: Stage 2 Reference DSP intonation, falsetto, optional extractors, and cache reuse')


if __name__ == '__main__':
    unittest.main()
