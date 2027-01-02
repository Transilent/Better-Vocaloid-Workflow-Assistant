"""Regression guards for real user diagnostic failures (DirectML GBK masking, SSL CA fallback,
external-edit tuning export deadlock, WASAPI error classification/fallback, and OpenUtau romaji guidance)."""
from __future__ import annotations

import json
from pathlib import Path
import ssl
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


class DirectmlGbkFallbackTests(unittest.TestCase):
    def test_log_cause_and_explain_classify_utf8_masked_directml_as_cpu_fallback(self):
        from vwa.app import error_recovery
        from vwa.preparation.pipeline import _worker_gpu_fault_reason

        sample_log = (
            "Loading romaji ASR ONNX model from 'experiments/romajiASR' on dml...\n"
            "Traceback (most recent call last):\n"
            "  File 'onnxruntime_inference_collection.py', line 296, in run\n"
            "    return self._sess.run(output_names, input_feed, run_options)\n"
            "UnicodeDecodeError: 'utf-8' codec can't decode byte 0xb2 in position 240: invalid start byte\n"
            "application.exceptions.Vocal2MidiError: Pipeline execution failed: "
            "'utf-8' codec can't decode byte 0xb2 in position 240: invalid start byte\n"
        )
        cause = error_recovery._log_cause(sample_log)
        self.assertIn('DirectML 推理中断', cause)
        explained = error_recovery.explain(cause, stage='midi')
        self.assertEqual(explained['action'], 'cpu')

        # 0x887a0004 (DXGI_ERROR_UNSUPPORTED) must also map to CPU fallback.
        com_log = (
            "Failed to create D3D11 device and context: COM error 0x887a0004\n"
            "UnicodeDecodeError: 'utf-8' codec can't decode byte 0xb2 in position 12: invalid start byte\n"
        )
        com_cause = error_recovery._log_cause(com_log)
        self.assertIn('0x887A0004', com_cause)
        self.assertEqual(error_recovery.explain(com_cause, stage='midi')['action'], 'cpu')

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            (job / 'midi_backing.log').write_text(sample_log, encoding='utf-8')
            reason = _worker_gpu_fault_reason(job, 'midi_backing', RuntimeError('midi_backing 失败（退出码 1）'))
            self.assertIsNotNone(reason)
            self.assertIn('DirectML', reason)


class SslCertifiFallbackTests(unittest.TestCase):
    def test_direct_urlopen_retries_with_certifi_then_direct_bypass_on_cert_error(self):
        from vwa.app import vwa_net

        cert_err = urllib.error.URLError(ssl.SSLCertVerificationError(1, 'certificate has expired'))
        calls: list[tuple[str, bool]] = []

        def fake_open(request, timeout, *, mode, url, public_download, on_redirect, ssl_context=None):
            calls.append((mode, ssl_context is not None))
            if len(calls) < 3:
                raise cert_err
            return 'ok-response'

        fake_ctx = ssl.create_default_context()
        with patch.object(vwa_net, '_proxy_preferences', return_value=('system', '')), \
                patch.object(vwa_net, '_certifi_ssl_context', return_value=fake_ctx), \
                patch.object(vwa_net, '_open_with_options', side_effect=fake_open):
            result = vwa_net.direct_urlopen('https://vwa.transilent.dev/api/vwa/feedback/challenge', timeout=5)
        self.assertEqual(result, 'ok-response')
        self.assertEqual(calls, [('system', False), ('system', True), ('direct', True)])

    def test_feedback_client_maps_remaining_ssl_cert_error_to_actionable_tls_message(self):
        from vwa.app import feedback_client

        cert_err = urllib.error.URLError(ssl.SSLCertVerificationError(1, 'certificate has expired'))
        with patch('vwa.app.vwa_net.direct_urlopen', side_effect=cert_err):
            with self.assertRaises(feedback_client.FeedbackSubmitError) as ctx:
                feedback_client.request_challenge(timeout=2)
        self.assertEqual(ctx.exception.error_code, 'tls_error')
        self.assertIn('在浏览器提交', str(ctx.exception))
        self.assertTrue(ctx.exception.fallback_url)


class TuningExternalEditHandoffTests(unittest.TestCase):
    def test_prepared_reference_handoff_marks_external_modification_and_base_unverified(self):
        from vwa.app.common import file_hash
        from vwa.tuning.tuning_workflow import prepared_reference_handoff

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            (job / 'exports/base').mkdir(parents=True)
            (job / 'audio').mkdir()
            (job / 'audio/lead.wav').write_bytes(b'RIFFfake')
            base = job / 'exports/base/voices.ustx'
            source = job / 'exports/voices.ustx'
            base.write_text('ustx_version: "0.6"\n', encoding='utf-8')
            source.write_text('ustx_version: "0.6"\n# original\n', encoding='utf-8')
            orig_sha = file_hash(source)
            base_sha = file_hash(base)
            (job / 'exports/report.json').write_text(json.dumps({
                'reference_handoff': {
                    'expression_tier': 'full_reference',
                    'base_outputs': {'ustx': 'exports/base/voices.ustx'},
                    'tracks': [{'track_index': 0, 'voice': 'lead', 'audio_path': 'audio/lead.wav'}],
                },
            }), encoding='utf-8')
            (job / 'exports/receipts.json').write_text(json.dumps({
                'exports/voices.ustx': {
                    'sha256': orig_sha,
                    'base_output': 'exports/base/voices.ustx',
                    'native_reference_changes': [{'track_index': 0, 'group_placement': 'p', 'parameter': 'dynamics'}],
                },
                'exports/base/voices.ustx': {'kind': 'clean_base', 'sha256': base_sha},
            }), encoding='utf-8')

            verified = prepared_reference_handoff(job, source, [0])
            self.assertTrue(verified['base_verified'])
            self.assertFalse(verified['external_modified'])

            # Simulate OpenUtau modifying and saving exports/voices.ustx externally.
            source.write_text('ustx_version: "0.6"\n# edited in OpenUtau\n', encoding='utf-8')
            modified = prepared_reference_handoff(job, source, [0])
            self.assertFalse(modified['base_verified'])
            self.assertTrue(modified['external_modified'])


class WasapiFallbackAndDiagnosticsTests(unittest.TestCase):
    def test_safe_profile_falls_back_to_512_and_256_when_large_periods_fail(self):
        from vwa.app import vwa_config
        from vwa.mixdown import audio_device_recovery as recovery
        from vwa.mixdown.mixdown_native_output import NativeOutputError

        calls: list[int] = []

        class FakeOutput:
            def __init__(self, dll_path, **kwargs):
                period = int(kwargs['period_frames'])
                calls.append(period)
                if period >= 1024:
                    raise NativeOutputError('ma_device_init(shared WASAPI) failed: Invalid argument (-2)')

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vwa_config.save_config_changes({'audio_buffer_profile': 'safe', 'audio_exclusive_mode': False}, root)
            with patch.object(recovery, 'resolve_device_index', return_value=-1):
                opened = recovery.open_wasapi_output('fake.dll', 48000, root=root, output_cls=FakeOutput)
        self.assertIsInstance(opened, FakeOutput)
        self.assertEqual(calls, [1024, 2048, 512])

    def test_wasapi_error_hints_and_diagnostics_separation(self):
        from vwa.app import operation_diagnostics as diag
        from vwa.mixdown.audio_device_recovery import classify_wasapi_error_hint
        from vwa.mixdown.mixdown_native_output import NativeOutputError

        self.assertIn('OpenUtau', classify_wasapi_error_hint(NativeOutputError('AUDCLNT_E_DEVICE_IN_USE (-302)')))
        self.assertIn('标准均衡', classify_wasapi_error_hint(NativeOutputError('format not supported (-304)')))

        audio_err = NativeOutputError('ma_device_init(shared WASAPI) failed: Device busy (-302)')
        fields = diag.failure_fields(audio_err)
        self.assertEqual(fields['code'], 'audio_output')
        self.assertIn('ma_device_init(shared WASAPI) failed: Device busy (-302)', fields.get('stderr_tail', ''))
        title, guidance = diag.error_text('audio_output')
        self.assertIn('音频输出', title)
        self.assertNotIn('CPU', guidance)

        gpu_fields = diag.failure_fields(raw='COM error 0x887a0004')
        self.assertEqual(gpu_fields['code'], 'device')


class OpenUtauRomajiNoticeTests(unittest.TestCase):
    def test_ustx_layout_flags_unbound_romaji_default_phonemizer_and_ignores_kana(self):
        from vwa.formats.ustx_adapter import Layout

        base_doc = {
            'ustx_version': '0.6',
            'resolution': 480,
            'tempos': [{'position': 0, 'bpm': 120}],
            'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
            'tracks': [{'phonemizer': 'OpenUtau.Core.DefaultPhonemizer', 'singer': ''}],
            'voice_parts': [{
                'track_no': 0,
                'position': 0,
                'notes': [
                    {'position': i * 240, 'duration': 200, 'tone': 60, 'lyric': lyr}
                    for i, lyr in enumerate(('shi', 'da', 're', 'ni', 'de', 'mo', 'ya', 'sa'))
                ],
            }],
            'wave_parts': [],
        }
        romaji_layout = Layout(base_doc)
        self.assertTrue(hasattr(romaji_layout, 'notice'))
        self.assertIn('平假名', romaji_layout.notice)

        kana_doc = json.loads(json.dumps(base_doc))
        for note, kana in zip(kana_doc['voice_parts'][0]['notes'], ('し', 'だ', 'れ', 'に', 'で', 'も', 'や', 'さ')):
            note['lyric'] = kana
        kana_layout = Layout(kana_doc)
        self.assertFalse(hasattr(kana_layout, 'notice'))


if __name__ == '__main__':
    unittest.main()
