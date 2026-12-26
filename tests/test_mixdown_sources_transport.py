import json
from unittest.mock import Mock
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from vwa.mixdown import mixdown_sources as sources, mixdown_transport as transport


class MixdownTests(unittest.TestCase):
    def test_audio_limits(self):
        limit = 8000 * sources.MAX_SOURCE_SECONDS
        for rate, channels, frames in [(7999, 1, 1), (384001, 1, 1), (8000, 3, 1),
                                       (8000, 1, 0), (8000, 2, limit + 1)]:
            with self.subTest(rate=rate, channels=channels, frames=frames), self.assertRaises(ValueError):
                sources._valid_audio_info(sources._AudioInfo(Path('a.wav'), rate, channels, frames))
        info = sources._AudioInfo(Path('a.wav'), 8000, 2, limit)
        self.assertIs(sources._valid_audio_info(info), info)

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


if __name__ == '__main__':
    unittest.main()
