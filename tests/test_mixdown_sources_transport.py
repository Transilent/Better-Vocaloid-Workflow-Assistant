import json
import tempfile
from unittest.mock import Mock, patch
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from vwa.mixdown import mixdown_sources as sources, mixdown_transport as transport


class MixdownTests(unittest.TestCase):
    def test_audio_limits(self):
        limit = 8000 * sources.MAX_SOURCE_SECONDS
        # Wave U2 (CM-5): multichannel (>=1ch) audio is accepted for FFmpeg stereo downmix; 0ch is still rejected.
        for rate, channels, frames in [(7999, 1, 1), (384001, 1, 1), (8000, 0, 1),
                                       (8000, 1, 0), (8000, 2, limit + 1)]:
            with self.subTest(rate=rate, channels=channels, frames=frames), self.assertRaises(ValueError):
                sources._valid_audio_info(sources._AudioInfo(Path('a.wav'), rate, channels, frames))
        info = sources._AudioInfo(Path('a.wav'), 8000, 2, limit)
        self.assertIs(sources._valid_audio_info(info), info)
        mc = sources._AudioInfo(Path('surround.wav'), 48000, 6, 48000)
        self.assertIs(sources._valid_audio_info(mc), mc)

    def test_cache_members_must_be_leaf_names(self):
        for name in ('', '.', '..', '../clip.wav', 'dir/clip.wav'):
            self.assertFalse(sources._safe_cached_name(name))
        self.assertTrue(sources._safe_cached_name('clip.wav'))

    def test_bounded_event_drain_keeps_order(self):
        client = transport.ResidentProcessClient()
        for seq in range(3):
            client._receive_event({'seq': seq})
        self.assertEqual(client.poll(max_events=2), [{'seq': 0}, {'seq': 1}])
        self.assertEqual(client.poll(), [{'seq': 2}])
        self.assertEqual(client.poll(), [])

    def test_disconnect_and_reconnect(self):
        client = transport.ResidentProcessClient()
        with self.assertRaises(transport.ServiceUnavailable):
            client._send({})
        process = client._process = Mock()
        process.poll.return_value = None
        client._ready = {'ready': True}
        self.assertEqual(client.start(), client._ready)
        process.stdin.write.side_effect = BrokenPipeError
        with self.assertRaises(transport.ServiceUnavailable):
            client._send({})
        process.poll.return_value = process.returncode = 1
        self.assertEqual(client.close(), 1)
        self.assertIsNone(client.ready)
        process.stdin = Mock()
        process.poll.return_value = None
        client._send({'cmd': 'play'})
        sent = json.loads(process.stdin.write.call_args.args[0])
        self.assertEqual(sent, {'cmd': 'play', 'protocol': transport.PROTOCOL_VERSION})

    def test_failed_startup_force_stop_does_not_permanently_close_client(self):
        client = transport.ResidentProcessClient()
        proc = Mock()
        proc.poll.return_value = 1
        proc.stdin = proc.stdout = proc.stderr = None
        client._process = proc
        client._force_stop()
        self.assertFalse(client._closing)
        self.assertIsNone(client._process)
        # Client must remain reusable for subsequent start() retries.
        alive = Mock()
        alive.poll.return_value = None
        client._process = alive
        client._ready = {'ready': True}
        self.assertEqual(client.start(), {'ready': True})

    def test_audio_profile_validation_migration_and_roundtrip(self):
        from vwa.app import vwa_config
        from vwa.mixdown.audio_device_recovery import resolve_audio_output_profile
        from vwa.state import workspace_settings

        for raw in ({'audio_buffer_profile': 'fast', 'audio_exclusive_mode': 1},
                    {'hardware': {'audio_buffer_profile': [], 'audio_exclusive_mode': 'false'}}):
            clean, warnings, _ = vwa_config.validate_and_migrate(raw)
            self.assertEqual(clean['audio_buffer_profile'], 'balanced')
            self.assertIs(clean['audio_exclusive_mode'], False)
            self.assertTrue(any('audio_buffer_profile' in warning for warning in warnings))
            self.assertTrue(any('audio_exclusive_mode' in warning for warning in warnings))

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            self.assertEqual(resolve_audio_output_profile(root), dict(
                period_frames=512, block_frames=512, capacity_frames=16384, share_mode='shared'))
            config = root / 'config.json'
            config.write_text(json.dumps(dict(audio_buffer_profile='safe', audio_exclusive_mode=True)), encoding='utf8')
            with patch.object(workspace_settings, 'DATA_ROOT', root):
                settings = workspace_settings.SettingsState([('Auto', 'auto')])
                self.assertEqual(settings.values['audio_buffer_profile'], 'safe')
                self.assertIs(settings.values['audio_exclusive_mode'], True)
                with self.assertRaises(ValueError):
                    settings.save('audio_buffer_profile', 'fast')
                with self.assertRaises(ValueError):
                    settings.save('audio_exclusive_mode', 'false')
                for name, frames in (('low', 256), ('balanced', 512), ('safe', 1024)):
                    settings.save('audio_buffer_profile', name)
                    stored = json.loads(config.read_bytes())
                    self.assertNotIn('audio_buffer_profile', stored)
                    self.assertEqual(stored['hardware']['audio_buffer_profile'], name)
                    self.assertIs(stored['hardware']['audio_exclusive_mode'], True)
                    self.assertEqual(resolve_audio_output_profile(root), dict(
                        period_frames=frames, block_frames=frames, capacity_frames=frames * 32,
                        share_mode='exclusive'))
                settings.save('audio_exclusive_mode', False)
                self.assertEqual(resolve_audio_output_profile(root)['share_mode'], 'shared')

    def test_exclusive_retries_target_then_default_then_safe_period(self):
        from vwa.app import vwa_config
        from vwa.mixdown import audio_device_recovery as recovery
        from vwa.mixdown.mixdown_native_output import NativeOutputError

        output = Mock(side_effect=[NativeOutputError('busy')] * 3 + ['opened'])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vwa_config.save_config_changes({'audio_buffer_profile': 'low', 'audio_exclusive_mode': True}, root)
            with patch.object(recovery, 'resolve_device_index', return_value=3), \
                    patch('vwa.mixdown.mixdown_native_output.NativeOutput', output), \
                    self.assertLogs(recovery.__name__, level='WARNING') as logs:
                self.assertEqual(recovery.make_wasapi_output('fake.dll', 48000, root=root), 'opened')
            self.assertIn('exclusive', ' '.join(logs.output).lower())
            self.assertIn('shared', ' '.join(logs.output).lower())
            calls = [call.kwargs for call in output.call_args_list]
            self.assertEqual([(kw.get('device_index', -1), kw['period_frames'], kw['share_mode'])
                              for kw in calls], [(3, 256, 'exclusive'), (3, 256, 'shared'),
                                                 (-1, 256, 'shared'), (-1, 2048, 'shared')])
            self.assertTrue(all(kw['capacity_frames'] == 8192 for kw in calls))
            explicit = Mock()
            recovery.open_wasapi_output('fake.dll', 48000, capacity_frames=4096, period_frames=128,
                                        share_mode='shared', root=root, output_cls=explicit)
            explicit.assert_called_once_with('fake.dll', sample_rate=48000, channels=2, capacity_frames=4096,
                                             period_frames=128, mode='wasapi', share_mode='shared')

    def test_open_wasapi_output_falls_back_to_default_device_and_larger_period(self):
        from vwa.mixdown import audio_device_recovery as recovery
        from vwa.mixdown.mixdown_native_output import NativeOutputError

        self.assertTrue(recovery.is_recoverable_device_error('WASAPI output callback stopped responding'))
        self.assertTrue(recovery.is_recoverable_device_error('ma_device_init(shared WASAPI) failed: Device busy (-300)'))

        calls = []

        class FakeOutput:
            def __init__(self, dll_path, **kwargs):
                calls.append(dict(kwargs))
                if len(calls) < 3:
                    raise NativeOutputError('ma_device_init(shared WASAPI) failed')

        with patch.object(recovery, 'resolve_device_index', return_value=2):
            out = recovery.open_wasapi_output(
                'fake.dll', sample_rate=48000, channels=2,
                capacity_frames=16384, period_frames=512, share_mode='shared', output_cls=FakeOutput,
            )
        self.assertIsInstance(out, FakeOutput)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].get('device_index'), 2)
        self.assertEqual(calls[0].get('period_frames'), 512)
        self.assertNotIn('device_index', calls[1])
        self.assertEqual(calls[1].get('period_frames'), 512)
        self.assertNotIn('device_index', calls[2])
        self.assertEqual(calls[2].get('period_frames'), 2048)


if __name__ == '__main__':
    unittest.main()
