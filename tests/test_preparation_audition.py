"""Preparation audition regression tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

APP = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(APP / 'src'), str(APP)]
os.environ.setdefault('BVWA_TESTING', '1')
os.environ.setdefault('VWA_TESTING', '1')
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from vwa.mixdown.mixdown_metering import StreamingMeter
from vwa.preparation import preparation_commands as prep, workflow
from tools import separation_ablation as bench
from vwa.preparation import separation_audition as audition


class AuditionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'source.wav'
        t = np.arange(12 * 44100) / 44100
        self.mix = (.4 * np.sin(2 * np.pi * 220 * t) * (t > 3)).astype('float32')
        self.mix[5 * 44100] = .99
        sf.write(self.source, self.mix, 44100, subtype='FLOAT')
        self.calls = []

    def runner(self, source, output, model):
        self.calls.append(model)
        samples, rate = sf.read(source)
        for key, scale in [('vocals', 1), ('lead', .9), ('backing', .1)]:
            sf.write(output / (key + '.wav'), samples * scale, rate, subtype='FLOAT')
        return dict(provider='mock', cold_load_sec=.001)

    def test_options(self):
        self.assertTrue(workflow.request_options({})['suppress_shared_notes'])
        self.assertEqual(workflow.execution_options({})['partition_policy'], 'repair')
        self.assertFalse(workflow.request_options({'partition_policy': 'keep_unison'})['suppress_shared_notes'])
        for key, value in [('partition_policy', 'other'), ('suppress_shared_notes', 1)]:
            with self.assertRaises(ValueError):
                workflow.validate_options({key: value})
            with self.assertRaises(ValueError):
                prep.PreparationDraft().edit(key, value)
        for policy in workflow.PARTITION_POLICIES:
            for suppress in (True, False):
                draft = prep.PreparationDraft().edit('suppress_shared_notes', suppress).edit('partition_policy', policy)
                with patch.object(prep, 'workspace_state', return_value=prep.draft_settings_changes(draft)):
                    restored = prep.restore_draft_settings(prep.PreparationDraft())
                with patch.object(prep, 'selected_component_issues', return_value=[]):
                    args = prep._job_arguments(restored)
                self.assertEqual(args['partition_policy'], policy)
                self.assertIs(args['suppress_shared_notes'], suppress)

    def test_excerpt(self):
        self.assertGreater(audition.suggest_audition_window(self.source, 3)['start_sec'], 0)
        self.assertEqual(audition.audition_window(self.source, 11, 40)['duration_sec'], 1.)
        with self.assertRaises(ValueError):
            audition.audition_window(self.source, -1)
        for policy in ['raw', 'limited', 'repair', 'keep_unison']:
            result = audition.run_separation_audition(self.source, 4.5, 1, pad_sec=1., chunk_sec=2.,
                                                       cache_dir=self.root, runner=self.runner, partition_policy=policy)
            window = result['window']
            self.assertEqual((window['padded_start_sec'], window['padded_end_sec']), (2., 10.))
            times = result['timings']
            self.assertEqual(times['reused_separation'], policy != 'raw')
            self.assertGreater(times['postprocess_sec'], 0)
            if policy != 'raw':
                self.assertEqual(times['cold_load_sec'] + times['inference_sec'], 0)
            self.assertEqual(result['device_telemetry']['final_provider'], 'mock')
            stems = result['stems']
            raw, _ = sf.read(stems['source']['raw_path'])
            np.testing.assert_array_equal(raw[:, 0], self.mix[198450:330750])
            levels = []
            for stem in stems.values():
                samples, sr = sf.read(stem['path'])
                self.assertLess(np.abs(samples).max(), .9)
                self.assertFalse(samples[[0, -1]].any())
                meter = StreamingMeter(sr, measure_peak=False)
                meter.observe(samples)
                if (level := meter.report()['integrated_lufs']) is not None:
                    levels.append(level)
            self.assertGreaterEqual(len(levels), 4)
            self.assertLess(np.ptp(levels), .15)
        self.assertEqual(self.calls, ['dual'])

    def test_matrix(self):
        manifest = self.root / 'clips.json'
        manifest.write_text(json.dumps([dict(id='test', audio_path='source.wav', start_sec=4., duration_sec=3.,
                                             ref_lead='source.wav', tags=['unison'])]), encoding='utf-8')
        report = bench.run_ablation(manifest, self.root, runner=self.runner)
        self.assertEqual(self.calls, list(bench.MODELS))
        self.assertEqual(len(report['cells']), 16)
        for cell in report['cells']:
            self.assertLess(cell['complementarity']['residual_ratio'], 1e-5)
            self.assertIn('lead_si_sdr_db', cell['quality_and_leakage']['references'])
            self.assertIn('intervals', cell['quality_and_leakage'])
            self.assertIn('onset_count_delta', cell['downstream_stability'])
            self.assertIn('f0_delta_cents', cell['downstream_stability'])
            self.assertGreater(cell['performance']['peak_rss_mb'], 0)
        self.assertEqual(json.loads((self.root / 'ablation_report.json').read_text(encoding='utf-8')), report)
        summary = (self.root / 'ablation_report.md').read_text(encoding='utf-8')
        self.assertIn('unison', summary)
        self.assertIn('perceptual quality', summary)

    def test_synthetic_references(self):
        report = bench.run_ablation(None, self.root, models=['dual'], policies=['raw'], synthetic_smoke=True)
        cell = report['cells'][0]
        refs = cell['quality_and_leakage']['references']
        self.assertGreater(refs['backing_into_lead'], 0)
        self.assertLess(refs['lead_into_backing'], 1e-6)
        self.assertGreater(refs['lead_recall'], .9)
        self.assertGreater(refs['backing_recall'], .9)
        self.assertLess(cell['complementarity']['residual_ratio'], 1e-6)
        self.assertEqual(cell['downstream_stability']['f0_delta_cents'], 0)
        self.assertEqual(cell['downstream_stability']['onset_count_delta'], 0)

    def test_quick(self):
        from tests.qt_harness import has_qt6 as _has_qt6
        if not _has_qt6():
            self.skipTest('Qt runtime unavailable')
        from PySide6.QtCore import qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQuick import QQuickItem
        from PySide6.QtTest import QTest
        from vwa.ui.quick_app import create_workspace
        app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        previous = qInstallMessageHandler(lambda _, ctx, msg: warnings.append(msg) if '.qml:' in msg else None)
        self.addCleanup(qInstallMessageHandler, previous)
        engine, window, owner, modes = create_workspace(app, root=APP, viewport=(1440, 900), scale=100)

        def wait(predicate):
            deadline = monotonic() + 15
            while not predicate():
                app.processEvents()
                sleep(.01)
                self.assertLess(monotonic(), deadline, (warnings, owner.separationAudition))

        def item(name):
            return window.findChild(QQuickItem, name)

        run = audition.run_separation_audition
        try:
            owner.navigate('processing', skip_song_apply=True)
            owner.setPreparationMusicPath(str(self.source))
            owner.setPreparationField('voice_mode', 'dual')
            owner.setPreparationField('separator_model', 'dual')
            owner.setPreparationField('suppress_shared_notes', False)
            owner.switchSeparationAuditionPolicy('raw')
            wait(lambda: item('preparationAdvancedOptions'))
            item('preparationAdvancedOptions').setProperty('expanded', True)
            wait(lambda: item('preparationSeparationAudition') and item('preparationSeparationAudition').isVisible())
            self.assertEqual(item('preparationPartitionPolicy').property('currentIndex'), 0)
            self.assertFalse(item('preparationSuppressSharedNotes').property('checked'))
            with patch.object(audition, 'run_separation_audition',
                              lambda *a, **kw: run(*a, **kw, runner=self.runner, cache_dir=self.root)):
                owner.runSeparationAudition(4., 3.)
                self.assertEqual(owner.separationAudition['state'], 'running')
                wait(lambda: owner.separationAudition['state'] == 'ready')
                owner.switchSeparationAuditionPolicy('limited')
                wait(lambda: owner.separationAudition['state'] == 'ready')
                self.assertTrue(owner.separationAudition['timings']['reused_separation'])
                self.assertEqual(self.calls, ['dual'])
                owner.playSeparationAuditionStem('lead')
                wait(lambda: owner._audition_player.playing)
                self.assertEqual(owner.separationAudition['playingStem'], 'lead')
                owner.stopSeparationAudition()
                self.assertFalse(owner._audition_player.playing)
                self.assertFalse(owner.separationAudition['playingStem'])
            self.assertFalse(warnings)
        finally:
            window.close()
            modes.close()
            owner.close()
            QTest.qWait(60)


import copy


from types import SimpleNamespace


ROOT=Path(__file__).resolve().parents[1]
from vwa.app.common import atomic_json
from tools.research.reference_audio import choose_track,accepted_pair,acoustic_design,exact_acoustic_samples,leave_song_out,FEATURES


def match(track,seconds,agreement,transpose=0,parameterized=True):
    return {'track_index':track,'track_name':str(track),'compared_seconds':seconds,
            'score_voiced_coverage':.95,'pitch_agreement':agreement,'transpose_semitones':transpose,
            'offset_seconds':.5,'parameterized':parameterized}


class ReferenceAudioTests(unittest.TestCase):
    def test_held_out_song_trials_and_acoustic_samples(self):
        lead=match(4,74,.85)
        assert choose_track([lead,match(3,37,.88,3)])==lead,'Short shifted harmony replaced main melody'
        assert choose_track([match(0,78,.74),match(1,9,.99)])['track_index']==0
        assert choose_track([lead,match(1,100,.99,parameterized=False)])==lead
        assert choose_track([match(0,10,.99,parameterized=False)]) is None
        assert accepted_pair(lead) and not accepted_pair(match(0,78,.744))
        assert not accepted_pair(match(0,9,.99))
        assert not accepted_pair(None)

        Q=705600000
        times=np.arange(0,11,.02);pitches=60+(np.maximum(0,np.floor((times-.5)/.5)).astype(int)%3)+2
        frames=np.column_stack([times,3*np.sin(times),-12+np.cos(times),.9+.05*np.sin(times),
                                -25+4*np.cos(times),pitches,np.ones(len(times))])
        original=frames.copy();cues,derivative,valid,meta=acoustic_design(frames)
        assert np.array_equal(frames,original),'Feature design modified source analysis'
        assert cues.shape==(len(times),5) and np.isfinite(cues).all()
        invalid=frames.copy();invalid[3,0]=invalid[2,0]
        try:acoustic_design(invalid);raise AssertionError('Duplicate time grid accepted')
        except ValueError:pass

        notes=[{'onset':i*Q,'duration':Q,'pitch':60+i%3,'lyrics':'ka'} for i in range(20)]
        points=[]
        for i in range(20):
            for part,value in ((.25,-.2),(.5,.1),(.75,.3)):
                points.extend([int((i+part)*Q),value])
        data={'time':{'tempo':[{'position':0,'bpm':120}]},'tracks':[{
            'mainGroup':{'uuid':'g','notes':notes,'parameters':{'tension':{'mode':'cubic','points':points}}},
            'mainRef':{'database':{'name':'Fixture'}}}]}
        pitch=SimpleNamespace(midi_pitch=pitches,voiced_mask=np.ones(len(times),dtype=bool),time_step_seconds=.02)
        selection=match(0,60,.9,2)
        with tempfile.TemporaryDirectory(dir=ROOT/'work',prefix='reference-audio-', ignore_cleanup_errors=True) as folder:
            path=Path(folder)/'teacher.svp';atomic_json(path,data)
            record={'file':str(path),'sha256':'fixture','bvid':'A','id':1}
            samples=exact_acoustic_samples(record,selection,frames,pitch)
            assert len(samples['y'])==60 and samples['x'].shape==(60,len(FEATURES))
            assert set(np.round(samples['y'],5))=={-.3,0.,.2},'Invented or interpolated source labels'
            assert abs(samples['times'][0]-.625)<1e-9,'Audio offset or tempo conversion failed'
            assert samples['globally_accepted']
            missing=copy.deepcopy(pitch);missing.voiced_mask[:]=False
            assert not len(exact_acoustic_samples(record,selection,frames,missing)['y'])
            mismatched=copy.deepcopy(pitch);mismatched.midi_pitch=mismatched.midi_pitch+3
            assert not len(exact_acoustic_samples(record,selection,frames,mismatched)['y'])
            # Rejected global pairs stay rejected even when a few knots match locally.
            unverified=dict(selection,pitch_agreement=.74)
            assert not exact_acoustic_samples(record,unverified,frames,pitch)['globally_accepted']

        datasets=[]
        for i,song in enumerate(('A','A','B','C')):
            x=np.ones((20,len(FEATURES)));x[:,1]=np.linspace(-1,1,20)
            datasets.append({'song':song,'id':i,'x':x,'y':x[:,1]*.2,'globally_accepted':True})
        result=leave_song_out(datasets)
        assert result['songs']==3 and len(result['folds'])==3 and not result['runtime_enabled']
        for fold in result['folds']:
            assert fold['heldout_song'] not in fold['training_songs']
            if fold['heldout_song']=='A':assert fold['heldout_ids']==[0,1]
        assert not leave_song_out(datasets[:2])['runtime_enabled']
        robust=leave_song_out(datasets,objective='pseudo_huber')
        assert robust['songs']==3 and not robust['runtime_enabled']
        assert all(f['heldout_song'] not in f['training_songs'] for f in robust['folds'])
        try:leave_song_out(datasets,objective='unknown');raise AssertionError('Unknown fit objective accepted')
        except ValueError:pass
        json.dumps(result,allow_nan=False)
        json.dumps(robust,allow_nan=False)
        print('PASS: melody selection, exact labels, local support, immutable features and whole-song validation')


from tools.research.reference_corpus import inspect,score_fingerprint,song_clusters,song_splits,sample_groups,fit_priors
from vwa.app.common import atomic_json,file_hash


class ReferenceCorpusTests(unittest.TestCase):
    def test_source_filtering_supervision_and_song_leakage(self):
        Q=705600000
        def data():
            return {'time':{'tempo':[{'position':0,'bpm':120}]},'library':[],
                'tracks':[{'name':'Lead','mainRef':{'database':{'name':'Test Voice'}},'groups':[],
                    'mainGroup':{'uuid':'main','notes':[{'onset':i*Q,'duration':Q,'pitch':60+i%3,
                        'lyrics':'ka','attributes':{'evenSyllableDuration':True,'dF0Vbr':0.,'tF0Left':.08}} for i in range(20)],
                        'parameters':{'pitchDelta':{'mode':'linear','points':[0,0,Q,0,2*Q,0]}}}}]}
        with tempfile.TemporaryDirectory(dir=ROOT/'work',prefix='reference-corpus-', ignore_cleanup_errors=True) as folder:
            path=Path(folder)/'test.svp';base=data();atomic_json(path,base);sha=file_hash(path)
            assert not inspect(path)['eligible'],'Zero placeholders/uniform converter presets entered supervision'
            assert file_hash(path)==sha
            changed=copy.deepcopy(base)
            changed['tracks'][0]['mainGroup']['parameters']['tension']={'mode':'cubic','points':[0,-.1,Q,.2,2*Q,-.1]}
            atomic_json(path,changed);row=inspect(path)
            assert row['eligible'] and row['varying_curves']==1
            static=copy.deepcopy(base);static['tracks'][0]['mainGroup']['parameters']['voicing']={'mode':'linear','points':[0,.8,Q,.8]}
            atomic_json(path,static);row=inspect(path)
            assert not row['eligible'] and row['reason']=='static_only'
            edits=copy.deepcopy(base);edits['tracks'][0]['mainGroup']['notes'][1]['attributes']['tNoteOffset']=.02
            edits['tracks'][0]['mainGroup']['notes'][2]['attributes']['tNoteOffset']=-.01
            atomic_json(path,edits);row=inspect(path)
            assert row['eligible'] and row['edited_attribute_groups']==1
            # Unused library snapshots do not become teacher data.
            unused=data();g=copy.deepcopy(changed['tracks'][0]['mainGroup']);g['uuid']='library'
            unused['library']=[g];atomic_json(path,unused)
            assert not inspect(path)['eligible']
            unused['tracks'][0]['groups']=[{'groupID':'library'},{'groupID':'library','blickOffset':10*Q}]
            atomic_json(path,unused);row=inspect(path)
            assert row['eligible'] and len(row['groups'])==2,'Repeated library instance counted twice'
            # A malformed curve is excluded locally, while real note edits survive.
            edits['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points']=[0,0,Q,2,Q,-2]
            atomic_json(path,edits);row=inspect(path)
            assert row['eligible'] and row['warnings']
            # Exact cubic knots are valid labels. Never invent intermediate labels with
            # a substitute interpolation and then claim they are native editor values.
            teacher=data();pts=[]
            for i in range(20):
                pts.extend([i*Q,.1 if i%2 else -.2,i*Q+Q//2,.2 if i%2 else -.1])
            teacher['tracks'][0]['mainGroup']['parameters']['tension']={'mode':'cubic','points':pts}
            atomic_json(path,teacher);record=inspect(path);record.update(title='Teacher',bvid='BV-test')
            samples=list(sample_groups(record,'tension'))
            assert len(samples)==1 and samples[0][2]['label_sampling']=='exact_source_knots_inside_notes'
            assert len(samples[0][1])==40
            assert not list(sample_groups(record,'breathiness'))
            # Different tuning, UUID, time offset and transposition of one score must
            # stay in the same partition, even with different uploaded video IDs.
            notes=teacher['tracks'][0]['mainGroup']['notes'];transposed=copy.deepcopy(notes)
            for n in transposed:n['onset']+=Q;n['pitch']+=5;n['uuid']='fresh'
            assert score_fingerprint(notes)==score_fingerprint(transposed)
            a={'sha256':'a','title':'Song SVP','bvid':'A','groups':[{'fingerprint':'params-a','score_fingerprint':score_fingerprint(notes)}]}
            b={'sha256':'b','title':'Other name','bvid':'B','groups':[{'fingerprint':'params-b','score_fingerprint':score_fingerprint(transposed)}]}
            split=song_splits([a,b]);assert split['a']==split['b']
            cluster=song_clusters([a,b]);assert cluster['a']==cluster['b']
            c={'sha256':'c','title':'Different','bvid':'A','groups':[]}
            split=song_splits([a,b,c]);assert len(set(split.values()))==1
            # Training artifacts are always shadow results, never automatic runtime
            # activation based on score-only labels or one positive error metric.
            rows=[]
            for i in range(4):
                r=copy.deepcopy(record);r['sha256']='teacher-'+str(i);rows.append(r)
            splits={r['sha256']:('train' if i<3 else 'holdout') for i,r in enumerate(rows)}
            result=fit_priors(rows,splits)
            assert all(not r['runtime_enabled'] for r in result['reports'].values())
            json.dumps(result,allow_nan=False)
        print('PASS: effective expression, unused groups, source preservation, exact knots, grouped holdout and shadow-model protection')


from tempfile import TemporaryDirectory


from scipy.signal import butter, sosfiltfilt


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
    # Stereo width alone cannot veto an isolated burst. Diffuse noise below still must fail.
    assert detect_breaths(source, notes, side_mid_db=-11.99) == events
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
