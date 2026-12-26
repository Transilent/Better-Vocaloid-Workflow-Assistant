"""Targeted regression tests for Phase 2A backend modernization."""
from __future__ import annotations

from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import math
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request

import numpy as np


class Phase2ABackendModernizationTests(unittest.TestCase):
    def test_win32_terminate_kernel32_has_explicit_signatures(self):
        if os.name != 'nt':
            self.skipTest('Windows-only ctypes check')
        from vwa.app import process_control

        kernel = process_control._terminate_kernel32()
        for name in (
            'CreateToolhelp32Snapshot', 'Process32FirstW', 'Process32NextW',
            'CloseHandle', 'OpenProcess', 'GetProcessTimes',
            'TerminateProcess', 'GetExitCodeProcess',
        ):
            fn = getattr(kernel, name)
            self.assertIsNotNone(fn.argtypes, f'{name} missing argtypes')
            self.assertIsNotNone(fn.restype, f'{name} missing restype')

    def test_eq_sosfreqz_matches_analytical_rbj_response(self):
        from vwa.mixdown import mixdown_nodes as eq
        from vwa.mixdown import mixdown_workspace_state as ws

        bands = [
            {'type': 'highpass', 'freq_hz': 85.0, 'gain_db': 0.0, 'q': 0.707, 'enabled': True},
            {'type': 'lowshelf', 'freq_hz': 160.0, 'gain_db': -2.5, 'q': 0.8, 'enabled': True},
            {'type': 'bell', 'freq_hz': 2800.0, 'gain_db': 3.5, 'q': 1.4, 'enabled': True},
            {'type': 'bell', 'freq_hz': 550.0, 'gain_db': -6.0, 'q': 2.0, 'enabled': False},
            {'type': 'highshelf', 'freq_hz': 9500.0, 'gain_db': 2.25, 'q': 0.7, 'enabled': True},
        ]
        for rate in (44100.0, 48000.0):
            freqs = eq.logarithmic_frequencies(128, sample_rate=rate)
            actual = eq.frequency_response_db(bands, freqs, sample_rate=rate, enabled_only=True)
            expected = [0.0 for _ in freqs]
            for index, raw in enumerate(bands):
                band = eq.normalize_band(raw, index, sample_rate=rate)
                if not band['enabled']:
                    continue
                b0, b1, b2, a0, a1, a2 = eq.biquad_coefficients(band, rate)
                for i, freq in enumerate(freqs):
                    omega = 2.0 * math.pi * freq / rate
                    z1 = complex(math.cos(omega), -math.sin(omega))
                    z2 = z1 * z1
                    mag = abs(b0 + b1 * z1 + b2 * z2) / max(abs(a0 + a1 * z1 + a2 * z2), 1e-15)
                    expected[i] += 20.0 * math.log10(max(mag, 1e-15))
            max_diff = max(abs(a - b) for a, b in zip(actual, expected, strict=True))
            self.assertLess(max_diff, 1e-6, f'EQ response drift at {rate} Hz: {max_diff}')

            curve = ws.eq_curve(bands, sample_rate=rate, points=128)
            self.assertEqual(len(curve), 128)
            for pt, ref_db in zip(curve, expected, strict=True):
                self.assertAlmostEqual(pt['y'], round(ref_db, 5), places=5)

    def test_streaming_meter_fast_path_and_k_weighting_single_source(self):
        from vwa.analysis import vocal_analyzer
        from vwa.mixdown import mixdown_metering as metering

        self.assertEqual(vocal_analyzer._k_weighting(48000), metering.k_weighting_sos(48000))
        rate = 48000
        t = np.arange(rate * 2, dtype=np.float64) / rate
        left = 0.25 * np.sin(2.0 * np.pi * 440.0 * t) + 0.08 * np.sin(2.0 * np.pi * 1760.0 * t)
        right = 0.22 * np.sin(2.0 * np.pi * 554.37 * t) + 0.06 * np.sin(2.0 * np.pi * 2217.46 * t)
        stereo = np.column_stack((left, right)).astype(np.float32)

        full = metering.StreamingMeter(rate, channels=2, measure_peak=True)
        fast = metering.StreamingMeter(rate, channels=2, measure_peak=False)
        for pos in range(0, len(stereo), 4096):
            chunk = stereo[pos:pos + 4096]
            full.observe(chunk, start_frame=pos)
            fast.observe(chunk, start_frame=pos)
        r_full = full.report()
        r_fast = fast.report()
        self.assertEqual(r_full['status'], 'measured')
        self.assertEqual(r_fast['status'], 'measured')
        self.assertAlmostEqual(r_full['integrated_lufs'], r_fast['integrated_lufs'], places=10)
        self.assertIsNotNone(r_full['true_peak_dbtp'])
        self.assertIsNone(r_fast['true_peak_dbtp'])

    def test_compare_range_runs_strictly_in_memory_without_measure_file(self):
        from vwa.mixdown import graph_engine, mixdown_ffmpeg, mixdown_loudness

        rate = 48000
        frames = rate * 2
        t = np.arange(frames, dtype=np.float32) / rate
        base = np.column_stack((0.18 * np.sin(2.0 * np.pi * 440.0 * t), 0.18 * np.sin(2.0 * np.pi * 440.0 * t)))

        class FakeGraph:
            def __init__(self, request, _cache_dir, **_kwargs):
                self.sample_rate = rate
                self.source_token = 'tok-1'
                self.duration_frames = frames
                self.channels = 2
                self.gain = float(request['gain'])
                self.pos = 0

            def seek(self, frame):
                self.pos = frame

            def render_block(self, count, capture_telemetry=False):
                del capture_telemetry
                chunk = base[self.pos:self.pos + count] * self.gain
                self.pos += len(chunk)
                return chunk

            def close(self):
                pass

        with patch.object(mixdown_ffmpeg, '_ffmpeg_executable', return_value='ffmpeg-unused'), \
             patch.object(graph_engine, 'MixGraph', side_effect=FakeGraph), \
             patch.object(mixdown_loudness, 'measure_file', side_effect=AssertionError('must not invoke ffmpeg')):
            result = mixdown_loudness.compare_range(
                {'gain': 1.0}, {'gain': 2.0}, 0, 2000, cache_dir='.',
            )
        self.assertEqual(result['status'], 'ready')
        self.assertAlmostEqual(result['lufs']['B'] - result['lufs']['A'], 6.02, delta=0.05)
        self.assertEqual(result['trim_db']['A'], 0.0)
        self.assertAlmostEqual(result['trim_db']['B'], -6.0, delta=0.1)

    def test_unified_midi_pairing_and_tempo_timeline(self):
        import mido
        from vwa.formats import lyrics_io, midi_io, project_score_reader

        midi = midi_io.new_midi(type=1, ticks_per_beat=480)
        track = mido.MidiTrack([
            mido.MetaMessage('set_tempo', tempo=500_000, time=0),
            mido.MetaMessage('lyrics', text='la', time=0),
            mido.Message('note_on', channel=0, note=60, velocity=100, time=0),
            mido.Message('note_on', channel=0, note=60, velocity=90, time=240),
            mido.Message('note_off', channel=0, note=60, velocity=0, time=240),
            mido.Message('note_off', channel=0, note=60, velocity=0, time=240),
            mido.Message('note_off', channel=0, note=64, velocity=0, time=0),
            mido.MetaMessage('end_of_track', time=0),
        ])
        midi.tracks.append(track)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            path = Path(tmp) / 'overlap.mid'
            midi_io.write_midi(midi, path)
            parsed = project_score_reader._parse_midi(path.read_bytes(), str(path))
            self.assertEqual(len(parsed.tracks[0].notes), 2)
            self.assertTrue(all(n.pairing_ambiguous for n in parsed.tracks[0].notes))
            self.assertTrue(any(i['code'] == 'orphan_note_off' for i in parsed.integrity_issues))
            with self.assertRaises(ValueError):
                midi_io.inspect_midi(path)

            cues = lyrics_io.midi_cues(path)
            self.assertEqual(len(cues), 1)
            self.assertEqual(cues[0].text, 'la')

        positions, points = midi_io.build_tempo_timeline(
            [{'tick': 0, 'tempo_microseconds_per_quarter': 500_000},
             {'tick': 480, 'tempo_microseconds_per_quarter': 250_000}],
            480,
        )
        self.assertAlmostEqual(midi_io.tick_to_seconds(480, positions, points, 480), 0.5, places=6)
        self.assertAlmostEqual(midi_io.tick_to_seconds(960, positions, points, 480), 0.75, places=6)

    def test_pooled_http_transfer_keepalive_redirects_and_ssrf_guard(self):
        from vwa.app import http_transfer, operation_diagnostics as diag, vwa_net

        payload = b'0123456789abcdef' * 256
        seen_connections = set()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_args):
                pass

            def do_GET(self):
                seen_connections.add(self.client_address)
                if self.path == '/redir':
                    self.send_response(302)
                    self.send_header('Location', '/ok')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                if self.path == '/unsafe':
                    self.send_response(302)
                    self.send_header('Location', 'https://127.0.0.1/secret')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                if self.path == '/missing':
                    self.send_response(404)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        http_transfer.close_sessions()
        try:
            redirects = []
            with http_transfer.pooled_urlopen(
                Request(base + '/redir'), timeout=5, allow_system_proxy=False, on_redirect=redirects.append
            ) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.geturl(), base + '/ok')
                self.assertEqual(resp.read(), payload)
            self.assertEqual(redirects, [base + '/ok'])

            for _ in range(3):
                with http_transfer.pooled_urlopen(Request(base + '/ok'), timeout=5, allow_system_proxy=False) as resp:
                    self.assertEqual(resp.read(), payload)
            # Keep-Alive pooling reuses the same TCP connection across requests.
            self.assertEqual(len(seen_connections), 1)

            with self.assertRaises(HTTPError) as ctx:
                http_transfer.pooled_urlopen(Request(base + '/missing'), timeout=5, allow_system_proxy=False)
            self.assertEqual(ctx.exception.code, 404)

            with self.assertRaises(OSError):
                http_transfer.pooled_urlopen(
                    Request(base + '/unsafe'), timeout=5, allow_system_proxy=False, public_download=True
                )

            # Custom opener must always win over pooled default; default upgrades to pooled_urlopen.
            custom = Mock()
            self.assertIs(http_transfer.resolve_transfer_opener(custom, vwa_net.direct_urlopen, 'https://example.org/a'), custom)
            resolved = http_transfer.resolve_transfer_opener(None, vwa_net.direct_urlopen, 'https://example.org/a')
            self.assertIsInstance(resolved, partial)
            self.assertIs(resolved.func, http_transfer.pooled_urlopen)
            self.assertTrue(resolved.keywords.get('public_download'))

            # DownloadTrace recognizes pooled_urlopen as supporting on_redirect.
            self.assertTrue(getattr(http_transfer.pooled_urlopen, '_vwa_supports_on_redirect', False))
            trace = diag.DownloadTrace(resolved, 'https://github.com/a', {'name': 'VWA-App-Update-v4.0.0.zip'}, 'single')
            self.assertEqual(trace.origin, 'github.com')
        finally:
            http_transfer.close_sessions()
            server.shutdown()
            server.server_close()

    def test_chorus_cached_rmvpe_f0_projection_and_render_passthrough(self):
        from vwa.analysis.vocal_analyzer import PitchResult
        from vwa.chorus import chorus_audio, chorus_pitch_dsp
        from vwa.chorus.chorus_project import ChorusProject, Edit, Recording
        import soundfile as sf

        midi = np.array([69.0, 69.0, np.nan, np.nan, 71.0, 71.0], dtype=np.float64)
        voiced = np.array([True, True, False, False, True, True], dtype=bool)
        f0 = chorus_audio._sample_f0_hz_from_pitch(PitchResult(0.01, midi, voiced), 1000, 60)
        self.assertIsNotNone(f0)
        self.assertAlmostEqual(float(f0[5]), 440.0, places=3)
        self.assertEqual(float(f0[25]), 0.0)
        self.assertAlmostEqual(float(f0[45]), 440.0 * (2.0 ** (2.0 / 12.0)), places=2)

        clean = chorus_pitch_dsp._sanitize_f0_hz(np.array([np.nan, 20.0, 220.0, 3000.0]), 4)
        self.assertEqual(clean.tolist(), [0.0, 0.0, 220.0, 0.0])

        rate = 44100
        t = np.arange(rate, dtype=np.float32) / rate
        vocal = (0.25 * np.sin(2.0 * np.pi * 220.0 * t) + 0.12 * np.sin(2.0 * np.pi * 440.0 * t))[:, None]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            wav = Path(tmp) / 'lead.wav'
            sf.write(wav, vocal, rate, subtype='FLOAT')
            track = Recording.read(wav, 'vocal', identity='t1')
            project = ChorusProject(
                tracks=(track,),
                edits=(Edit('t1', 'pitch', 0.1, 0.8, 3.0),),
                pitch_engine='signalsmith',
            )
            fake_pitch = PitchResult(0.01, np.full(100, 57.0, dtype=np.float64), np.ones(100, dtype=bool))
            captured = []
            real_render = chorus_pitch_dsp.render_continuous_pitch

            def spy(clip, sr, shift, check, **kwargs):
                captured.append(kwargs.get('f0_hz'))
                return real_render(clip, sr, shift, check, **kwargs)

            with patch('vwa.analysis.vocal_analyzer.cached_rmvpe_pitch', return_value=fake_pitch), \
                 patch('vwa.chorus.chorus_pitch_dsp.render_continuous_pitch', side_effect=spy):
                rendered = chorus_audio.render_track(project, track, 'pitch')

            self.assertEqual(rendered.shape, (rate, 1))
            self.assertTrue(np.isfinite(rendered).all())
            self.assertTrue(captured and captured[0] is not None)
            self.assertAlmostEqual(float(np.median(captured[0])), 220.0, delta=0.5)


if __name__ == '__main__':
    unittest.main()
