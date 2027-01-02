"""Tests for Mixdown Bus Reverb + Stereo Width (B4), Acoustic QA/Diff (D17), REAPER portable export + BPM (D18), and Multi-GPU Adapter Selector (U8)."""
from __future__ import annotations

import importlib.util
import json
import math
import os
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

_HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None
ROOT = Path(__file__).resolve().parents[1]


def _write_stereo_wav(path: Path, *, sample_rate: int = 44100, seconds: float = 0.8,
                      freq_hz: float = 440.0, amp_l: float = 0.25, amp_r: float = 0.20,
                      high_amp: float = 0.0) -> Path:
    frames = int(sample_rate * seconds)
    buf = bytearray()
    for i in range(frames):
        t = i / sample_rate
        base = math.sin(2.0 * math.pi * freq_hz * t)
        bright = high_amp * math.sin(2.0 * math.pi * 5200.0 * t) if high_amp else 0.0
        left = max(-0.999, min(0.999, amp_l * base + bright))
        right = max(-0.999, min(0.999, amp_r * math.cos(2.0 * math.pi * freq_hz * t) + bright))
        buf.extend(struct.pack('<hh', int(left * 32767), int(right * 32767)))
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(buf))
    return path


class TestMixdownBusMetricsAndGpuPure(unittest.TestCase):
    def test_resolve_job_bpm_priority_and_fallback(self):
        from vwa.mixdown.mixdown_handoff_service import resolve_job_bpm

        self.assertEqual(resolve_job_bpm(None), 120.0)
        self.assertEqual(resolve_job_bpm(''), 120.0)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            self.assertEqual(resolve_job_bpm(job), 120.0)

            (job / 'request.json').write_text(json.dumps({'bpm': 128}), encoding='utf-8')
            self.assertAlmostEqual(resolve_job_bpm(job), 128.0)

            (job / 'separation-report.json').write_text(
                json.dumps({'tempo_analysis': {'effective_bpm': 96.5}}), encoding='utf-8'
            )
            self.assertAlmostEqual(resolve_job_bpm(job), 96.5)

            lead_dir = job / 'midi' / 'lead'
            lead_dir.mkdir(parents=True, exist_ok=True)
            (lead_dir / 'report.json').write_text(json.dumps({'bpm': 134.25}), encoding='utf-8')
            self.assertAlmostEqual(resolve_job_bpm(job), 134.25)

            # Invalid BPM in midi report falls back to separation-report.json
            (lead_dir / 'report.json').write_text(json.dumps({'bpm': -10}), encoding='utf-8')
            self.assertAlmostEqual(resolve_job_bpm(job), 96.5)

    def test_compute_export_metrics_and_diff(self):
        from vwa.mixdown.mixdown_handoff_service import compute_export_metrics

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vocal = _write_stereo_wav(root / 'vocal.wav', freq_hz=440.0, amp_l=0.25, amp_r=0.25)
            inst = _write_stereo_wav(root / 'inst.wav', freq_hz=220.0, amp_l=0.20, amp_r=0.18)
            exp1 = _write_stereo_wav(root / 'exp1.wav', freq_hz=440.0, amp_l=0.20, amp_r=0.18, high_amp=0.01)
            exp2 = _write_stereo_wav(root / 'exp2.wav', freq_hz=440.0, amp_l=0.35, amp_r=0.25, high_amp=0.08)

            m1, d1 = compute_export_metrics(
                exp1, instrumental_path=inst, vocal_paths=[str(vocal)], true_peak_dbtp=-2.4
            )
            self.assertEqual(d1, {})
            self.assertIn('integrated_lufs', m1)
            self.assertAlmostEqual(m1['true_peak_dbtp'], -2.4, places=2)
            self.assertIn('crest_factor_db', m1)
            self.assertIn('stereo_width_ratio', m1)
            self.assertIn('phase_correlation', m1)
            self.assertIn('vocal_to_instrumental_db', m1)
            for band in ('low_20_250hz_db', 'mid_250_3000hz_db', 'presence_3000_8000hz_db', 'air_8000_16000hz_db'):
                self.assertIn(band, m1)

            m2, d2 = compute_export_metrics(
                exp2, previous_wav_path=exp1, previous_metrics=m1,
                instrumental_path=inst, vocal_paths=[str(vocal)],
            )
            self.assertIn('summary_zh', d2)
            self.assertIn('3–8kHz', d2['summary_zh'])
            self.assertGreater(m2['presence_3000_8000hz_db'], m1['presence_3000_8000hz_db'])
            self.assertGreater(d2['delta']['presence_3000_8000hz_db'], 0.0)

            # Fallback diff when previous file no longer exists on disk
            exp1.unlink()
            m3, d3 = compute_export_metrics(exp2, previous_wav_path=exp1, previous_metrics=m1)
            self.assertIn('summary_zh', d3)
            self.assertIn('delta', d3)
            self.assertEqual(m3['path'], str(exp2.resolve()))

    def test_bus_reverb_width_and_per_track_override_view(self):
        from vwa.mixdown.mixdown_bus import VocalBus
        from vwa.mixdown.mixdown_handoff_service import recompute_view
        from vwa.mixdown.mixdown_request import _settings
        from vwa.mixdown.mixdown_workspace_state import MixdownWorkspaceState

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vocal = _write_stereo_wav(root / 'lead.wav')
            state = MixdownWorkspaceState(output=root / 'out.wav')
            state.set_source('vocal-1', vocal)
            state.set_option('width', 1.3)
            state.set_option('reverbEnabled', True)
            state.set_option('reverbRoom', 'wide')
            state.set_option('reverbMix', 0.26)
            state.set_track('vocal-1', 'send', 0.75)

            req_bus = state.request(root / 'out.wav')
            parsed_bus = _settings(req_bus)
            self.assertTrue(VocalBus._uses_bus_send(parsed_bus.vocals[0], parsed_bus))

            view = recompute_view(
                state, player=None, preview=None, support={}, support_ready=True,
                support_probe_busy=False, initialized=True, active_kind='',
                source_edit_pending=False, match_busy=False, match_state={'status': 'off'},
                listen_reduction='', export_receipt=None, registered_mix_id='',
                preset_plan=None, preset_undo=False,
            )
            self.assertAlmostEqual(view['width'], 1.3)
            self.assertTrue(view['reverbEnabled'])
            self.assertEqual(view['reverbRoom'], 'wide')
            self.assertAlmostEqual(view['reverbMix'], 0.26)
            self.assertEqual(view['perTrackRoomIds'], [])

            # Enable per-track room -> overrides bus send
            state.set_track_effect('vocal-1', 'wet', 0.35)
            req_override = state.request(root / 'out.wav')
            parsed_override = _settings(req_override)
            self.assertFalse(VocalBus._uses_bus_send(parsed_override.vocals[0], parsed_override))
            view_override = recompute_view(
                state, player=None, preview=None, support={}, support_ready=True,
                support_probe_busy=False, initialized=True, active_kind='',
                source_edit_pending=False, match_busy=False, match_state={'status': 'off'},
                listen_reduction='', export_receipt=None, registered_mix_id='',
                preset_plan=None, preset_undo=False,
            )
            self.assertEqual(view_override['perTrackRoomIds'], ['vocal-1'])

            # Clearing per-track wet restores bus send
            state._find_track('vocal-1')['fx'].pop('wet', None)
            req_restored = state.request(root / 'out.wav')
            parsed_restored = _settings(req_restored)
            self.assertTrue(VocalBus._uses_bus_send(parsed_restored.vocals[0], parsed_restored))

    def test_gpu_adapter_enumeration_and_settings_validation(self):
        from vwa.app import runtime_devices
        from vwa.state.workspace_settings import SettingsState, enumerate_gpu_adapters

        fake_adapters = [
            SimpleNamespace(index=0, name='NVIDIA GeForce RTX 4070', dedicated_vram_bytes=12 << 30,
                            shared_vram_bytes=0, is_software=False),
            SimpleNamespace(index=1, name='Intel(R) Iris(R) Xe Graphics', dedicated_vram_bytes=128 << 20,
                            shared_vram_bytes=8 << 30, is_software=False),
            SimpleNamespace(index=2, name='Microsoft Basic Render Driver', dedicated_vram_bytes=0,
                            shared_vram_bytes=0, is_software=True),
        ]
        with patch.object(runtime_devices, 'adapters', return_value=fake_adapters):
            rows = enumerate_gpu_adapters()
        self.assertEqual(rows[0], {'label': '自动选择（默认）', 'value': 'auto'})
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]['value'], 0)
        self.assertIn('0 · NVIDIA GeForce RTX 4070', rows[1]['label'])
        self.assertIn('12.0 GiB', rows[1]['label'])
        self.assertEqual(rows[2]['value'], 1)
        self.assertIn('1 · Intel(R) Iris(R) Xe Graphics', rows[2]['label'])
        self.assertIn('共享 8.0 GiB', rows[2]['label'])

        # Graceful fallback when DXGI enumeration is unavailable
        with patch.object(runtime_devices, 'adapters', side_effect=RuntimeError('dxgi unavailable')):
            fallback = enumerate_gpu_adapters()
        self.assertEqual(fallback, [{'label': '自动选择（默认）', 'value': 'auto'}])

        saved: list[dict] = []
        import vwa.state.workspace_settings as _ws
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            with patch.object(_ws, 'DATA_ROOT', Path(td)):
                state = SettingsState([('自动', 'auto')])
        self.assertEqual(state.values['dml_adapter'], 'auto')
        self.assertTrue(state.save('dml_adapter', 0, persist=saved.append))
        self.assertEqual(state.values['dml_adapter'], 0)
        runtime_devices.validate(state.values['dml_adapter'], state.values['cpu_threads'])
        self.assertTrue(state.save('dml_adapter', '1', persist=saved.append))
        self.assertEqual(state.values['dml_adapter'], 1)
        runtime_devices.validate(state.values['dml_adapter'], state.values['cpu_threads'])
        self.assertTrue(state.save('dml_adapter', 'auto', persist=saved.append))
        self.assertEqual(state.values['dml_adapter'], 'auto')
        for bad in (-1, 'invalid', True):
            with self.assertRaises(ValueError):
                state.save('dml_adapter', bad, persist=saved.append)


@unittest.skipUnless(_HAS_PYSIDE6, 'Qt 6 unavailable')
class TestMixdownBusMetricsAndGpuQt(unittest.TestCase):
    def test_quick_mixdown_reverb_reset_metrics_and_reaper_portable_bpm(self):
        from PySide6.QtCore import QObject, QUrl
        from PySide6.QtGui import QGuiApplication
        from tests.qt_harness import pump
        from vwa.ui.quick_mixdown import QuickMixdown
        from vwa.ui.quick_work import WorkerLane

        app = QGuiApplication.instance() or QGuiApplication([])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'song-job'
            (job / 'midi' / 'lead').mkdir(parents=True, exist_ok=True)
            (job / 'midi' / 'lead' / 'report.json').write_text(json.dumps({'bpm': 142.5}), encoding='utf-8')
            vocal = _write_stereo_wav(root / 'vocal.wav', freq_hz=440.0, amp_l=0.25, amp_r=0.25)
            backing = _write_stereo_wav(root / 'backing.wav', freq_hz=220.0, amp_l=0.18, amp_r=0.18)
            exp1 = _write_stereo_wav(root / 'mix1.wav', freq_hz=440.0, amp_l=0.22, amp_r=0.20, high_amp=0.01)
            exp2 = _write_stereo_wav(root / 'mix2.wav', freq_hz=440.0, amp_l=0.32, amp_r=0.24, high_amp=0.09)

            host = QObject()
            worker = WorkerLane(host, 'test-mix-worker')
            mix = QuickMixdown(host, worker)
            try:
                mix._initialized = True
                mix._support_ready = True
                mix._state.job = str(job)
                mix._state.set_source('vocal-1', vocal)
                mix._state.set_source('instrumental', backing)

                # B4: setOption width + bus reverb + per-track override + reset to bus
                mix.setOption('width', 1.3)
                mix.setOption('reverbEnabled', True)
                mix.setOption('reverbRoom', 'wide')
                mix.setOption('reverbMix', 0.25)
                mix.setTrack('vocal-1', 'send', 0.65)
                self.assertAlmostEqual(mix.view['width'], 1.3)
                self.assertEqual(mix.view['perTrackRoomIds'], [])

                mix.setStudioTrack('vocal-1', 'wet', 0.4)
                self.assertIn('vocal-1', mix.view['perTrackRoomIds'])
                mix.setStudioTrack('vocal-1', 'wet', -1)
                self.assertEqual(mix.view['perTrackRoomIds'], [])

                mix.setStudioTrack('vocal-1', 'wet', 0.3)
                self.assertIn('vocal-1', mix.view['perTrackRoomIds'])
                mix.resetStudioTrackReverbToBus('vocal-1')
                self.assertEqual(mix.view['perTrackRoomIds'], [])

                # D17: inspectExportMetrics populates exportMetrics and then exportMetricsDiff
                mix._state.result = str(exp1)
                self.assertTrue(mix.inspectExportMetrics())
                for _ in range(80):
                    pump(app, 25)
                    if mix.view.get('exportMetrics', {}).get('path') == str(exp1.resolve()):
                        break
                self.assertEqual(mix.view['exportMetrics']['path'], str(exp1.resolve()))
                self.assertEqual(mix.view['exportMetricsDiff'], {})

                mix._state.result = str(exp2)
                self.assertTrue(mix.inspectExportMetrics())
                for _ in range(80):
                    pump(app, 25)
                    if mix.view.get('exportMetrics', {}).get('path') == str(exp2.resolve()):
                        break
                self.assertEqual(mix.view['exportMetrics']['path'], str(exp2.resolve()))
                self.assertIn('summary_zh', mix.view['exportMetricsDiff'])
                self.assertIn('3–8kHz', mix.view['exportMetricsDiff']['summary_zh'])

                # D18: REAPER 1-arg backward compat + 2-arg portable copy_dry_stems + real BPM
                rpp_rel = root / 'song-rel.rpp'
                mix.exportReaperProject(QUrl.fromLocalFile(str(rpp_rel)))
                for _ in range(80):
                    pump(app, 25)
                    if rpp_rel.is_file() and not mix._active_kind:
                        break
                self.assertTrue(rpp_rel.is_file())
                self.assertIn('TEMPO 142.5 4 4', rpp_rel.read_text(encoding='utf-8'))
                self.assertFalse((root / 'song-rel_stems').exists())

                rpp_portable = root / 'song-portable.rpp'
                mix.exportReaperProject(QUrl.fromLocalFile(str(rpp_portable)), True)
                for _ in range(80):
                    pump(app, 25)
                    if rpp_portable.is_file() and not mix._active_kind:
                        break
                self.assertTrue(rpp_portable.is_file())
                self.assertIn('TEMPO 142.5 4 4', rpp_portable.read_text(encoding='utf-8'))
                stems_dir = root / 'song-portable_stems'
                self.assertTrue(stems_dir.is_dir())
                copied = sorted(p.name for p in stems_dir.glob('*.wav'))
                self.assertEqual(copied, ['01_vocal.wav', '02_backing.wav'])
            finally:
                mix.close(2.0)
                worker.close(2.0)

    def test_qml_mixdown_bus_qa_reaper_and_settings_gpu_adapter(self):
        from PySide6.QtGui import QGuiApplication
        from tests.qt_harness import QmlHarness, capture_fatal_qml_warnings, pump
        from vwa.app import runtime_devices
        from vwa.ui.quick_app import create_workspace

        tmp = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.enterContext(patch.dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software',
                                     VWA_TESTING='1', BVWA_TESTING='1', VWA_DATA_DIR=tmp,
                                     VWA_JOBS_DIR=str(Path(tmp) / 'jobs')))
        import vwa.state.workspace_settings as _ws
        self.enterContext(patch.object(_ws, 'DATA_ROOT', Path(tmp)))
        self.enterContext(patch('vwa.app.vwa_config.save_config_changes', side_effect=lambda changes, *_a, **_kw: changes))
        fake_adapters = [
            SimpleNamespace(index=0, name='NVIDIA GeForce RTX 4060', dedicated_vram_bytes=8 << 30,
                            shared_vram_bytes=0, is_software=False),
            SimpleNamespace(index=1, name='AMD Radeon 780M Graphics', dedicated_vram_bytes=512 << 20,
                            shared_vram_bytes=8 << 30, is_software=False),
        ]
        self.enterContext(patch.object(runtime_devices, 'adapters', return_value=fake_adapters))

        app = QGuiApplication.instance() or QGuiApplication([])
        fatal = self.enterContext(capture_fatal_qml_warnings())
        engine, window, controller, _modes = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)
        scene = QmlHarness(window, fatal)
        find, wait = scene.find, scene.wait
        try:
            # Navigate to MixdownPage & switch to Reverb tab
            controller.navigate('audio_mixdown', skip_song_apply=True)
            mix_loader = find('shellLoader_audio_mixdown')
            wait(lambda: mix_loader and mix_loader.isVisible() and mix_loader.property('item'), 'mixdown')
            mix_page = mix_loader.property('item')
            mix_page.setTab(2)
            pump(app, 150)

            self.assertIsNotNone(find('mixdownBusReverbSection'))
            self.assertIsNotNone(find('mixdownBusReverbEnabled'))
            self.assertIsNotNone(find('mixdownBusReverbRoom'))
            self.assertIsNotNone(find('mixdownBusReverbMix'))
            self.assertIsNotNone(find('mixdownTrackReverbSend'))
            width_slider = find('mixdownMasterWidthSlider')
            self.assertIsNotNone(width_slider)
            self.assertEqual(str(width_slider.property('valueText')), '100%')
            controller.mixdown.setOption('width', 1.3)
            pump(app, 80)
            self.assertEqual(str(width_slider.property('valueText')), '130%')
            self.assertTrue(find('mixdownTrackReverbSend').property('visible'))

            # Set per-track wet -> override notice & reset button appear
            controller.mixdown.setStudioTrack('vocal-1', 'wet', 0.3)
            pump(app, 100)
            self.assertFalse(find('mixdownTrackReverbSend').property('visible'))
            reset_btn = find('mixdownResetTrackReverbToBus')
            self.assertIsNotNone(reset_btn)
            self.assertTrue(reset_btn.property('visible'))
            reset_btn.clicked.emit()
            pump(app, 100)
            self.assertTrue(find('mixdownTrackReverbSend').property('visible'))

            # D17: Acoustic QA button hidden initially, visible once exportMetrics exists, opens UiPopover
            qa_btn = find('mixdownAcousticQaBtn')
            self.assertIsNotNone(qa_btn)
            self.assertFalse(qa_btn.property('visible'))
            controller.mixdown._export_metrics = {
                'integrated_lufs': -14.2, 'true_peak_dbtp': -1.1, 'peak_dbfs': -1.2,
                'crest_factor_db': 9.8, 'clipping_risk': False, 'stereo_width_ratio': 0.42,
                'phase_correlation': 0.88, 'vocal_to_instrumental_db': 2.5,
                'low_20_250hz_db': -7.0, 'mid_250_3000hz_db': -3.2,
                'presence_3000_8000hz_db': -9.4, 'air_8000_16000hz_db': -15.1,
            }
            controller.mixdown._export_metrics_diff = {
                'summary_zh': '响度 +0.8 LUFS，齿音/临场区(3–8kHz) +1.2 dB，无削波风险',
            }
            controller.mixdown._recompute_and_emit()
            pump(app, 100)
            self.assertTrue(qa_btn.property('visible'))
            qa_btn.clicked.emit()
            wait(lambda: find('mixdownAcousticQaPopover') and find('mixdownAcousticQaPopover').property('opened'), 'qa popover')
            diff_label = find('mixdownAcousticQaDiffSummary')
            self.assertIsNotNone(diff_label)
            self.assertIn('3–8kHz', str(diff_label.property('text')))
            find('mixdownAcousticQaPopover').close()
            pump(app, 100)

            # D18: REAPER export popover opens with portable copy stems checkbox
            mix_page.property('reaperPicker').property('open').call() if hasattr(mix_page.property('reaperPicker'), 'property') else mix_page.property('reaperExportLoader').ensure().open()
            wait(lambda: find('mixdownReaperExportPopover') and find('mixdownReaperExportPopover').property('opened'), 'reaper popover')
            copy_cb = find('mixdownReaperCopyStems')
            self.assertIsNotNone(copy_cb)
            self.assertFalse(mix_page.property('reaperCopyStems'))
            copy_cb.setProperty('checked', True)
            copy_cb.toggled.emit()
            pump(app, 80)
            self.assertTrue(mix_page.property('reaperCopyStems'))
            find('mixdownReaperExportPopover').close()
            pump(app, 100)

            # U8: SettingsHardwareTab GPU adapter selector
            controller.openSettingsTab('hardware')
            wait(lambda: find('settingsGpuAdapter') and find('settingsGpuAdapter').isVisible(), 'settings gpu adapter')
            gpu_combo = find('settingsGpuAdapter')
            self.assertIsNotNone(gpu_combo)
            adapters = controller.support.gpuAdapters
            self.assertEqual(len(adapters), 3)
            self.assertEqual(adapters[0]['value'], 'auto')
            self.assertEqual(adapters[1]['value'], 0)
            controller.support.setSetting('dml_adapter', 0)
            pump(app, 80)
            self.assertEqual(controller.support.settings['dml_adapter'], 0)
            self.assertEqual(gpu_combo.property('currentIndex'), 1)
            controller.support.setSetting('dml_adapter', 1)
            pump(app, 80)
            self.assertEqual(controller.support.settings['dml_adapter'], 1)
            self.assertEqual(gpu_combo.property('currentIndex'), 2)
        finally:
            controller.close(2.5)
            window.close()
            engine.deleteLater()
            pump(app, 100)


if __name__ == '__main__':
    unittest.main()
