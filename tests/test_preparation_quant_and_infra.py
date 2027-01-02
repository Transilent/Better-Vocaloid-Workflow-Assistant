"""Wave 1 Track 1 regression tests: B1, B6, B8, D1, D2, D3, D4, D5."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import mido
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]


class Wave1PrepInfraUnitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_b6_lyrics_export_job_writes_lrc_alongside_srt_and_vtt(self):
        from vwa.formats.lyrics_io import export_job

        job = self.root / 'job-lrc'
        (job / 'midi').mkdir(parents=True)
        mid = mido.MidiFile(charset='utf8')
        mid.tracks.append(mido.MidiTrack([mido.MetaMessage('set_tempo', tempo=500000)]))
        mid.tracks.append(mido.MidiTrack([
            mido.MetaMessage('lyrics', text='你', time=480),
            mido.Message('note_on', note=60, velocity=80, time=0),
            mido.Message('note_off', note=60, velocity=0, time=240),
            mido.MetaMessage('lyrics', text='好', time=0),
            mido.Message('note_on', note=62, velocity=80, time=0),
            mido.Message('note_off', note=62, velocity=0, time=240),
        ]))
        mid.save(job / 'midi' / 'vocals.mid')

        export_job(job, {'voice_mode': 'single', 'language': 'zh'})
        report = json.loads((job / 'subtitles' / 'report.json').read_text(encoding='utf-8'))
        self.assertEqual(report['outputs'], [
            'subtitles/vocals.srt',
            'subtitles/vocals.vtt',
            'subtitles/vocals.lrc',
        ])
        lrc_text = (job / 'subtitles' / 'vocals.lrc').read_text(encoding='utf-8')
        self.assertIn('[00:00.50]你好', lrc_text)
        self.assertIn('subtitles/vocals.lrc', report['sha256'])

    def test_b8_capabilities_uses_analysis_dereverb_key(self):
        from vwa.preparation.preparation_capabilities import preparation_request

        req_on = preparation_request({'analysis_dereverb': True, 'language': 'zh'}, {'midi'})
        req_off = preparation_request({'analysis_dereverb': False, 'language': 'zh'}, {'midi'})
        ids_on = {r.component_id for r in req_on.requirements}
        ids_off = {r.component_id for r in req_off.requirements}
        self.assertIn('dereverb_foxjoy', ids_on)
        self.assertNotIn('dereverb_foxjoy', ids_off)

    def test_b8_cache_manager_hooked_in_quick_bridge_startup_cleanup(self):
        source = (ROOT / 'src/vwa/ui/quick_bridge.py').read_text(encoding='utf-8')
        self.assertIn('CacheManager(data_root).enforce_all()', source)

    def test_d1_ja_lyric_mode_end_to_end(self):
        from vwa.app.common import inference_inputs, legacy_midi_signature, midi_signature
        from vwa.app.vwa_schemas import build_create_job_spec
        from vwa.preparation.pipeline import create_job
        from vwa.preparation.preparation_commands import PreparationDraft, make_preset_document
        from vwa.preparation.preparation_languages import lyric_output_mode
        from vwa.preparation.workflow import validate_options
        from vwa.tuning.preset_documents import validate_document

        self.assertEqual(lyric_output_mode({'language': 'ja'}, lambda k, d=None: d), 'romaji')
        self.assertEqual(lyric_output_mode({'language': 'ja', 'ja_lyric_mode': 'kana'}, lambda k, d=None: d), 'kana')
        with self.assertRaises(ValueError):
            lyric_output_mode({'language': 'ja', 'ja_lyric_mode': 'bad'}, lambda k, d=None: d)

        opts = validate_options({'language': 'ja', 'ja_lyric_mode': 'kana'})
        self.assertEqual(opts['ja_lyric_mode'], 'kana')
        with self.assertRaises(ValueError):
            validate_options({'ja_lyric_mode': 'invalid'})

        try:
            spec = build_create_job_spec(language='ja', ja_lyric_mode='kana')
        except ImportError:
            # Bare CI L0 runner may not install optional pydantic runtime.
            pass
        else:
            self.assertEqual(spec.ja_lyric_mode, 'kana')

        draft = PreparationDraft().edit('language', 'ja').edit('ja_lyric_mode', 'kana')
        doc = validate_document(make_preset_document(draft, '测试日语假名预设'))
        self.assertEqual(doc['payload']['options']['ja_lyric_mode'], 'kana')

        src_wav = self.root / 'ja.wav'
        import wave
        with wave.open(str(src_wav), 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(np.zeros(8000, dtype=np.int16).tobytes())
        jobs_root = self.root / 'jobs'
        jobs_root.mkdir()
        with patch('vwa.preparation.pipeline.validate_job_root', return_value=jobs_root):
            job = create_job(
                local_music=str(src_wav),
                parent=jobs_root,
                language='ja',
                ja_lyric_mode='kana',
                voice_mode='single',
                project_formats=['svp'],
                remember=False,
            )
        req = json.loads((job / 'request.json').read_text(encoding='utf-8'))
        self.assertEqual(req['ja_lyric_mode'], 'kana')
        (job / 'audio').mkdir(exist_ok=True)
        (job / 'audio' / 'vocals.wav').write_bytes(src_wav.read_bytes())
        self.assertEqual(inference_inputs(job, req, 'vocals')['lyric_mode'], 'kana')
        req_romaji = {**req, 'ja_lyric_mode': 'romaji'}
        self.assertNotEqual(midi_signature(job, req, 'vocals'), midi_signature(job, req_romaji, 'vocals'))
        self.assertNotEqual(legacy_midi_signature(job, req, 'vocals'), legacy_midi_signature(job, req_romaji, 'vocals'))

    def test_b1_request_summary_displays_smart_and_simple_quantization(self):
        from vwa.ui.quick_results import _request_summary

        smart_row = {'request': {'midi_quantize_grid': '1/16', 'midi_quantize_mode': 'smart', 'midi_quantize_simplicity': 4.0}}
        simple_row = {'request': {'midi_quantize_grid': '1/8', 'midi_quantize_mode': 'simple'}}
        legacy_row = {'request': {'midi_quantize_grid': '1/16', 'midi_quantize_mode': 'bayes'}}
        self.assertIn('4', _request_summary(smart_row)['requestPreview'])
        self.assertIn('1/8', _request_summary(simple_row)['requestPreview'])
        self.assertIn('2.5', _request_summary(legacy_row)['requestPreview'])


class Wave1PrepInfraOffscreenTests(unittest.TestCase):
    def test_d1_d2_d5_offscreen_controls_and_auto_audition(self):
        os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        try:
            from PySide6.QtCore import QObject, qInstallMessageHandler
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtTest import QTest
        except ImportError:
            self.skipTest('Qt 6 unavailable')
        import soundfile as sf
        from vwa.preparation import separation_audition as audition
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication(['test_wave1_prep_infra'])
        warnings = []
        previous = qInstallMessageHandler(lambda _, ctx, msg: warnings.append(msg) if '.qml:' in msg else None)
        self.addCleanup(qInstallMessageHandler, previous)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            source = root / 'vocal_late.wav'
            t = np.arange(10 * 44100) / 44100
            mix = (0.35 * np.sin(2 * np.pi * 440 * t) * (t > 4.0)).astype('float32')
            sf.write(source, mix, 44100, subtype='FLOAT')

            def mock_runner(src, out, model):
                samples, rate = sf.read(src)
                for key, scale in (('vocals', 1.0), ('lead', 0.9), ('backing', 0.1)):
                    sf.write(out / f'{key}.wav', samples * scale, rate, subtype='FLOAT')
                return dict(provider='mock', cold_load_sec=0.001)

            engine, window, controller, modes = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)
            try:
                prevent_save = patch.object(controller._preparation_writes, 'schedule')
                prevent_save.start()
                self.addCleanup(prevent_save.stop)

                controller.navigate('processing', skip_song_apply=True)
                page = None
                for _ in range(100):
                    QTest.qWait(40)
                    page = window.findChild(QObject, 'preparationPage')
                    if page is not None and page.property('visible'):
                        break
                self.assertIsNotNone(page, warnings)

                # D1: Japanese lyric mode combo activates for language='ja'
                controller.setPreparationField('language', 'ja')
                QTest.qWait(60)
                lyric_mode = page.findChild(QObject, 'preparationLyricMode')
                self.assertIsNotNone(lyric_mode)
                self.assertTrue(lyric_mode.property('enabled'))
                lyric_mode.setProperty('currentIndex', 1)
                lyric_mode.activated.emit(1)
                QTest.qWait(40)
                self.assertEqual(controller.preparation['ja_lyric_mode'], 'kana')

                # D5: Download settings button opens PreparationSourcesDialog on "download" pane
                dl_btn = page.findChild(QObject, 'preparationDownloadSettings')
                self.assertIsNotNone(dl_btn)
                dl_btn.clicked.emit()
                QTest.qWait(80)
                sources_dialog = window.findChild(QObject, 'preparationSourcesDialog')
                self.assertIsNotNone(sources_dialog)
                self.assertEqual(sources_dialog.property('pane'), 'download')
                sources_dialog.close()
                QTest.qWait(40)

                # D2: Empty audition start auto-locates vocal window via suggest_audition_window
                controller.setPreparationMusicPath(str(source))
                controller.setPreparationField('voice_mode', 'dual')
                controller.setPreparationField('separator_model', 'dual')
                real_run = audition.run_separation_audition
                with patch.object(
                    audition,
                    'run_separation_audition',
                    lambda *a, **kw: real_run(*a, **kw, runner=mock_runner, cache_dir=root),
                ):
                    controller.runSeparationAudition(-1.0, 3.0)
                    deadline = monotonic() + 15
                    while controller.separationAudition['state'] != 'ready':
                        app.processEvents()
                        sleep(0.01)
                        self.assertLess(monotonic(), deadline, controller.separationAudition)
                    self.assertGreater(controller.separationAudition['startSec'], 0.0)
                    self.assertIn('自动定位人声段', controller.separationAudition['message'])

                qml_errors = [m for m in warnings if 'ReferenceError' in m or 'TypeError' in m or 'Error:' in m]
                self.assertEqual(qml_errors, [], warnings)
            finally:
                window.close()
                modes.close()
                controller.close()
                QTest.qWait(60)


if __name__ == '__main__':
    unittest.main()
