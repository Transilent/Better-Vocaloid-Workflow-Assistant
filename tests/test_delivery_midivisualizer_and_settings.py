"""Wave 1 Track 2 verification: PV Studio, Publishing, Spotlight MRU, Preset Library & Settings."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tests.test_delivery_handoff import song
from vwa.delivery import handoff, publication, pv_midivisualizer as vis
from vwa.delivery.choreography import NoteSpan

ROOT = Path(__file__).resolve().parents[1]
QML_DIR = ROOT / 'src/quick_ui'


def _minimal_png_bytes(width: int, height: int) -> bytes:
    """Build a valid PNG header enough for header dimension validation in unit mocks."""
    return b'\x89PNG\r\n\x1a\n' + struct.pack('>I4sII', 13, b'IHDR', width, height) + b'\x08\x06\x00\x00\x00' + b'\x00' * 16


class MidiVisualizerPipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mix, self.ir = song(self.root)
        self.ir.notes = [
            NoteSpan(0, 3200, 'a', 0, 60, 'score_to_mix', 2, 90),
            NoteSpan(1600, 4000, 'b', 1, 67, 'score_to_mix', 0, 84),
        ]
        self.mid = vis.write_notes_midi(self.ir.notes, 8000, self.root / 'midi/lead/lead.mid')
        self.exe = self.root / 'MIDIVisualizer.exe'
        self.exe.write_bytes(b'MZ')

    def test_midivisualizer_overlay_png_and_prores_mocked(self):
        png_bytes = _minimal_png_bytes(320, 180)
        captured_cmds: list[list[str]] = []

        def fake_popen(cmd, **kwargs):
            captured_cmds.append(list(cmd))
            out_dir = Path(cmd[cmd.index('--export') + 1])
            (out_dir / 'frame_0.png').write_bytes(png_bytes)
            (out_dir / 'frame_1.png').write_bytes(png_bytes)
            proc = MagicMock()
            proc.__enter__.return_value = proc
            proc.poll.return_value = 0
            proc.returncode = 0
            return proc

        def fake_run(cmd, **kwargs):
            captured_cmds.append(list(cmd))
            if 'prores_ks' in cmd:
                Path(cmd[-1]).write_bytes(b'MOV-STUB')
                return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')
            return subprocess.CompletedProcess(cmd, 0, stdout=b'frame=2\nprogress=end\n', stderr=b'')

        stage_png = self.root / 'stage_png'
        with patch.object(vis.subprocess, 'Popen', side_effect=fake_popen), \
                patch('vwa.delivery.handoff_alpha.subprocess.run', side_effect=fake_run):
            res_png = vis.render_midivisualizer_overlay(
                stage_png, self.mid, exe_path=self.exe, width=320, height=180, fps=30,
                preset='png_sequence', ffmpeg_path='ffmpeg.exe',
            )
        self.assertEqual(res_png['role'], 'midivisualizer_overlay')
        self.assertEqual(res_png['engine'], 'midivisualizer')
        self.assertEqual(res_png['frame_count'], 2)
        self.assertEqual(res_png['path'], 'overlays/png/MidiVis_000000.png')
        self.assertTrue((stage_png / 'overlays/png/MidiVis_000000.png').is_file())
        self.assertTrue((stage_png / 'overlays/png/MidiVis_000001.png').is_file())

        stage_mov = self.root / 'stage_mov'
        with patch.object(vis.subprocess, 'Popen', side_effect=fake_popen), \
                patch.object(vis.subprocess, 'run', side_effect=fake_run), \
                patch('vwa.delivery.handoff_alpha.subprocess.run', side_effect=fake_run):
            res_mov = vis.render_midivisualizer_overlay(
                stage_mov, self.mid, exe_path=self.exe, width=320, height=180, fps=30,
                preset='prores_4444', ffmpeg_path='ffmpeg.exe',
            )
        self.assertEqual(res_mov['role'], 'midivisualizer_overlay')
        self.assertEqual(res_mov['engine'], 'midivisualizer')
        self.assertEqual(res_mov['preset'], 'prores_4444')
        self.assertEqual(res_mov['path'], 'overlays/MidiVis-4444.mov')
        self.assertTrue((stage_mov / 'overlays/MidiVis-4444.mov').is_file())
        self.assertTrue(any('--midi' in cmd and str(self.exe.resolve()) == cmd[0] for cmd in captured_cmds))
        self.assertTrue(any('prores_ks' in cmd for cmd in captured_cmds))

    def test_handoff_pack_uses_midivisualizer_and_records_engine(self):
        png_bytes = _minimal_png_bytes(320, 180)
        called_vis = []

        def fake_vis(stage_dir, midi_path, **kwargs):
            called_vis.append((Path(midi_path).name, kwargs.get('exe_path'), kwargs.get('preset')))
            rel = 'overlays/png/MidiVis_000000.png'
            out = Path(stage_dir) / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(png_bytes)
            return dict(
                path=rel, preset='png_sequence', frame_count=15, alpha_mode='straight',
                source_alpha_bits=8, encoded_alpha_bits=8, color_primaries='bt709',
                frame_rate=dict(num=30, den=1), audio=False,
                role='midivisualizer_overlay', engine='midivisualizer',
            )

        def fake_lyrics(stage_dir, *args, **kwargs):
            rel = 'overlays/png/Lyrics_000000.png'
            out = Path(stage_dir) / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(png_bytes)
            return dict(path=rel, preset='png_sequence', frame_count=15, alpha_mode='straight', role='lyrics_overlay')

        with patch.dict(handoff.ASPECT_DIMENSIONS, {'16:9': (320, 180)}), \
                patch.object(handoff, 'render_midivisualizer_overlay', side_effect=fake_vis), \
                patch.object(handoff, 'render_alpha_overlay', side_effect=fake_lyrics):
            pack = handoff.build_handoff_pack(
                self.root, mix_audio_path=self.mix, ir=self.ir, end_frame=4000,
                include_pianoroll_overlay=True, alpha_preset='png_sequence',
                pianoroll_engine='midivisualizer', midivisualizer_path=str(self.exe),
            )
        self.assertEqual(called_vis, [('Notes.mid', str(self.exe), 'png_sequence')])
        manifest = json.loads((pack / 'manifest.json').read_bytes())
        self.assertEqual(manifest['pianoroll']['engine'], 'midivisualizer')
        self.assertEqual(manifest['overlays'][0]['role'], 'midivisualizer_overlay')
        self.assertEqual(manifest['overlays'][0]['engine'], 'midivisualizer')
        self.assertTrue((pack / 'markers/Notes.mid').is_file())
        for path in pack.rglob('*'):
            if path.suffix in ('.otio', '.jsx', '.json', '.csv'):
                self.assertNotIn(self.root.name.encode(), path.read_bytes())

    def test_handoff_pack_falls_back_gracefully_when_midivisualizer_fails(self):
        png_bytes = _minimal_png_bytes(320, 180)
        builtin_called = []

        def fake_builtin(stage_dir, *args, **kwargs):
            builtin_called.append(True)
            rel = 'overlays/png/PianoRoll_000000.png'
            out = Path(stage_dir) / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(png_bytes)
            return dict(path=rel, preset='png_sequence', frame_count=15, alpha_mode='straight', role='pianoroll_overlay')

        def fake_lyrics(stage_dir, *args, **kwargs):
            rel = 'overlays/png/Lyrics_000000.png'
            out = Path(stage_dir) / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(png_bytes)
            return dict(path=rel, preset='png_sequence', frame_count=15, alpha_mode='straight', role='lyrics_overlay')

        with patch.dict(handoff.ASPECT_DIMENSIONS, {'16:9': (320, 180)}), \
                patch.object(handoff, 'render_midivisualizer_overlay', side_effect=RuntimeError('OpenGL 3.2 missing')), \
                patch.object(handoff, 'render_pianoroll_overlay', side_effect=fake_builtin), \
                patch.object(handoff, 'render_alpha_overlay', side_effect=fake_lyrics):
            pack = handoff.build_handoff_pack(
                self.root, mix_audio_path=self.mix, ir=self.ir, end_frame=4000,
                include_pianoroll_overlay=True, alpha_preset='png_sequence',
                pianoroll_engine='midivisualizer', midivisualizer_path=str(self.exe),
            )
        self.assertEqual(builtin_called, [True])
        manifest = json.loads((pack / 'manifest.json').read_bytes())
        self.assertEqual(manifest['pianoroll']['engine'], 'builtin')
        self.assertEqual(manifest['overlays'][0]['role'], 'pianoroll_overlay')
        self.assertTrue(any('MIDIVisualizer' in w for w in manifest['warnings']))

    def test_render_midivisualizer_pv_end_to_end_call_chain(self):
        png_bytes = _minimal_png_bytes(160, 128)
        frame_bytes = bytes(160 * 128 * 4)
        out_mp4 = self.root / 'out.mp4'
        seen_frames = []

        def fake_popen(cmd, **kwargs):
            proc = MagicMock()
            proc.__enter__.return_value = proc
            proc.poll.return_value = 0
            proc.returncode = 0
            if cmd[0] == str(self.exe.resolve()):
                out_dir = Path(cmd[cmd.index('--export') + 1])
                (out_dir / 'frame_0.png').write_bytes(png_bytes)
                (out_dir / 'frame_1.png').write_bytes(png_bytes)
            else:
                proc.stdout = io.BytesIO(frame_bytes * 2)
            return proc

        def fake_verify_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout=b'frame=2\nprogress=end\n', stderr=b'')

        def fake_render_still(image_path, audio_path, output_path, *, piano_frames=None, **kwargs):
            self.assertIsNotNone(piano_frames)
            frames = list(piano_frames(160, 128, 30, 0, 3, 'ffmpeg.exe'))
            seen_frames.extend(frames)
            Path(output_path).write_bytes(b'MP4-STUB')
            return {'output': str(output_path), 'encoder': 'libx264', 'video_policy': 'pianoroll_pv'}

        with patch.dict('vwa.delivery.pv_still.ASPECT_DIMENSIONS', {'16:9': (160, 128)}), \
                patch.object(vis.subprocess, 'Popen', side_effect=fake_popen), \
                patch('vwa.delivery.handoff_alpha.subprocess.run', side_effect=fake_verify_run), \
                patch('vwa.delivery.pv_still.render_still_pv', side_effect=fake_render_still):
            receipt = vis.render_midivisualizer_pv(
                None, self.mix, out_mp4, exe_path=self.exe, ir=self.ir,
                end_frame=4000, ffmpeg_path='ffmpeg.exe',
            )
        self.assertEqual(receipt['pianoroll_engine'], 'midivisualizer')
        self.assertEqual(len(seen_frames), 3)
        self.assertEqual(len(seen_frames[0]), 160 * 128 * 4)
        sidecar = json.loads(out_mp4.with_suffix('.mixdown.json').read_text(encoding='utf-8'))
        self.assertEqual(sidecar['pianoroll_engine'], 'midivisualizer')

    def test_no_qt_import_in_delivery_modules(self):
        subprocess.run([sys.executable, '-B', '-c', f"""
import sys
sys.path.insert(0, {str(ROOT / 'src')!r})
class Deny:
    def find_spec(self, name, *args):
        if name.startswith('PySide6'):
            raise AssertionError(name)
sys.meta_path.insert(0, Deny())
import vwa.delivery.handoff, vwa.delivery.pv_midivisualizer, vwa.delivery.publication
"""], check=True, timeout=30)

    def test_publication_text_ai_declaration_and_tags(self):
        draft = {
            'title': '测试翻唱',
            'description': '原曲：Test',
            'ai_declaration': True,
            'tags': ['翻唱', '术力口'],
            'platform': 'bilibili',
        }
        text_on = publication.publication_text(draft)
        self.assertIn('本作品包含 AI 合成歌声。', text_on)
        self.assertIn('翻唱、术力口', text_on)
        draft_off = {**draft, 'ai_declaration': False, 'platform': 'xiaohongshu'}
        text_off = publication.publication_text(draft_off)
        self.assertNotIn('本作品包含 AI 合成歌声。', text_off)
        self.assertIn('#翻唱 #术力口', text_off)

    def test_uidialog_budget_preserved(self):
        dialog_count = 0
        for path in sorted(QML_DIR.rglob('*.qml')):
            if path == QML_DIR / 'UiDialog.qml':
                continue
            text = path.read_text(encoding='utf-8')
            dialog_count += len(re.findall(r'(?<![\w.])UiDialog\s*\{', text))
        self.assertLessEqual(dialog_count, 18, f'UiDialog budget exceeded: {dialog_count}')
        self.assertNotIn('UiDialog', (QML_DIR / 'SettingsPresetLibrary.qml').read_text(encoding='utf-8'))


import importlib.util as _importlib_util

_HAS_PYSIDE6 = _importlib_util.find_spec('PySide6') is not None


@unittest.skipUnless(_HAS_PYSIDE6, 'Qt 6 unavailable')
class Wave1OffscreenUiTests(unittest.TestCase):
    def setUp(self):
        try:
            os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', VWA_TESTING='1', BVWA_TESTING='1')
            from PySide6.QtCore import QCoreApplication, QEvent, QUrl  # noqa: F401
            from PySide6.QtGui import QGuiApplication  # noqa: F401
        except ImportError:
            self.skipTest('Qt 6 unavailable')
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _create_scene(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtGui import QGuiApplication
        from tests.qt_harness import QmlHarness, capture_fatal_qml_warnings
        from vwa.state.preset_store import PresetStore
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        fatal = self.enterContext(capture_fatal_qml_warnings())
        self.enterContext(patch.dict(os.environ, VWA_DATA_DIR=str(self.root), VWA_JOBS_DIR=str(self.root / 'jobs')))
        self.enterContext(patch('vwa.ui.quick_ux_hub.DATA_ROOT', self.root))
        self.enterContext(patch('vwa.ui.quick_support._new_preset_library',
                                side_effect=lambda: PresetStore(self.root / 'user-presets')))
        engine, window, controller, modes = create_workspace(app, root=ROOT, show=True, viewport=(1280, 820), scale=100)
        controller.ux._root = self.root
        controller.ux._recent_cache = []
        controller.ux._recent_prune_requested = True
        ui = QmlHarness(window, fatal)

        def cleanup():
            window.hide()
            modes.close()
            controller.close()
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        self.addCleanup(cleanup)
        return app, window, controller, ui, fatal

    def test_delivery_b2_b3_b7_ui_flows(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QImage
        from tests.qt_harness import pump, visual_items

        app, window, controller, ui, fatal = self._create_scene()
        panel = controller.delivery

        # --- B2: ai_declaration & tags in DeliveryPublicationPanel ---
        controller.navigate('publishing', skip_song_apply=True)
        ui.wait(lambda: ui.find('deliveryAiDeclaration') and ui.find('deliveryTagsField'), 'publishing fields')
        ai_box = ui.find('deliveryAiDeclaration')
        tags_field = ui.find('deliveryTagsField')
        self.assertTrue(bool(ai_box.property('checked')))
        ai_box.setProperty('checked', False)
        ai_box.toggled.emit()
        pump(app, 60)
        self.assertFalse(panel.view['ai_declaration'])

        tags_field.setProperty('text', '翻唱, 术力口，#SynthV  翻唱、Vocaloid')
        tags_field.editingFinished.emit()
        pump(app, 60)
        self.assertEqual(panel.view['tags'], ['翻唱', '术力口', 'SynthV', 'Vocaloid'])
        self.assertEqual(tags_field.property('text'), '翻唱 术力口 SynthV Vocaloid')
        panel.edit('tags', ['#混音', '混音', '人声'])
        self.assertEqual(panel.view['tags'], ['混音', '人声'])

        # --- B3: MIDIVisualizer engine selector + fallback in exportStillPv ---
        controller.navigate('video_mixdown', skip_song_apply=True)
        panel.edit('pv_mode', 'still')
        panel.edit('pv_pianoroll_enabled', True)
        ui.wait(lambda: ui.find('deliveryPianoRollEngine') and ui.find('deliveryPianoRollEngine').isVisible(), 'engine combo')
        engine_combo = ui.find('deliveryPianoRollEngine')
        self.assertFalse(engine_combo.isEnabled())

        exe = self.root / 'MIDIVisualizer.exe'
        exe.write_bytes(b'MZ')
        panel.pick('pv_midivisualizer_path', QUrl.fromLocalFile(str(exe)))
        ui.wait(lambda: engine_combo.isEnabled(), 'engine enabled')
        panel.edit('pv_pianoroll_engine', 'midivisualizer')
        ui.wait(lambda: engine_combo.property('currentIndex') == 1, 'engine index 1')
        self.assertFalse(ui.find('deliveryPianoRollLayout').isEnabled())
        self.assertFalse(ui.find('deliveryPianoRollF0').isEnabled())

        # Verify Handoff file preview reflects MidiVis output filename
        song_dir = self.root / 'song'
        song_dir.mkdir(parents=True, exist_ok=True)
        mix, ir = song(song_dir)
        ir.notes = [NoteSpan(0, 3200, 'a', 0, 60, 'score_to_mix')]
        mid = vis.write_notes_midi(ir.notes, 8000, song_dir / 'lead.mid')
        panel.pick('pv_pianoroll_score_path', QUrl.fromLocalFile(str(mid)))
        panel.edit('delivery_task', 'handoff')
        panel.edit('handoff_include_pianoroll_overlay', True)
        panel.edit('handoff_alpha_preset', 'prores_4444')
        ui.wait(lambda: ui.find('deliveryHandoffFiles') and 'MidiVis-4444.mov' in ui.find('deliveryHandoffFiles').property('text'),
                'handoff midivis mov')
        panel.edit('handoff_alpha_preset', 'png_sequence')
        ui.wait(lambda: 'MidiVis_000000.png' in ui.find('deliveryHandoffFiles').property('text'), 'handoff midivis png')

        # --- B7: DeliverySpriteOptions visible in Handoff mode ---
        ui.wait(lambda: ui.find('deliverySpriteToggle') and ui.find('deliverySpriteToggle').isVisible(),
                'sprite toggle visible in handoff')
        panel.edit('pv_sprite_enabled', True)
        ui.wait(lambda: any(item.isVisible() for item in visual_items(window.contentItem(), 'pv_sprite_closed_path')),
                'sprite picker visible in handoff')
        sprite_img = self.root / 'sprite_closed.png'
        self.assertTrue(QImage(32, 32, QImage.Format_RGB32).save(str(sprite_img)))
        panel.pick('pv_sprite_closed_path', QUrl.fromLocalFile(str(sprite_img)))
        ui.wait(lambda: ui.find('deliveryHandoffSprite') and ui.find('deliveryHandoffSprite').isEnabled(),
                'handoff sprite checkbox enabled')

        # Verify QuickDelivery.exportStillPv invokes render_midivisualizer_pv & falls back cleanly on error
        panel.edit('delivery_task', 'render')
        # Wave U4 (DP-6): sprite + pianoroll can now stay enabled together; disable sprite to isolate MIDIVisualizer path.
        panel.edit('pv_sprite_enabled', False)
        panel.edit('pv_pianoroll_enabled', True)
        panel.edit('pv_pianoroll_engine', 'midivisualizer')
        out_ok = self.root / 'mv_ok.mp4'
        with patch('vwa.delivery.pv_midivisualizer.render_midivisualizer_pv',
                   side_effect=lambda *a, **kw: (out_ok.write_bytes(b'OK'), {'output': str(out_ok), 'encoder': 'libx264', 'pianoroll_engine': 'midivisualizer'})[1]) as mock_mv:
            panel.exportStillPv(QUrl.fromLocalFile(str(out_ok)))
            ui.wait(lambda: not panel.view['busy'], 'mv export done')
            mock_mv.assert_called_once()
        self.assertEqual(Path(panel.view['last_mp4_path']), out_ok)

        out_fb = self.root / 'mv_fb.mp4'
        with patch('vwa.delivery.pv_midivisualizer.render_midivisualizer_pv',
                   side_effect=RuntimeError('OpenGL 3.2 unavailable')) as mock_mv_fail, \
                patch('vwa.delivery.pv_pianoroll.render_pianoroll_pv',
                      side_effect=lambda *a, **kw: (out_fb.write_bytes(b'FB'), {'output': str(out_fb), 'encoder': 'libx264'})[1]) as mock_builtin:
            panel.exportStillPv(QUrl.fromLocalFile(str(out_fb)))
            ui.wait(lambda: not panel.view['busy'], 'mv fallback done')
            mock_mv_fail.assert_called_once()
            mock_builtin.assert_called_once()
        self.assertIn('MIDIVisualizer', panel.message)
        self.assertIn('回退', panel.message)
        self.assertEqual(fatal, [])

    def test_spotlight_recent_items_d21(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from tests.qt_harness import pump

        app, window, controller, ui, fatal = self._create_scene()
        svp = self.root / 'solo_tune.svp'
        svp.write_text('{}', encoding='utf-8')
        chorus_file = self.root / 'my_cover.vwachorus'
        chorus_file.write_text('{}', encoding='utf-8')
        # Add a real song directory and a recent file inside it with the same title to verify deduplication
        from vwa.state.project_state import update_project
        song_job = self.root / 'jobs/dup_song'
        (song_job / 'exports').mkdir(parents=True, exist_ok=True)
        update_project(song_job, {'title': 'DupSong'})
        dup_svp = song_job / 'exports/DupSong.svp'
        dup_svp.write_text('{}', encoding='utf-8')
        ui.wait(lambda: not controller.songs._lane.kind, 'initial song scan idle')
        self.enterContext(patch('vwa.ui.quick_song_workspace.job_directories', return_value=[song_job]))
        controller.songs.refreshRecent()
        ui.wait(lambda: any(s.get('title') == 'DupSong' for s in controller.songs.recent), 'dup song in recent')
        controller.ux.recordRecent(str(dup_svp), 'tuning', 'DupSong', 'SVP')
        controller.ux.recordRecent(str(svp), 'tuning', 'Solo Tune', 'SVP')
        controller.ux.recordRecent(str(chorus_file), 'chorus', 'My Cover', 'VWACHORUS')
        pump(app, 60)

        window.requestActivate()
        ui.wait(window.isActive, 'active')
        QTest.keyClick(window, Qt.Key_K, Qt.ControlModifier)
        ui.wait(lambda: ui.find('shellSpotlight') and ui.find('shellSpotlight').property('opened'), 'spotlight')
        ui.wait(lambda: any(s.get('title') == 'DupSong' for s in controller.songs.recent), 'dup song after open')
        pump(app, 60)
        spot = ui.find('shellSpotlight')
        raw_matches = spot.property('matches')
        matches = raw_matches.toVariant() if hasattr(raw_matches, 'toVariant') else list(raw_matches)
        recent_rows = [row for row in matches if row.get('group') == '最近文件']
        self.assertEqual(len(recent_rows), 2)
        self.assertFalse(any(row.get('label') == 'DupSong' for row in recent_rows))
        hints = {row['label']: row['hint'] for row in recent_rows}
        self.assertIn('调教', hints['Solo Tune'])
        self.assertIn('修音', hints['My Cover'])

        search = ui.find('shellSpotlightSearch')
        search.setProperty('text', 'Solo Tune')
        pump(app, 60)
        raw_filtered = spot.property('matches')
        filtered = raw_filtered.toVariant() if hasattr(raw_filtered, 'toVariant') else list(raw_filtered)
        self.assertTrue(any(row.get('label') == 'Solo Tune' and row.get('group') == '最近文件' for row in filtered))

        with patch.object(controller, 'navigate') as mock_nav, \
                patch.object(controller._tuning, 'chooseProject') as mock_choose:
            search.forceActiveFocus()
            pump(app, 40)
            QTest.keyClick(window, Qt.Key_Return)
            ui.wait(lambda: not spot.property('visible') and mock_nav.called, 'spotlight ran recent item')
            mock_nav.assert_called_once_with('tuning', skip_song_apply=True)
            mock_choose.assert_called_once()
            chosen_url = mock_choose.call_args.args[0]
            self.assertEqual(Path(chosen_url.toLocalFile()).resolve(), svp.resolve())
        self.assertEqual(fatal, [])

    def test_preset_library_d22_and_settings_d23(self):
        from tests.qt_harness import pump, visual_items

        app, window, controller, ui, fatal = self._create_scene()
        controller.navigate('updates', skip_song_apply=True)

        # --- D23c: ui_scale 5 stops in General tab ---
        ui.wait(lambda: ui.find('settingsUiScale') and ui.find('settingsUiScale').isVisible(), 'ui scale')
        scale_seg = ui.find('settingsUiScale')
        raw_values = scale_seg.property('values')
        values = raw_values.toVariant() if hasattr(raw_values, 'toVariant') else list(raw_values)
        self.assertEqual(list(values), [100, 110, 115, 125, 130])
        scale_seg.activated.emit(2)
        pump(app, 60)
        self.assertEqual(controller.support.settings['ui_scale'], 115)
        scale_seg.activated.emit(4)
        pump(app, 60)
        self.assertEqual(controller.support.settings['ui_scale'], 130)

        # --- D23b: refreshAudioDevices in Hardware tab ---
        controller.openSettingsTab('hardware')
        ui.wait(lambda: ui.find('settingsRefreshAudioDevices') and ui.find('settingsRefreshAudioDevices').isVisible(),
                'refresh audio button')
        with patch.object(controller.ux, 'refreshAudioDevices') as mock_refresh:
            ui.find('settingsRefreshAudioDevices').clicked.emit()
            mock_refresh.assert_called_once()

        # --- D23a: auto_restart_updates in About tab ---
        controller.openSettingsTab('about')
        ui.wait(lambda: ui.find('settingsAutoRestartUpdates') and ui.find('settingsAutoRestartUpdates').isVisible(),
                'auto restart checkbox')
        auto_restart = ui.find('settingsAutoRestartUpdates')
        before_val = bool(controller.support.settings['auto_restart_updates'])
        auto_restart.setProperty('checked', not before_val)
        auto_restart.toggled.emit()
        pump(app, 60)
        self.assertEqual(bool(controller.support.settings['auto_restart_updates']), not before_val)

        # --- D22: inspectPreset, copyPreset, renamePreset in SettingsPresetLibrary ---
        controller.openSettingsTab('presets')
        ui.wait(lambda: ui.find('settingsPresetEntries') is not None, 'preset list mounted')
        entries_view = ui.find('settingsPresetEntries')
        for _ in range(80):
            pump(app, 80)
            if (controller.support.presetLibrary['loaded']
                    and not controller.support.presetLibrary['busy']
                    and int(entries_view.property('count')) > 0):
                break
        self.assertGreater(int(entries_view.property('count')), 0, controller.support.presetLibrary)

        # Inspect first preset -> inline card (NO modal / NO UiDialog)
        inspect_btns = [item for item in visual_items(window.contentItem(), 'presetInspectBtn') if item.isVisible()]
        self.assertTrue(inspect_btns)
        inspect_btns[0].clicked.emit()
        inspect_panel = ui.find('presetInspectPanel')
        inspect_text = ui.find('presetInspectText')
        for _ in range(60):
            pump(app, 80)
            if (inspect_panel.isVisible() and bool(inspect_text.property('text'))
                    and not controller.support.presetLibrary['inspect_busy']):
                break
        self.assertTrue(inspect_panel.isVisible())
        self.assertTrue(bool(inspect_text.property('text')))
        self.assertFalse(window.property('theme').property('hasActiveModal'))
        ui.find('presetInspectCloseBtn').clicked.emit()
        ui.wait(lambda: not inspect_panel.isVisible(), 'preset inspect closed')

        # Copy first preset -> creates a new user preset entry
        before_count = int(entries_view.property('count'))
        copy_btns = [item for item in visual_items(window.contentItem(), 'presetCopyBtn') if item.isVisible() and item.isEnabled()]
        self.assertTrue(copy_btns)
        copy_btns[0].clicked.emit()
        for _ in range(100):
            pump(app, 100)
            if (not controller.support.presetLibrary['busy']
                    and int(entries_view.property('count')) == before_count + 1):
                break
        self.assertEqual(int(entries_view.property('count')), before_count + 1, controller.support.presetLibrary)

        # Scroll copied user preset (appended at end) into ListView viewport, then rename via inline panel
        entries_view.positionViewAtEnd()
        pump(app, 100)
        rename_btns = [item for item in visual_items(window.contentItem(), 'presetRenameBtn') if item.isVisible() and item.isEnabled()]
        self.assertTrue(rename_btns)
        rename_btns[0].clicked.emit()
        ui.wait(lambda: ui.find('presetRenamePanel') and ui.find('presetRenamePanel').isVisible(), 'rename panel open')
        ui.find('presetRenameField').setProperty('text', '我的定制风格')
        ui.find('presetRenameConfirmBtn').clicked.emit()
        for _ in range(100):
            pump(app, 100)
            if (not controller.support.presetLibrary['busy']
                    and any((e.get('alias') == '我的定制风格') for e in controller.support.presetLibrary['entries'])):
                break
        self.assertTrue(any((e.get('alias') == '我的定制风格') for e in controller.support.presetLibrary['entries']),
                        controller.support.presetLibrary)
        self.assertFalse(ui.find('presetRenamePanel').isVisible())
        self.assertFalse(window.property('theme').property('hasActiveModal'))
        self.assertEqual(fatal, [])


if __name__ == '__main__':
    unittest.main()
