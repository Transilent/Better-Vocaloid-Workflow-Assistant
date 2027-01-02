"""Tests for the mix PCM contract and its source adapters."""
from pathlib import Path
import tempfile
import unittest

import numpy as np
import soundfile as sf


class ChoreographyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mix = self.root / 'mix.wav'
        sf.write(self.mix, np.zeros(96000), 48000)

    def test_mix_selection_origin_is_preserved(self):
        from contextlib import nullcontext
        from unittest import mock

        from vwa.mixdown.mixdown_export import render_wav
        from vwa.mixdown.mixdown_ffmpeg import MixdownError, _ffmpeg_executable
        from vwa.mixdown.mixdown_handoff_service import build_export_receipt
        from vwa.state.project_state import update_project

        output = self.root / 'selection.wav'
        request = dict(vocals=[dict(path=str(self.mix), gain_db=0, offset_seconds=0)],
                       output_path=str(output), instrumental_db=0, eq_low_cut_hz=0,
                       eq_presence_db=0, compression_strength=0, reverb_mix=0,
                       preview_start_seconds=.25, preview_duration_seconds=1)
        try:
            ffmpeg = _ffmpeg_executable()
            patch_ctx = nullcontext()
        except MixdownError:
            ffmpeg = self.root / 'missing-ffmpeg.exe'

            class _StubGraph:
                sample_rate = 48000
                channels = 1
                duration_frames = 96000
                effects_backend = 'stub'

                def __init__(self, *args, **kwargs):
                    self.cursor = 0

                def seek(self, frame):
                    self.cursor = int(frame)

                def render_block(self, count, *, capture_telemetry=False):
                    n = min(int(count), max(0, self.duration_frames - self.cursor))
                    self.cursor += n
                    return np.zeros((n, self.channels), dtype=np.float32)

                def loudness(self):
                    return {'integrated_lufs': -18.0, 'true_peak_dbtp': -6.0, 'true_peak_time_ms': 0.0}

                def close(self):
                    pass

            patch_ctx = mock.patch('vwa.mixdown.graph_engine.MixGraph', _StubGraph)

        with patch_ctx:
            report = render_wav(request, ffmpeg=ffmpeg)
        receipt = build_export_receipt(report, {}, [], [])
        rate = sf.info(output).samplerate
        self.assertEqual(receipt['timeline'], dict(schema='vwa.mix_timeline/v1', sample_rate=rate,
                                                  render_start_frame=rate // 4, render_end_frame=5 * rate // 4,
                                                  rendered_frames=rate, source_domain='mix_graph'))
        update_project(self.root, {'mixdown': dict(last_export_path=str(output), timeline=receipt['timeline'],
                                                  output_sha256=receipt['output_sha256'])})
        from vwa.delivery.choreography_sources import build_song_choreography
        ir = build_song_choreography(self.root, mix_audio_path=output)
        self.assertEqual(ir.clock.render_start_frame, rate // 4)
        self.assertEqual(ir.maps[0].offset_frames, -rate // 4)
        self.assertEqual(ir.maps[0].status, 'verified')
        from vwa.delivery.choreography_sources import cues_for_rendered_mix
        from vwa.formats.lyrics_io import Cue, TimedWord
        cues = [Cue(.1, .2, 'before'), Cue(.5, 2, 'song', (TimedWord(.5, .75, 'song'),))]
        selected = cues_for_rendered_mix(self.root, output, cues)
        self.assertEqual(selected, [Cue(.25, 1., 'song', (TimedWord(.25, .5, 'song'),))])
        sf.write(output, np.ones(rate), rate)
        stale = build_song_choreography(self.root, mix_audio_path=output)
        self.assertEqual(stale.maps[0].status, 'unresolved')
        self.assertEqual(stale.clock.render_start_frame, 0)
        self.assertEqual(cues_for_rendered_mix(self.root, output, cues), cues)

    def test_choreography_ir_roundtrip_and_validation(self):
        from vwa.delivery.choreography import (
            BeatPoint, SectionSpan, SongChoreographyIR, load_choreography, load_overrides,
            save_choreography, save_overrides,
        )
        from vwa.delivery.choreography_sources import build_song_choreography
        source = self.root / 'timed.lrc'
        source.write_text('[00:00.10]<00:00.10>One <00:00.50>two<00:00.90>')
        ir = build_song_choreography(self.root, mix_audio_path=self.mix, lyrics_source=source)
        ir.beats.append(BeatPoint(frame=24000))
        ir.sections.append(SectionSpan(start=0, end=48000, label='verse'))
        self.assertEqual(ir.lyrics[0].tokens[1].start, 24000)
        path = self.root / 'delivery/choreography.json'
        save_choreography(path, ir)
        self.assertEqual(load_choreography(path), ir)
        overrides = path.with_name('choreography.overrides.json')
        self.assertEqual(load_overrides(overrides), {})
        save_overrides(overrides, {'edited': True})
        self.assertEqual(load_overrides(overrides), {'edited': True})
        for target, key, bad in [
            (('clock',), 'sample_rate', True), (('clock',), 'duration_frames', -1),
            (('assets', 'mix'), 'path', '../mix.wav'), (('assets', 'mix'), 'sha256', 'x'),
            (('maps', 0), 'scale_den', 0), (('maps', 0), 'confidence', float('nan')),
            (('lyrics', 0), 'timing', 'bogus'), (('lyrics', 0), 'map_id', 'missing'),
        ]:
            with self.subTest(target=target, key=key):
                doc = ir.to_dict()
                node = doc
                for index in target:
                    node = node[index]
                node[key] = bad
                with self.assertRaises(ValueError):
                    SongChoreographyIR.from_dict(doc)
        # Wave U4 (DP-5): out-of-bounds spans and beats are clamped/normalized with warnings instead of crashing.
        for target, key, oob in [
            (('lyrics', 0, 'tokens', 0), 'end', 999999),
            (('beats', 0), 'frame', 96000),
            (('sections', 0), 'end', 0),
        ]:
            with self.subTest(clamped_target=target, key=key):
                doc = ir.to_dict()
                node = doc
                for index in target:
                    node = node[index]
                node[key] = oob
                normalized = SongChoreographyIR.from_dict(doc)
                self.assertTrue(normalized.warnings)

    def test_video_offset_is_not_applied_to_still_twice(self):
        from vwa.delivery.choreography import apply_video_offset_to_mix_frame
        from vwa.delivery.choreography_sources import build_song_choreography
        source = self.root / 'line.lrc'
        source.write_text('[00:00.50]first')
        ir = build_song_choreography(self.root, mix_audio_path=self.mix, video_offset_ms=100)
        self.assertEqual(ir.lyrics[0].start, 24000)
        self.assertEqual(apply_video_offset_to_mix_frame(24000, 48000, 100), 28800)
        self.assertEqual(apply_video_offset_to_mix_frame(24000, 48000, 100, mode='still'), 24000)

    def test_core_delivery_imports_without_export_runtime(self):
        import subprocess
        import sys
        source = Path(__file__).resolve().parents[1] / 'src'
        code = """
import sys
sys.path.insert(0, sys.argv[1])
class DenyExport:
    def find_spec(self, fullname, *args):
        if fullname.split('.')[0] in {'libresvip', 'pysubs2', 'PIL', 'torch', 'pypinyin', 'wanakana'}:
            raise AssertionError(fullname)
sys.meta_path.insert(0, DenyExport())
from vwa.delivery import choreography, timebase, pv_still, pv_lyrics, choreography_sources, jizura_studio
"""
        subprocess.run([sys.executable, '-B', '-c', code, str(source)], timeout=30, check=True)

    def test_extended_score_loader_is_process_local(self):
        import os
        import sys
        from vwa.app.common import ROOT
        from vwa.delivery.pv_lyrics import load_timed_cues
        from vwa.formats.conversion_registry import export_runtime

        if not export_runtime(ROOT):
            self.skipTest('Export component unavailable')
        source = self.root / 'example.ust'
        source.write_text('[#VERSION]\nUST Version1.2\n[#SETTING]\nTempo=120.00\nTracks=1\n'
                          '[#0000]\nLength=480\nLyric=a\nNoteNum=60\n'
                          '[#0001]\nLength=480\nLyric=b\nNoteNum=61\nTempo=60\n[#TRACKEND]\n')
        before = list(sys.path), os.getenv('APPDATA'), os.getenv('LOCALAPPDATA')
        cues = load_timed_cues(source)
        self.assertEqual([(c.start, c.end) for c in cues], [(0, .5), (.5, 1.5)])
        self.assertEqual(before, (sys.path, os.getenv('APPDATA'), os.getenv('LOCALAPPDATA')))

    def test_source_priority_and_invalid_metadata(self):
        import json
        from vwa.delivery.choreography_sources import build_song_choreography
        lead = self.root / 'midi/lead'
        lead.mkdir(parents=True)
        (lead / 'lead.quality.json').write_text(json.dumps({'syllables': [
            dict(start=.1, end=.4, lyric='hello'), dict(start=.5, end=.8, lyric='world')]}))
        (lead / 'report.json').write_text('{"tempo": -1, "phrases": 123}')
        (lead / 'lead.pitch.npz').write_bytes(b'invalid')
        line = self.root / 'line.lrc'
        line.write_text('[00:00.01]line')
        def build():
            return build_song_choreography(self.root, mix_audio_path=self.mix)

        ir = build()
        self.assertEqual(ir.lyrics[0].tokens[0].text, 'hello')
        self.assertTrue(any('pitch' in w for w in ir.warnings))
        self.assertTrue(any('report' in w for w in ir.warnings))
        (self.root / 'words.lrc').write_text('[00:00.05]<00:00.05>word<00:00.15>')
        self.assertEqual(build().lyrics[0].tokens[0].text, 'word')
        explicit = build_song_choreography(self.root, mix_audio_path=self.mix, lyrics_source=line)
        self.assertEqual(explicit.lyrics[0].text, 'line')
        (self.root / 'words.lrc').write_text('invalid')
        (lead / 'lead.quality.json').write_text('{"syllables": [{"start":-1}]}')
        (lead / 'lead.csv').write_text('onset,offset,pitch,lyric\n0.5,0.8,60,CSV')
        self.assertEqual(build().lyrics[0].text, 'CSV')


if __name__ == '__main__':
    unittest.main()
