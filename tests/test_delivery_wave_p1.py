"""Wave P1 regression tests with synthetic media and no external encoder."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np

from vwa.delivery import handoff, handoff_subtitles as subs, jizura_studio, pv_sections
from vwa.delivery.choreography import BeatPoint, SectionSpan, load_choreography
from vwa.delivery.choreography_sources import build_song_choreography
from vwa.delivery.pv_director import render_directed_jizura_lrc
from vwa.delivery.pv_still import build_still_filter_graph
from vwa.delivery.pv_templates import PV_TEMPLATES, resolve_template_config
from vwa.formats.lyrics_io import Cue, TimedWord


class WaveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mix = self.root / 'master.wav'
        self.samples = np.arange(32000, dtype='<i2')
        with wave.open(str(self.mix), 'wb') as out:
            out.setparams((1, 2, 8000, 0, 'NONE', ''))
            out.writeframes(self.samples.tobytes())
        self.lyrics = self.root / 'source.lrc'
        self.lyrics.write_text('[00:00.00]<00:00.00>one<00:01.00>two<00:02.00>three<00:03.00>')
        self.ir = build_song_choreography(self.root, mix_audio_path=self.mix, lyrics_source=self.lyrics)
        self.ir.beats = [BeatPoint(i) for i in (0, 4000, 12000)]
        self.ir.sections = [SectionSpan(0, 8000, 'intro'), SectionSpan(8000, 32000, 'verse')]

    def test_graph(self):
        self.assertEqual(set(PV_TEMPLATES), {'classic', 'karaoke', 'vertical_jp', 'chorus_vertical', 'kichiku_bold'})
        for name in PV_TEMPLATES:
            config = resolve_template_config(name)
            self.assertEqual(config['aspect'], '9:16' if name == 'chorus_vertical' else '16:9')
        for mode, filt in [('spectrum', 'showfreqs'), ('waveform', 'showwaves')]:
            graph = build_still_filter_graph(audio_visual=mode, fps=60, start_frame=3, end_frame=1005,
                                             ass_file=self.root / 'lyrics.ass')
            self.assertIn('atrim=start_sample=3:end_sample=1005,asetpts=PTS-STARTPTS,asplit=2[a_out][a_vis]', graph)
            self.assertLess(graph.index('asplit'), graph.index(filt))
            self.assertLess(graph.index(filt), graph.index("ass='"))
            self.assertIn('rate=60', graph)
        self.assertNotIn('asplit', build_still_filter_graph(start_frame=3, end_frame=1005))

    def test_subtitles(self):
        cue = Cue(.003, 2.007, 'a{b}', (TimedWord(.003, .004, 'a'), TimedWord(.337, 1.81, '{b}')))
        ass = subs.render_karaoke_ass([cue])
        self.assertEqual(sum(map(int, re.findall(r'\\kf(\d+)', ass))), 201)
        self.assertIn(r'\{b\}', ass)
        self.assertIn(r'\fad', subs.render_karaoke_ass([Cue(0, 1, 'plain')]))
        vertical = subs.render_karaoke_ass([Cue(0, 2, '「ABC」—…！' * 6)], style_mode='vertical_jp',
                                            translation_cues=[Cue(.1, 2, 'note')])
        self.assertGreater(len(set(re.findall(r'\\pos\((\d+),', vertical))), 1)
        self.assertIn(',Translation,', vertical)
        self.assertNotIn(r'\kf', vertical)
        self.assertIn('00:00:00,003 --> 00:00:02,007', subs.render_srt([cue]))
        self.assertTrue(subs.render_vtt([cue]).startswith('WEBVTT\n\n'))
        self.assertIn('<00:00.34>', subs.render_enhanced_lrc([cue]))
        plain = [Cue(1, 2, 'plain')]
        self.assertEqual(subs.render_lrc(plain), subs.render_enhanced_lrc(plain))

    def test_slice_and_recommend(self):
        clip = pv_sections.slice_choreography_range(self.ir, 4000, 12000)
        self.assertEqual([b.frame for b in clip.beats], [0])
        self.assertEqual([(s.start, s.end) for s in clip.sections], [(0, 4000), (4000, 8000)])
        self.assertEqual([(t.start, t.end) for t in clip.lyrics[0].tokens], [(0, 4000), (4000, 8000)])
        cues = pv_sections.slice_cues_range(pv_sections.choreography_cues(self.ir), .5, 1.5)
        self.assertEqual(cues, pv_sections.choreography_cues(clip))
        self.assertEqual(clip.maps[0].offset_frames, -4000)
        rows = pv_sections.recommend_clip_ranges(self.ir, self.mix, durations=(1, 2, 15))
        self.assertTrue(0 < len(rows) <= 3)
        for row in rows:
            self.assertTrue(0 <= row['start_frame'] < row['end_frame'] <= 32000)
            self.assertEqual(row['label'], '推荐片段')

    def test_director_and_catalog(self):
        for raw in ['a/b', 'a*b', 'a|b', 'a!b']:
            lrc, count = render_directed_jizura_lrc([Cue(0, 1, raw), Cue(7, 8, 'hello,world')],
                                                     enable_director=True, enable_flash=True)
            self.assertIn('[00:00.00]' + raw + '\n', lrc)
            self.assertIn('[00:01.00][interlude 6]', lrc)
            self.assertIn('hello,/world!', lrc)
            self.assertEqual(count, 1)
        lrc, count = render_directed_jizura_lrc([Cue(0, 1, '[interlude 6]'), Cue(7, 8, 'next')])
        self.assertEqual(lrc.count('[interlude'), 1)
        self.assertTrue(jizura_studio.jizura_catalog_matches(Path(__file__).resolve().parents[1]))
        server = jizura_studio.JizuraBridgeServer(install_dir=self.root,
                                                  session=dict(output_dir=self.root, restore_mode='auto'))
        self.assertEqual(server.session['restore_mode'], 'fresh')
        server.update_session(dict(output_dir=self.root, restore_mode='resume'))
        self.assertEqual(server.session['restore_mode'], 'resume')

    def test_pack(self):
        self.ir.warnings.append(str(self.root))
        options = dict(mix_audio_path=self.mix, ir=self.ir, start_frame=123, end_frame=11111,
                       include_stems=True, stems={'vocals': self.mix}, translation_cues=[Cue(0, 1, 'note')])
        folder = handoff.build_handoff_pack(self.root, **options)
        data = json.loads((folder / 'manifest.json').read_bytes())
        self.assertEqual(data['schema'], 'vwa.handoff/v1')
        self.assertNotIn(str(self.root), str(data))
        for row in data['files']:
            target = folder / row['path']
            self.assertTrue(target.resolve().is_relative_to(folder.resolve()))
            self.assertEqual(row['sha256'], hashlib.sha256(target.read_bytes()).hexdigest())
            self.assertEqual(row['bytes'], target.stat().st_size)
        self.assertTrue((folder / 'subtitles/Translation.srt').is_file())
        self.assertEqual(load_choreography(folder / 'choreography.json').clock.duration_frames, 10988)
        for name in ('Master', 'Vocals'):
            with wave.open(str(folder / f'audio/{name}.wav'), 'rb') as src:
                self.assertEqual(src.readframes(32000), self.samples[123:11111].tobytes())
        with patch.dict('sys.modules', soundfile=None):
            other = handoff.build_handoff_pack(self.root, **options)
        self.assertNotEqual(folder, other)
        with self.assertRaises(FileNotFoundError):
            handoff.build_handoff_pack(self.root, cover_path=self.root / 'missing.png', **options)
        with self.assertRaises(InterruptedError):
            handoff.build_handoff_pack(self.root, cancel=lambda: True, **options)
        self.assertEqual(set(folder.parent.iterdir()), {folder, other})

    def test_task_switch(self):
        os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        try:
            from PySide6.QtCore import QCoreApplication, QEvent, qInstallMessageHandler
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtTest import QTest
        except ImportError:
            self.skipTest('Qt not installed')
        from tests.qt_harness import visual_items
        from vwa.ui.quick_app import create_workspace
        type(self).app = app = QGuiApplication.instance() or QGuiApplication([])
        with patch.dict(os.environ, VWA_DATA_DIR=str(self.root), VWA_JOBS_DIR=str(self.root / 'jobs')):
            engine, window, bridge, modes = create_workspace(app, root=Path.cwd(), show=True, viewport=(1040, 680), scale=125)
            warnings = []
            previous = qInstallMessageHandler(lambda _, ctx, msg: warnings.append(msg) if '.qml' in msg else None)
            try:
                bridge.navigate('video_mixdown', skip_song_apply=True)
                QTest.qWait(350)
                panel = bridge.delivery
                for task in ('handoff', 'render'):
                    panel.edit('delivery_task', task)
                    QTest.qWait(80)
                    self.assertEqual(panel.view['delivery_task'], task)
                    hits = list(visual_items(window.contentItem(), 'deliveryHandoffPanel'))
                    self.assertEqual(len(hits), 1)
                    self.assertEqual(hits[0].property('visible'), task == 'handoff')
                for mode in ('still', 'jizura'):
                    panel.edit('pv_mode', mode)
                    QTest.qWait(50)
                self.assertFalse(warnings, warnings)
            finally:
                qInstallMessageHandler(previous)
                window.hide()
                modes.close()
                bridge.close()
                engine.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                QTest.qWait(60)


if __name__ == '__main__':
    unittest.main()
