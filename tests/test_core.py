"""Regression checks for timekeeping, content integrity and portable paths."""
import unittest
import sys
import json
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
from vwa.app.common import app_path, clean_lyrics, extract_bv, file_hash
from vwa.delivery.publication import load_bundle, validate_content
from tests.support import ensure_fixture
import mido
import numpy as np
from vwa.preparation.mdx import Transform
from vwa.formats.midi_io import merge_voices
from vwa.formats.midi_io import inspect_midi


class CoreTests(unittest.TestCase):
    def test_timekeeping_content_integrity_and_portable_paths(self):
        vendor = str(APP / 'vendor')
        sys.path.insert(0, vendor)
        self.addCleanup(sys.path.remove, vendor)

        default_paths = json.loads((APP / 'packaging/config.example.json').read_bytes())
        assert all(app_path(default_paths[key]).is_relative_to(APP)
                   for key in ('python', 'vocal2midi', 'ffmpeg', 'mdx_model', 'chorus_model'))
        assert extract_bv('https://www.bilibili.com/video/BV1000000000/?x=1') == 'BV1000000000'
        assert clean_lyrics('歌 词，\n测试！') == '歌词测试'
        try:
            app_path('@/../../outside')
        except ValueError:
            pass
        else:
            raise AssertionError('Escaping internal path accepted')
        scratch = APP / 'work/core-tests'
        scratch.mkdir(parents=True, exist_ok=True)
        for voice, pitch in [('lead', 60), ('backing', 67)]:
            midi = mido.MidiFile(ticks_per_beat=480, charset='utf8')
            track = mido.MidiTrack()
            midi.tracks.append(track)
            track.extend([mido.MetaMessage('set_tempo', tempo=500000),
                          mido.MetaMessage('lyrics', text='测', time=240),
                          mido.Message('note_on', note=pitch, velocity=80, time=0),
                          mido.Message('note_off', note=pitch, velocity=0, time=480)])
            midi.save(scratch / (voice + '.mid'))
        # Use the same merging entrypoint as the pipeline.
        merge_voices([('Lead Vocal', scratch / 'lead.mid'), ('Backing Vocal', scratch / 'backing.mid')], scratch / 'voices.mid')
        info = inspect_midi(scratch / 'voices.mid')
        assert info['notes'] == 2 and info['lyrics_events'] == 2
        merged = mido.MidiFile(scratch / 'voices.mid', charset='utf8')
        starts = []
        for track in merged.tracks:
            tick = 0
            for message in track:
                tick += message.time
                if message.type == 'note_on' and message.velocity:
                    starts.append(mido.tick2second(tick, merged.ticks_per_beat, 500000))
        assert starts == [0.25, 0.25], starts
        wave = np.random.default_rng(42).normal(0, .1, (2, 8192)).astype(np.float32)
        stft = Transform(2048, 512)
        rebuilt = stft.inverse(stft.forward(wave, 1025))
        assert rebuilt.shape == wave.shape and np.max(np.abs(wave - rebuilt)) < 1e-5
        bundle = ensure_fixture(APP)
        data = load_bundle(bundle, 'bilibili')
        assert data['final_publish'] == 'human_only' and data['platform_covers']['bilibili']['policy'] == 'contain'
        assert file_hash(bundle / 'cover.jpg') == file_hash(Path(data['cover']['source']))
        assert data['platform_covers']['bilibili']['4:3']['width'] == 1440
        assert data['platform_covers']['bilibili']['4:3']['height'] == 1080
        # Wave U4 (DP-1): title length limits and user-edited media return non-blocking warnings instead of raising.
        title_warnings = validate_content({'title': '字' * 21, 'description': 'STAFF'}, 'xiaohongshu')
        assert title_warnings, 'Expected non-blocking length warning for oversized title'
        video = Path(data['video']['path'])
        with video.open('ab') as stream:
            stream.write(b'integrity-test')
        modified_data = load_bundle(bundle, 'bilibili')
        assert modified_data.get('warnings'), 'Expected non-blocking warning for modified finished video'
        with video.open('r+b') as stream:
            stream.truncate(data['video']['bytes'])
        load_bundle(bundle, 'bilibili')
        print('PASS: portable paths, exact MIDI timing, spectral reconstruction, original cover and video integrity')


if __name__ == '__main__':
    unittest.main()
