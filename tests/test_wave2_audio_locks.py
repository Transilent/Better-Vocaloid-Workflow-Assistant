"""Wave 2 Sub-Package 2.5 regression suite: lock-free audio seek/params, transport, and preview locks."""
from __future__ import annotations

from contextlib import ExitStack, closing
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

import numpy as np

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'
for entry in (SRC, APP, APP / 'tests'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

os.environ.setdefault('VWA_TESTING', '1')
os.environ.setdefault('BVWA_TESTING', '1')

from vwa.mixdown import mixdown_bus, mixdown_realtime_service, mixdown_realtime_session, mixdown_sources, mixdown_transport  # noqa: E402
from vwa.tuning.review_audio_preview import ReviewAudioPreview  # noqa: E402
from vwa.ui.quick_piano_tone import PianoTonePreview  # noqa: E402


def _write_stereo_wav(path: Path, *, frames: int = 48000, rate: int = 48000, freq: float = 330.0) -> Path:
    t = np.arange(frames, dtype=np.float64) / rate
    samples = np.column_stack([
        0.18 * np.sin(2.0 * np.pi * freq * t),
        0.18 * np.cos(2.0 * np.pi * freq * t),
    ])
    pcm = np.rint(samples * 32767.0).astype('<i2')
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(pcm.tobytes())
    return path


class _DummySoundFile:
    def __init__(self, path: str | Path, mode: str = 'r'):
        with wave.open(str(path), 'rb') as stream:
            self.samplerate = stream.getframerate()
            self.channels = stream.getnchannels()
            self.frames = stream.getnframes()
            raw = stream.readframes(self.frames)
        data = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32767.0
        self._audio = data.reshape(-1, self.channels)
        self._pos = 0

    def seek(self, frame: int) -> None:
        self._pos = max(0, min(self.frames, int(frame)))

    def read(self, count: int, *, dtype: str = 'float32', always_2d: bool = True) -> np.ndarray:
        end = min(self.frames, self._pos + int(count))
        chunk = self._audio[self._pos:end].astype(dtype, copy=True)
        self._pos = end
        return chunk if always_2d else chunk

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class _DummySoundFileMod:
    @staticmethod
    def SoundFile(path, mode='r'):
        return _DummySoundFile(path, mode)

    @staticmethod
    def info(path):
        with wave.open(str(path), 'rb') as stream:
            return SimpleNamespace(
                samplerate=stream.getframerate(),
                channels=stream.getnchannels(),
                frames=stream.getnframes(),
            )


class Wave2AudioLocksTests(unittest.TestCase):
    def test_resident_process_client_stderr_storm_close_under_half_second(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-storm-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            worker_mod = root / 'storm_worker.py'
            worker_mod.write_text(
                "import json, sys, threading, time\n"
                "def _worker_main():\n"
                "    sys.stdout.write(json.dumps({'type': 'ready', 'pid': 1}) + '\\n')\n"
                "    sys.stdout.flush()\n"
                "    def storm():\n"
                "        while True:\n"
                "            try:\n"
                "                sys.stderr.write('storm log payload line\\n')\n"
                "                sys.stderr.flush()\n"
                "                time.sleep(0.001)\n"
                "            except Exception:\n"
                "                return\n"
                "    t = threading.Thread(target=storm, daemon=True)\n"
                "    t.start()\n"
                "    while True:\n"
                "        line = sys.stdin.readline()\n"
                "        if not line:\n"
                "            time.sleep(5)\n"
                "            return 0\n",
                encoding='utf-8',
            )

            class _StormClient(mixdown_transport.ResidentProcessClient):
                _WORKER_MODULE = 'storm_worker'

            client = _StormClient(extra_paths=root, startup_timeout=5.0)
            client.start()
            try:
                time.sleep(0.06)
                t0 = time.monotonic()
                client.close(timeout=0.35)
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 0.5, f'close() deadlocked or lagged under stderr storm: {elapsed:.3f}s')
                self.assertFalse(client.is_alive)
            finally:
                if client.is_alive:
                    client.close(timeout=0.5)

    def test_vocal_bus_seek_and_apply_parameters_lock_externalized(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-bus-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            ffmpeg_stub = root / 'ffmpeg.exe'
            ffmpeg_stub.write_bytes(b'stub')
            vocal_path = _write_stereo_wav(root / 'vocal.wav', frames=96000, freq=440.0)
            backing_path = _write_stereo_wav(root / 'backing.wav', frames=96000, freq=220.0)
            request = {
                'vocals': [{'path': str(vocal_path), 'gain_db': -3.0, 'pan': 0.0, 'offset_seconds': 0.0, 'reverb_send': 0.4}],
                'instrumental_path': str(backing_path),
                'instrumental_db': -6.0,
                'output_path': str(root / 'mix.wav'),
                'width': 1.0,
                'compression_strength': 0.4,
                'eq_low_cut_hz': 0.0,
                'eq_presence_db': 0.0,
                'reverb_enabled': True,
                'reverb_mix': 0.25,
                'reverb_profile': 'natural',
                'reverb_predelay_ms': 12.0,
                'eq_bands': [{'type': 'bell', 'freq_hz': 1200.0, 'gain_db': 2.0, 'q': 1.0, 'enabled': True}],
            }

            def passthrough_decode(source, destination, _sr, _ch, _ff, _log, _cancel):
                shutil.copy2(source, destination)
                return _DummySoundFileMod.info(destination)

            with (
                patch.object(mixdown_sources, '_decode_to_float_wav', side_effect=passthrough_decode),
                patch.object(mixdown_sources, '_decoder_identity', return_value='dummy-decoder'),
            ):
                bus = mixdown_bus.VocalBus(
                    request,
                    root / 'cache',
                    numpy=np,
                    soundfile=_DummySoundFileMod,
                    pedalboard=None,
                    ffmpeg=ffmpeg_stub,
                    measure_reverb=False,
                )
                self.addCleanup(bus.close)

                # Slow down _build_slots during seek() to confirm snapshot() never blocks waiting for warmup.
                orig_build_slots = bus._build_slots
                in_slow_build = threading.Event()

                def slow_build(*args, **kwargs):
                    in_slow_build.set()
                    time.sleep(0.18)
                    return orig_build_slots(*args, **kwargs)

                max_wait = 0.0
                stop_reader = threading.Event()
                reader_errors = []

                def reader():
                    nonlocal max_wait
                    while not stop_reader.is_set():
                        t0 = time.perf_counter()
                        try:
                            snap = bus.snapshot()
                            assert snap['sample_rate'] == 48000
                        except Exception as exc:
                            reader_errors.append(exc)
                            return
                        dt = time.perf_counter() - t0
                        if dt > max_wait:
                            max_wait = dt
                        time.sleep(0.002)

                reader_thread = threading.Thread(target=reader, daemon=True)
                reader_thread.start()
                try:
                    with patch.object(bus, '_build_slots', side_effect=slow_build):
                        bus.seek(60000)
                finally:
                    stop_reader.set()
                    reader_thread.join(timeout=2.0)

                self.assertTrue(in_slow_build.is_set())
                self.assertFalse(reader_errors, reader_errors)
                self.assertLess(max_wait, 0.05, f'VocalBus._lock was held across seek warmup: max_wait={max_wait:.3f}s')
                pcm = bus.render(512)
                self.assertEqual(pcm.shape, (512, 2))
                self.assertTrue(np.isfinite(pcm).all())

                # Verify apply_parameters unlock-and-reprepare on drifted plan preserves fallback_slot_history.
                edit = dict(request)
                edit['eq_bands'] = [{'type': 'bell', 'freq_hz': 1800.0, 'gain_db': 4.0, 'q': 1.0, 'enabled': True}]
                plan = bus.prepare_parameters(edit)
                bus.render_without_telemetry(4096)
                with patch.object(bus, '_build_slots', side_effect=slow_build):
                    bus.apply_parameters(plan)
                self.assertEqual(bus.last_warmup['strategy'], 'fallback_slot_history')

    def test_realtime_service_and_session_lock_decoupling(self):
        # Prove _RealtimeWorkerServer NEVER holds _condition during emit() or _close_*().
        events = []
        condition_unblocked = {'opening': False, 'close': False}
        server_holder = {}

        def probed_sink(ev):
            events.append(ev)
            srv = server_holder.get('srv')
            if srv is not None and ev.get('type') == 'opening':
                ok = threading.Event()

                def probe():
                    with srv._condition:
                        ok.set()

                t = threading.Thread(target=probe, daemon=True)
                t.start()
                condition_unblocked['opening'] = ok.wait(0.25)

        class _ClosingGraph:
            sample_rate = 8000
            channels = 2
            duration_frames = 8000
            position_frame = 0

            def close(self):
                srv = server_holder['srv']
                ok = threading.Event()

                def probe():
                    with srv._condition:
                        ok.set()

                t = threading.Thread(target=probe, daemon=True)
                t.start()
                condition_unblocked['close'] = ok.wait(0.25)

        class _MockSession:
            def __init__(self, g, *_a, **_kw):
                self._g = g

            def start(self):
                return self

            def set_volume(self, _v):
                pass

            def seek(self, *_a, **_kw):
                return 1

            def snapshot(self):
                return {'state': 'paused', 'native': {'media_frame': 0, 'queued_frames': 0}, 'render_ms': ()}

            def close(self, timeout=5.0):
                self._g.close()

        with ExitStack() as stack:
            srv = mixdown_realtime_service._RealtimeWorkerServer(
                graph_factory=lambda _req, _dir, **_kw: _ClosingGraph(),
                session_factory=lambda g, of, **kw: _MockSession(g),
                output_factory_factory=lambda _g, _s: (lambda: object()),
                event_sink=probed_sink,
                tick_seconds=0.05,
            )
            server_holder['srv'] = srv
            srv.start()
            stack.callback(lambda: (srv._request_stop(), srv._worker_thread.join(timeout=2.0), srv._stop_event.set(), srv._ticker_thread.join(timeout=1.0)))

            srv.handle_command({
                'cmd': 'open', 'request_id': 'g1', 'request': {}, 'cache_dir': str(APP / 'work'), 'dll_path': 'x.dll',
            })
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not any(e.get('type') == 'live_ready' for e in events):
                time.sleep(0.01)
            srv.handle_command({'cmd': 'release', 'request_id': 'g1', 'control_id': 'r1'})
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not any(e.get('type') == 'live_released' for e in events):
                time.sleep(0.01)
        self.assertTrue(condition_unblocked['opening'], '_condition was held during emit()')
        self.assertTrue(condition_unblocked['close'], '_condition was held during _close_resources()')

        # RealtimeAuditionSession pointer-swap snapshot isolation under concurrent reads.
        class _MiniRenderer:
            sample_rate = 8000
            channels = 2
            duration_frames = 1000
            position_frame = 0

            def close(self):
                pass

        class _MiniOutput:
            def close(self):
                pass

            def snapshot(self):
                return {'sample_rate': 8000, 'channels': 2, 'capacity_frames': 1024, 'period_frames': 128, 'media_frame': 0}

        session = mixdown_realtime_session.RealtimeAuditionSession(_MiniRenderer(), _MiniOutput(), block_frames=128)
        state = dict(session.snapshot())
        for idx in range(50):
            state['rendered_frames'] = idx
            session._publish(state)
            snap = session.snapshot()
            self.assertEqual(snap['rendered_frames'], idx)
        session.close()

    def test_piano_tone_strong_ref_and_review_audio_preview_lock_free_unlink(self):
        import ctypes
        from vwa.ui import quick_piano_tone

        played_buffers = []
        stopped = []
        fake_winsound = SimpleNamespace(
            SND_MEMORY=1, SND_ASYNC=2, SND_NODEFAULT=4, SND_PURGE=8, SND_FILENAME=16,
            PlaySound=lambda buf, flags: stopped.append((buf, flags)),
        )
        fake_winmm = SimpleNamespace(
            PlaySoundW=lambda buf, _hmod, flags: (played_buffers.append((buf, flags)), 1)[1],
        )
        fake_windll = SimpleNamespace(winmm=fake_winmm)
        with patch.dict(sys.modules, {'winsound': fake_winsound}), patch.object(ctypes, 'windll', fake_windll, create=True):
            tone = PianoTonePreview(hardware_playback=True)
            self.assertTrue(tone.play(69))
            self.assertIsNotNone(tone._active_wav)
            self.assertEqual(len(played_buffers), 1)
            self.assertIs(quick_piano_tone._playing_buffer, played_buffers[-1][0])
            self.assertEqual(played_buffers[-1][0].raw[:len(tone._active_wav)], tone._active_wav)
            tone.stop()
            self.assertIsNone(tone._active_wav)
            self.assertEqual(stopped, [(None, 0)])

        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-rev-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            src = _write_stereo_wav(root / 'src.wav', frames=24000, rate=48000)
            lock_states = []
            review = ReviewAudioPreview(hardware_playback=True)
            review._player = SimpleNamespace(
                PlaySound=lambda _arg, _flags: lock_states.append(review._lock.locked()),
            )
            slice_wav = _write_stereo_wav(root / 'slice.wav', frames=4800, rate=48000)
            review._path = slice_wav
            review.playing = True
            with patch.object(Path, 'unlink', side_effect=[PermissionError('locked'), None]):
                review.stop()
            self.assertEqual(lock_states, [False], 'PlaySound(None, 0) must run outside self._lock')

            # Concurrent play + stop + expire stress under offscreen (hardware_playback=False).
            stress = ReviewAudioPreview(hardware_playback=False)
            for idx in range(8):
                ok = stress.play(src, 0.0, 0.1, key=f'k-{idx}', pad_sec=0.05, out_dir=root)
                self.assertTrue(ok)
                if idx % 2 == 0:
                    stress._expire(stress._generation)
                else:
                    stress.stop()
            stress.cleanup()
            self.assertFalse(stress.playing)


if __name__ == '__main__':
    unittest.main(verbosity=2)
