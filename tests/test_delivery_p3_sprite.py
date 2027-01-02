"""Offline planning, straight-alpha round trips, editor ordering and compact Quick controls."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np

from tests.qt_harness import QmlHarness, has_qt6, visual_items
from tests.test_delivery_alpha import _FFMPEG, _ASS
from tests.test_delivery_handoff import song
from vwa.delivery import handoff, handoff_alpha, pv_sprite_render as render, pv_still
from vwa.delivery.choreography import MixClock, NoteSpan, SongChoreographyIR, VocalActivitySpan
from vwa.delivery.pv_sprite import SpriteConfig, build_sprite_plan, sprite_events_summary


class SpriteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.clip = SongChoreographyIR(MixClock(3000, 30000), {})
        self.config = SpriteConfig(closed_path='a', open_path='b', high_path='c', blink_path='d')

    def test_score(self):
        self.clip.notes = [NoteSpan(0, 500, 'a', 0, 65, 'm', carried_over=True),
                           NoteSpan(500, 1200, 'b', 0, 67, 'm'), NoteSpan(501, 1000, 'c', 1, 73, 'm'),
                           NoteSpan(1500, 1800, 'd', 0, 60, 'm')]
        events = build_sprite_plan(self.clip, self.config)
        self.assertEqual((events[0].state, events[0].flip_x, events[0].scale), ('open', False, 1))
        self.assertEqual((events[5].state, events[5].flip_x), ('high', True))
        self.assertGreater(events[5].scale, events[6].scale)
        self.assertLess(events[5].offset_y, events[6].offset_y)
        self.assertEqual(events[11].state, 'open')
        self.assertFalse(events[15].flip_x)
        self.assertEqual(sprite_events_summary(events)['flip_count'], 2)
        self.assertEqual(build_sprite_plan(self.clip, SpriteConfig(closed_path='a'))[5].state, 'closed')
        singing = replace(self.config, preset='singing', flip_on_note=False, bounce_enabled=False)
        still = build_sprite_plan(self.clip, singing)
        self.assertEqual((still[5].state, still[5].scale, still[5].flip_x), ('open', 1, False))
        full = replace(self.config, preset='full_expression', blink_interval_s=.3)
        plan = build_sprite_plan(self.clip, full)
        self.assertIn('blink', {e.state for e in plan})
        self.assertIn('open_blink', {e.state for e in plan})
        self.assertEqual(plan[7:160], build_sprite_plan(self.clip, full, start_frame=7, end_frame=160))

    def test_activity_and_rms_hold(self):
        path = self.root / 'mix.wav'
        levels = [-50, -30, -60, -60, -37, -42, -20, -37, -30]
        with wave.open(str(path), 'wb') as stream:
            stream.setparams((1, 2, 3000, 0, 'NONE', ''))
            stream.writeframes(np.repeat(32767 * 10 ** (np.array(levels) / 20), 100).astype('<i2').tobytes())
        self.clip.clock.duration_frames = 900
        events = build_sprite_plan(self.clip, self.config, mix_audio_path=path)
        self.assertEqual([e.state == 'open' for e in events], [False, True, True, True, True, False, False, False, True])
        self.assertFalse(any(e.flip_x for e in events))
        self.assertEqual(render.aligned_vocal({'vocals': path}, self.clip.clock), path)
        self.assertIsNone(render.aligned_vocal({'vocals': path}, MixClock(3000, 800)))
        cut = replace(self.clip, clock=MixClock(3000, 100))
        self.assertEqual(build_sprite_plan(cut, self.config, mix_audio_path=path,
                                           audio_offset_samples=100)[0].state, 'open')
        self.clip.vocal_activity = [VocalActivitySpan(0, 100)]
        events = build_sprite_plan(self.clip, self.config, mix_audio_path=path)
        self.assertEqual([e.state for e in events[:2]], ['open', 'closed'])

    def test_relative_draft_paths(self):
        from vwa.state.project_state import resolve_paths, update_project
        paths = {f'pv_sprite_{state}_path': str(self.root / f'{state}.png')
                 for state in ('closed', 'open', 'high', 'blink')}
        data = update_project(self.root, {'delivery': paths})
        resolved = resolve_paths(self.root, data)['delivery']
        for key, value in paths.items():
            self.assertEqual(data['delivery'][key], Path(value).name)
            self.assertEqual(resolved[key], value)

    def test_no_qt(self):
        subprocess.run([sys.executable, '-B', '-c', f"""
import sys
sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})
class Deny:
    def find_spec(self, name, *args):
        if name.startswith('PySide6'):
            raise AssertionError(name)
sys.meta_path.insert(0, Deny())
import vwa.delivery.pv_sprite, vwa.delivery.pv_sprite_render
"""], check=True, timeout=30)

    def test_visual_stream_is_bounded(self):
        for mode in ('waveform', 'spectrum'):
            graph = pv_still.build_still_filter_graph(sprite=True, audio_visual=mode, offset_frames=123,
                                                       frame_count=150, width=1080, height=1920)
            self.assertIn('trim=start_frame=123:end_frame=273', graph)
            self.assertIn('overlay=alpha=straight', graph)
            self.assertNotIn('unpremultiply', graph)

    def test_composite(self):
        canvas = np.full((2, 2, 4), [0, 0, 200, 255], np.uint8)
        sprite = np.array([[[200, 0, 0, 128], [0, 200, 0, 255]]], np.uint8)
        render.compose_sprite_frame(canvas, sprite, flip_x=True, scale=1, offset_y=0, anchor_y=1)
        self.assertEqual(canvas[1].tolist(), [[0, 200, 0, 255], [100, 0, 100, 255]])
        render.compose_sprite_frame(canvas, sprite, flip_x=False, scale=3, offset_y=-1, anchor_y=1)

    def test_handoff(self):
        mix, ir = song(self.root)
        image = self.root / 'art.png'
        image.write_bytes(b'fixture')

        def layer(stage, *args, **kwargs):
            stem = 'Sprite' if len(args) == 2 else 'Lyrics'
            name = 'overlays/png/' + stem + '_000000.png'
            (stage / name).parent.mkdir(parents=True, exist_ok=True)
            (stage / name).write_bytes(b'fixture')
            return dict(role=stem.lower() + '_overlay', path=name, preset='png_sequence',
                        frame_count=240, alpha_mode='straight')

        with patch.object(handoff, 'render_alpha_overlay', layer), patch.object(handoff, 'render_sprite_overlay', layer):
            pack = handoff.build_handoff_pack(self.root, mix_audio_path=mix, ir=ir, cover_path=image,
                                              sprite_config=SpriteConfig(closed_path=str(image)),
                                              include_sprite_overlay=True, alpha_preset='png_sequence')
        manifest = json.loads((pack / 'manifest.json').read_bytes())
        self.assertTrue((pack / 'artwork/sprites/closed.png').is_file())
        self.assertNotIn(self.root.name.encode(), (pack / 'manifest.json').read_bytes())
        expected_sprite_events = build_sprite_plan(
            ir, SpriteConfig(closed_path=str(pack / 'artwork/sprites/closed.png')),
            fps=30, mix_audio_path=mix,
        )
        self.assertEqual(
            manifest['sprite_timeline'],
            dict(preset='hajimi_bounce', sources={'closed': 'artwork/sprites/closed.png'},
                 event_count=len(expected_sprite_events), **sprite_events_summary(expected_sprite_events)),
        )
        self.assertGreater(manifest['sprite_timeline']['peak_scale'], 1.0)
        for item in manifest['files']:
            content = (pack / item['path']).read_bytes()
            self.assertEqual(hashlib.sha256(content).hexdigest(), item['sha256'])
            if item['path'].endswith(('.json', '.otio', '.jsx')):
                self.assertNotIn(self.root.name.encode(), content)
        comp = json.loads((pack / 'after-effects/Composition.json').read_bytes())
        self.assertEqual(comp['overlay'], comp['overlays'][0]['path'])
        self.assertEqual([o['role'] for o in comp['overlays']], ['sprite_overlay', 'lyrics_overlay'])
        jsx = (pack / 'after-effects/BuildComposition.jsx').read_text('utf-8-sig')
        self.assertNotRegex(jsx, r'\b(?:const|let)\b|=>|\beval\s*\(|\x60')
        for term in ('d.overlays', 'd.overlay,', 'AlphaMode.STRAIGHT', 'conformFrameRate = fps'):
            self.assertIn(term, jsx)
        if shutil.which('node'):
            subprocess.run(['node', '--check'], input=jsx.encode(), check=True, timeout=20)
        timeline = json.loads((pack / 'timeline/Song.otio').read_bytes())
        self.assertEqual(timeline['OTIO_SCHEMA'], 'Timeline.1')
        tracks = timeline['tracks']['children']
        self.assertEqual([t['name'] for t in tracks], ['V1', 'V2', 'V3', 'A1'])
        self.assertEqual([t['metadata']['sequence'] for t in tracks[1:3]], ['Sprite_%06d.png', 'Lyrics_%06d.png'])

    @unittest.skipUnless(_FFMPEG, 'FFmpeg unavailable')
    def test_feathered_overlay_and_pv(self):
        size = 128
        y, x = np.ogrid[-64:64, -64:64]
        pixels = np.full((size, size, 4), [73, 121, 155, 255], np.uint8)
        pixels[..., 3] = np.clip((60 - np.hypot(x, y)) * 10, 0, 255)
        img = self.root / 'art.png'
        subprocess.run([_FFMPEG, '-v', 'error', '-f', 'rawvideo', '-s', '128x128', '-pix_fmt', 'rgba',
                        '-i', 'pipe:0', '-frames:v', '1', str(img)], input=pixels.tobytes(), check=True, timeout=30)
        config = SpriteConfig(closed_path=str(img), scale_ratio=1, anchor_y=1, bounce_enabled=False)
        self.clip.clock.duration_frames = 3000
        for preset in ('png_sequence', 'prores_4444'):
            receipt = render.render_sprite_overlay(self.root, self.clip, config, preset=preset,
                                                   width=size, height=size, ffmpeg_path=_FFMPEG)
            self.assertEqual((receipt['frame_count'], receipt['role'], receipt['audio']), (30, 'sprite_overlay', False))
            raw = subprocess.check_output([_FFMPEG, '-v', 'error', '-i', str(self.root / receipt['path']),
                                           '-frames:v', '1', '-pix_fmt', 'rgba', '-f', 'rawvideo', '-'], timeout=30)
            actual = np.frombuffer(raw, np.uint8).reshape(pixels.shape)
            for matte in ([0]*3, [255]*3, [255, 0, 0], [0, 0, 255]):
                def over(p):
                    return matte + (p[..., :3].astype(float) - matte) * (p[..., 3:] / 255)
                np.testing.assert_allclose(over(actual), over(pixels), atol=0 if preset == 'png_sequence' else 5)
        with self.assertRaises(InterruptedError):
            handoff_alpha.render_rgba_stream_overlay(self.root, iter([pixels]), name_stem='Cancel',
                duration_seconds=1, preset='png_sequence', width=size, height=size, ffmpeg_path=_FFMPEG,
                cancel=lambda: True)
        mix, ir = song(self.root)
        opts = dict(sprite_config=config, ir=ir, audio_visual='waveform', start_frame=800, end_frame=8800,
                    ass_text=_ASS, ffmpeg_path=_FFMPEG, aspect='9:16')
        with patch.dict(pv_still.ASPECT_DIMENSIONS, {'9:16': (180, 320)}):
            out = render.render_sprite_pv(img, mix, self.root / 'pv.mp4', **opts)
            self.assertEqual((out['width'], out['duration_seconds']), (180, 1))
            preview = render.render_sprite_preview_frame(None, mix, self.root / 'pv.png', timestamp_seconds=.5, **opts)
            self.assertTrue(preview.read_bytes().startswith(b'\x89PNG'))
            short = render.render_sprite_preview_clip(img, mix, self.root / 'short.mp4', **opts)
            self.assertTrue(short.is_file())

    @unittest.skipUnless(has_qt6(), 'Qt unavailable')
    def test_offscreen(self):
        os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        from PySide6.QtCore import QCoreApplication, QEvent, QUrl, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication, QImage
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
                ui.wait(lambda: ui.find('deliverySpriteToggle') and ui.find('deliverySpriteToggle').isVisible(), 'toggle')
                panel.edit('pv_sprite_enabled', True)
                panel.edit('pv_sprite_preset', 'full_expression')
                ui.wait(lambda: ui.find('deliverySpritePreset').property('currentIndex') == 2, 'preset')
                self.assertTrue(next(visual_items(window.contentItem(), 'pv_sprite_blink_path')).isVisible())
                for name in ('deliverySpriteToggle', 'deliverySpritePreset', 'deliveryPvMode'):
                    control = ui.find(name)
                    self.assertGreater(control.width(), 0)
                    self.assertLessEqual(control.width(), ui.find('deliveryVideoPanel').width())
                img = self.root / 'cat.png'
                self.assertTrue(QImage(32, 32, QImage.Format_RGB32).save(str(img)))
                before = _pv_inputs('still', panel.view)
                panel.pick('pv_sprite_closed_path', QUrl.fromLocalFile(str(img)))
                configured = _pv_inputs('still', panel.view)['preset_sha256']
                self.assertNotEqual(before['preset_sha256'], configured)
                self.assertTrue(QImage(64, 64, QImage.Format_RGB32).save(str(img)))
                self.assertNotEqual(configured, _pv_inputs('still', panel.view)['preset_sha256'])
                self.assertTrue(ui.find('deliverySpriteBadge').isVisible())
                panel.edit('delivery_task', 'handoff')
                panel.edit('handoff_alpha_preset', 'png_sequence')
                panel.edit('handoff_include_sprite_overlay', True)
                ui.wait(lambda: ui.find('deliveryHandoffFiles') and
                        'Sprite_000000.png' in ui.find('deliveryHandoffFiles').property('text'), 'sprite files')
                self.assertTrue(ui.find('deliveryHandoffSprite').isEnabled())
                panel.edit('handoff_alpha_preset', 'prores_4444')
                self.assertIn('Sprite-4444.mov', ui.find('deliveryHandoffFiles').property('text'))
                panel.edit('pv_sprite_closed_path', '')
                self.assertFalse(ui.find('deliveryHandoffSprite').isEnabled())
                self.assertFalse(warnings, warnings)
            finally:
                window.hide()
                modes.close()
                bridge.close()
                engine.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == '__main__':
    unittest.main()
