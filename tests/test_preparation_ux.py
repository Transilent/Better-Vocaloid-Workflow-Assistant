"""Preparation ux regression tests."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from vwa.delivery import video_mixdown


class StillImageDeliveryDurationTests(unittest.TestCase):
    def test_probe_audio_duration_reads_wav_precisely(self):
        import soundfile as sf

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            wav = Path(tmp) / "mix.wav"
            sr = 44100
            samples = np.zeros((int(sr * 3.25), 2), dtype=np.float32)
            sf.write(str(wav), samples, sr)
            dur = video_mixdown._probe_audio_duration("ffmpeg", wav)
            self.assertIsNotNone(dur)
            self.assertAlmostEqual(dur, 3.25, places=2)

    def test_still_image_mux_passes_explicit_duration_t(self):
        import soundfile as sf

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / "job"
            job.mkdir()
            cover = root / "cover.png"
            cover.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
            mix = root / "mix.wav"
            sr = 44100
            sf.write(str(mix), np.zeros((int(sr * 4.5), 2), dtype=np.float32), sr)
            out = root / "out.mp4"

            captured = []

            def fake_run(argv, *_args, **_kwargs):
                captured.append(list(argv))
                if "-y" in argv or "-n" in argv:
                    Path(argv[-1]).write_bytes(b"\x00" * 2048)

            with (
                mock.patch.object(video_mixdown, "load_config", return_value={"ffmpeg": "ffmpeg"}),
                mock.patch("vwa.state.storage.require_free_space"),
                mock.patch("vwa.preparation.pipeline.run_process", side_effect=fake_run),
                mock.patch("vwa.formats.project_io.inspect_video", return_value={"duration": 4.5, "width": 1920, "height": 1080}),
            ):
                video_mixdown._render(
                    job, cover, mix, out, offset=0.0, normalize=False,
                )

            mux_cmds = [cmd for cmd in captured if "-loop" in cmd]
            self.assertEqual(len(mux_cmds), 1)
            cmd = mux_cmds[0]
            self.assertIn("-t", cmd)
            t_val = float(cmd[cmd.index("-t") + 1])
            self.assertTrue(math.isclose(t_val, 4.5, abs_tol=0.05))
            self.assertIn("-shortest", cmd)


class PreparationMissingComponentPlanTests(unittest.TestCase):
    def test_duality_karaoke_missing_plan_lists_both_separators(self):
        from vwa.state.workspace_controller import WorkspaceController

        from dataclasses import replace

        ctrl = WorkspaceController()
        ctrl.draft = replace(
            ctrl.draft,
            separator_model="duality_karaoke",
            fields={**ctrl.draft.fields, "target": "project", "expression_tier": "full_reference"},
        )
        rows = [
            {"id": "builtin", "status": "ready", "title": "内置分离"},
            {"id": "duality_kara2", "status": "missing", "title": "Mel-Band RoFormer 三轨"},
            {"id": "roformer_onnx", "status": "missing", "title": "BS-RoFormer ONNX"},
            {"id": "expression", "status": "missing", "title": "WORLD 分析器"},
            {"id": "chinese", "status": "ready", "title": "中文识别"},
        ]
        ctrl.set_catalog(ctrl.runtime, rows, onnx_precision=ctrl.onnx_precision)
        plan = ctrl.component_plan
        self.assertTrue(plan["ready"])
        self.assertIn("duality_kara2", plan["missingIds"])
        self.assertIn("roformer_onnx", plan["missingIds"])
        self.assertIn("expression", plan["missingIds"])
        self.assertTrue(plan["builtinReady"])


class PreparationAndSliderQmlSourceTests(unittest.TestCase):
    def test_preparation_page_guards_missing_components_and_svp_width(self):
        root = Path(__file__).resolve().parents[1]
        prep = (root / "src/quick_ui/PreparationPage.qml").read_text(encoding="utf-8")
        self.assertIn("separatorComponentIds", prep)
        self.assertIn("refreshPreparationPlan", prep)
        params = (root / "src/quick_ui/PreparationOutputParamsSection.qml").read_text(encoding="utf-8")
        self.assertIn("implicitWidth: 424", params)
        slider = (root / "src/quick_ui/UiSlider.qml").read_text(encoding="utf-8")
        self.assertIn("sliderPrecisionArea", slider)
        self.assertIn("preventStealing: true", slider)


class PreparationRecommendationAndYueSyncTests(unittest.TestCase):
    def test_recommendation_cards_do_not_force_legacy_pytorch_on_speed_or_balanced(self):
        from vwa.preparation import preparation_commands, preparation_recommendation

        draft = preparation_commands.PreparationDraft()
        res = preparation_recommendation.Resources(
            ram=16 * 1024**3,
            output_free=50 * 1024**3,
            install_free=50 * 1024**3,
            vendor="NVIDIA",
            vram=8 * 1024**3,
            shared=8 * 1024**3,
            dml=True,
            cuda=True,
            preference="auto",
        )
        fake_rows = [
            {"id": "ffmpeg", "status": "ready", "title": "FFmpeg"},
            {"id": "rmvpe", "status": "ready", "title": "RMVPE"},
            {"id": "builtin", "status": "ready", "can_use": True, "title": "内置分离"},
            {"id": "duality_kara2", "status": "missing", "can_install": True, "download_bytes": 230 * 1024**2, "required_bytes": 300 * 1024**2, "title": "Mel-Band RoFormer 三轨"},
            {"id": "dereverb_foxjoy", "status": "missing", "can_install": True, "download_bytes": 90 * 1024**2, "required_bytes": 120 * 1024**2, "title": "FoxJoy 去混响"},
            {"id": "roformer", "status": "ready", "health": {"installed_runtimes": ["cuda"]}, "title": "BS-RoFormer（旧版 PyTorch）"},
            {"id": "tifa", "status": "ready", "title": "TiFA"},
            {"id": "chinese", "status": "ready", "title": "中文识别"},
        ]
        with (
            mock.patch.object(preparation_recommendation, "local_resources", return_value=res),
            mock.patch.object(
                preparation_recommendation.component_operations,
                "preparation_catalog",
                side_effect=lambda ids, alternate=None, check=None: [
                    row for row in fake_rows
                    if row["id"] in ids or (alternate and row["id"] == alternate[0])
                ],
            ),
        ):
            _, _, cards = preparation_recommendation.probe_recommendation_cards(draft, "en", "auto", lambda: False)

        # 极速出谱 must stay on fast built-in separation, never legacy PyTorch.
        self.assertEqual(cards["speed"]["separator"], "builtin")
        self.assertEqual(cards["speed"]["changes"]["separator_model"], "dual")
        self.assertEqual(cards["speed"]["changes"]["midi_steps"], 8)
        # 均衡翻调 must NOT silently push retired legacy PyTorch, and must show the modern Duality upgrade banner.
        self.assertEqual(cards["balanced"]["separator"], "builtin")
        self.assertEqual(cards["balanced"]["bs_banner"]["bundle_id"], "hq_separation")
        # 精细精修 also exposes the modern Duality upgrade banner.
        self.assertEqual(cards["quality"]["bs_banner"]["bundle_id"], "hq_separation")
        self.assertEqual(cards["quality"]["changes"]["midi_steps"], 32)

    def test_cantonese_supported_in_convert_svp_language_map(self):
        from vwa.formats.project_convert_worker import _build_output_options

        opts = _build_output_options("svp", language="yue", lyric_mode="adapt", source_stem="song")
        self.assertEqual(opts.get("language_override"), "cantonese")


import json
import os
import shutil
from threading import Event
from zipfile import ZipFile

import sys


from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
from tests.factories import structural_note_fixture as fixture
from vwa.preparation import lyrics_sources, pipeline, preparation_commands as commands
from vwa.state import project_state, task_actions_service, task_contract


class PreparationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def score(self, fmt):
        kind = {'vsqx': 'vsqx4', 'vprx': 'vpr'}.get(fmt, fmt)
        source = fixture(self.root / f'input.{fmt}', kind, notes=[(480*i, 480, 60+i) for i in range(4)])
        if fmt == 'vprx':
            with ZipFile(source) as archive:
                data = json.loads(archive.read('Project/sequence.json'))
            data['version']['major'] = 7
            with ZipFile(source, 'w') as archive:
                archive.writestr('Project/sequence.json', json.dumps(data))
        return source

    def test_injection_arguments(self):
        draft = commands.PreparationDraft()
        self.assertFalse(draft.injecting)
        draft = draft.edit('preparation_mode', 'inject').edit('reference_mode', 'netease')
        for path in ('', 'missing.svp', 'input.mid', 'input.acep2'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                commands._job_arguments(draft.edit('score_path', path))
        protected = self.root / 'encrypted.acep'
        protected.write_bytes(b'ACEP2')
        with self.assertRaisesRegex(ValueError, 'ACEP2'):
            commands._job_arguments(draft.edit('score_path', str(protected)))
        for key in commands.workflow.REFERENCE_FLAGS:
            draft = draft.edit('injection_' + key, True)
        for fmt, timbre in [('svp', ['tension', 'breathiness', 'voicing']),
                            ('ustx', ['tension', 'breathiness', 'voicing']),
                            ('acep', ['tension', 'breathiness', 'falsetto']),
                            ('vpr', ['breathiness']), ('vprx', []), ('vsqx', ['breathiness'])]:
            with self.subTest(fmt=fmt), patch('vwa.analysis.expression_component.status', return_value={'ready': True}):
                selected = draft.edit('score_path', str(self.score(fmt)))
                args = commands._job_arguments(selected)
                self.assertFalse(args['recognize_lyrics'])
                self.assertEqual(args['project_formats'], [])
                self.assertEqual([s[0] for s in pipeline.planned_steps(args)[0]],
                                 ['metadata', 'download', 'audio', 'separation', 'exports'])
                flags = args['injection']['options']
                self.assertEqual({k for k, v in flags.items() if v},
                                 {'export_pitch', 'reference_dynamics', *('reference_' + k for k in timbre)})
                self.assertNotIn('score_path', commands.draft_settings_changes(selected)['quick_preparation']['options'])

    def test_injection_runner(self):
        import numpy as np
        try:
            import soundfile as sf
            import scipy.signal  # noqa: F401
        except ImportError:
            self.skipTest('Audio runtime unavailable')
        audio = self.root / 'vocal.wav'
        sf.write(audio, np.zeros((44100 * 3, 2)), 44100, subtype='FLOAT')
        source = self.score('svp')
        original = source.read_bytes()
        draft = commands.PreparationDraft(voice_mode='import').set_stem('lead', str(audio))
        draft = draft.edit('preparation_mode', 'inject').edit('score_path', str(source))
        draft = draft.edit('auto_harmony_mode', 'dual_3rd')
        pitch = np.r_[np.full(80, np.nan), np.repeat([63., 64., 65., 66.], 50) + .1]

        def run(job, **kwargs):
            pipeline.run(job)
            pipeline.run(job)
            return 0

        with (patch.object(pipeline, 'validate_job_root', return_value=self.root),
              patch.object(pipeline, 'validate_dependencies'),
              patch.object(pipeline, 'remember_job'),
              patch.object(pipeline, 'resolve_tools', return_value={'python': sys.executable, 'ffmpeg': sys.executable}),
              patch.object(pipeline, 'run_process', side_effect=lambda args, *_: shutil.copyfile(audio, args[-1])),
              patch.object(commands, 'run_process', side_effect=run),
              patch('vwa.preparation.score_vocal_injection.infer_pitch', return_value=(pitch, .01)) as infer,
              patch('vwa.tuning.vocal_expression.analyze', return_value={'points': [(0, 0), (1, 1), (3, 0)]})):
            result = task_actions_service.run_preparation(draft, None, False, Event(), lambda _: None)
            changed = draft.edit('auto_harmony_mode', 'upper_3rd')
            again = pipeline.reuse_download(Path(result['job']), **commands._job_arguments(changed))
            pipeline.run(again)
            self.assertEqual(json.loads((again / 'injection_receipt.json').read_bytes())['harmony_tracks'],
                             ['Harmony - upper_3rd'])
        self.assertEqual(result['state'], 'done', result)
        self.assertEqual(infer.call_count, 1)
        job = Path(result['job'])
        output = job / 'exports/voices.svp'
        self.assertEqual(source.read_bytes(), original)
        notes = json.loads(original)['tracks'][0]['mainGroup']['notes']
        group = json.loads(output.read_text(encoding='utf8').rstrip(chr(0)))['tracks'][0]['mainGroup']
        self.assertEqual(group['notes'], notes)
        self.assertTrue(group['parameters']['pitchDelta']['points'])
        from vwa.app.common import file_hash
        from vwa.preparation.score_vocal_injection import inject_reference_vocal_to_score

        receipt = json.loads((job / 'injection_receipt.json').read_bytes())
        self.assertTrue(receipt['notes_preserved_exact'])
        self.assertEqual(receipt['output_score_sha256'], file_hash(output))
        self.assertEqual(receipt['auto_harmony_mode'], 'dual_3rd')
        self.assertEqual(receipt['harmony_tracks'], ['Harmony - upper_3rd', 'Harmony - lower_3rd'])
        single = self.root / 'single.svp'
        with patch('vwa.tuning.vocal_expression.analyze', return_value={'points': [(0, 0), (1, 1), (3, 0)]}):
            report = inject_reference_vocal_to_score(
                source, audio, single, pitch_provider=lambda _: (pitch, .01), auto_harmony_mode='upper_3rd',
                expression_options={'export_pitch': True, 'reference_dynamics': True})
        self.assertEqual(report['harmony_track_count'], 1)
        self.assertEqual(source.read_bytes(), original)
        for path, count in [(single, 1), (output, 2)]:
            tracks = json.loads(path.read_text(encoding='utf8').rstrip(chr(0)))['tracks']
            self.assertEqual(tracks[0]['mainGroup'], group)
            self.assertEqual([t['name'] for t in tracks[1:]], receipt['harmony_tracks'][:count])
        self.assertTrue(result['injection_receipt']['pitch_written'])
        self.assertEqual(result['injection_receipt']['direct'], ['loudness'])
        self.assertEqual(project_state.read_project(job)['preparation']['projects'], ['exports/voices.svp'])
        self.assertEqual(task_contract.handoff(job, verify=True), 'awaiting_tuning')
        self.assertEqual({d for d in self.root.iterdir() if d.is_dir()}, {job, again})

    def test_lyrics_round_trip(self):
        raw = '你好，世界。！？；、\nHello,.!?'
        timed = '[00:01]' + raw.replace('\n', '\n[00:03]')
        source = self.root / 'song.wav'
        source.write_bytes(b'fixture')
        local = self.root / 'lyrics.lrc'
        local.write_text(timed, encoding='utf8')
        online = lyrics_sources.fetch('12345', reader=lambda *_: {'lrc': {'lyric': timed}})
        draft = commands.PreparationDraft(music_path=str(source)).edit('target', 'separation')
        draft = draft.apply_lyrics('lead', online, display_raw=True)
        draft = draft.apply_lyrics('backing', lyrics_sources.preparation_lrc(local), display_raw=True)
        self.assertEqual(draft.view['lyrics'], raw)
        self.assertEqual(draft.view['backing_lyrics'], raw)
        pasted = raw + '\n\nEncore!'
        draft = draft.edit('backing_lyrics', pasted)
        with patch.object(pipeline, 'validate_job_root', return_value=self.root):
            job = commands.create_from_draft(draft)
        request = json.loads((job / 'request.json').read_bytes())
        self.assertEqual(request['lyrics_raw'], raw)
        self.assertEqual(request['backing_lyrics_raw'], pasted)
        self.assertEqual(lyrics_sources.load_reference_lyrics(job).display_text, raw)
        self.assertEqual(lyrics_sources.load_reference_lyrics(job, voice='backing').display_text, pasted)

    def test_ace_falsetto_only(self):
        from vwa.preparation.score_vocal_injection import _measure

        report = {'parameters': {}, 'falsetto': {'points': [(0, 0), (1, .5)], 'status': 'detected'}}
        with patch('vwa.tuning.vocal_timbre.analyze', return_value=report) as analyze:
            result = _measure(self.root / 'vocal.wav', [(0, 1, 60)], .6,
                              {'reference_falsetto': True, 'reference_dynamics': False}, None, 'acep')
        self.assertTrue(analyze.call_args.kwargs['falsetto_only'])
        self.assertEqual(result['falsetto']['points'], [[0, 0], [1, .3]])

    def test_navigation_offscreen(self):
        os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        for path in (os.getenv('VWA_TEST_QT6_ROOT'), ROOT / 'runtime/qt6', ROOT.parent / 'preview/vwa/runtime/qt6'):
            if path and Path(path).is_dir():
                sys.path.append(str(path))
        try:
            from PySide6.QtCore import QObject, QUrl, qInstallMessageHandler
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtTest import QTest
        except ImportError:
            self.skipTest('Qt 6 unavailable')
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        messages = []
        previous = qInstallMessageHandler(lambda kind, context, msg: messages.append(msg))
        try:
            engine, window, controller, _ = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)
            try:
                prevent_save = patch.object(controller._preparation_writes, 'schedule')
                prevent_save.start()
                self.addCleanup(prevent_save.stop)
                controller.navigate('processing', skip_song_apply=True)
                for _ in range(100):
                    QTest.qWait(50)
                    page = window.findChild(QObject, 'preparationPage')
                    # The async loader exposes children before Component.onCompleted.
                    if page is not None and page.property('visible'):
                        break
                groups = window.property('navGroups').toVariant()
                tuning = next(row for row in groups[0]['pages'] if row['route'] == 'tuning')
                self.assertEqual(tuning['label'], controller.text('校对与快速调教'))
                self.assertEqual(tuning['short'], controller.text('校对'))
                self.assertIsNotNone(page, messages)
                advanced = page.findChild(QObject, 'preparationAdvancedOptions')
                advanced.setProperty('expanded', True)
                controller.setPreparationField('audio_formats', ['wav'])
                controller.setPreparationField('wav_bit_depth', 'pcm24')
                QTest.qWait(80)
                depth = page.findChild(QObject, 'preparationWavBitDepth')
                self.assertTrue(depth.property('visible'), messages)
                self.assertEqual(depth.property('currentIndex'), 1)
                depth.setProperty('currentIndex', 2)
                depth.activated.emit(2)
                self.assertEqual(controller.preparation['wav_bit_depth'], 'pcm16')
                controller.setPreparationField('audio_formats', ['flac'])
                self.assertFalse(depth.property('visible'))
                q_mode = page.findChild(QObject, 'preparationMidiQuantizeMode')
                q_simplicity = page.findChild(QObject, 'preparationMidiQuantizeSimplicity')
                q_grid = page.findChild(QObject, 'preparationMidiQuantizeGrid')
                q_simplicity_row = page.findChild(QObject, 'preparationMidiQuantizeSimplicityRow')
                q_grid_row = page.findChild(QObject, 'preparationMidiQuantizeGridRow')
                self.assertIsNotNone(q_mode)
                self.assertIsNotNone(q_simplicity)
                self.assertIsNotNone(q_grid)
                self.assertEqual(q_mode.property('currentIndex'), 0)
                self.assertFalse(q_simplicity_row.property('visible'))
                self.assertFalse(q_grid_row.property('visible'))
                # Switch to smart musical quantization -> shows simplicity, hides strict grid.
                q_mode.setProperty('currentIndex', 1)
                q_mode.activated.emit(1)
                QTest.qWait(60)
                self.assertEqual(controller.preparation['midi_quantize_mode'], 'smart')
                self.assertEqual(controller.preparation['midi_quantize_grid'], '1/16')
                self.assertTrue(q_simplicity_row.property('visible'))
                self.assertFalse(q_grid_row.property('visible'))
                q_simplicity.setProperty('currentIndex', 2)
                q_simplicity.activated.emit(2)
                QTest.qWait(40)
                self.assertEqual(controller.preparation['midi_quantize_simplicity'], 4.0)
                # Switch to strict grid snap -> shows grid, hides simplicity.
                q_mode.setProperty('currentIndex', 2)
                q_mode.activated.emit(2)
                QTest.qWait(60)
                self.assertEqual(controller.preparation['midi_quantize_mode'], 'simple')
                self.assertFalse(q_simplicity_row.property('visible'))
                self.assertTrue(q_grid_row.property('visible'))
                q_grid.setProperty('currentIndex', 1)
                q_grid.activated.emit(1)
                QTest.qWait(40)
                self.assertEqual(controller.preparation['midi_quantize_grid'], '1/8')
                # Switch back to off -> hides both secondary rows.
                q_mode.setProperty('currentIndex', 0)
                q_mode.activated.emit(0)
                QTest.qWait(40)
                self.assertEqual(controller.preparation['midi_quantize_grid'], 'off')
                self.assertFalse(q_simplicity_row.property('visible'))
                self.assertFalse(q_grid_row.property('visible'))
                # Verify midi_steps, mp3, include_instrumental controls inside Advanced section.
                steps_combo = page.findChild(QObject, 'preparationMidiSteps')
                self.assertIsNotNone(steps_combo)
                steps_combo.setProperty('currentIndex', 1)
                steps_combo.activated.emit(1)
                QTest.qWait(40)
                self.assertEqual(controller.preparation['midi_steps'], 16)
                formats_row = page.findChild(QObject, 'preparationAudioFormats')
                self.assertIsNotNone(formats_row)
                mp3_btn = next((c for c in formats_row.childItems() if c.objectName() == 'preparationAudioFormat_mp3'), None)
                self.assertIsNotNone(mp3_btn)
                self.assertEqual(mp3_btn.property('text'), 'MP3')
                inc_inst = page.findChild(QObject, 'preparationIncludeInstrumental')
                self.assertIsNotNone(inc_inst)
                self.assertTrue(inc_inst.property('checked'))
                advanced.setProperty('expanded', False)
                for field, name in [('lyrics', 'preparationLeadLyrics'), ('backing_lyrics', 'preparationBackingLyrics')]:
                    controller.setPreparationField(field, 'One，two！\n三。')
                    QTest.qWait(120)
                    self.assertEqual(controller.preparation[field], 'One，two！\n三。')
                    self.assertEqual(page.findChild(QObject, name).property('text'), 'One，two！\n三。')
                bfill = page.findChild(QObject, 'preparationBackingFillFromLead')
                self.assertIsNotNone(bfill)
                self.assertFalse(bfill.property('checked'))
                self.assertFalse(bfill.property('enabled'))  # disabled while manual backing_lyrics is non-empty
                controller.setPreparationField('backing_lyrics', '')
                QTest.qWait(80)
                self.assertTrue(bfill.property('enabled'))
                controller.setPreparationField('backing_fill_from_lead', True)
                QTest.qWait(50)
                self.assertTrue(bfill.property('checked'))
                controller.setPreparationField('voice_mode', 'single')
                QTest.qWait(50)
                self.assertFalse(bfill.property('visible'))
                controller.setPreparationField('voice_mode', 'dual')
                controller.setPreparationField('backing_fill_from_lead', False)
                QTest.qWait(50)
                controller.setPreparationField('target', 'midi')
                controller.setPreparationField('project_formats', ['mid'])
                QTest.qWait(50)
                harmony = page.findChild(QObject, 'preparationAutoHarmony')
                self.assertFalse(harmony.property('visible'))
                controller.setPreparationField('project_formats', ['svp'])
                for _ in range(100):
                    QTest.qWait(50)
                    if harmony.property('visible'):
                        break
                self.assertTrue(harmony.property('visible'), messages)
                controller.setPreparationField('auto_harmony_mode', 'upper_3rd')
                QTest.qWait(50)
                self.assertEqual(harmony.property('currentIndex'), 1)
                mode = page.findChild(QObject, 'preparationMode')
                self.assertEqual(mode.property('currentIndex'), 0)
                mode.activated.emit(1)
                QTest.qWait(150)
                self.assertTrue(page.property('injecting'))
                self.assertFalse(harmony.property('visible'))
                self.assertFalse(page.findChild(QObject, 'preparationLyricSettings').property('visible'))
                controller.chooseInjectionScore(QUrl.fromLocalFile(str(self.score('vprx'))))
                pitch_control = page.findChild(QObject, 'preparationInjectionPitch')
                for _ in range(100):
                    QTest.qWait(50)
                    if pitch_control.property('visible'):
                        break
                self.assertTrue(page.property('hasParamFormat'), messages)
                self.assertEqual(controller.preparation['injection_controls'], ['dynamics'])
                self.assertTrue(pitch_control.property('visible'), messages)
                self.assertTrue(harmony.property('visible'), messages)
                from PySide6.QtCore import Qt
                harmony.forceActiveFocus()
                QTest.keyClick(window, Qt.Key_Down)
                QTest.keyClick(window, Qt.Key_Down)
                QTest.qWait(100)
                self.assertEqual(harmony.property('currentIndex'), 3)
                self.assertEqual(controller.preparation['auto_harmony_mode'], 'dual_3rd')
                controller.state.preparation_task.update(state='done', job=str(self.root),
                    injection_receipt={'available': True, 'direct': ['loudness'], 'phrases': 2})
                controller.preparationTaskChanged.emit()
                QTest.qWait(150)
                self.assertTrue(page.findChild(QObject, 'preparationInjectionReceipt').property('visible'))
                mode.activated.emit(0)
                QTest.qWait(150)
                self.assertTrue(page.findChild(QObject, 'preparationLyricSettings').property('visible'))
            finally:
                window.close()
                QTest.qWait(100)
                del window, engine
        finally:
            qInstallMessageHandler(previous)
        self.assertFalse([msg for msg in messages if '.qml' in msg or 'QQml' in msg])


sys.path[:0] = [str(ROOT / 'src'), str(ROOT), str(ROOT / 'tests')]


class UserFeedbackPrepResultsTests(unittest.TestCase):
    def test_single_voice_mode_never_pairs_with_duality_karaoke(self):
        from unittest.mock import patch
        from vwa.preparation.preparation_commands import PreparationDraft, _job_arguments
        from vwa.preparation import preparation_recommendation as rec

        # 1) Switching dual + duality_karaoke -> single auto-downgrades separator to duality
        draft = PreparationDraft().edit('voice_mode', 'dual').edit('separator_model', 'duality_karaoke')
        self.assertEqual(draft.separator_model, 'duality_karaoke')
        single = draft.edit('voice_mode', 'single')
        self.assertEqual(single.voice_mode, 'single')
        self.assertEqual(single.separator_model, 'duality')

        # 2) Attempting to set duality_karaoke while single stays normalized to duality
        still_single = single.edit('separator_model', 'duality_karaoke')
        self.assertEqual(still_single.separator_model, 'duality')

        # 3) _job_arguments never emits single_separator='duality_karaoke' (which crashes pipeline.py:83)
        from vwa.preparation import preparation_commands as pc
        forced = PreparationDraft(voice_mode='single', separator_model='duality_karaoke')
        with patch.object(pc, 'selected_component_issues', return_value=[]):
            args = _job_arguments(forced)
        self.assertEqual(args.get('single_separator'), 'duality')

        # 4) with_options preserves single + single_separator
        from vwa.preparation import workflow
        restored = PreparationDraft().with_options(
            {**single.preferences(), 'voice_mode': 'single', 'single_separator': 'duality'},
            workflow.default_graph(),
        )
        self.assertEqual(restored.voice_mode, 'single')
        self.assertEqual(restored.separator_model, 'duality')

        # 5) Recommendation engine under single mode never recommends duality_karaoke
        fake_res = rec.Resources(
            ram=16 * 1024**3, output_free=100 * 1024**3, install_free=100 * 1024**3,
            vram=8 * 1024**3, dml=True, cuda=False, precision='fp16_10s', preference='auto',
        )
        ready_rows = [
            {'id': cid, 'status': 'ready', 'title': cid}
            for cid in ('builtin', 'duality_kara2', 'roformer_onnx', 'dereverb_foxjoy',
                        'chinese', 'tifa', 'expression', 'export_engine', 'game', 'rmvpe', 'ffmpeg')
        ]
        with (patch.object(rec, 'local_resources', return_value=fake_res),
              patch.object(rec.component_operations, 'preparation_catalog', return_value=ready_rows)):
            _, _, cards = rec.probe_recommendation_cards(single, 'zh', 'auto', lambda: False)
        self.assertNotEqual(cards['quality']['separator'], 'duality_karaoke')
        self.assertNotEqual(cards['quality']['changes'].get('separator_model'), 'duality_karaoke')

    def test_negotiation_summary_human_readable_summary_and_dedup_curve(self):
        from vwa.state.negotiation_summary import negotiation_summary

        report = {
            'projects': {
                'capability_negotiation': {
                    'svp': {
                        'summary': {
                            'direct': ['loudness', 'tension', 'breathiness'],
                            'approximated': ['falsetto'],
                            'unsupported': [],
                        }
                    }
                },
                'outputs': [
                    {'file': 'a.svp', 'expression_density': {'mode': 'original', 'points_before': 174212, 'points_after': 174212}},
                    {'file': 'b.svp', 'expression_density': {'mode': 'editable', 'points_before': 10000, 'points_after': 900}},
                ],
            }
        }
        receipt = negotiation_summary(report)
        self.assertTrue(receipt['available'])
        self.assertIn('3', receipt['summary'])
        self.assertIn('1', receipt['summary'])
        # Prefers informative reduction curve over no-op 174212 -> 174212
        self.assertIn('10000 → 900', receipt['curve_summary'])

    def test_qml_structural_guards_for_prep_and_results_ux(self):
        prep_qml = (ROOT / 'src/quick_ui/PreparationActionDock.qml').read_text(encoding='utf-8')
        results_qml = (ROOT / 'src/quick_ui/ResultsDetailPane.qml').read_text(encoding='utf-8')
        card_qml = (ROOT / 'src/quick_ui/NegotiationReceiptCard.qml').read_text(encoding='utf-8')

        # Bug #3: Redo with current settings exists both as dirty-draft CTA and in More menu
        self.assertIn('objectName: "redoPreparationWithCurrentSettings"', prep_qml)
        self.assertIn('objectName: "preparationRedoMenuItem"', prep_qml)
        self.assertIn('draftChangedAfterDone', prep_qml)

        # Bug #4: Bottom done actions uses strictly single-row RowLayout (not wrapping Flow)
        self.assertRegex(prep_qml, r'RowLayout\s*\{\s*id: preparationDoneActions')
        self.assertNotRegex(prep_qml, r'Flow\s*\{\s*id: preparationDoneActions')

        # Bug #2: NegotiationReceiptCard is left-aligned, collapsed by default, and placed inside detailScroll in ResultsPage
        self.assertIn('leftAligned: true', card_qml)
        self.assertIn('property bool expanded: false', card_qml)
        self.assertGreater(
            results_qml.index('objectName: "resultsNegotiationReceipt"'),
            results_qml.index('id: detailScroll'),
        )


if __name__ == '__main__':
    unittest.main()
