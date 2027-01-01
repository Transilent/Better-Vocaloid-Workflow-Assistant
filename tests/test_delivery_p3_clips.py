"""Score cuts, editable handoff, FFmpeg and Quick smoke tests."""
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
from unittest.mock import MagicMock, patch
import wave

import numpy as np

from tests.qt_harness import QmlHarness, has_qt6, visual_items
from tests.test_delivery_alpha import _FFMPEG, _ASS
from tests.test_delivery_handoff import song
from vwa.delivery import handoff, handoff_jianying as jy, pv_clip_render as render, pv_still
from vwa.delivery.choreography import BeatPoint, NoteSpan, VocalActivitySpan
from vwa.delivery.pv_clip_slicer import ClipSliceConfig, ClipSource, build_clip_plan, clip_events_summary


class ClipTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mix, self.ir = song(self.root)
        self.sources = [ClipSource(str(self.root / f'private-{i}.mp4')) for i in range(2)]
        self.ir.notes = [NoteSpan(0, 1600, 'a', 0, 60, 'score_to_mix'),
                         NoteSpan(3200, 4800, 'b', 0, 72, 'score_to_mix'),
                         NoteSpan(3200, 6400, 'c', 1, 67, 'score_to_mix')]

    def test_plan(self):
        def plan(**settings):
            return build_clip_plan(self.ir, self.sources, ClipSliceConfig(**settings))

        for mode in ('alternate', 'pitch_map', 'sequential'):
            rows = plan(mode=mode)
            self.assertEqual([(e.start_frame, e.end_frame, e.source_index, e.flip_x) for e in rows],
                             [(0, 6, 0, True), (12, 24, 1, False)])
        self.assertEqual(plan(sustain_policy='extend_to_next')[0].end_frame, 12)
        self.assertEqual([e.source_index for e in plan(mode='vocal_switch')], [1, 0, 1, 0])
        split = plan(polyphony_policy='split_tracks')
        self.assertEqual([e.track_index for e in split], [0, 0, 1])
        self.assertEqual(clip_events_summary(split)['track_count'], 2)
        self.ir.notes[0].pitch = 88
        self.assertEqual([e.source_index for e in plan(mode='pitch_map')], [1, 0])
        self.ir.notes[0].carried_over = True
        self.sources = [ClipSource('one', .1, .2)]
        self.assertEqual([e.flip_x for e in plan()], [False, True])
        self.assertEqual(plan()[0].end_frame, 3)
        held = plan(sustain_policy='hold_last_frame', flip_on_note=False)
        self.assertEqual(held[0].end_frame, 6)
        self.assertFalse(any(e.flip_x for e in held))
        self.assertEqual(clip_events_summary(held)['hold_tail_count'], 2)

    def test_audio_only(self):
        self.ir.notes = []
        self.ir.beats = [BeatPoint(0), BeatPoint(4000)]
        self.assertEqual([e.source_index for e in build_clip_plan(self.ir, self.sources, ClipSliceConfig())], [0, 1])
        self.ir.beats = []
        self.ir.clock.duration_frames = 8000
        with wave.open(str(self.mix), 'wb') as stream:
            stream.setparams((1, 2, 8000, 0, 'NONE', ''))
            stream.writeframes(np.repeat([0, 20000, 0, 20000, 0], 2000).astype('<i2').tobytes())
        cfg = ClipSliceConfig(mode='vocal_switch')
        rows = build_clip_plan(self.ir, self.sources, cfg, mix_audio_path=self.mix, audio_offset_samples=2000)
        self.assertEqual([e.source_index for e in rows], [1, 0, 1, 0])
        rows = build_clip_plan(self.ir, self.sources, ClipSliceConfig(), mix_audio_path=self.mix)
        self.assertEqual([e.source_index for e in rows], [0, 1])
        self.ir.vocal_activity = [VocalActivitySpan(0, 800)]
        rows = build_clip_plan(self.ir, self.sources, cfg, mix_audio_path=self.mix)
        self.assertEqual([e.end_frame for e in rows], [3, 30])

    def test_relative_draft_paths(self):
        from vwa.state.project_state import resolve_paths, update_project
        paths = {f'pv_clip_source_{i}': str(self.root / f'{i}.mp4') for i in range(1, 5)}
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
import vwa.delivery.pv_clip_slicer, vwa.delivery.pv_clip_render
"""], check=True, timeout=30)

    @unittest.skipUnless(_FFMPEG, 'FFmpeg unavailable')
    def test_ffmpeg(self):
        for source, color in zip(self.sources, ('red', 'blue')):
            subprocess.run([_FFMPEG, '-loglevel', 'error', '-f', 'lavfi', '-i',
                            f'color={color}:s=160x90:r=30:d=1,drawbox=x=0:y=0:w=40:h=90:c=white:t=fill',
                            '-c:v', 'libx264', source.path], check=True, timeout=30)
        opts = dict(ffmpeg_path=_FFMPEG, ir=self.ir, start_frame=0, end_frame=8000)
        out = self.root / 'result.mp4'
        with patch.dict(pv_still.ASPECT_DIMENSIONS, {'16:9': (160, 90)}):
            receipt = render.render_clip_pv(self.sources, self.mix, out, **opts)
            png = render.render_clip_preview_frame(self.sources, self.mix, self.root / 'still.png',
                                                   timestamp_seconds=.5, **opts)
            preview = render.render_clip_preview_clip(self.sources, self.mix, self.root / 'preview.mp4',
                                                       ass_text=_ASS, **opts)
            # A late selected range exercises both the sample offset and preview-local seek.
            late = replace(self.ir, notes=[NoteSpan(8000, 64000, 'd', 0, 64, 'score_to_mix')])
            held = render.render_clip_preview_clip(self.sources, self.mix, self.root / 'held.mp4',
                                                   ir=late, start_frame=8000, end_frame=64000,
                                                   timestamp_seconds=3, ffmpeg_path=_FFMPEG,
                                                   clip_config=ClipSliceConfig(sustain_policy='hold_last_frame'))
        self.assertEqual(receipt['video_policy'], 'clip_pv')
        self.assertAlmostEqual(render.probe_clip_duration(held, _FFMPEG), 5, delta=.05)
        for path in (out, preview):
            self.assertAlmostEqual(render.probe_clip_duration(path, _FFMPEG), 1, delta=.05)

        def pixels(path):
            raw = subprocess.check_output([_FFMPEG, '-loglevel', 'error', '-i', str(path), '-f',
                                           'rawvideo', '-pix_fmt', 'rgb24', '-'], timeout=30)
            return np.frombuffer(raw, dtype='uint8').reshape(-1, 90, 160, 3)

        held_frames = pixels(held)
        self.assertEqual(len(held_frames), 150)
        self.assertGreater(held_frames[-1, 45, 150].min(), 200)
        frames = pixels(out)
        self.assertEqual(len(frames), 30)
        self.assertGreater(frames[1, 45, 10, 0], 200)
        self.assertLess(frames[1, 45, 10, 2], 30)
        self.assertGreater(frames[1, 45, 150].min(), 200)
        self.assertLess(frames[9].max(), 20)
        for frame in (frames[15], pixels(png)[0]):
            self.assertGreater(frame[45, 10].min(), 200)
            self.assertGreater(frame[45, 150, 2], 200)
            self.assertLess(frame[45, 150, 0], 30)

    def test_pack(self):
        sources = [replace(s, trim_start_seconds=.1, duration_seconds=1) for s in self.sources]
        for s in sources:
            Path(s.path).write_bytes(b'fixture')
        pack = handoff.build_handoff_pack(self.root, mix_audio_path=self.mix, ir=self.ir,
                                          clip_sources=sources, include_clip_timeline=True, end_frame=8000)
        data = json.loads((pack / 'manifest.json').read_bytes())
        self.assertEqual(data['clip_timeline']['event_count'], 2)
        for row in data['files']:
            payload = (pack / row['path']).read_bytes()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), row['sha256'])
            if row['path'].endswith(('.json', '.csv', '.jsx', '.otio')):
                self.assertNotIn(self.root.name.encode(), payload)
        self.assertNotIn(self.root.name, str(data))
        self.assertTrue((pack / 'clips/Clip-01.mp4').is_file())
        self.assertIn('clips/Clip-02.mp4', (pack / 'markers/Clips.csv').read_text('utf-8'))
        otio_file = pack / 'timeline/Song.otio'
        track = json.loads(otio_file.read_bytes())['tracks']['children'][-1]
        self.assertEqual([c['OTIO_SCHEMA'] for c in track['children']], ['Clip.2', 'Gap.1'] * 2)
        first = track['children'][0]
        self.assertEqual(first['source_range']['start_time']['value'], 3)
        self.assertEqual(first['media_references']['DEFAULT_MEDIA']['target_url'], '../clips/Clip-01.mp4')
        self.assertTrue(first['metadata']['flip_x'])
        try:
            import opentimelineio as otio
        except ImportError:
            otio = None
        if otio:
            timeline = otio.adapters.read_from_file(str(otio_file))
            payload = otio.adapters.write_to_string(timeline, adapter_name='otio_json')
            restored = otio.adapters.read_from_string(payload, adapter_name='otio_json')
            self.assertEqual(len(restored.tracks[-1]), 4)
            self.assertEqual(restored.tracks[-1][0].source_range.duration.value, 6)
        ae = pack / 'after-effects'
        script = (ae / 'BuildComposition.jsx').read_text('utf-8-sig')
        self.assertNotRegex(script, r'\b(?:const|let)\b|=>|\beval\s*\(|\x60')
        self.assertIn('[-scale, scale]', script)
        self.assertIn('layer.startTime = start - source_in', script)
        self.assertEqual(len(json.loads((ae / 'Composition.json').read_bytes())['clip_tracks'][0]['events']), 2)
        if shutil.which('node'):
            subprocess.run(['node', '--check'], input=script.encode(), check=True, timeout=30)

    def test_jianying(self):
        module = MagicMock(__version__='test')
        script = module.DraftFolder.return_value.create_draft.return_value
        sources = [replace(s, path=Path(s.path).name) for s in self.sources]
        for source in sources:
            (self.root / source.path).write_bytes(b'fixture')

        def save():
            target = Path(module.DraftFolder.call_args.args[0]) / 'VWA-song'
            target.mkdir()
            content = dict(paths=[str(self.root / s.path) for s in sources],
                           tracks=[dict(type=k, segments=[1]) for k in ('audio', 'video')])
            (target / 'draft_content.json').write_text(json.dumps(content))
        script.save.side_effect = save
        with patch.object(jy, '_adapter', return_value=module):
            draft = jy.build_jianying_draft(self.root, title='song', warnings=[], master_audio=self.mix,
                                            cover_path=None, srt_path=None, duration_seconds=8,
                                            width=1080, height=1920, clip_sources=sources,
                                            clip_events=build_clip_plan(self.ir, sources, ClipSliceConfig()))
        module.DraftFolder.return_value.create_draft.assert_called_once_with('VWA-song', 1080, 1920, allow_replace=False)
        self.assertEqual(module.VideoSegment.call_count, 2)
        self.assertEqual(script.add_segment.call_count, 3)
        content = json.loads((self.root / draft['path'] / 'draft_content.json').read_bytes())
        self.assertEqual(content['paths'], ['../../' + s.path for s in sources])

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
                ui.wait(lambda: ui.find('deliveryClipToggle') and ui.find('deliveryClipToggle').isVisible(), 'toggle')
                panel.edit('pv_sprite_enabled', True)
                panel.edit('pv_clip_enabled', True)
                self.assertFalse(panel.view['pv_sprite_enabled'])
                panel.edit('pv_clip_mode', 'vocal_switch')
                panel.edit('pv_clip_sustain', 'hold_last_frame')
                ui.wait(lambda: ui.find('deliveryClipMode').property('currentIndex') == 3, 'voice')
                self.assertTrue(next(visual_items(window.contentItem(), 'pv_clip_source_2')).isVisible())
                for name in ('deliveryClipToggle', 'deliveryClipMode', 'deliveryClipSustain'):
                    control = ui.find(name)
                    self.assertGreater(control.width(), 0)
                    self.assertLessEqual(control.width(), ui.find('deliveryVideoPanel').width())
                for i, source in enumerate(self.sources, 1):
                    Path(source.path).write_bytes(b'fixture')
                    panel.pick(f'pv_clip_source_{i}', QUrl.fromLocalFile(source.path))
                    self.assertEqual(panel.view['clip_ready'], i == 2)
                before = _pv_inputs('still', panel.view)
                Path(source.path).write_bytes(b'replaced')
                panel.pick('pv_clip_source_2', QUrl.fromLocalFile(source.path))
                self.assertNotEqual(before['preset_sha256'], _pv_inputs('still', panel.view)['preset_sha256'])
                self.assertTrue(ui.find('deliveryClipBadge').isVisible())
                panel.edit('delivery_task', 'handoff')
                panel.edit('handoff_include_clip_timeline', True)
                ui.wait(lambda: ui.find('deliveryHandoffFiles') and
                        'markers/Clips.csv' in ui.find('deliveryHandoffFiles').property('text'), 'cuts')
                self.assertIn('clips/', ui.find('deliveryHandoffFiles').property('text'))
                panel.edit('pv_clip_source_2', '')
                self.assertFalse(ui.find('deliveryHandoffClips').isEnabled())
                panel.edit('pv_clip_mode', 'alternate')
                self.assertTrue(panel.view['clip_ready'])
                panel.edit('pv_sprite_enabled', True)
                self.assertFalse(panel.view['pv_clip_enabled'])
                self.assertFalse(warnings, warnings)
            finally:
                window.hide()
                modes.close()
                bridge.close()
                engine.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == '__main__':
    unittest.main()
