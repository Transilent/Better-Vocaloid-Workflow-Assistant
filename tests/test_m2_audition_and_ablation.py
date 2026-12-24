"""Regression coverage for preparation controls, excerpt comparison and ablation."""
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
from vwa.preparation import separation_ablation as bench, separation_audition as audition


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
        from tests.test_v400_beta1_ux_regressions import _has_qt6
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


if __name__ == '__main__':
    unittest.main()
