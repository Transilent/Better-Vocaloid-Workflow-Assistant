"""M5 clipboard, DAW handoff, CLI isolation and optional workspace tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]
if os.environ.get('VWA_TEST_QT6_ROOT'):
    sys.path.append(os.environ['VWA_TEST_QT6_ROOT'])
os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', BVWA_TESTING='1', VWA_TESTING='1')

from vwa.app import model_batch, vwa_config
from vwa.chorus import chorus_model_worker, chorus_project
from vwa.formats import commonnote, score_contract, tunelab_bridge
from vwa.mixdown.reaper_rpp import export_reaper_project

try:
    from PySide6.QtCore import QObject, QUrl, qInstallMessageHandler
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtTest import QTest
except ImportError:
    QGuiApplication = None


class InteropTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_clipboard(self):
        from vwa.tuning.tuning_clock import SV_QUARTER, TempoMap

        note = dict(onset=480, duration=480, pitch=60, lyric='la')
        data = commonnote.export_commonnote([note])
        self.assertEqual(data['notes'], [dict(start=480, length=480, pitch=60, label='la')])
        self.assertEqual(commonnote.parse_commonnote(commonnote.dumps_commonnote(data)), data)
        self.assertEqual(commonnote.to_tuning_notes(data), [note])
        clock = TempoMap([dict(position=0, bpm=120), dict(position=SV_QUARTER, bpm=60)])
        clip = commonnote.from_tuning_notes([dict(start=.5, end=1.5, pitch=60, lyric='la')], clock)
        self.assertEqual(commonnote.to_tuning_notes(clip), [note])
        for bad in ['{', {}, dict(data, header={'resolution': False}), dict(data, notes=[None]),
                    dict(data, notes=data['notes'] * 4097), dict(data, extra=float('nan')),
                    *(dict(data, notes=[dict(data['notes'][0], **change)]) for change in
                      [dict(length=0), dict(start=1.5), dict(pitch=True), dict(pitch=128), dict(label=2)])]:
            with self.assertRaises(ValueError):
                commonnote.parse_commonnote(bad)

    def test_reaper(self):
        import soundfile as sf

        path = self.root / '分轨 one.wav'
        sf.write(path, [0.] * 8000, 8000)
        target = self.root / 'mix.rpp'
        params = dict(vocals=[dict(id='v', name='A "B"', path=path, offset_ms=125, gain_db=-6,
                                   pan=-.25, muted=True)], instrumental_path=path, instrumental_offset_ms=-250,
                      instrumental_solo=True)
        result = export_reaper_project(params, target, bpm=99, sample_rate=48000)
        self.assertTrue(result['relative_paths'])
        text = target.read_text(encoding='utf8')
        for token in ('TEMPO 99', 'SAMPLERATE 48000', 'POSITION 0.125', 'SOFFS 0.25', 'LENGTH 0.75',
                      'MUTESOLO 1 0 0', 'MUTESOLO 0 1 0', 'FILE "分轨 one.wav"', 'NAME \'A "B"\''):
            self.assertIn(token, text)
        volume, pan = text.split('VOLPAN ')[1].split()[:2]
        self.assertAlmostEqual(float(volume), 10 ** (-6 / 20))
        self.assertEqual(float(pan), -.25)
        self.assertEqual(text.count('<'), text.count('>'))
        export_reaper_project(params, target, stem_mode='wet_stems', wet_stems={'v': path, 'instrumental': path})
        text = target.read_text(encoding='utf8')
        for field in ('SOFFS', 'POSITION'):
            self.assertEqual(text.count(field + ' 0.0\n'), 2)
        with patch('vwa.mixdown.reaper_rpp.os.path.relpath', side_effect=ValueError):
            self.assertFalse(export_reaper_project(params, target)['relative_paths'])
        self.assertIn(str(path), target.read_text(encoding='utf8'))
        export_reaper_project(params, target, stem_mode='copy_dry_stems')
        self.assertEqual(len(list((self.root / 'mix_stems').glob('*.wav'))), 2)
        before = target.read_bytes()
        with self.assertRaises(ValueError):
            export_reaper_project(dict(params, instrumental_offset_ms=-1100), target)
        self.assertEqual(target.read_bytes(), before)

    def test_cli(self):
        sample = self.root / 'input.tlpx'
        sample.write_bytes(b'fixture')
        info = dict(gui='TuneLab.exe', cli='TuneLab.Cli.exe', available=True)

        def run(args, **kwargs):
            data = Path(kwargs['env']['TUNELAB_DATA_DIR'])
            self.assertEqual(data.parent.parent, self.root)
            self.assertEqual(kwargs['cwd'], data.parent)
            self.assertEqual(args[1], '--headless')
            self.assertEqual(Path(args[0]).name, info['cli'])
            self.assertIn('creationflags', kwargs)
            if '--project' in args:
                copy = Path(args[args.index('--project') + 1])
                self.assertEqual(copy.read_bytes(), sample.read_bytes())
                self.assertEqual(copy.parent, data.parent)
            if '--path' in args:
                self.assertEqual(Path(args[args.index('--path') + 1]).parent, data.parent)
                return subprocess.CompletedProcess(args, 1, '', 'missing engine')
            return subprocess.CompletedProcess(args, 0, 'tunelab mcp', '')

        with patch.object(tunelab_bridge, 'discover', return_value=info), patch.object(subprocess, 'run', run):
            result = tunelab_bridge.probe_cli_capabilities(sandbox_dir=self.root, sample_project=sample)
        self.assertTrue(result['mcp_listed'])
        self.assertEqual(result['commands']['audio']['returncode'], 1)
        self.assertEqual(list(self.root.iterdir()), [sample])

    def test_real_cli_when_installed(self):
        if not tunelab_bridge.discover()['cli']:
            self.skipTest('TuneLab CLI unavailable')
        result = tunelab_bridge.probe_cli_capabilities(sandbox_dir=self.root)
        self.assertEqual(result['commands']['app_info']['returncode'], 0)
        self.assertFalse(json.loads(result['commands']['app_info']['stdout'])['hasEditor'])

    def test_shared_contracts_and_preferences(self):
        self.assertIs(chorus_model_worker, model_batch)
        self.assertIs(chorus_project.SCORE_SUFFIXES, score_contract.SCORE_SUFFIXES)
        key = 'show_chorus_workspace'
        self.assertTrue(vwa_config.load_appearance(self.root)[key])
        self.assertTrue(vwa_config.validate_and_migrate({key: 'false'})[0][key])
        vwa_config.save_config_changes({key: False}, self.root)
        self.assertFalse(vwa_config.load_appearance(self.root)[key])

    @unittest.skipUnless(QGuiApplication, 'Qt runtime unavailable')
    def test_copy_paste_undo(self):
        from test_wave4_3_piano_roll_ux import TuningPianoRollEditingTests

        app = QGuiApplication.instance() or QGuiApplication([])
        parent, lane, tuning = TuningPianoRollEditingTests()._make_tuning(self.root)
        try:
            initial = list(tuning.project.notes)
            self.assertTrue(tuning.copyNotesAsCommonNote())
            self.assertEqual(len(commonnote.parse_commonnote(app.clipboard().text())['notes']), len(initial))
            tuning._selected_notes = tuple(initial[:2])
            self.assertTrue(tuning.copyNotesAsCommonNote())
            self.assertTrue(tuning.pasteNotesFromCommonNote(), tuning.message)
            self.assertEqual(len(tuning.project.notes), len(initial) + 2)
            tuning.undoRegions()
            self.assertEqual(list(tuning.project.notes), initial)
            tuning.redoRegions()
            self.assertEqual(len(tuning.project.notes), len(initial) + 2)
            app.clipboard().setText('{}')
            self.assertFalse(tuning.pasteNotesFromCommonNote())
        finally:
            tuning.close()
            lane.close()

    @unittest.skipUnless(QGuiApplication, 'Qt runtime unavailable')
    def test_shell(self):
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        previous = qInstallMessageHandler(lambda level, context, msg: warnings.append(msg) if '.qml' in msg else None)
        try:
            engine, window, bridge, _ = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)
            try:
                # The phrase player now owns playAction, including reference playback without a selection.
                for route, item in [('updates', 'settingsShowChorusWorkspace'), ('tuning', 'playPhrase'),
                                    ('audio_mixdown', 'mixdownExportReaperButton')]:
                    bridge.navigate(route, skip_song_apply=True)
                    # PageLoader is asynchronous: poll for the page item instead of
                    # assuming the old synchronous setSource completion time.
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline:
                        if window.findChild(QObject, item) is not None:
                            break
                        QTest.qWait(20)
                    self.assertIsNotNone(window.findChild(QObject, item), item)
                import soundfile as sf

                wav = self.root / 'dry.wav'
                sf.write(wav, [0.] * 8000, 8000)
                mix = bridge.mixdown
                mix._state.set_source('vocal-1', wav)
                mix._state.set_track('vocal-1', 'offset', .25)
                target = self.root / 'worker.rpp'
                mix.exportReaperProject(QUrl.fromLocalFile(str(target)))
                for _ in range(100):
                    if not mix._active_kind:
                        break
                    QTest.qWait(30)
                self.assertFalse(mix._active_kind)
                self.assertIn('POSITION 0.25', target.read_text(encoding='utf8'))
                bridge.navigate('chorus', skip_song_apply=True)
                QTest.qWait(200)
                self.assertEqual(bridge.route, 'chorus')
                with patch.object(bridge.support._appearance_writes, 'schedule'):
                    for show in (False, True):
                        bridge.support.setSetting('show_chorus_workspace', show)
                        QTest.qWait(200)
                        self.assertEqual(bridge.route, 'processing')
                        pipeline = window.property('pipeline').toVariant()
                        groups = window.property('navGroups').toVariant()
                        self.assertEqual(any(s['route'] == 'chorus' for s in pipeline), show)
                        self.assertEqual(any(s['route'] == 'chorus' for g in groups for s in g['pages']), show)
            finally:
                window.close()
                QTest.qWait(100)
                del window, engine
        finally:
            qInstallMessageHandler(previous)
        self.assertEqual(warnings, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
