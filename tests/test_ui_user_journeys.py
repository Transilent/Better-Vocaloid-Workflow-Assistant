"""Ui user journeys regression tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
for candidate in (os.environ.get('VWA_TEST_QT6_ROOT'), ROOT / 'runtime/qt6',
                  ROOT.parent / 'preview/vwa/runtime/qt6'):
    if candidate and Path(candidate).is_dir():
        sys.path.append(str(candidate))
os.environ.update(QT_QPA_PLATFORM='offscreen', BVWA_TESTING='1', VWA_TESTING='1', QT_QUICK_BACKEND='software')

from PySide6.QtCore import QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from tests.factories import structural_note_fixture as fixture
from vwa.analysis.pitch_accuracy import save_pitch
from vwa.app.common import file_hash
from vwa.tuning.tuning_timeline import ProjectNotes
from vwa.state import task_contract, task_store
from vwa.ui import quick_results
from vwa.ui.quick_app import create_workspace


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _make_tone(path, freq=261.63, seconds=5.0, rate=8000):
    t = np.arange(round(seconds * rate), dtype=np.float32) / rate
    wave = 0.25 * np.sin(2.0 * np.pi * freq * t)
    sf.write(path, wave, rate)


class P0UserJourneyTests(unittest.TestCase):
    def wait_for(self, app, predicate, timeout=10.0):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            app.processEvents()
            result = predicate()
            if result:
                return result
            QTest.qWait(10)
        self.fail('Quick UI state did not settle within timeout')

    def _find_visible(self, app, window, name, visible=True):
        return self.wait_for(
            app,
            lambda: next((obj for obj in window.findChildren(QQuickItem, name)
                          if obj.isVisible() == visible), None),
        )

    def test_single_voice_ustx_secondary_only_labels_partner_guard_and_toolbar_geometry(self):
        app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        previous = qInstallMessageHandler(
            lambda _lvl, _ctx, msg: warnings.append(msg) if '.qml' in msg else None
        )
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                root = Path(tmp).resolve()

                # --- Job 1: Single-voice USTX with ALL 6 high-priority actions + partner-deleted edge case ---
                job1 = root / 'job_ustx_single'
                for sub in ('audio', 'exports/base', 'midi'):
                    (job1 / sub).mkdir(parents=True)
                notes = (
                    (0, 360, 72),      # 0: octave_or_pitch -> drop octave (-12 -> 60)
                    (420, 360, 52),    # 1: octave_or_pitch -> raise octave (+12 -> 64)
                    (840, 360, 62),    # 2: octave_or_pitch -> set to G4 (67)
                    (1260, 90, 60),    # 3: over_segmented first
                    (1350, 90, 60),    # 4: partner ALSO marked as high-confidence ghost!
                    (1600, 360, 64),   # 5: under_segmented -> split
                    (2050, 180, 65),   # 6: lyric_suspect -> inline lyric
                )
                base_ustx = job1 / 'exports/base/voices.ustx'
                main_ustx = job1 / 'exports/voices.ustx'
                fixture(base_ustx, 'ustx', notes)
                main_ustx.write_bytes(base_ustx.read_bytes())
                _make_tone(job1 / 'audio/vocals.wav', 261.63)
                _make_tone(job1 / 'audio/source.wav', 220.0)
                measured = np.full(500, 60.0, dtype=np.float32)
                save_pitch(
                    job1 / 'midi/vocals.pitch.npz',
                    SimpleNamespace(midi_pitch=measured, voiced_mask=np.ones(500, bool), time_step_seconds=0.01),
                )
                _write_json(job1 / 'request.json', {
                    'source_title': 'USTX 单轨用户链路测试', 'language': 'zh',
                    'voice_mode': 'single', 'source_kind': 'local',
                })
                _write_json(job1 / 'status.json', {'state': 'done'})
                items1 = [
                    {'id': 'drop-oct', 'voice': 'vocals', 'tier': 'high', 'category': 'octave_or_pitch',
                     'severity': 'high', 'start': 0.0, 'end': 360 / 960, 'pitch': 72, 'lyric': 'a',
                     'reason': '疑似高八度错', 'suggested_action': {'type': 'set_pitch', 'pitch': 60, 'delta': -12}},
                    {'id': 'raise-oct', 'voice': 'vocals', 'tier': 'high', 'category': 'octave_or_pitch',
                     'severity': 'high', 'start': 420 / 960, 'end': 780 / 960, 'pitch': 52, 'lyric': 'a',
                     'reason': '疑似低八度错', 'suggested_action': {'type': 'set_pitch', 'pitch': 64, 'delta': 12}},
                    {'id': 'set-g4', 'voice': 'vocals', 'tier': 'high', 'category': 'octave_or_pitch',
                     'severity': 'high', 'start': 840 / 960, 'end': 1200 / 960, 'pitch': 62, 'lyric': 'a',
                     'reason': '音高偏离', 'suggested_action': {'type': 'set_pitch', 'pitch': 67, 'delta': 5}},
                    {'id': 'merge-pair', 'voice': 'vocals', 'tier': 'high', 'category': 'over_segmented',
                     'severity': 'medium', 'start': 1260 / 960, 'end': 1350 / 960, 'pitch': 60, 'lyric': 'a',
                     'reason': '过切分', 'suggested_action': {'type': 'merge_next', 'partner_start': 1350 / 960}},
                    {'id': 'ghost-partner', 'voice': 'vocals', 'tier': 'high', 'category': 'ghost_note',
                     'severity': 'high', 'start': 1350 / 960, 'end': 1440 / 960, 'pitch': 60, 'lyric': 'a',
                     'reason': '幽灵碎音', 'suggested_action': {'type': 'delete_note', 'high_confidence': True}},
                    {'id': 'split-one', 'voice': 'vocals', 'tier': 'high', 'category': 'under_segmented',
                     'severity': 'medium', 'start': 1600 / 960, 'end': 1960 / 960, 'pitch': 64, 'lyric': 'a',
                     'reason': '音符内持续变音', 'suggested_action': {'type': 'split_note', 'split_time': 1780 / 960, 'second_pitch': 67}},
                    {'id': 'insert-gap', 'voice': 'vocals', 'tier': 'high', 'category': 'missed_syllable',
                     'severity': 'medium', 'start': 2.5, 'end': 2.8, 'pitch': 69, 'lyric': '光',
                     'reason': '漏音', 'suggested_action': {'type': 'insert_note'}},
                    {'id': 'lyric-one', 'voice': 'vocals', 'tier': 'high', 'category': 'lyric_suspect',
                     'severity': 'medium', 'start': 2050 / 960, 'end': 2230 / 960, 'pitch': 65, 'lyric': 'a',
                     'reason': '占位词', 'suggested_action': {'type': 'edit_lyric'}},
                ]
                _write_json(job1 / 'midi/report.json', {
                    'review_items': items1,
                    'review_summary': {'high_count': 8, 'secondary_count': 0, 'total': 8},
                    'tempo_analysis': {'effective_bpm': 148.0, 'tempo_source': 'auto_estimated'},
                    'dry_vocal_health': {'clarity': 'clean'},
                })
                [art1] = task_contract.register(job1, [{'role': 'editor_project', 'path': main_ustx}], 'exports')

                # --- Job 2: Secondary-only SVP (0 high, 2 secondary) + 2-track dual-voice toolbar check ---
                job2 = root / 'job_svp_secondary_dual'
                for sub in ('audio', 'exports/base', 'midi'):
                    (job2 / sub).mkdir(parents=True)
                svp2_path = job2 / 'exports/voices.svp'
                fixture(svp2_path, 'svp', ((0, 360, 60), (480, 360, 62)))
                svp2_data = json.loads(svp2_path.read_text(encoding='utf-8'))
                backing_track = json.loads(json.dumps(svp2_data['tracks'][0]))
                backing_track['name'] = 'Backing Vocal'
                backing_track['dispOrder'] = 1
                backing_track['mainGroup']['uuid'] = 'backing-group'
                backing_track['mainRef']['groupID'] = 'backing-group'
                svp2_data['tracks'].append(backing_track)
                _write_json(svp2_path, svp2_data)
                (job2 / 'exports/base/voices.svp').write_bytes(svp2_path.read_bytes())
                _make_tone(job2 / 'audio/lead.wav', 261.63)
                _write_json(job2 / 'request.json', {
                    'source_title': '仅次要提示双轨曲', 'language': 'zh',
                    'voice_mode': 'dual', 'source_kind': 'local',
                })
                _write_json(job2 / 'status.json', {'state': 'done'})
                _write_json(job2 / 'midi/report.json', {
                    'review_items': [
                        {'id': 'sec-1', 'voice': 'lead', 'tier': 'secondary', 'category': 'short_ornament',
                         'severity': 'low', 'start': 0.0, 'end': 360 / 960, 'pitch': 60, 'lyric': 'a',
                         'reason': '极短有声装饰音', 'suggested_action': {'type': 'review_only'}},
                        {'id': 'sec-2', 'voice': 'backing', 'tier': 'secondary', 'category': 'falsetto_flip',
                         'severity': 'low', 'start': 0.5, 'end': 840 / 960, 'pitch': 62, 'lyric': 'a',
                         'reason': '跨越假声转换', 'suggested_action': {'type': 'review_only'}},
                    ],
                    'review_summary': {'high_count': 0, 'secondary_count': 2, 'total': 2},
                    'tempo_analysis': {'effective_bpm': 120.0, 'tempo_source': 'fallback_default'},
                    'dry_vocal_health': {'clarity': 'heavy_reverb'},
                })
                [art2] = task_contract.register(job2, [{'role': 'editor_project', 'path': svp2_path}], 'exports')

                with (patch.object(task_store, 'job_directories', return_value=[job1, job2]),
                      patch.object(task_store, 'is_registered_job', side_effect=lambda path: Path(path) in (job1, job2))):
                    engine, window, bridge, _modes = create_workspace(
                        app, root=ROOT, viewport=(1440, 900), scale=100
                    )
                    try:
                        # 0) PreparationPage completion bar: yellow review CTA shows exact error count and jumps straight into TuningPage review!
                        prep_diag1 = quick_results.prepared_diagnostics(job1)
                        self.assertEqual(prep_diag1['reviewHighCount'], 8)
                        self.assertTrue(prep_diag1['hasReviewTarget'])
                        bridge.navigate('processing', skip_song_apply=True)
                        bridge.state.preparation_task.update(
                            state='done', job=str(job1), diagnostics=prep_diag1, styleProfile={'available': False},
                        )
                        bridge.preparationTaskChanged.emit()
                        loader = window.findChild(QQuickItem, 'shellLoader_processing')
                        self.wait_for(app, lambda: loader.property('item') and loader.isVisible())
                        prep_cta = self._find_visible(app, window, 'preparationReviewNotesButton')
                        self.assertTrue(bool(prep_cta.property('warning')))
                        self.assertFalse(bool(prep_cta.property('quiet')))
                        self.assertIn('8', prep_cta.property('text'))
                        for width, height in ((1440, 900), (1280, 720)):
                            window.resize(width, height)
                            QTest.qWait(60)
                            app.processEvents()
                            action_bar = self._find_visible(app, window, 'preparationActionBar')
                            pos = prep_cta.mapToItem(action_bar, 0, 0)
                            self.assertGreaterEqual(pos.x(), 0.0, f'Prep review CTA x<0 at {width}x{height}')
                            self.assertLessEqual(
                                pos.x() + prep_cta.width(), action_bar.width() + 1.0,
                                f'Prep review CTA clipped at {width}x{height}',
                            )
                        window.resize(1440, 900)
                        QTest.qWait(50)
                        prep_cta.clicked.emit()
                        tuning = bridge.tuning
                        self.wait_for(app, lambda: bridge.route == 'tuning' and tuning.reviewPanelOpen
                                      and tuning.project and tuning.project.score_editor
                                      and tuning.project.score_editor.format == 'ustx' and not tuning.worker.kind)
                        # Child items can report visible before the async page finishes binding.
                        self._find_visible(app, window, 'shellLoader_tuning')
                        check_btn_high = self._find_visible(app, window, 'tuningCheckIssues')
                        self.assertGreater(tuning.issueCount, 0)
                        self.assertTrue(bool(check_btn_high.property('warning')))
                        self.assertFalse(bool(check_btn_high.property('quiet')))

                        # 0b) PreparationPage secondary-only job -> quiet CTA (not yellow warning)
                        prep_diag2 = quick_results.prepared_diagnostics(job2)
                        self.assertEqual(prep_diag2['reviewHighCount'], 0)
                        self.assertEqual(prep_diag2['reviewSecondaryCount'], 2)
                        bridge.navigate('processing', skip_song_apply=True)
                        bridge.state.preparation_task.update(
                            state='done', job=str(job2), diagnostics=prep_diag2, styleProfile={'available': False},
                        )
                        bridge.preparationTaskChanged.emit()
                        prep_cta2 = self._find_visible(app, window, 'preparationReviewNotesButton')
                        self.assertFalse(bool(prep_cta2.property('warning')))
                        self.assertTrue(bool(prep_cta2.property('quiet')))
                        self.assertIn('2', prep_cta2.property('text'))

                        # 1) Secondary-only job on ResultsPage -> non-warning button; opens Tuning with secondary auto-expanded & non-warning check button!
                        d2 = quick_results.detail(job2)
                        self.assertEqual(d2['preparationDiagnostics']['reviewHighCount'], 0)
                        self.assertEqual(d2['preparationDiagnostics']['reviewSecondaryCount'], 2)
                        bridge.navigate('results', skip_song_apply=True)
                        bridge.state.set_task_rows(quick_results.scan())
                        bridge.state.focus_task(str(job2))
                        bridge.state.set_task_detail(str(job2), d2)
                        bridge.taskChanged.emit()
                        cta2 = self._find_visible(app, window, 'resultsReviewNotesButton')
                        self.assertFalse(bool(cta2.property('warning')))
                        self.assertIn('2', cta2.property('text'))
                        cta2.clicked.emit()
                        self.wait_for(app, lambda: bridge.route == 'tuning' and tuning.reviewPanelOpen and not tuning.worker.kind)
                        check_btn_sec = self._find_visible(app, window, 'tuningCheckIssues')
                        self.assertEqual(tuning.issueCount, 0)
                        self.assertFalse(bool(check_btn_sec.property('warning')))
                        sec_section = self._find_visible(app, window, 'tuningSecondaryReview')
                        self.assertTrue(bool(sec_section.property('expanded')),
                                        'Secondary section must auto-expand when there are 0 high-priority items')

                        # 2) Dual-voice (2-track) toolbar geometry non-clipping check at 1440x900 AND 1280x720!
                        for width, height in ((1440, 900), (1280, 720)):
                            window.resize(width, height)
                            QTest.qWait(80)
                            app.processEvents()
                            toolbar = self._find_visible(app, window, 'tuningToolbar')
                            check_btn = self._find_visible(app, window, 'tuningCheckIssues')
                            pos = check_btn.mapToItem(toolbar, 0, 0)
                            self.assertGreaterEqual(pos.x(), 0.0, f'Check button x<0 at {width}x{height}')
                            self.assertLessEqual(
                                pos.x() + check_btn.width(), toolbar.width() + 1.0,
                                f'Check button clipped at {width}x{height}: right={pos.x() + check_btn.width()} > toolbar={toolbar.width()}'
                            )
                        window.resize(1440, 900)
                        QTest.qWait(50)

                        # 3) Single-voice USTX full user journey: specific fixLabel, audition vocals/source,
                        #    partner-deleted merge guard, split, insert, inline lyric, draft reload & export!
                        d1 = quick_results.detail(job1)
                        self.assertEqual(d1['preparationDiagnostics']['reviewHighCount'], 8)
                        bridge.navigate('results', skip_song_apply=True)
                        bridge.state.focus_task(str(job1))
                        bridge.state.set_task_detail(str(job1), d1)
                        bridge.taskChanged.emit()
                        cta1 = self._find_visible(app, window, 'resultsReviewNotesButton')
                        self.assertTrue(bool(cta1.property('warning')))
                        self.assertIn('8', cta1.property('text'))
                        cta1.clicked.emit()
                        self.wait_for(app, lambda: bridge.route == 'tuning' and tuning.reviewPanelOpen
                                      and tuning.project and tuning.project.score_editor
                                      and tuning.project.score_editor.format == 'ustx' and not tuning.worker.kind)

                        by_id = {row['id']: row for row in tuning.reviewItems}
                        self.assertEqual(by_id['drop-oct']['fixLabel'], '降八度 (-12)')
                        self.assertEqual(by_id['raise-oct']['fixLabel'], '升八度 (+12)')
                        self.assertEqual(by_id['set-g4']['fixLabel'], '改为 G4')
                        self.assertEqual(by_id['ghost-partner']['fixLabel'], '删除碎音')
                        self.assertEqual(by_id['merge-pair']['fixLabel'], '合并为单音符')
                        self.assertEqual(by_id['split-one']['fixLabel'], '在变音处拆分')
                        self.assertEqual(by_id['insert-gap']['fixLabel'], '补回音符')

                        # Single-voice vocals.wav + source.wav audition works
                        tuning.toggleReviewAudio('drop-oct')
                        self.wait_for(app, lambda: tuning.reviewAudioPlayingId == 'drop-oct')
                        self.assertEqual(tuning._review_preview.last_slice_info['source'].name, 'vocals.wav')
                        tuning.setReviewAudioMode('mix')
                        tuning.toggleReviewAudio('drop-oct')
                        self.wait_for(app, lambda: tuning.reviewAudioPlayingId == 'drop-oct')
                        self.assertEqual(tuning._review_preview.last_slice_info['source'].name, 'source.wav')
                        tuning.stopReviewAudio()

                        # Deleting ghost-partner must cleanly flip merge-pair's canFix to False (no broken button!)
                        self.assertTrue(by_id['merge-pair']['canFix'])
                        self.assertTrue(tuning.cleanAllHighConfidenceGhosts(), tuning.reviewNotice)
                        after_ghost = {row['id']: row for row in tuning.reviewItems}
                        self.assertNotIn('ghost-partner', after_ghost)
                        self.assertFalse(after_ghost['merge-pair']['canFix'],
                                         'merge_next canFix must turn False once its partner note was deleted')
                        # Undo restores both ghost-partner and merge-pair canFix!
                        tuning.undoRegions()
                        restored = {row['id']: row for row in tuning.reviewItems}
                        self.assertTrue(restored['merge-pair']['canFix'])

                        # Apply full review fixes on USTX: pitch drop, merge, split, insert, inline lyric
                        self.assertTrue(tuning.applyReviewFix('drop-oct'), tuning.reviewNotice)
                        self.assertTrue(tuning.applyReviewFix('set-g4'), tuning.reviewNotice)
                        self.assertTrue(tuning.applyReviewFix('merge-pair'), tuning.reviewNotice)
                        self.assertTrue(tuning.applyReviewFix('split-one'), tuning.reviewNotice)
                        self.assertTrue(tuning.applyReviewFix('insert-gap'), tuning.reviewNotice)
                        self.assertTrue(tuning.applyReviewLyric('lyric-one', '星'), tuning.reviewNotice)

                        # Export edited USTX candidate and verify round-trip readback!
                        out_ustx = job1 / 'exports/reviewed_candidate.ustx'
                        tuning.exportStudioProject(QUrl.fromLocalFile(str(out_ustx)))
                        self.wait_for(app, lambda: not tuning.worker.kind)
                        self.assertTrue(out_ustx.is_file(), tuning.studioNotice)
                        exported = ProjectNotes.load(out_ustx)
                        exported_notes = sorted(
                            exported.notes.values(), key=lambda n: n['start']
                        )
                        pitches = [n['pitch'] for n in exported_notes]
                        lyrics = [n['lyric'] for n in exported_notes]
                        self.assertIn(60, pitches)
                        self.assertIn(67, pitches)
                        self.assertIn(69, pitches)
                        self.assertIn('光', lyrics)
                        self.assertIn('星', lyrics)
                        # Immutable base untouched
                        self.assertEqual(
                            file_hash(base_ustx),
                            file_hash(main_ustx),
                        )

                        # Reopen the same project and verify draft restores structural edits & resolutions!
                        tuning.saveDraftRevision()
                        artifact1 = next(row for row in d1['artifacts'] if row['id'] == art1)
                        tuning.accept_task(job1, artifact1, openReview=True)
                        self.wait_for(app, lambda: tuning.project and not tuning.worker.kind)
                        self.assertIn('drop-oct', tuning.reviewResolvedIds)
                        self.assertIn('insert-gap', tuning.reviewResolvedIds)
                        self.assertIn('lyric-one', tuning.reviewResolvedIds)
                    finally:
                        tuning.stopReviewAudio()
                        window.close()
                        _modes.close()
                        bridge.close()
                        app.processEvents()
        finally:
            qInstallMessageHandler(previous)
        self.assertFalse(warnings, '\n'.join(warnings))


import time
import tomllib


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from PySide6.QtCore import QObject

from tests.factories import sample_svp_dict as _sample_svp_dict
from tests.qt_harness import find_item, wait_until
from vwa.app.i18n import set_language
from vwa.state.mcp_setup_helper import CLIENTS, check_mcp_readiness, config_snippet
from vwa.state.negotiation_summary import negotiation_summary


from vwa.ui.quick_tuning import QuickTuning
from vwa.ui.quick_work import WorkerLane


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def wait(self, check):
        wait_until(check, 12, 'desktop state')

    def test_receipt(self):
        for bad in (None, 3, [], {'projects': [None, {'features': 7}]}):
            self.assertFalse(negotiation_summary(bad)['available'])
        report = dict(projects=dict(capability_negotiation=dict(svp=dict(summary=dict(
            direct=['loudness'], approximated=['falsetto'], unsupported=['vocal_modes']))),
            outputs=[dict(file='a.svp', expression_density=dict(mode='editable', points_after=3, points_before=42))]))
        labels = set()
        self.addCleanup(set_language, 'zh-CN')
        for language in ('zh-CN', 'en', 'ja'):
            set_language(language)
            receipt = negotiation_summary(report)
            self.assertTrue(all(receipt[k] for k in ('direct', 'approximated', 'unsupported')))
            self.assertIn('42 → 3', receipt['curves'][0])
            labels.add(receipt['curves'][0])
        self.assertEqual(len(labels), 3)
        proposal = dict(tracks=[dict(curves=dict(loudness=dict(point_count=25)))])
        self.assertIn('25', negotiation_summary(expression_proposal=proposal)['proposals'][0])
        for mode in ('dense', 'original'):
            self.assertTrue(negotiation_summary(tuning_receipt=dict(expression_density=mode))['available'])

    def test_clients_and_stdio(self):
        folder = str(self.root / 'exchange space')
        for name in CLIENTS:
            text = config_snippet(name, folder)
            config = (tomllib.loads(text)['mcp_servers'] if name == 'Codex CLI' else json.loads(text)['mcpServers'])
            self.assertEqual(config['vwa']['args'][-1], folder)
            self.assertNotIn('LIVE_BRIDGE', text)
        report = check_mcp_readiness(folder)
        self.assertTrue(report['ok'], report)
        self.assertEqual(report['toolCount'], 10)

    def test_settings_and_guidance(self):
        engine, window, bridge, _ = create_workspace(self.app, root=Path.cwd(), show=True, scale=150)
        try:
            self.wait(lambda: find_item(window, 'shellLoader_processing').property('item') is not None)
            bridge.openSettingsTab('agent')
            self.wait(lambda: find_item(window, 'agentSettings'))
            panel = find_item(window, 'agentSettings')
            self.assertNotIn('liveBridge', panel.property('info'))
            client = find_item(window, 'mcpClient')
            self.wait(lambda: client.property('count') == 4)
            self.assertEqual(client.property('currentText'), 'Claude Desktop')
            bridge.support.state.values['mcp_exchange_dir'] = str(self.root / 'exchange')
            bridge.support.copyMcpConfig('Cursor')
            self.wait(lambda: not bridge.support.mcpInfo['busy'])
            self.assertIn('mcpServers', QGuiApplication.clipboard().text())
            bridge.support.runMcpSelfCheck()
            self.wait(lambda: not bridge.support.mcpInfo['busy'])
            self.assertTrue(bridge.support.mcpInfo['result']['ok'])
            from vwa.state.project_state import update_project
            job = self.root / 'song'
            job.mkdir()
            update_project(job, {'title': 'Test'})
            bridge.songs._set_job(job, persist=False)
            self.wait(lambda: bridge.songs.nextSteps)
            self.assertFalse(bridge.songs.readiness['prepared'])
            self.assertEqual(bridge.songs.nextSteps[0]['action_id'], 'run_preparation')
            bridge.songs._set_job(None, persist=False)
            bridge.songs._guidance = dict(next_steps=[dict(action_id='inspect_tuning', stage='tuning',
                                                         title_zh='检查并精调唱腔', reason_zh='已有可编辑乐谱。')])
            bridge.songs.runNextStep('inspect_tuning')
            self.wait(lambda: bridge.route == 'tuning')
            self.wait(lambda: find_item(window, 'shellLoader_tuning').property('item') is not None)
            source = self.root / 'tuning.svp'
            source.write_text(json.dumps(_sample_svp_dict()), encoding='utf-8')
            tuning = bridge.tuning
            tuning.load_song_project(str(source), '')
            self.wait(lambda: tuning.project is not None and not tuning.worker.kind)
            identity = next(iter(tuning.project.notes))
            tuning.selectNote(identity)
            find_item(window, 'tuningDetails').clicked.emit()
            self.wait(lambda: find_item(window, 'tuningNoteInspector').property('visible'))
            actions = []
            bridge.toastActionRequested.connect(lambda *args: actions.append(args))
            self.assertTrue(tuning.editNoteField(identity, 'pitch', 68), tuning.message)
            self.assertEqual(len(actions), 1)
            bridge.triggerToastAction('stale')
            self.assertEqual(tuning.project.notes[identity]['pitch'], 68)
            bridge.triggerToastAction(actions[0][-1])
            self.assertEqual(tuning.project.notes[identity]['pitch'], 60)
        finally:
            bridge.close()
            window.close()
            engine.deleteLater()
            self.app.processEvents()

    def load(self, large=False, shared=False):
        data = _sample_svp_dict()
        group = data['tracks'][0]['mainGroup']
        group['parameters'] = dict(pitchDelta=dict(mode='cubic', points=[
            v for i in range(100000 if large else 8) for v in (i*20000, i % 90)]))
        for note in group['notes']:
            note['duration'] //= 10
            note['onset'] //= 10
        if shared:
            data['version'] = 196
            from copy import deepcopy
            copy = deepcopy(group)
            copy['uuid'] = '00000000-0000-0000-0000-000000000002'
            data['library'].append(copy)
            track = data['tracks'][0]
            track['groups'] = [dict(track['mainRef'], groupID=copy['uuid'], blickOffset=i*705600000)
                               for i in (2, 4)]
        path = self.root / 'test.svp'
        if large:
            data['opaque'] = ''
            data['opaque'] = 'x' * (8*1024**2 - len(json.dumps(data).encode()))
        path.write_bytes(json.dumps(data).encode())
        if large:
            self.assertEqual(path.stat().st_size, 8*1024**2)
        self.owner = QObject()
        self.lane = WorkerLane(self.owner, 'test-edit')
        panel = QuickTuning(self.owner, self.lane, root=self.root)
        panel.project = ProjectNotes.load(path, allow_curve_edits=True)
        panel._active = panel.project.editable[0]
        panel._selected = [panel._active]
        panel._mode = 'single'
        panel._left, panel._span = 0., 4.
        panel._update_notes(schedule_curves=False, notify_pitch=False)
        identity = next(iter(panel.project.notes))
        panel._selected_notes = (identity,)
        self.addCleanup(panel.close)
        return panel, identity

    def test_fields_and_drag(self):
        panel, identity = self.load()
        fields = {row['key']: row for row in panel.inspectorSelection()['fields']}
        self.assertIn('expression.take_id', fields)
        self.assertTrue(panel.editNoteField(identity, 'vibrato.depth_cents', 25), panel.message)
        self.assertEqual(panel._history.count, 1)
        self.assertTrue(panel.beginCurveGesture(identity, 3))
        for _ in range(12):
            self.assertTrue(panel.updateCurveGesturePreview(.000043, 120))
        self.assertTrue(panel.commitCurveGesture(.000043, 120))
        self.wait(lambda: not self.lane.kind)
        self.assertEqual(panel._history.count, 2, panel.message)
        self.assertEqual(panel.sparseAnchors(identity, 0, 1)[3]['value'], 120)
        result, _ = panel.project.score_editor.materialize(panel.project.snapshot.data, list(panel.project.note_edits))
        self.assertEqual(result['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points'][7], 120)
        from vwa.tuning.tuning_workflow import apply_snapshot
        opts = {**panel._draft_options(), 'expression_mode': 'preserve', 'track_indices': [0]}
        output, _ = apply_snapshot(panel.project.snapshot, opts, cancel=lambda: None, progress=lambda _: None)
        group = output['tracks'][0]['mainGroup']
        self.assertEqual(group['parameters']['pitchDelta']['points'][7], 120)
        self.assertEqual(group['notes'][0]['attributes']['dF0Vbr'], result['tracks'][0]['mainGroup']['notes'][0]['attributes']['dF0Vbr'])
        panel.undo()
        self.assertEqual(panel.sparseAnchors(identity, 0, 1)[3]['value'], 3)
        panel.undo()
        self.assertFalse(panel.project.note_edits)
        self.assertTrue(panel.insertSparseAnchor(identity, .001, -1120))
        self.wait(lambda: not self.lane.kind)
        self.assertEqual(len(panel.sparseAnchors(identity, 0, 1)), 9)
        self.assertTrue(panel.deleteSparseAnchor(identity, 8))
        self.wait(lambda: not self.lane.kind)
        self.assertEqual(len(panel.sparseAnchors(identity, 0, 1)), 8)
        self.assertTrue(panel.editNoteField(identity, 'pitch', 68), panel.message)
        self.assertEqual(panel.project.notes[identity]['pitch'], 68)

    def test_shared(self):
        # Wave T2 (B1): editing a shared SVP library group auto-detaches it in one undoable step.
        panel, _ = self.load(shared=True)
        editor = panel.project.score_editor
        self.assertTrue(editor.shared_ids)
        identity = next(iter(editor.shared_ids))
        self.assertTrue(panel.editNoteField(identity, 'pitch', 71), panel.message)
        self.assertIn('自动独立', panel.studioNotice)
        data, _ = editor.materialize(panel.project.snapshot.data, list(panel.project.note_edits))
        self.assertEqual(len(data['library']), 2)
        self.assertIn(71, [n['pitch'] for n in data['library'][1]['notes']])
        self.assertNotIn(71, [n['pitch'] for n in data['library'][0]['notes']])
        panel.undo()
        self.assertFalse(panel.project.note_edits)

    def test_style_undo(self):
        from vwa.tuning.style_catalog import VISIBLE_STYLES
        panel, _ = self.load()
        previous = panel._options['performance_style']
        new = next(style for style in VISIBLE_STYLES if style != previous)
        self.assertTrue(panel.applyStudioStyle(new))
        self.assertEqual(panel._options['performance_style'], new)
        panel.undo()
        self.assertEqual(panel._options['performance_style'], previous)

    def test_short_cross_note(self):
        panel, _ = self.load()
        self.assertTrue(panel.brushPitchAbsolute(panel._active, 'draw', [[0., 72.], [.2, 79.]]), panel.message)
        self.assertEqual(len(panel.project.pitch_strokes), 4)
        self.assertEqual(max(y for row in panel.project.pitch_strokes for x, y in row['points']), 1200)
        self.assertEqual(panel._history.count, 1)
        panel.undo()
        self.assertFalse(panel.project.pitch_strokes)

    def test_preview_8mb(self):
        panel, identity = self.load(large=True)
        self.assertTrue(panel.beginCurveGesture(identity, 5000))
        seconds = panel.project.score_editor.clock.to_seconds(100000000)
        timings = []
        for i in range(200):
            start = time.perf_counter_ns()
            curve = panel.updateCurveGesturePreview(seconds, i)
            timings.append((time.perf_counter_ns()-start)/1e6)
            self.assertEqual(len(curve), 49)
        p95 = sorted(timings)[189]
        print(f'8 MiB SVP drag preview P95 {p95:.3f} ms')
        self.assertLessEqual(p95, 16)


if __name__ == '__main__':
    unittest.main()
