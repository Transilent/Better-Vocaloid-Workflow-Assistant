"""Score clocks, real F0, transparent exports and the optional desktop bridge."""
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from tests.qt_harness import QmlHarness, has_qt6
from tests.test_delivery_alpha import _ASS, _FFMPEG
from tests.test_delivery_handoff import song
from vwa.delivery import handoff, pv_midivisualizer as vis, pv_pianoroll as roll, pv_still
from vwa.delivery.choreography import NoteSpan
from vwa.delivery.choreography_sources import build_song_choreography, load_aligned_pitch_curve
from vwa.delivery.pv_sections import slice_choreography_range
from vwa.formats.project_score_reader import read_score


class PianoRollTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mix, self.ir = song(self.root)
        self.ir.notes = [NoteSpan(0, 3200, 'a', 0, 60, 'score_to_mix', 2, 70),
                         NoteSpan(1600, 4000, 'b', 1, 66, 'score_to_mix')]
        self.mid = vis.write_notes_midi(self.ir.notes, 8000, self.root / 'midi/lead/lead.mid')
        self.pitch = self.mid.with_suffix('.pitch.npz')
        self.clip = slice_choreography_range(self.ir, 0, 4000)

    def test_clock_and_smf(self):
        self.assertEqual(self.mid.read_bytes()[:10], b'MThd\x00\x00\x00\x06\x00\x01')
        rows = read_score(self.mid)['notes']
        self.assertEqual([(n['pitch'], n['end_seconds']) for n in rows], [(60, .4), (66, .5)])
        self.assertEqual((rows[0]['channel'], rows[0]['velocity']), (2, 70))
        ir = build_song_choreography(self.root)
        self.assertEqual((ir.clock.sample_rate, ir.clock.duration_frames), (48000, 72000))
        self.assertEqual(ir.maps[0].method, 'score_clock')
        self.assertNotIn('mix', ir.assets)
        self.assertEqual(ir, build_song_choreography(self.root, mix_audio_path=None, score_path=self.mid))
        self.assertIsNone(load_aligned_pitch_curve(self.root, ir))
        self.pitch.write_bytes(b'broken')
        self.assertIsNone(load_aligned_pitch_curve(self.root, ir))
        np.savez(self.pitch, midi_pitch=np.arange(60, 80), voiced_mask=np.arange(20) != 5,
                 time_step=.05, rms_db=np.zeros(20))
        receipt = dict(output_sha256=self.ir.assets['mix']['sha256'], timeline=dict(render_start_frame=800))
        mapped = build_song_choreography(self.root, mix_audio_path=self.mix, mix_receipt=receipt)
        t, p, v = load_aligned_pitch_curve(self.root, slice_choreography_range(mapped, 800, 2000))
        np.testing.assert_allclose(t, [0, .05, .1])
        np.testing.assert_allclose(p, [64, np.nan, 66])
        np.testing.assert_array_equal(v, [True, False, True])
        with self.assertRaises(ValueError):
            build_song_choreography(self.root / 'empty')

    def test_relative_paths(self):
        from vwa.state.project_state import resolve_paths, update_project
        paths = dict(pv_pianoroll_score_path=str(self.mid), pv_midivisualizer_path=str(self.root / 'tool.exe'))
        data = update_project(self.root, {'delivery': paths})
        resolved = resolve_paths(self.root, data)['delivery']
        for key, value in paths.items():
            self.assertFalse(Path(data['delivery'][key]).is_absolute())
            self.assertEqual(resolved[key], value)

    def test_raster(self):
        curve = (np.arange(5) * .1, [60, 61, np.nan, 64, 65], [1, 1, 0, 1, 1])
        for layout in roll.PIANOROLL_LAYOUTS:
            config = roll.PianoRollConfig(layout=layout, show_grid=False, window_seconds=.5, playhead_ratio=.1)
            opts = dict(fps=30, width=160, height=160, pitch_curve=curve)
            frames = list(roll.pianoroll_frames(self.clip, config, **opts))
            self.assertEqual(len(frames), 15)
            first = frames[0]
            self.assertEqual(first.dtype, np.uint8)
            self.assertEqual(first[0, 0, 3], 0)
            plain = next(roll.pianoroll_frames(self.clip, replace(config, show_f0=False), **opts))
            blank = next(roll.pianoroll_frames(replace(self.clip, notes=[]), replace(config, show_f0=False), **opts))
            self.assertGreater(np.count_nonzero(plain[..., 3] > blank[..., 3]), 100)
            pixels = (first[..., :3] == [255, 219, 92]).all(axis=-1) & (first[..., 3] > 0)
            if layout == 'waterfall':
                self.assertFalse(np.array_equal(plain[-5], blank[-5]))
                pixels = pixels[:138][::-1].T
            else:
                pixels = pixels[:, 16:]
            self.assertTrue(pixels[:, :25].any() and pixels[:, 90:].any())
            self.assertFalse(pixels[:, 45:75].any())
            subset = list(roll.pianoroll_frames(self.clip, config, start_frame=4, end_frame=7, **opts))
            np.testing.assert_array_equal(subset, frames[4:7])

    @unittest.skipUnless(_FFMPEG, 'FFmpeg unavailable')
    def test_alpha_and_video(self):
        config = roll.PianoRollConfig(opacity=.6)
        opts = dict(width=160, height=128, fps=30)
        expected = next(roll.pianoroll_frames(self.clip, config, **opts))
        for preset in ('png_sequence', 'prores_4444'):
            result = roll.render_pianoroll_overlay(self.root, self.clip, config, preset=preset,
                                                    ffmpeg_path=_FFMPEG, **opts)
            self.assertEqual((result['role'], result['frame_count']), ('pianoroll_overlay', 15))
            raw = subprocess.check_output([_FFMPEG, '-v', 'error', '-i', str(self.root / result['path']),
                                           '-frames:v', '1', '-pix_fmt', 'rgba', '-f', 'rawvideo', '-'], timeout=30)
            actual = np.frombuffer(raw, np.uint8).reshape(expected.shape)
            for matte in ([0]*3, [255]*3, [255, 0, 0], [0, 0, 255]):
                def over(image):
                    return matte + (image[..., :3].astype(float) - matte) * (image[..., 3:] / 255)
                np.testing.assert_allclose(over(actual), over(expected), atol=0 if preset == 'png_sequence' else 12)
        with patch.dict(pv_still.ASPECT_DIMENSIONS, {'16:9': (160, 128)}):
            for audio in (None, self.mix):
                options = dict(job_dir=self.root, score_path=self.mid, ffmpeg_path=_FFMPEG, ass_text=_ASS,
                               audio_visual='waveform', start_frame=0, end_frame=4000 if audio else 24000)
                png = roll.render_pianoroll_preview_frame(None, audio, self.root / 'frame.png',
                                                           timestamp_seconds=.1, **options)
                self.assertTrue(png.read_bytes().startswith(b'\x89PNG'))
                video = roll.render_pianoroll_preview_clip(png, audio, self.root / 'preview.mp4', **options)
                self.assertTrue(video.is_file())
                out = self.root / 'video.mp4'
                receipt = roll.render_pianoroll_pv(None, audio, out, **options)
                self.assertEqual(receipt['video_policy'], 'pianoroll_pv')
                self.assertEqual(receipt['duration_seconds'], .5)
                probe = subprocess.run([_FFMPEG, '-i', str(out), '-f', 'null', '-'], capture_output=True,
                                       check=True, timeout=30)
                self.assertEqual(b'Audio:' in probe.stderr, bool(audio))

    @unittest.skipUnless(_FFMPEG, 'FFmpeg unavailable')
    def test_external(self):
        exe = self.root / 'MIDIVisualizer.exe'
        opts = dict(exe_path=exe, width=160, height=128, ffmpeg_path=_FFMPEG)
        with self.assertRaises(FileNotFoundError):
            vis.render_midivisualizer_overlay(self.root, self.mid, **opts)
        exe.touch()
        self.assertEqual(vis.detect_midivisualizer(str(exe))['path'], str(exe))
        command = vis.build_midivisualizer_command(exe, self.mid, self.root, config_path='styles.ini')
        for option, value in (('format', 'PNG'), ('config', 'styles.ini'), ('midi', str(self.mid)),
                              ('export', str(self.root)), ('framerate', '30'), ('size', '1920'),
                              ('out-alpha', '1'), ('fix-premultiply', '1'), ('hide-window', '1')):
            self.assertEqual(command[command.index('--' + option) + 1], value)
        proc = MagicMock()
        proc.__enter__.return_value = proc
        proc.poll.return_value = proc.returncode = 0
        with patch.object(vis.subprocess, 'Popen', return_value=proc):
            with self.assertRaisesRegex(RuntimeError, 'no frames'):
                vis.render_midivisualizer_overlay(self.root, self.mid, **opts)
            proc.returncode = 1
            with self.assertRaisesRegex(RuntimeError, 'OpenGL'):
                vis.render_midivisualizer_overlay(self.root, self.mid, **opts)
        proc.returncode = 0
        popen = subprocess.Popen
        layer = roll.render_pianoroll_overlay(self.root, self.clip, roll.PianoRollConfig(), preset='png_sequence',
                                              ffmpeg_path=_FFMPEG, width=160, height=128)

        def launch(cmd, **kwargs):
            if cmd[0] != str(exe):
                return popen(cmd, **kwargs)
            shutil.copyfile(self.root / layer['path'], Path(cmd[cmd.index('--export') + 1]) / 'output_0.png')
            return proc

        with patch.object(vis.subprocess, 'Popen', side_effect=launch):
            result = vis.render_midivisualizer_overlay(self.root, self.mid, **opts)
        self.assertEqual(result['path'], 'overlays/png/MidiVis_000000.png')
        self.assertTrue((self.root / result['path']).is_file())

    @unittest.skipUnless(_FFMPEG, 'FFmpeg unavailable')
    def test_pack(self):
        with patch.dict(handoff.ASPECT_DIMENSIONS, {'16:9': (320, 180)}):
            pack = handoff.build_handoff_pack(self.root, mix_audio_path=self.mix, ir=self.ir, end_frame=4000,
                                              include_pianoroll_overlay=True, alpha_preset='png_sequence',
                                              ffmpeg_path=_FFMPEG)
        manifest = json.loads((pack / 'manifest.json').read_bytes())
        roles = ['pianoroll_overlay', 'lyrics_overlay']
        self.assertEqual([item['role'] for item in manifest['overlays']], roles)
        self.assertTrue((pack / 'markers/Notes.mid').is_file())
        script = (pack / 'after-effects/BuildComposition.jsx').read_text('utf-8-sig')
        self.assertNotRegex(script, r'\b(?:const|let)\b|=>|\beval\s*\(')
        self.assertIn('AlphaMode.STRAIGHT', script)
        self.assertIn('conformFrameRate = fps', script)
        if shutil.which('node'):
            subprocess.run(['node', '--check'], input=script.encode(), check=True, timeout=30)
        file = pack / 'timeline/Song.otio'
        tracks = json.loads(file.read_bytes())['tracks']['children']
        video = [t for t in tracks if t['name'] in ('V2', 'V3')]
        self.assertEqual([t['metadata']['role'] for t in video], roles)
        self.assertEqual(video[0]['metadata']['sequence'], 'PianoRoll_%06d.png')
        self.assertEqual(video[0]['metadata']['alpha_mode'], 'straight')
        for path in pack.rglob('*'):
            if path.suffix in ('.otio', '.jsx', '.json', '.csv'):
                self.assertNotIn(self.root.name.encode(), path.read_bytes())
        try:
            import opentimelineio as otio
        except ImportError:
            return
        self.assertTrue(otio.adapters.read_from_file(str(file)).tracks)

    @unittest.skipUnless(_FFMPEG, 'FFmpeg unavailable')
    def test_all_layers(self):
        from vwa.delivery.pv_sprite import SpriteConfig
        from vwa.delivery.pv_clip_slicer import ClipSource
        sprite = self.root / 'sprite.png'
        movie = self.root / 'movie.mp4'
        subprocess.run([_FFMPEG, '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=160x128:r=30:d=1',
                        '-frames:v', '1', str(sprite), str(movie)], check=True, timeout=30)
        with patch.dict(handoff.ASPECT_DIMENSIONS, {'16:9': (320, 180)}):
            pack = handoff.build_handoff_pack(self.root, mix_audio_path=self.mix, ir=self.ir, end_frame=4000,
                                              include_pianoroll_overlay=True, alpha_preset='png_sequence',
                                              include_sprite_overlay=True, sprite_config=SpriteConfig(closed_path=str(sprite)),
                                              include_clip_timeline=True, clip_sources=[ClipSource(str(movie), duration_seconds=1)],
                                              ffmpeg_path=_FFMPEG)
        manifest = json.loads((pack / 'manifest.json').read_bytes())
        self.assertEqual(manifest['clip_timeline']['config']['mode'], 'alternate')
        roles = ['sprite_overlay', 'pianoroll_overlay', 'lyrics_overlay']
        self.assertEqual([item['role'] for item in manifest['overlays']], roles)
        data = json.loads((pack / 'after-effects/Composition.json').read_bytes())
        self.assertEqual([item['role'] for item in data['overlays']], roles)
        tracks = json.loads((pack / 'timeline/Song.otio').read_bytes())['tracks']['children']
        self.assertEqual([(t['name'], t['metadata']['role']) for t in tracks if t['name'] in ('V2', 'V3', 'V4')],
                         list(zip(('V2', 'V3', 'V4'), roles)))

    def test_no_qt(self):
        subprocess.run([sys.executable, '-B', '-c', f"""
import sys
sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})
class Deny:
    def find_spec(self, name, *args):
        if name.startswith('PySide6'):
            raise AssertionError(name)
sys.meta_path.insert(0, Deny())
import vwa.delivery.pv_pianoroll, vwa.delivery.pv_midivisualizer
"""], check=True, timeout=30)

    @unittest.skipUnless(has_qt6(), 'Qt unavailable')
    def test_offscreen(self):
        os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        from PySide6.QtCore import QCoreApplication, QEvent, QUrl, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from vwa.ui.quick_app import create_workspace
        from vwa.ui.quick_delivery import _pv_inputs

        type(self).app = app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        previous = qInstallMessageHandler(lambda _, ctx, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, previous)
        with patch.dict(os.environ, VWA_DATA_DIR=str(self.root), VWA_JOBS_DIR=str(self.root / 'jobs')):
            engine, window, bridge, modes = create_workspace(app, root=Path.cwd(), show=True, viewport=(1040, 680))
            ui = QmlHarness(window, warnings)
            try:
                bridge.navigate('video_mixdown', skip_song_apply=True)
                panel = bridge.delivery
                panel.edit('pv_mode', 'still')
                ui.wait(lambda: ui.find('deliveryPianoRollToggle') and
                        ui.find('deliveryPianoRollToggle').isVisible(), 'toggle')
                panel.edit('pv_sprite_enabled', True)
                panel.edit('pv_pianoroll_enabled', True)
                # Wave U4 (DP-6): sprite + piano roll can be composited together; clip mode remains mutually exclusive.
                self.assertTrue(panel.view['pv_sprite_enabled'])
                panel.edit('pv_clip_enabled', True)
                self.assertFalse(panel.view['pv_pianoroll_enabled'])
                self.assertFalse(panel.view['pv_sprite_enabled'])
                panel.edit('pv_pianoroll_enabled', True)
                self.assertFalse(panel.view['pv_clip_enabled'])
                panel.pick('pv_pianoroll_score_path', QUrl.fromLocalFile(str(self.mid)))
                self.assertTrue(panel.view['pianoroll_ready'])
                self.assertFalse(panel.view['mix_audio_path'])
                ui.wait(lambda: ui.find('deliveryPage').property('canStillPv'), 'score only')
                self.assertTrue(ui.find('deliveryPianoRollBadge').isVisible())

                def digest():
                    return _pv_inputs('still', panel.view)['preset_sha256']

                exe = self.root / 'MIDIVisualizer.exe'
                exe.touch()
                panel.pick('pv_midivisualizer_path', QUrl.fromLocalFile(str(exe)))
                self.assertTrue(panel.view['midivisualizer_available'])
                panel.edit('pv_midivisualizer_path', '')
                self.assertFalse(panel.view['pv_midivisualizer_path'])
                if _FFMPEG:
                    with patch.dict(pv_still.ASPECT_DIMENSIONS, {'16:9': (160, 128)}), \
                            patch.object(pv_still, 'load_config', return_value={'ffmpeg': _FFMPEG}), \
                            patch('vwa.ui.quick_delivery.DATA_ROOT', self.root):
                        panel.previewStillFrame()
                        ui.wait(lambda: not panel.view['busy'], 'silent preview')
                        self.assertTrue(Path(panel.view['pv_preview_image']).is_file(), panel.message)
                hashes = [digest()]
                panel.edit('pv_pianoroll_layout', 'waterfall')
                hashes.append(digest())
                panel.edit('pv_pianoroll_show_f0', False)
                hashes.append(digest())
                vis.write_notes_midi(self.ir.notes[:1], 8000, self.mid)
                panel.pick('pv_pianoroll_score_path', QUrl.fromLocalFile(str(self.mid)))
                self.assertEqual(len(set(hashes + [digest()])), 4)
                ui.wait(lambda: ui.find('deliveryPianoRollLayout').property('currentIndex') == 1, 'layout')
                self.assertFalse(ui.find('deliveryPianoRollF0').property('checked'))
                for name in ('deliveryPianoRollToggle', 'deliveryPianoRollLayout', 'deliveryPianoRollF0'):
                    control = ui.find(name)
                    self.assertGreater(control.width(), 0)
                    self.assertLessEqual(control.width(), ui.find('deliveryVideoPanel').width())
                panel.edit('delivery_task', 'handoff')
                panel.edit('handoff_include_pianoroll_overlay', True)
                for preset, filename in [('prores_4444', 'PianoRoll-4444.mov'), ('png_sequence', 'PianoRoll_000000.png')]:
                    panel.edit('handoff_alpha_preset', preset)
                    ui.wait(lambda: ui.find('deliveryHandoffFiles') and
                            filename in ui.find('deliveryHandoffFiles').property('text'), filename)
                panel.edit('pv_pianoroll_score_path', '')
                self.assertFalse(panel.view['pianoroll_ready'])
                self.assertFalse(warnings, warnings)
            finally:
                window.hide()
                modes.close()
                bridge.close()
                engine.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == '__main__':
    unittest.main()
