"""Delivery regressions exercised without a window or encoder."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from vwa.delivery import pv_lyrics, pv_still
from vwa.formats.lyrics_io import Cue, lrc, score_cues


class PvTimingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_still_subtitles_receive_target_frame_rate(self):
        image, audio = self.root / 'art.png', self.root / 'mix.wav'
        image.touch()
        audio.touch()
        with patch.object(pv_still, 'probe_audio_duration', return_value=1), \
                patch.object(pv_still, 'detect_h264_encoder', return_value=('test', [])), \
                patch.object(pv_still, '_run_ffmpeg_progress', side_effect=InterruptedError) as run:
            for fps in (30, 60):
                with self.assertRaises(InterruptedError):
                    pv_still.render_still_pv(image, audio, self.root / 'out.mp4', ffmpeg_path='ffmpeg',
                                             fps=fps, ass_text='lyrics', subtle_zoom=False, spectrum_bar=False)
                command = run.call_args.args[0]
                self.assertEqual(command[command.index('-framerate') + 1], str(fps))
                self.assertIn("ass='", command[command.index('-filter_complex') + 1])

    def test_still_requested_subtitles_cannot_fail_silently(self):
        try:
            from vwa.ui.quick_delivery import QuickDelivery
        except ModuleNotFoundError as exc:
            if exc.name == 'PySide6':
                self.skipTest('Qt unavailable')
            raise
        image, audio = self.root / 'art.png', self.root / 'mix.wav'
        image.touch()
        audio.touch()
        view = dict(pv_effective_still_image=str(image), mix_audio_path=str(audio),
                    pv_still_subtitles=True, pv_effective_lyrics='broken-auto.lrc')
        results = []
        panel = SimpleNamespace(job=str(self.root), view=view,
                                _start=lambda action, label, work, *args: results.append(work(None, None)))
        with patch.object(pv_lyrics, 'extract_song_cues', side_effect=[
            RuntimeError('bad'), ([], ''), ([Cue(0, 1, 'a')], 'x'),
        ]) as extract, patch.object(pv_lyrics, 'render_ass', side_effect=RuntimeError('bad')), \
                patch.object(pv_still, 'render_still_pv', return_value={'output': str(self.root / 'out.mp4')}) as render:
            # Real subtitle extraction error still raises _SubtitleError.
            with self.assertRaises(ValueError):
                QuickDelivery.exportStillPv(panel, None)
            extract.assert_called_with(str(self.root), None)
            render.assert_not_called()
            # Wave U4 (DP-3): empty cues skips burning subtitles with a non-blocking warning and renders cleanly.
            QuickDelivery.exportStillPv(panel, None)
            receipt = results[-1]
            self.assertEqual(render.call_count, 1)
            self.assertIsNone(render.call_args.kwargs['ass_text'])
            self.assertIn('当前范围无歌词', receipt.get('subtitle_warning', ''))
            # Real ASS renderer crash still raises _SubtitleError.
            with self.assertRaises(ValueError):
                QuickDelivery.exportStillPv(panel, None)
            self.assertEqual(render.call_count, 1)

    def test_sample_duration_uses_native_frame_count(self):
        import wave
        path = self.root / 'short.wav'
        with wave.open(str(path), 'wb') as stream:
            stream.setparams((2, 2, 44100, 0, 'NONE', ''))
            stream.writeframes(bytes(4 * 321))
        self.assertEqual(pv_still.probe_audio_duration('absent-ffmpeg', path), 321 / 44100)

    def test_lrc_offset_is_consumed_once(self):
        cues = lrc('[offset:+200]\n[00:01.00]<00:01.00>a<00:01.50>b<00:02.00>')
        self.assertEqual(cues[0].start, 1.2)
        self.assertEqual([(w.start, w.end) for w in cues[0].words], [(1.2, 1.7), (1.7, 2.2)])
        self.assertIn('[00:01.20]ab', pv_lyrics.render_jizura_lrc(cues)[0])

    def test_score_tempo_changes_preserve_absolute_time(self):
        from vwa.tuning.tuning_clock import TempoMap
        beat = 480 * 1470000
        clock = TempoMap([dict(position=0, bpm=120), dict(position=beat, bpm=60)])
        cues = score_cues([(0, beat + 1, 'a'), (beat, 2 * beat, 'b')], clock.to_seconds)
        self.assertEqual(len(cues), 1)
        self.assertAlmostEqual(cues[0].words[1].start, .5)
        self.assertAlmostEqual(cues[0].words[1].end, 1.5)

    def test_delivery_generated_lyrics_are_not_rediscovered(self):
        delivery = self.root / 'delivery'
        for sub in ('handoff', 'previews', 'outputs'):
            (delivery / sub).mkdir(parents=True)
            (delivery / sub / 'lyrics.lrc').touch()
        for name in ('generated.srt', 'lyrics.vwa.lrc', 'pv.jizura.json', 'choreography.json', 'user.vtt'):
            (delivery / name).touch()
        (delivery / 'manifest.json').write_text('{"outputs":[{"path":"delivery/generated.srt"}]}')
        rows = pv_lyrics.discover_song_lyric_sources(self.root)
        self.assertEqual([row['label'] for row in rows], ['user.vtt'])

    def test_automatic_fallback_does_not_override_explicit_choice(self):
        broken = self.root / 'a.lrc'
        broken.write_text('bad')
        (self.root / 'b.lrc').write_text('[00:00.10]line')
        (self.root / 'c.yrc').write_text('[100,300](100,300,0)word')
        cues, path = pv_lyrics.extract_song_cues(self.root)
        self.assertEqual(Path(path).name, 'c.yrc')
        self.assertEqual(cues[0].words[0].text, 'word')
        with self.assertRaises(ValueError):
            pv_lyrics.extract_song_cues(self.root, broken)

    def test_export_provenance_v3_invalidates_on_input_change(self):
        try:
            from vwa.ui.quick_delivery import _export_status, _pv_provenance
        except ModuleNotFoundError as exc:
            if exc.name == 'PySide6':
                self.skipTest('Qt unavailable')
            raise
        output = self.root / 'out.mp4'
        output.touch()
        draft = dict(last_mp4_path=str(output))
        for key in ('mix_audio_path', 'pv_lyrics_path', 'pv_still_image', 'choreography_path'):
            path = self.root / key
            path.write_bytes(b'abc')
            draft[key] = str(path)
        receipt = _pv_provenance(str(output), 'still', draft)
        draft['export_provenance'] = receipt
        self.assertEqual(receipt['format'], 3)
        self.assertTrue({'mode', 'mix_sha256', 'lyrics_sha256', 'image_sha256', 'choreography_sha256',
                         'preset_sha256', 'renderer_version', 'output_path', 'output_sha256'} <= receipt.keys())
        legacy = dict(receipt, format=2)
        self.assertEqual(_export_status(dict(draft, export_provenance=legacy)), 'current')
        self.assertEqual(_export_status(draft), 'current')
        for key in ('mix_audio_path', 'pv_lyrics_path', 'pv_still_image', 'choreography_path'):
            Path(draft[key]).write_bytes(b'xyz')
            self.assertEqual(_export_status(draft), 'stale', key)
            Path(draft[key]).write_bytes(b'abc')
        draft['pv_still_zoom'] = True
        self.assertEqual(_export_status(draft), 'stale')


if __name__ == '__main__':
    unittest.main()
