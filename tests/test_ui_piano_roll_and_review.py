"""Ui piano roll and review regression tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
for candidate in (os.environ.get('VWA_TEST_QT6_ROOT'), ROOT / 'runtime/qt6',
                  ROOT.parent / 'preview/vwa/runtime/qt6'):
    if candidate and Path(candidate).is_dir():
        sys.path.append(str(candidate))
os.environ.update(QT_QPA_PLATFORM='offscreen', BVWA_TESTING='1', VWA_TESTING='1')

from PySide6.QtCore import Qt, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from tests.factories import BLICK
from tests.factories import structural_note_fixture as fixture
from vwa.analysis.pitch_accuracy import save_pitch
from vwa.app.common import file_hash
from vwa.state import task_contract, task_store
from vwa.tuning.review_audio_preview import ReviewAudioPreview, extract_audition_slice_wav, resolve_review_audio_sources
from vwa.ui import quick_results
from vwa.ui.quick_app import create_workspace


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


def finding(identity, category, start, end, pitch, suggested_action, **fields):
    return {'id': identity, 'category': category, 'start': start, 'end': end, 'pitch': pitch,
            'voice': 'lead', 'tier': 'high', 'severity': 'high', 'lyric': 'a',
            'reason': '稳定音高与音符不一致', 'suggested_action': suggested_action, **fields}


class PreviewTests(unittest.TestCase):
    def test_bounds_fades_sources_and_silent_playback(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            job = Path(temporary)
            audio = job / 'audio'
            audio.mkdir()
            rate = 8000
            dry, mix = audio / 'lead.wav', audio / 'source.wav'
            sf.write(dry, np.full(rate * 6, 1.2), rate, subtype='FLOAT')
            sf.write(mix, np.full((rate * 6, 2), .25), rate)
            self.assertEqual(resolve_review_audio_sources(job), {'dry': dry, 'mix': mix})
            self.assertEqual(resolve_review_audio_sources(job, 'backing'), {'dry': None, 'mix': mix})
            vocals = audio / 'vocals.wav'
            vocals.touch()
            self.assertEqual(resolve_review_audio_sources(job, 'backing')['dry'], vocals)

            expected_clips = [(2., 2.25, 3.25), (.1, .2, 1.7), (5.7, 6., 1.8)]
            for first, last, expected in expected_clips:
                with self.subTest(first=first):
                    with patch.object(sf.SoundFile, 'read', autospec=True, side_effect=sf.SoundFile.read) as read:
                        result, duration = extract_audition_slice_wav(dry, first, last, out_dir=job)
                    read.assert_called_once()
                    self.assertEqual(read.call_args.args[1], round(expected * rate))
                    self.assertAlmostEqual(duration, expected)
                    wave, actual_rate = sf.read(result)
                    self.assertEqual(actual_rate, rate)
                    self.assertEqual(len(wave), round(expected * rate))
                    self.assertEqual(sf.info(result).subtype, 'PCM_16')
                    self.assertEqual((wave[0], wave[-1]), (0, 0))
                    self.assertLess(wave[1], wave[79])
                    self.assertLessEqual(float(np.max(np.abs(wave))), .98)
            with self.assertRaises(ValueError):
                extract_audition_slice_wav(dry, 8., 9., out_dir=job)

            preview = ReviewAudioPreview()
            device = Mock()
            try:
                with patch.dict(sys.modules, {'winsound': device}):
                    self.assertTrue(preview.play(mix, 2., 2.25, key='mix', out_dir=job))
                    self.assertEqual(preview.active_key, 'mix')
                    self.assertTrue(preview.playing)
                    info = preview.last_slice_info
                    self.assertEqual(info['source'], mix)
                    self.assertEqual(sf.info(info['path']).channels, 2)
                    preview.stop()
                    self.assertFalse(info['path'].exists())
                    self.assertFalse(preview.playing)
                    self.assertEqual(preview.active_key, '')
                    self.assertTrue(preview.play(dry, .1, .12, pad_sec=0, out_dir=job))
                    deadline = monotonic() + 2
                    while preview.last_slice_info['path'].exists() and monotonic() < deadline:
                        sleep(.005)
                    self.assertFalse(preview.playing)
                    self.assertFalse(preview.last_slice_info['path'].exists())
                    device.PlaySound.assert_not_called()
            finally:
                preview.cleanup()


class ReviewWorkspaceTests(unittest.TestCase):
    def wait_for(self, predicate):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            self.app.processEvents()
            if result := predicate():
                return result
            QTest.qWait(10)
        self.fail('Quick state did not settle')

    def test_review_from_results_and_undoable_actions(self):
        self.app = QGuiApplication.instance() or QGuiApplication([])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            job = Path(temporary).resolve()
            for name in ('audio', 'exports', 'midi'):
                (job / name).mkdir()
            notes = ((0, 360, 72), (450, 60, 60), (610, 60, 61), (960, 120, 62),
                     (1080, 240, 62), (1500, 360, 64), (1970, 120, 65), (2200, 96, 66))
            base = job / 'exports/base/voices.svp'
            base.parent.mkdir()
            fixture(base, 'svp', notes)
            source = job / 'exports/voices.svp'
            generated = json.loads(base.read_text(encoding='utf-8'))
            generated['tracks'][0]['mainGroup']['parameters']['pitchDelta'] = {
                'mode': 'linear', 'points': [0, -1200, 360 * BLICK, -1200]}
            write_json(source, generated)
            write_json(job / 'request.json', {'language': 'zh', 'source_kind': 'local'})
            write_json(job / 'status.json', {'state': 'done'})
            for name in ('lead', 'source'):
                sf.write(job / 'audio' / f'{name}.wav', np.full(8000 * 6, .1), 8000)
            pitch_data = job / 'midi/lead/lead.pitch.npz'
            pitch_data.parent.mkdir()
            measured = np.full(600, 60., dtype=np.float32)
            save_pitch(pitch_data, SimpleNamespace(midi_pitch=measured, voiced_mask=np.isfinite(measured), time_step_seconds=.01))
            write_json(job / 'exports/report.json', {'reference_handoff': {
                'expression_tier': 'pitch_only', 'base_outputs': {'svp': 'exports/base/voices.svp'},
                'tracks': [{'track_index': 0, 'voice': 'lead', 'audio_path': 'audio/lead.wav'}]},
                'projects': {'tracks': [{'pitch_source': {'source_sha256': file_hash(pitch_data)}}]}})
            write_json(job / 'exports/receipts.json', {
                'exports/base/voices.svp': {'kind': 'clean_base', 'sha256': file_hash(base)},
                'exports/voices.svp': {'base_output': 'exports/base/voices.svp', 'sha256': file_hash(source)}})
            proposed = [
                finding('pitch', 'octave_or_pitch', 0, .375, 72, {'type': 'set_pitch', 'pitch': 60}),
                finding('ghost-a', 'ghost_note', 450/960, 510/960, 60, {'type': 'delete_note', 'high_confidence': True}),
                finding('ghost-b', 'ghost_note', 610/960, 670/960, 61, {'type': 'delete_note', 'high_confidence': True}),
                finding('merge', 'over_segmented', 1, 1.125, 62, {'type': 'merge_next', 'partner_start': 1.125}),
                finding('split', 'under_segmented', 1500/960, 1860/960, 64,
                        {'type': 'split_note', 'split_time': 1680/960, 'second_pitch': 67}),
                finding('insert', 'missed_syllable', 2.6, 2.85, 69, {'type': 'insert_note'}),
                finding('lyric', 'lyric_suspect', 1970/960, 2090/960, 65, {'type': 'edit_lyric'}),
                {**finding('minor', 'short_ornament', 2200/960, 2296/960, 66, {'type': 'review_only'}),
                 'tier': 'secondary', 'severity': 'low'},
            ]
            write_json(job / 'midi/report.json', {'review_items': proposed, 'review_summary': {
                'high_count': 7, 'secondary_count': 1, 'total': 8}, 'tempo_analysis': {
                'effective_bpm': 132., 'tempo_source': 'auto_estimated'}})
            write_json(job / 'separation-report.json', {'dry_vocal_health': {'clarity': 'clean'}})
            [target] = task_contract.register(job, [{'role': 'editor_project', 'path': source}], 'exports')

            warnings = []
            previous_handler = qInstallMessageHandler(lambda _level, _context, message:
                                                       warnings.append(message) if '.qml' in message else None)
            try:
                with (patch.object(task_store, 'job_directories', return_value=[job]),
                      patch.object(task_store, 'is_registered_job', side_effect=lambda path: Path(path) == job)):
                    self.exercise_workspace(job, target)
            finally:
                qInstallMessageHandler(previous_handler)
            self.assertFalse(warnings, '\n'.join(warnings))

    def exercise_workspace(self, job, target):
        _engine, window, bridge, modes = create_workspace(self.app, root=ROOT, viewport=(1440, 900), scale=100)
        try:
            def item(name, visible=True):
                def find():
                    return next((obj for obj in window.findChildren(QQuickItem, name)
                                 if obj.isVisible() == visible), None)
                return self.wait_for(find)

            job_id = str(job)
            detail = quick_results.detail(job)
            diagnostics = detail['preparationDiagnostics']
            self.assertIn('132', diagnostics['bpmLabel'])
            self.assertEqual(diagnostics['vocalHealthClarity'], 'clean')
            self.assertTrue(diagnostics['vocalHealthLabel'])
            self.assertEqual([diagnostics[key] for key in ('reviewHighCount', 'reviewSecondaryCount', 'reviewTotalCount')],
                             [7, 1, 8])
            self.assertEqual(diagnostics['reviewArtifactId'], target)
            artifact = next(row for row in detail['artifacts'] if row['id'] == target)
            bridge.navigate('tuning', skip_song_apply=True)
            tuning = bridge.tuning
            tuning.accept_task(job, artifact)
            self.wait_for(lambda: tuning.project and not tuning.worker.kind)
            self.assertFalse(tuning.reviewPanelOpen)
            item('tuningPhraseDirectory')
            item('tuningCheckIssues').clicked.emit()
            item('tuningReviewPanel')
            self.assertEqual(tuning.reviewActiveId, 'pitch')
            tuning.setReviewPanelOpen(False)

            bridge.navigate('results', skip_song_apply=True)
            bridge.state.set_task_rows(quick_results.scan())
            bridge.state.focus_task(job_id)
            bridge.state.set_task_detail(job_id, detail)
            bridge.taskChanged.emit()
            cta = item('resultsReviewNotesButton')
            self.assertIn('7', cta.property('text'))
            with patch.object(bridge.songs, 'apply_to_page', wraps=bridge.songs.apply_to_page) as apply_song:
                cta.clicked.emit()
                self.wait_for(lambda: bridge.route == 'tuning' and tuning.reviewPanelOpen and not tuning.worker.kind)
                apply_song.assert_not_called()
            self.assertEqual(tuning.reviewActiveId, 'pitch')
            self.assertEqual(tuning.reviewProgress['autoGhostCount'], 2)
            self.assertEqual(tuning.reviewMarkers['gaps'][0]['id'], 'insert')
            self.assertEqual(next(row for row in tuning.reviewItems if row['id'] == 'insert')['note_id'], '')
            self.assertEqual(len(tuning.reviewMarkers['notes']), 7)
            item('tuningReviewExport')
            self.assertFalse(item('tuningSecondaryReview').property('expanded'))
            QTest.keyClick(window, Qt.Key_Down, Qt.AltModifier)
            self.wait_for(lambda: tuning.reviewActiveId == 'ghost-a')
            QTest.keyClick(window, Qt.Key_Up, Qt.AltModifier)
            self.wait_for(lambda: tuning.reviewActiveId == 'pitch')

            tuning.setReviewCategoryFilter('pitch')
            self.assertEqual([row['id'] for row in tuning.reviewItems], ['pitch'])
            self.assertTrue(tuning.reviewMixAvailable)
            tuning.toggleReviewAudio('pitch')
            self.wait_for(lambda: tuning.reviewAudioPlayingId == 'pitch')
            self.assertEqual(tuning._review_preview.last_slice_info['source'].name, 'lead.wav')
            tuning.setReviewAudioMode('mix')
            self.assertEqual(tuning.reviewAudioPlayingId, '')
            tuning.toggleReviewAudio('pitch')
            self.wait_for(lambda: tuning.reviewAudioPlayingId == 'pitch')
            self.assertEqual(tuning._review_preview.last_slice_info['source'].name, 'source.wav')
            tuning.setReviewCategoryFilter('all')

            def score():
                notes = sorted(tuning.project.notes.values(), key=lambda row: row['start'])
                return [(row['start'], row['end'], row['pitch'], row['lyric']) for row in notes]

            original = score()
            self.assertTrue(tuning.applyReviewFix('pitch'), tuning.reviewNotice)
            self.assertEqual(score()[0][2], 60)
            self.assertEqual(tuning.reviewActiveId, 'ghost-a')
            tuning.undoRegions()
            self.assertEqual(score(), original)
            self.assertEqual(tuning.reviewActiveId, 'pitch')
            tuning.redoRegions()
            self.assertIn('pitch', tuning.reviewResolvedIds)
            tuning.undoRegions()

            self.assertTrue(tuning.applyReviewFix('ghost-a'), tuning.reviewNotice)
            self.assertEqual(len(score()), len(original) - 1)
            tuning.undoRegions()
            self.assertTrue(tuning.cleanAllHighConfidenceGhosts(), tuning.reviewNotice)
            self.assertEqual(len(score()), len(original) - 2)
            self.assertEqual(set(tuning.reviewResolvedIds), {'ghost-a', 'ghost-b'})
            tuning.undoRegions()
            self.assertEqual(score(), original)
            self.assertEqual(tuning.reviewProgress['autoGhostCount'], 2)

            self.assertTrue(tuning.applyReviewFix('merge'), tuning.reviewNotice)
            self.assertEqual(score()[3][:2], (1., 1.375))
            tuning.undoRegions()
            self.assertTrue(tuning.applyReviewFix('split'), tuning.reviewNotice)
            self.assertEqual(score()[6][:3], (1.75, 1.9375, 67))
            tuning.undoRegions()
            tuning.focusReviewItem('insert')
            scene = item('tuningScorePaint')
            self.wait_for(lambda: scene._scene.get('reviewGaps'))
            self.assertTrue(scene._scene['reviewFlags'])
            self.assertTrue(scene._scene['reviewGaps'][0][-1])
            self.assertTrue(tuning.applyReviewFix('insert'), tuning.reviewNotice)
            self.assertEqual(score()[-1][2:], (69, 'a'))
            self.assertFalse(tuning.reviewMarkers['gaps'])
            candidate = job / 'exports/candidate.svp'
            tuning.exportStudioProject(QUrl.fromLocalFile(str(candidate)))
            self.wait_for(lambda: not tuning.worker.kind)
            self.assertTrue(candidate.is_file(), tuning.studioNotice)
            self.assertEqual(tuning.project.sha256, file_hash(job / 'exports/voices.svp'))
            output = json.loads(candidate.read_bytes().rstrip(b'\x00'))['tracks'][0]['mainGroup']
            last_note = output['notes'][-1]
            points = output['parameters']['pitchDelta']['points']
            self.assertTrue(any(last_note['onset'] < tick < last_note['onset'] + last_note['duration']
                                for tick in points[::2]))
            tuning.undoRegions()
            self.assertTrue(tuning.reviewMarkers['gaps'])

            self.assertTrue(tuning.applyReviewLyric('lyric', 'la'), tuning.reviewNotice)
            self.assertEqual(score()[-2][-1], 'la')
            self.assertEqual(tuning.reviewActiveId, 'minor')
            self.assertTrue(item('tuningSecondaryReview').property('expanded'))
            tuning.dismissReviewItem('minor')
            self.assertIn('minor', tuning.reviewResolvedIds)
            tuning.undoRegions()
            self.assertNotIn('minor', tuning.reviewResolvedIds)
            tuning.undoRegions()
            self.assertEqual(score(), original)

            tuning.toggleReviewAudio('pitch')
            self.wait_for(lambda: tuning.reviewAudioPlayingId == 'pitch')
            bridge.navigate('results', skip_song_apply=True)
            self.assertEqual(tuning.reviewAudioPlayingId, '')

            bridge.navigate('tuning', skip_song_apply=True)
            tuning.toggleReviewAudio('pitch')
            self.wait_for(lambda: tuning.reviewAudioPlayingId == 'pitch')
            tuning.reloadProject()
            self.assertEqual(tuning.reviewAudioPlayingId, '')
            self.wait_for(lambda: not tuning.worker.kind)
            self.assertFalse(tuning.reviewPanelOpen)

            # Generated VSQX holds still carry independently editable MIDI keys.
            held = fixture(job / 'held.vsqx', 'vsqx4')
            held.write_text(held.read_text('utf8').replace('<y>a</y>', '<y>-</y>', 1), encoding='utf8')
            write_json(job / 'midi/report.json', {'review_items': [finding(
                'hold', 'pitch_deviation', 0, .5, 72, {'type': 'set_pitch', 'pitch': 60})]})
            tuning.load_song_project(held, job)
            self.wait_for(lambda: tuning.view['source'] == str(held) and not tuning.worker.kind)
            tuning.setReviewPanelOpen(True)
            self.assertTrue(tuning.reviewItems[0]['canFix'])
            self.assertTrue(tuning.applyReviewFix('hold'), tuning.reviewNotice)
            self.assertEqual(score()[0][2], 60)
            tuning.undoRegions()
            self.assertEqual(score()[0][2], 72)

            # VSQX phoneme lock (<p lock="1">) and part timingProtected (<sCtrl>) must NOT block set_pitch fixes.
            locked_vsqx = fixture(job / 'phoneme_locked.vsqx', 'vsqx4', protected=True)
            locked_vsqx.write_text(
                locked_vsqx.read_text('utf8').replace('<note ', '<sCtrl><t>0</t></sCtrl><note ', 1),
                encoding='utf8',
            )
            write_json(job / 'midi/report.json', {'review_items': [
                finding('vsqx-pitch', 'octave_or_pitch', 0, .5, 72, {'type': 'set_pitch', 'pitch': 64}),
                finding('vsqx-del', 'ghost_note', 0, .5, 72, {'type': 'delete_note', 'high_confidence': True}),
            ]})
            tuning.load_song_project(locked_vsqx, job)
            self.wait_for(lambda: tuning.view['source'] == str(locked_vsqx) and not tuning.worker.kind)
            tuning.setReviewPanelOpen(True)
            items_by_id = {row['id']: row for row in tuning.reviewItems}
            self.assertTrue(items_by_id['vsqx-pitch']['canFix'], items_by_id['vsqx-pitch'])
            self.assertFalse(items_by_id['vsqx-del']['canFix'], items_by_id['vsqx-del'])
            self.assertTrue(items_by_id['vsqx-del']['fixBlockReason'])
            self.assertTrue(tuning.applyReviewFix('vsqx-pitch'), tuning.reviewNotice)
            self.assertEqual(score()[0][2], 64)
            tuning.undoRegions()
            self.assertEqual(score()[0][2], 72)

            # Explicit hard note lock (`locked=True`) still blocks review deletion cleanly and surfaces card error.
            protected = fixture(job / 'protected.vpr', 'vpr', protected=False)
            with ZipFile(protected) as archive:
                seq = json.loads(archive.read('Project/sequence.json').decode('utf-8'))
                extra = archive.read('Project/Additional/opaque.bin')
            seq['tracks'][0]['parts'][0]['notes'][0]['locked'] = True
            with ZipFile(protected, 'w') as archive:
                archive.writestr('Project/sequence.json', json.dumps(seq))
                archive.writestr('Project/Additional/opaque.bin', extra)
            write_json(job / 'midi/report.json', {'review_items': [finding(
                'protected', 'ghost_note', 0, .5, 72, {'type': 'delete_note', 'high_confidence': True})]})
            tuning.load_song_project(protected, job)
            self.wait_for(lambda: tuning.view['source'] == str(protected) and not tuning.worker.kind)
            tuning.setReviewPanelOpen(True)
            self.assertFalse(tuning.reviewItems[0]['canFix'])
            self.assertTrue(tuning.reviewItems[0]['fixBlockReason'])
            self.assertFalse(tuning.applyReviewFix('protected'))
            self.assertTrue(tuning.reviewNotice)
            self.assertTrue(tuning.reviewItems[0]['lastError'])
            self.assertFalse(tuning.project.note_edits)
            self.assertNotIn('protected', tuning.reviewResolvedIds)
            self.assertTrue(tuning.editingIssues()['rows'])
        finally:
            window.close()
            modes.close()
            bridge.close()
            self.app.processEvents()


APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'
for p in (str(SRC), str(APP)):
    if p not in sys.path:
        sys.path.insert(0, p)


from tests.factories import sample_svp_dict as _sample_svp_dict
from tests.qt_harness import make_tuning


class DeferredFileDialogTests(unittest.TestCase):
    def test_open_multiple_save_and_cancellation_preserve_acceptance_snapshots(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlComponent, QQmlEngine

        app = QGuiApplication.instance() or QGuiApplication([])
        engine = QQmlEngine()
        component = QQmlComponent(engine)
        component.setData(b'''
import QtQuick
import QtQuick.Dialogs
import "core"
VwaFileDialog {
    property string marker: "before"
    property var delivered: []
    captureContext: () => marker
    onChosen: file => { delivered = [{file: String(file), context: chosenContext}] }
    onChosenFiles: files => { delivered = [{files: files.map(String), context: chosenContext}] }
}
''', QUrl.fromLocalFile(str(SRC / 'quick_ui/DeferredFileDialogTest.qml')))
        with tempfile.TemporaryDirectory(prefix='vwa-file-dialog-', ignore_cleanup_errors=True) as temp:
            first, second = Path(temp) / 'first.wav', Path(temp) / 'second.wav'
            first.touch()
            second.touch()
            urls = [QUrl.fromLocalFile(str(first)), QUrl.fromLocalFile(str(second))]
            for mode in (0, 1, 2):  # FileDialog.OpenFile, OpenFiles, SaveFile
                with self.subTest(mode=mode):
                    dialog = component.create()
                    self.assertIsNotNone(dialog, component.errorString())
                    try:
                        self.assertTrue(dialog.setProperty('fileMode', mode))
                        self.assertTrue(dialog.setProperty('selectedFile', urls[0]))
                        dialog.accepted.emit()
                        self.assertEqual(dialog.property('delivered').toVariant(), [])
                        dialog.setProperty('marker', 'after')
                        dialog.setProperty('selectedFile', urls[1])
                        app.processEvents()
                        delivered = dialog.property('delivered').toVariant()
                        self.assertEqual(delivered[0]['context'], 'before')
                        self.assertEqual(delivered[0].get('files', [delivered[0].get('file')]),
                                         [urls[0].toString()])
                        self.assertEqual('files' in delivered[0], mode == 1)
                        dialog.rejected.emit()
                        app.processEvents()
                        self.assertEqual(dialog.property('delivered').toVariant(), delivered)
                    finally:
                        dialog.deleteLater()
                        app.processEvents()


class PianoTonePreviewTests(unittest.TestCase):
    def test_chorus_session_uses_profile_for_block_and_output(self):
        from vwa.ui.quick_chorus_playback import QuickChorusPlaybackMixin
        from vwa.mixdown import audio_device_recovery

        chorus = Mock(_session=None, _intent=True, _audio_focus=None, _position=0,
                      _studio_amounts={'volume': 70}, _error=False)
        chorus._frame.return_value = 0
        project = SimpleNamespace(rate=48000)
        buffer = SimpleNamespace(audio=np.zeros((2048, 2), dtype=np.float32))
        cfg = {'audio_buffer_profile': 'safe', 'audio_exclusive_mode': True}
        with patch.object(audio_device_recovery.vwa_config, 'load_validated_config', return_value=(cfg, [])), \
                patch('vwa.mixdown.mixdown_realtime_core.native_output_path', return_value='fake.dll'), \
                patch('vwa.mixdown.mixdown_realtime_session.RealtimeAuditionSession') as session, \
                patch('vwa.mixdown.mixdown_native_output.NativeOutput') as output:
            QuickChorusPlaybackMixin._load_buffer(chorus, project, 'original', 'key', buffer)
            self.assertEqual(session.call_args.kwargs['block_frames'], 1024)
            session.call_args.args[1]()
            output.assert_called_once_with('fake.dll', sample_rate=48000, channels=2, capacity_frames=32768,
                                           period_frames=1024, mode='wasapi', share_mode='exclusive')

    def test_chorus_soft_note_respects_playback_intent(self):
        from vwa.ui.quick_chorus import QuickChorus

        chorus = SimpleNamespace(_intent=False, _piano_tone=Mock())
        QuickChorus.playPianoNote(chorus, 60, True)
        chorus._piano_tone.play.assert_called_once_with(60, soft=True)
        chorus._intent = True
        QuickChorus.playPianoNote(chorus, 60, True)
        chorus._piano_tone.play.assert_called_once_with(60, soft=True)

    @unittest.skipUnless(
        sys.platform == 'win32' and (ROOT / 'components/native-audio/vwa_native_output.dll').is_file(),
        'Requires built Windows native output DLL (vwa_native_output.dll)',
    )
    def test_settings_audio_probe_submits_entire_tone(self):
        from vwa.mixdown.mixdown_native_output import NativeOutput
        from vwa.ui.quick_support import QuickSupport

        dll = ROOT / 'components/native-audio/vwa_native_output.dll'
        lane = Mock(kind='')
        support = SimpleNamespace(audio_probe_lane=lane, _closed=False, _audio_focus=None)
        QuickSupport.testAudioOutput(support)
        _, work, _ = lane.start.call_args.args
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.return_value = False
        with NativeOutput(dll, mode='null', capacity_frames=32768) as output:
            with patch('vwa.ui.quick_support.resolve_component_path', return_value=dll), \
                    patch('vwa.mixdown.audio_device_recovery.make_wasapi_output') as factory:
                factory.return_value.__enter__.return_value = output
                work(stop, None)
                snapshot = output.snapshot()
                self.assertEqual(snapshot['stale_epoch_writes'], 0)
                self.assertEqual(snapshot['queued_frames'], 24000)
                self.assertEqual(snapshot['accepted_end_frame'], 24000)
                self.assertTrue(np.any(output.pull(24000)))
                self.assertEqual(output.snapshot()['submitted_frames'], 24000)

                partial = Mock()
                partial.write.return_value = 123
                factory.return_value.__enter__.return_value = partial
                with self.assertRaisesRegex(RuntimeError, '123.*24000'):
                    work(stop, None)
                partial.mark_end.assert_not_called()
                partial.set_playing.assert_not_called()

    def test_audio_setting_changes_release_open_wasapi_sessions(self):
        from vwa.ui.quick_bridge import QuickBridge
        from vwa.ui.quick_support import QuickSupport

        chorus = SimpleNamespace(_session=object(), _stop_session=Mock())
        mixdown = SimpleNamespace(_player=object(), release_audio_output=Mock())
        bridge = SimpleNamespace(
            _chorus=chorus,
            _mixdown=mixdown,
            loaded_panel=lambda name: {'chorus': chorus, 'mixdown': mixdown}.get(name),
        )
        QuickBridge.reset_audio_output_sessions(bridge)
        chorus._stop_session.assert_called_once_with()
        mixdown.release_audio_output.assert_called_once_with()

        reset_mock = Mock()
        support = SimpleNamespace(
            owner=SimpleNamespace(reset_audio_output_sessions=reset_mock),
            state=SimpleNamespace(save=Mock(return_value=True)),
            _appearance_writes=SimpleNamespace(schedule=Mock()),
            settingsChanged=SimpleNamespace(emit=Mock()),
            _active_operation_names=lambda: (),
            _error=Mock(),
        )
        QuickSupport.setSetting(support, 'audio_exclusive_mode', True)
        QuickSupport.setSetting(support, 'audio_buffer_profile', 'low')
        self.assertEqual(reset_mock.call_count, 2)

    def test_equal_temperament_wav_synthesis_and_caching(self):
        from vwa.ui.quick_piano_tone import PianoTonePreview, midi_frequency_hz, synthesize_piano_wav

        self.assertAlmostEqual(midi_frequency_hz(69), 440.0, places=4)
        self.assertAlmostEqual(midi_frequency_hz(81), 880.0, places=4)
        self.assertAlmostEqual(midi_frequency_hz(60), 261.6256, places=3)

        synthesize_piano_wav.cache_clear()
        wav = synthesize_piano_wav(69, soft=False)
        soft_wav = synthesize_piano_wav(69, soft=True)
        self.assertEqual(wav[:4], b'RIFF')
        self.assertEqual(wav[8:12], b'WAVE')
        self.assertGreater(len(wav), len(soft_wav))
        pcm = np.frombuffer(wav[44:], dtype='<i2')
        self.assertGreater(int(np.max(np.abs(pcm))), 2000)
        # Click-free endpoints
        self.assertLess(abs(int(pcm[0])), 20)
        self.assertLess(abs(int(pcm[-1])), 20)
        _ = synthesize_piano_wav(69, soft=False)
        self.assertGreaterEqual(synthesize_piano_wav.cache_info().hits, 1)

        player = PianoTonePreview(hardware_playback=False)
        self.assertTrue(player.play(69))
        self.assertEqual(player.last_midi, 69)
        self.assertFalse(player.last_soft)
        self.assertTrue(player.play(60, soft=True))
        self.assertEqual(player.last_midi, 60)
        self.assertTrue(player.last_soft)
        player.muted = True
        self.assertFalse(player.play(64))
        self.assertEqual(player.last_midi, 60)


class TuningPianoRollEditingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtGui import QGuiApplication

        cls.app = QGuiApplication.instance() or QGuiApplication(['test_wave4_3'])


    def test_marquee_delete_split_merge_insert_left_resize_and_brush(self):
        with tempfile.TemporaryDirectory(prefix='vwa-wave43-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            parent, lane, tuning = make_tuning(root)
            try:
                ordered = sorted(tuning.project.notes.values(), key=lambda r: r['start'])
                self.assertEqual(len(ordered), 4)
                ids = [n['id'] for n in ordered]

                # 1. Marquee select 2 notes -> deleteSelectedNotes -> undo restores
                tuning.selectNotes(ids[1:3])
                summary = tuning.selectedNoteSummary()
                self.assertEqual(summary['count'], 2)
                self.assertTrue(summary['canMerge'])
                self.assertTrue(summary['canDelete'])
                self.assertTrue(tuning.deleteSelectedNotes())
                self.assertEqual(len(tuning.project.notes), 2)
                self.assertEqual(tuning._selected_notes, ())
                tuning.undoRegions()
                self.assertEqual(len(tuning.project.notes), 4)

                # 2. Split note at midpoint -> 5 notes -> undo restores 4
                self.assertTrue(tuning.splitNoteAt(ids[0], -1.0))
                self.assertEqual(len(tuning.project.notes), 5)
                tuning.undoRegions()
                self.assertEqual(len(tuning.project.notes), 4)

                # 3. Merge two adjacent selected notes -> 3 notes -> undo restores 4
                tuning.selectNotes(ids[0:2])
                self.assertTrue(tuning.mergeSelectedNotes())
                self.assertEqual(len(tuning.project.notes), 3)
                tuning.undoRegions()
                self.assertEqual(len(tuning.project.notes), 4)

                # 4. Left-edge resize keeps note end fixed and shifts start later
                first_note = tuning.project.notes[ids[0]]
                orig_end = first_note['end']
                tuning.selectNotes([ids[0]])
                self.assertTrue(tuning.editNoteGeometry(ids[0], 'resize_left', first_note['start'] + 0.125, first_note['pitch'], True))
                resized = tuning.project.notes[ids[0]]
                self.assertAlmostEqual(resized['end'], orig_end, places=3)
                self.assertGreater(resized['start'], first_note['start'] + 0.1)
                tuning.undoRegions()

                # 5. Insert note on empty space after last note + soft piano audition
                last_end = ordered[-1]['end']
                self.assertTrue(tuning.insertNoteAt(last_end + 0.5, last_end + 1.0, 69))
                self.assertEqual(len(tuning.project.notes), 5)
                self.assertEqual(parent.piano_tone.last_midi, 69)
                self.assertTrue(parent.piano_tone.last_soft)
                # Newly inserted note can also be deleted cleanly via deleteSelectedNotes
                self.assertTrue(tuning.deleteSelectedNotes())
                self.assertEqual(len(tuning.project.notes), 4)

                # 6. Select all + transpose +12 + cross-note absolute pitch brush + restore curve
                self.assertTrue(tuning.selectAllNotes())
                self.assertEqual(len(tuning._selected_notes), 4)
                self.assertTrue(tuning.transposeSelectedNotes(12))
                self.assertEqual(tuning.project.notes[ids[0]]['pitch'], 72)
                tuning.undoRegions()

                # Cross-note continuous brush across notes 0 and 1
                n0, n1 = tuning.project.notes[ids[0]], tuning.project.notes[ids[1]]
                samples = [
                    [n0['start'] + 0.05, n0['pitch'] + 0.5],
                    [n0['end'] - 0.05, n0['pitch'] + 0.8],
                    [n1['start'] + 0.05, n1['pitch'] - 0.5],
                    [n1['end'] - 0.05, n1['pitch'] - 0.2],
                ]
                self.assertTrue(tuning.brushPitchAbsolute(tuning._active, 'draw', samples))
                self.assertGreaterEqual(len(tuning.project.pitch_strokes), 2)
                tuning.selectNotes(ids[:2])
                self.assertTrue(tuning.restoreSelectedNotesCurve())
                self.assertEqual(len(tuning.project.pitch_strokes), 0)

                # 7. Piano key click triggers normal (non-soft) reference tone
                tuning.playPianoNote(64, False)
                self.assertEqual(parent.piano_tone.last_midi, 64)
                self.assertFalse(parent.piano_tone.last_soft)
            finally:
                tuning.close()
                lane.close()

    def test_qml_shared_piano_roll_contracts(self):
        core = (SRC / 'quick_ui/core/CoreTimelineCanvas.qml').read_text(encoding='utf-8')
        self.assertIn('signal pitchZoomRequested(real delta, real anchorY)', core)

        tuning_page = (SRC / 'quick_ui/TuningPage.qml').read_text(encoding='utf-8')
        self.assertIn('readonly property bool shortcutReady:', tuning_page)
        self.assertIn('page.controller.deleteSelectedNotes()', tuning_page)
        inspector = (SRC / 'quick_ui/TuningInspectorPane.qml').read_text(encoding='utf-8')
        self.assertIn('tuningMultiNoteInspector', inspector)
        self.assertIn('page.controller.toggleReferenceTransport(-1)', tuning_page)

        tuning_tl = (SRC / 'quick_ui/TuningTimeline.qml').read_text(encoding='utf-8')
        for token in ('tuningPianoGutter', 'tuningRulerMouse', 'tuningNoteContextMenu',
                      'tuningDragHud', 'tuningReferencePlayhead', 'resize_left',
                      'brushPitchAbsolute', 'playPianoNote'):
            self.assertIn(token, tuning_tl)
        for obsolete in ('function intervalIndex(', 'function indexNotes(', 'function visibleSlice(',
                         'function collectEdges(', 'function snapTime(', 'function scoreScene(', 'score.scene ='):
            self.assertNotIn(obsolete, tuning_tl)
        self.assertIn('controller.timeline.projectScene(score, viewportState, sceneInteraction)', tuning_tl)
        canvas = (SRC / 'quick_ui/TuningCanvas.qml').read_text(encoding='utf-8')
        self.assertNotIn('notes: page.controller.notes', tuning_page + canvas)

        chorus_tl = (SRC / 'quick_ui/ChorusPitchLane.qml').read_text(encoding='utf-8')
        for token in ('chorusPianoGutter', 'chorusRulerMouse', 'playPianoNote',
                      'onPitchZoomRequested', 'selectAllVocalNotes', 'nudgeSelectedPitch'):
            self.assertIn(token, chorus_tl)

        chorus_page = (SRC / 'quick_ui/ChorusPage.qml').read_text(encoding='utf-8')
        self.assertIn('pitch.selectAllVocalNotes()', chorus_page)
        self.assertIn('pitch.nudgeSelectedPitch(100)', chorus_page)
        self.assertIn('pitch.nudgeSelectedPitch(10)', chorus_page)

    def test_python_scene_submission_keeps_legacy_setter_and_preview_picking(self):
        from vwa.ui.quick_tuning_canvas import TuningScorePaintItem

        with tempfile.TemporaryDirectory(prefix='vwa-scene-', ignore_cleanup_errors=True) as temp:
            parent, lane, tuning = make_tuning(Path(temp))
            try:
                from tests.factories import viewport

                view = {**viewport(), 'activeTrack': tuning._active}
                item = TuningScorePaintItem()
                adapter = tuning.timeline
                adapter.projectScene(item, view, {'noteTool': True})
                snapshot = item._scene
                self.assertTrue(snapshot['notes'])
                item.set_python_scene(snapshot)
                self.assertIs(item._scene, snapshot)
                item.scene = snapshot
                self.assertIs(item._scene, snapshot)
                note = next(iter(tuning.project.notes.values()))
                preview = tuning.previewNoteGeometry(note['id'], 'move', note['start'] + .1, note['pitch'] + 1, True)
                self.assertEqual(preview['notes'][0]['id'], note['id'])
                adapter.projectScene(item, view, {'previewNotes': preview['notes']})
                box = next(b for b in adapter._engine().layout_notes(view, preview['notes']) if b['note']['id'] == note['id'])
                hit = adapter.hitTest(box['x'] + box['width'] / 2, box['y'] + 2, view, preview['notes'])
                self.assertEqual(hit['noteId'], note['id'])
                self.assertEqual(hit['note']['pitch'], note['pitch'] + 1)
                self.assertIn([box[k] for k in ('x', 'y', 'width', 'height')], [n[:4] for n in item._scene['notes']])
                tuning.selectNote(note['id'])
                self.assertTrue(tuning.editNoteGeometry(note['id'], 'move', note['start'], note['pitch'] + 2, False))
                adapter.projectScene(item, view, {})
                self.assertIs(adapter._engine().project, tuning.project)
                item.scene = {}
                self.assertEqual(item._scene, {})
            finally:
                tuning.close()
                lane.close()

    def test_real_qml_pointer_selection_drag_resize_marquee_lyric_and_zoom(self):
        from PySide6.QtCore import QObject, QPoint, Qt, QUrl, QEvent, QCoreApplication, qInstallMessageHandler
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        from PySide6.QtQuickControls2 import QQuickStyle
        from PySide6.QtTest import QTest
        from vwa.ui.quick_tuning_canvas import register_tuning_painters
        from vwa.ui.quick_app import apply_ui_font
        from tests.qt_harness import visual_items

        register_tuning_painters()
        QQuickStyle.setStyle('Basic')
        apply_ui_font(self.app)
        warnings = []
        previous_handler = qInstallMessageHandler(lambda kind, context, message: warnings.append(message))
        try:
            with tempfile.TemporaryDirectory(prefix='vwa-roll-pointer-', ignore_cleanup_errors=True) as temp:
                parent, lane, tuning = make_tuning(Path(temp))
                tuning.setSnapEnabled(False)
                engine = QQmlEngine()
                engine.addImportPath(str(SRC / 'quick_ui'))
                engine.rootContext().setContextProperty('testTuning', tuning)
                component = QQmlComponent(engine)
                component.setData(b'''
import QtQuick
import VwaTheme
import "core"
Window {
    width: 1000; height: 500; visible: true
    TuningTimeline {
        anchors.fill: parent
        theme: VwaTheme; controller: testTuning; view: testTuning.view
        tracks: testTuning.tracks; notes: []; regions: testTuning.regions
    }
}
''', QUrl.fromLocalFile(str(SRC / 'quick_ui/PointerSceneTest.qml')))
                window = component.create()
                try:
                    self.assertIsNotNone(window, component.errorString())
                    QTest.qWait(100)
                    roll = next(visual_items(window.contentItem(), 'tuningTimelineCanvas'))
                    roll.setProperty('topRow', 55.)
                    painter = next(visual_items(window.contentItem(), 'tuningScorePaint'))

                    from PySide6.QtGui import QWheelEvent

                    def wheel(x, modifiers):
                        pos = QPoint(x, 210)
                        event = QWheelEvent(pos, pos, QPoint(), QPoint(0, 120), Qt.NoButton,
                                            modifiers, Qt.ScrollUpdate, False)
                        self.app.sendEvent(window, event)

                    def anchor():
                        return roll.property('pitchOffset') + (210 - roll.property('plotTop')) / roll.property('pitchRowHeight')

                    initial_row = anchor()
                    wheel(500, Qt.AltModifier)
                    self.assertAlmostEqual(roll.property('verticalZoom'), 1.15)
                    self.assertAlmostEqual(anchor(), initial_row)
                    wheel(20, Qt.AltModifier)
                    self.assertAlmostEqual(roll.property('verticalZoom'), 1.15 ** 2)
                    self.assertAlmostEqual(anchor(), initial_row)
                    wheel(20, Qt.NoModifier)
                    self.assertAlmostEqual(anchor(), initial_row - 2)
                    wheel(500, Qt.ShiftModifier)
                    self.assertAlmostEqual(anchor(), initial_row - 4)
                    QTest.mouseDClick(window, Qt.LeftButton, pos=QPoint(20, 210))
                    self.assertAlmostEqual(roll.property('verticalZoom'), 1.)
                    for action, zoom in (('Out', 1 / 1.15), ('In', 1.), ('In', 1.15), ('Reset', 1.)):
                        button = next(visual_items(roll, 'tuningPitchZoom' + action))
                        self.assertTrue(button.isVisible())
                        corner = button.mapToScene(QPoint(round(button.width()), round(button.height())))
                        self.assertLessEqual(corner.x(), roll.property('plotLeft') + 1)
                        self.assertLessEqual(corner.y(), roll.property('rulerHeight') + 1)
                        center = button.mapToScene(QPoint(round(button.width() / 2), round(button.height() / 2)))
                        QTest.mouseClick(window, Qt.LeftButton, pos=center.toPoint())
                        self.assertAlmostEqual(roll.property('verticalZoom'), zoom)
                    roll.setProperty('topRow', 55.)

                    def boxes():
                        QTest.qWait(35)
                        view = roll.property('viewportState').toVariant()
                        return tuning.timeline._engine().layout_notes(view)

                    def point(box, edge='body'):
                        x = box['x'] + (2 if edge == 'left' else box['width'] - 2 if edge == 'right' else box['width'] / 2)
                        return QPoint(round(x), round(box['y'] + box['height'] / 2))

                    def drag(first, last, modifiers=Qt.NoModifier):
                        QTest.mouseMove(window, first, delay=20)
                        QTest.mousePress(window, Qt.LeftButton, modifiers, first)
                        QTest.mouseMove(window, (first + last) / 2, delay=20)
                        QTest.mouseMove(window, last, delay=35)
                        QTest.mouseRelease(window, Qt.LeftButton, modifiers, last)
                        QTest.qWait(40)

                    initial = boxes()
                    self.assertEqual(len(initial), 4)
                    self.assertEqual(len(painter._scene['notes']), 4)
                    first = initial[-1]
                    identity = first['note']['id']
                    QTest.mouseClick(window, Qt.LeftButton, pos=point(first))
                    self.assertEqual(tuning._selected_notes, (identity,))
                    second = next(b for b in initial if b['note']['id'] != identity)
                    QTest.mouseClick(window, Qt.LeftButton, Qt.ControlModifier, point(second))
                    self.assertEqual(set(tuning._selected_notes), {identity, second['note']['id']})
                    QTest.mouseClick(window, Qt.LeftButton, pos=point(first))
                    QTest.mouseClick(window, Qt.LeftButton, Qt.ShiftModifier, point(second))
                    self.assertEqual(len(tuning._selected_notes), 4)
                    QTest.mouseClick(window, Qt.LeftButton, pos=point(first))
                    original = dict(tuning.project.notes[identity])
                    start = point(first)
                    drag(start, start + QPoint(24, -20))
                    self.assertGreater(tuning.project.notes[identity]['start'], original['start'], (tuning.message, warnings))
                    self.assertEqual(tuning.project.notes[identity]['pitch'], original['pitch'] + 1)
                    tuning.undoRegions()
                    first = next(b for b in boxes() if b['note']['id'] == identity)
                    drag(point(first, 'right'), point(first, 'right') + QPoint(-20, 0))
                    self.assertLess(tuning.project.notes[identity]['end'], original['end'])
                    tuning.undoRegions()
                    first = next(b for b in boxes() if b['note']['id'] == identity)
                    drag(point(first, 'left'), point(first, 'left') + QPoint(18, 0))
                    self.assertGreater(tuning.project.notes[identity]['start'], original['start'])
                    self.assertAlmostEqual(tuning.project.notes[identity]['end'], original['end'])
                    tuning.undoRegions()
                    boxes()
                    drag(QPoint(61, 490), QPoint(986, 50))
                    self.assertEqual(len(tuning._selected_notes), 4)
                    first = min(boxes(), key=lambda b: b['note']['start'])
                    identity = first['note']['id']
                    QTest.mouseDClick(window, Qt.LeftButton, pos=point(first))
                    QTest.qWait(40)
                    editor = next(visual_items(window.contentItem(), 'tuningInlineLyric'))
                    self.assertTrue(editor.property('visible'))
                    editor.setProperty('text', 'edited')
                    QTest.keyClick(window, Qt.Key_Return)
                    QTest.qWait(40)
                    self.assertEqual(tuning.project.notes[identity]['lyric'], 'edited')
                    self.assertTrue(editor.property('visible'))
                    self.assertNotEqual(editor.property('text'), 'edited')
                    QTest.keyClick(window, Qt.Key_Escape)
                    QTest.qWait(40)
                    QTest.mouseClick(window, Qt.RightButton, pos=point(first))
                    QTest.qWait(40)
                    self.assertTrue(roll.findChild(QObject, 'tuningNoteContextMenu').property('visible'))
                    QTest.keyClick(window, Qt.Key_Escape)
                    old_span = tuning.viewportSpan
                    roll.zoomAt(.8, 1.)
                    QTest.qWait(40)
                    self.assertLess(tuning.viewportSpan, old_span)
                    old_left = tuning.viewportStart
                    roll.panBy(.2)
                    QTest.qWait(40)
                    self.assertGreater(tuning.viewportStart, old_left)
                    self.assertFalse([m for m in warnings if 'TuningTimeline.qml' in m or 'Traceback' in m], warnings)
                finally:
                    if window:
                        window.close()
                        window.deleteLater()
                    engine.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                    tuning.close()
                    lane.close()
        finally:
            qInstallMessageHandler(previous_handler)

    def test_curved_svp_allows_drag_resize_and_export_with_manual_pitch_strokes(self):
        """Projects with native parameter/pitch curves must remain draggable & resizable in Tuning UI."""
        from PySide6.QtCore import QObject
        from vwa.tuning.tuning_timeline import ProjectNotes
        from vwa.tuning.tuning_workflow import apply_snapshot, read_source
        from vwa.ui.quick_piano_tone import PianoTonePreview
        from vwa.ui.quick_tuning import QuickTuning
        from vwa.ui.quick_work import WorkerLane

        quarter = 705_600_000
        with tempfile.TemporaryDirectory(prefix='vwa-w43-curved-', ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            data = _sample_svp_dict()
            # Populate native pitchDelta and loudness parameters like a real tuned/prepared SVP.
            data['tracks'][0]['mainGroup']['parameters'] = {
                'pitchDelta': {'mode': 'linear', 'points': [0, 0, quarter, 45, 2 * quarter, -30, 4 * quarter, 0]},
                'loudness': {'mode': 'linear', 'points': [0, 0, 2 * quarter, 2.5, 4 * quarter, 0]},
                'tension': {'mode': 'linear', 'points': []},
                'breathiness': {'mode': 'linear', 'points': []},
                'voicing': {'mode': 'linear', 'points': []},
                'gender': {'mode': 'linear', 'points': []},
            }
            src = root / 'curved.svp'
            src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

            # Explicit strict load (allow_curve_edits=False) still reports curve protection,
            # while Wave T2 default load (allow_curve_edits=True) unlocks curve-bearing notes.
            strict = ProjectNotes.load(src, allow_curve_edits=False)
            strict_first = sorted(strict.notes.values(), key=lambda r: r['start'])[0]
            self.assertTrue(strict_first['timingReason'])
            self.assertTrue(strict_first['pitchReason'])
            default_loaded = ProjectNotes.load(src)
            default_first = sorted(default_loaded.notes.values(), key=lambda r: r['start'])[0]
            self.assertEqual(default_first['timingReason'], '')
            self.assertEqual(default_first['pitchReason'], '')

            # Interactive Tuning UI loads with allow_curve_edits=True so notes drag & resize freely.
            parent = QObject()
            parent.piano_tone = PianoTonePreview(hardware_playback=False)
            lane = WorkerLane(parent, 'tuning-curved-test')
            tuning = QuickTuning(parent, lane, root=root)
            try:
                project = ProjectNotes.load(src, allow_curve_edits=True)
                tuning.project = project
                tuning._mode = 'single'
                tuning._active = next(iter(project.tracks))
                tuning._selected = [tuning._active]
                tuning._left, tuning._span = project.minimum, max(4.0, project.maximum - project.minimum)
                tuning._update_notes(schedule_curves=False, notify_pitch=False)

                ordered = sorted(tuning.project.notes.values(), key=lambda r: r['start'])
                target_note = ordered[-1]
                self.assertEqual(target_note['timingReason'], '')
                self.assertEqual(target_note['pitchReason'], '')

                # Draw a manual pitch stroke on the target note, then drag + resize both edges!
                tuning.selectNotes([target_note['id']])
                samples = [
                    [target_note['start'] + 0.05, target_note['pitch'] + 0.6],
                    [target_note['end'] - 0.05, target_note['pitch'] + 0.3],
                ]
                self.assertTrue(tuning.brushPitchAbsolute(tuning._active, 'draw', samples))
                self.assertEqual(len(tuning.project.pitch_strokes), 1)

                # Drag horizontally and vertically (+2 semitones, +0.1s)
                self.assertTrue(tuning.editNoteGeometry(target_note['id'], 'move', target_note['start'] + 0.1, target_note['pitch'] + 2, True))
                moved = tuning.project.notes[target_note['id']]
                self.assertEqual(moved['pitch'], target_note['pitch'] + 2)
                self.assertGreater(moved['start'], target_note['start'] + 0.05)

                # Resize right edge (extend duration) and left edge (trim start)
                self.assertTrue(tuning.editNoteGeometry(target_note['id'], 'resize', moved['end'] + 0.15, moved['pitch'], True))
                wider = tuning.project.notes[target_note['id']]
                self.assertGreater(wider['end'], moved['end'] + 0.1)
                self.assertTrue(tuning.editNoteGeometry(target_note['id'], 'resize_left', wider['start'] + 0.1, wider['pitch'], True))
                trimmed = tuning.project.notes[target_note['id']]
                self.assertGreater(trimmed['start'], wider['start'] + 0.05)

                # Export / apply_snapshot with draft options succeeds cleanly
                opts = tuning._draft_options()
                self.assertTrue(opts.get('allow_curve_edits'))
                snap = read_source(src)
                output, _report = apply_snapshot(
                    snap,
                    {**opts, 'expression_mode': 'preserve', 'track_indices': [0]},
                    cancel=lambda: None,
                    progress=lambda _msg: None,
                )
                out_note = output['tracks'][0]['mainGroup']['notes'][-1]
                self.assertEqual(out_note['pitch'], target_note['pitch'] + 2)
            finally:
                tuning.close()
                lane.close()

    def test_all_app_menus_use_themed_ui_menu_items(self):
        """App menus use themed wrappers; the native style reads the shared singleton."""
        import re

        pat_item = re.compile(r'\bMenuItem\b(?=\s*\{)')
        pat_sep = re.compile(r'\bMenuSeparator\b(?=\s*\{)')
        offenders = []
        for qml in sorted((SRC / 'quick_ui').rglob('*.qml')):
            if qml.name in ('UiMenuItem.qml', 'UiMenuSeparator.qml'):
                continue
            text = qml.read_text(encoding='utf-8')
            if qml.parent.name == 'VwaControls':
                self.assertIn('import VwaTheme', text, qml.name)
                continue
            if pat_item.search(text) or pat_sep.search(text):
                offenders.append(str(qml.relative_to(SRC / 'quick_ui')))
        self.assertEqual(offenders, [], f'Unthemed MenuItem/MenuSeparator found in: {offenders}')

        menu_item = (SRC / 'quick_ui/core/UiMenuItem.qml').read_text(encoding='utf-8')
        self.assertIn('height: visible ? implicitHeight : 0', menu_item)
        self.assertIn('item.t.text', menu_item)
        menu_sep = (SRC / 'quick_ui/core/UiMenuSeparator.qml').read_text(encoding='utf-8')
        self.assertIn('height: visible ? implicitHeight : 0', menu_sep)
        ui_menu = (SRC / 'quick_ui/UiMenu.qml').read_text(encoding='utf-8')
        self.assertIn('palette.windowText', ui_menu)
        self.assertIn('delegate: UiMenuItem', ui_menu)

        # Every ScrollBar across src/quick_ui/ must use themed UiScrollBar
        pat_sb = re.compile(r'(?<![A-Za-z0-9_])ScrollBar\s*\{')
        raw_sb = [
            str(qml.relative_to(SRC / 'quick_ui'))
            for qml in sorted((SRC / 'quick_ui').rglob('*.qml'))
            if qml.name != 'UiScrollBar.qml' and qml.parent.name != 'VwaControls'
            and pat_sb.search(qml.read_text(encoding='utf-8'))
        ]
        self.assertEqual(raw_sb, [], f'Unthemed ScrollBar found in: {raw_sb}')

        # TuningTimeline & TuningParameterLane should have zero remaining JS Canvas painters
        pat_canvas = re.compile(r'(?<![A-Za-z0-9_])Canvas\s*\{')
        for rel in ('quick_ui/TuningTimeline.qml', 'quick_ui/TuningParameterLane.qml'):
            self.assertIsNone(pat_canvas.search((SRC / rel).read_text(encoding='utf-8')),
                              f'JS Canvas still present in {rel}')

    def test_vwa_controls_do_not_inflate_ui_buttons_or_clip_leading_labels(self):
        """VwaControls native style must follow Basic implicitBackgroundWidth sizing so UiButton stays compact."""
        from PySide6.QtCore import QUrl
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtQuickControls2 import QQuickStyle
        from vwa.ui.quick_icon_provider import VwaIconProvider

        QQuickStyle.setStyle('VwaControls')
        engine = QQmlApplicationEngine()
        engine.addImportPath(str(SRC / 'quick_ui'))
        engine.addImageProvider('vwa-icon', VwaIconProvider(APP))
        qml = (
            "import QtQuick\nimport QtQuick.Controls\nimport VwaTheme\n"
            "Item {\n  width: 800; height: 200\n  Row {\n    spacing: 2\n"
            "    UiButton { leftPadding: 6; rightPadding: 6; glyph: 'undo'; text: '撤销' }\n"
            "    UiButton { leftPadding: 7; rightPadding: 7; text: '指针'; selected: true }\n"
            "    UiButton { leftPadding: 7; rightPadding: 7; leadingGlyph: 'layers'; text: '单轨编辑' }\n"
            "    UiButton { leftPadding: 7; rightPadding: 7; leadingGlyph: 'pitch'; text: '参数轨'; selected: true }\n"
            "  }\n}\n"
        )
        engine.loadData(qml.encode('utf-8'), QUrl.fromLocalFile(str(SRC / 'quick_ui' / '_vwa_controls_size_probe.qml')))
        root = engine.rootObjects()[0]
        buttons = root.childItems()[0].childItems()
        undo_btn, ptr_btn, track_btn, param_btn = buttons
        self.assertLessEqual(undo_btn.width(), 38.0, f'Icon button inflated to {undo_btn.width()}px')
        self.assertLessEqual(ptr_btn.width(), 52.0, f'Short label button inflated to {ptr_btn.width()}px')
        for btn in (track_btn, param_btn):
            ci = btn.property('contentItem')
            lbl = btn.findChild(object, 'uiButtonLabel')
            self.assertLessEqual(
                lbl.x() + lbl.width(), ci.width() + 1.0,
                f'{btn.property("text")} label overflowed contentItem: x={lbl.x()} w={lbl.width()} ci.w={ci.width()}',
            )

    def test_expression_painting_supports_ustx_auto_curves_and_vpr_controllers(self):
        """USTX auto-creates missing tenc/brec descriptors and VPR/VPRX reads & paints dynamics/breathiness."""
        from vwa.tuning import tuning_workflow as workflow

        ustx = {
            'ustx_version': '0.6',
            'tempo': 120.0,
            'tempos': [{'position': 0, 'bpm': 120.0}],
            'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
            'expressions': {},
            'tracks': [{'singer': 'Demo'}],
            'voice_parts': [{
                'track_no': 0, 'position': 0,
                'notes': [{'position': 0, 'duration': 960, 'tone': 60, 'lyric': 'a'}],
                'curves': [],
            }],
        }
        painted_ustx = workflow.paint_studio_expression(ustx, 'ustx', [
            {'track': 0, 'channel': 'tension', 'tool': 'draw', 'points': [[0.1, 0.4], [0.5, 0.6]]},
            {'track': 0, 'channel': 'breathiness', 'tool': 'draw', 'points': [[0.1, 0.2], [0.5, 0.3]]},
        ])
        self.assertIn('tenc', painted_ustx['expressions'])
        self.assertIn('brec', painted_ustx['expressions'])
        curves_out = workflow.studio_expression(painted_ustx, 'ustx', 0)
        self.assertTrue(curves_out['tension'] and curves_out['breathiness'])

        vpr = {
            'version': {'major': 5, 'minor': 0, 'revision': 0},
            'masterTrack': {
                'tempo': {'events': [{'pos': 0, 'value': 12000}]},
                'timeSig': {'events': [{'bar': 0, 'numer': 4, 'denom': 4}]},
            },
            'tracks': [{
                'type': 0, 'name': 'Lead',
                'parts': [{
                    'pos': 480, 'duration': 1920,
                    'notes': [{'pos': 0, 'duration': 960, 'number': 60, 'lyric': 'a'}],
                    'controllers': [{'name': 'dynamics', 'events': [{'pos': 0, 'value': 64}, {'pos': 960, 'value': 64}]}],
                }],
            }],
        }
        painted_vpr = workflow.paint_studio_expression(vpr, 'vpr', [
            {'track': 0, 'channel': 'loudness', 'tool': 'draw', 'points': [[0.6, 0.5], [1.0, 0.5]]},
            {'track': 0, 'channel': 'breathiness', 'tool': 'draw', 'points': [[0.6, 0.4], [1.0, 0.4]]},
        ])
        vpr_curves = workflow.studio_expression(painted_vpr, 'vpr', 0)
        self.assertTrue(vpr_curves['loudness'] and vpr_curves['breathiness'])
        # Non-zero VPR part offset (480 ticks = 0.5s at 120 BPM) must round-trip in seconds
        self.assertTrue(any(0.55 <= pt[0] <= 1.05 and pt[1] > 0.3 for seg in vpr_curves['breathiness'] for pt in seg))

    def test_interactive_note_edits_unlock_prepared_phonemes_dur_retakes_and_overrides(self):
        """Interactive mode (allow_curve_edits=True) unlocks move/resize/lyric/delete on SVP/USTX notes with phonemes/dur/retakes."""
        from vwa.tuning.tuning_timeline import ProjectNotes
        from vwa.tuning.tuning_workflow import read_project

        svp = _sample_svp_dict()
        notes = svp['tracks'][0]['mainGroup']['notes']
        notes[0]['phonemes'] = 'n i'
        notes[0]['attributes'] = {'dur': [0.9, 1.1]}
        notes[1]['phonemes'] = 'h a o'
        notes[1]['retakes'] = {'pitch': [{'id': 1, 'seed': 42}]}
        notes[1]['pitchControls'] = [{'type': 'point', 'pos': 0, 'pitch': 62}]
        svp['tracks'][0]['mainGroup']['parameters']['pitchDelta'] = {'mode': 'cubic', 'points': [0, 12.0, 705_600_000, -8.0]}

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            svp_path = Path(tmp) / 'prepared.svp'
            svp_path.write_text(json.dumps(svp, ensure_ascii=False), encoding='utf-8')

            strict = ProjectNotes.load(svp_path, allow_curve_edits=False)
            strict_notes = sorted(strict.notes.values(), key=lambda r: r['start'])
            self.assertTrue(strict_notes[0]['timingReason'])
            self.assertTrue(strict_notes[0]['lyricReason'])
            self.assertTrue(strict_notes[1]['pitchReason'])

            interactive = ProjectNotes.load(svp_path, allow_curve_edits=True)
            inter_notes = sorted(interactive.notes.values(), key=lambda r: r['start'])
            for row in (inter_notes[0], inter_notes[1]):
                self.assertEqual(row['timingReason'], '')
                self.assertEqual(row['pitchReason'], '')
                self.assertEqual(row['lyricReason'], '')

            # Default preserve policy keeps manual phonemes across timing and lyric changes.
            raw = read_project(svp_path, 'svp')
            edited_geom, _ = interactive.score_editor.materialize(raw, [
                {'note_id': inter_notes[0]['id'], 'duration': 600_000_000, 'pitch': 61},
                {'note_id': inter_notes[1]['id'], 'lyric': '呀'},
                {'note_id': inter_notes[3]['id'], 'deleted': True},
            ])
            out_notes = edited_geom['tracks'][0]['mainGroup']['notes']
            self.assertEqual(len(out_notes), 3)
            self.assertEqual(out_notes[0]['duration'], 600_000_000)
            self.assertEqual(out_notes[0]['phonemes'], 'n i')
            self.assertEqual(out_notes[0]['attributes']['dur'], [0.9, 1.1])
            self.assertEqual(out_notes[1]['lyrics'], '呀')
            self.assertEqual(out_notes[1]['phonemes'], 'h a o')


from copy import deepcopy


from unittest.mock import patch


sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]

from tests.factories import sample_svp_dict

from vwa.tuning.curve_follow import Interval, follow_native_group, follow_points
from vwa.tuning.tuning_score_edits import plan_merge_notes
from vwa.tuning.tuning_timeline import ProjectNotes
from vwa.tuning import tuning_workflow as workflow

Q = 705_600_000


class NativeFollowTests(unittest.TestCase):
    def test_move_resize_delete_and_neighbor_ownership(self):
        points = [(0, 0), (10, 1), (15, 2), (20, 9), (25, 8), (40, 7)]
        moved = dict(follow_points(points, [Interval(10, 20, 30, 40)]))
        self.assertEqual(moved[35], 2)
        self.assertEqual(moved[10], 0)
        self.assertEqual(moved[19], 0)
        self.assertEqual(moved[20], 9)
        self.assertEqual(moved[40], 7)
        extended = dict(follow_points(points, [Interval(10, 20, 10, 30)]))
        self.assertEqual(extended[15], 2)
        self.assertEqual(extended[20], 0)
        self.assertNotIn(25, extended)
        trimmed = dict(follow_points(points, [Interval(10, 20, 13, 20)]))
        self.assertEqual(trimmed[15], 2)
        self.assertEqual(trimmed[10], 0)
        deleted = dict(follow_points(points, [Interval(10, 20, 10, 20, deleted=True)]))
        self.assertEqual(deleted[10], 0)
        self.assertEqual(deleted[20], 9)

    def test_native_formats_relative_and_absolute_channels(self):
        cases = {
            'svp': {'parameters': {key: {'mode': 'linear', 'points': [10, 1, 15, 2, 20, 9]}
                                   for key in ('pitchDelta', 'loudness', 'tension', 'breathiness')},
                    'pitchControls': [{'type': 'point', 'pos': 15, 'pitch': 60}]},
            'ustx': {'curves': [{'abbr': k, 'xs': [10, 15, 20], 'ys': [1, 2, 9]}
                                for k in ('pitd', 'dyn', 'tenc', 'brec')]},
            'vpr': {'controllers': [{'name': k, 'events': [{'pos': 10, 'value': 1},
                                                         {'pos': 15, 'value': 2}, {'pos': 20, 'value': 9}]}
                                    for k in ('pitchBend', 'dynamics', 'breathiness')]},
            'acep': {'parameters': {key: [{'type': 'data', 'offset': 10, 'values': [1, 2, 3, 4, 5, 6]}]
                                    for key in ('pitchDelta', 'energy', 'tension', 'breathiness')}},
            'ufdata': {'pitch': {'isAbsolute': True, 'ticks': [10, 15, 20], 'values': [60, 61, 64]}},
        }
        cases['vprx'] = deepcopy(cases['vpr'])
        for format, group in cases.items():
            with self.subTest(format=format):
                original = deepcopy(group)
                follow_native_group(group, format, [Interval(10, 20, 30, 40, 2)])
                if format == 'svp':
                    for curve in group['parameters'].values():
                        self.assertEqual(dict(zip(curve['points'][::2], curve['points'][1::2]))[35], 2)
                    self.assertIn({'type': 'point', 'pos': 35, 'pitch': 62}, group['pitchControls'])
                elif format == 'ustx':
                    for curve in group['curves']:
                        self.assertEqual(dict(zip(curve['xs'], curve['ys']))[35], 2)
                elif format in ('vpr', 'vprx'):
                    for curve in group['controllers']:
                        self.assertEqual({p['pos']: p['value'] for p in curve['events']}[35], 2)
                elif format == 'acep':
                    for segments in group['parameters'].values():
                        points = {s['offset'] + i: y for s in segments for i, y in enumerate(s['values'])}
                        self.assertEqual(points[35], 6)
                else:
                    self.assertEqual(dict(zip(group['pitch']['ticks'], group['pitch']['values']))[35], 63)
                self.assertNotEqual(group, original)


class EditingIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vwa-editing-', ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'song.svp'
        self.raw = sample_svp_dict()
        # Non-grid boundaries and a free gap before each note.
        for i, note in enumerate(self.raw['tracks'][0]['mainGroup']['notes']):
            note['onset'] = (i * 2 + 1) * Q // 2
            note['duration'] = Q * 3 // 5
        self.raw['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points'] = [
            0, 0, Q // 2, 12, Q * 3 // 4, 24, Q * 11 // 10, 0,
            Q * 3 // 2, 9, Q * 2, -9, Q * 21 // 10, 0]
        self.source.write_text(json.dumps(self.raw), encoding='utf-8')
        self.project = ProjectNotes.load(self.source, allow_curve_edits=True)
        self.ids = [n['id'] for n in sorted(self.project.notes.values(), key=lambda n: n['start'])]

    def gesture(self, ids, action, seconds, pitch=60, push=False):
        p = self.project
        changes = p.score_editor.gesture_selection(p.note_patches, ids, ids[0], action,
                                                   seconds, pitch, True, push, edits=p.note_edits)
        edits = p.score_editor.update_many(p.note_edits, changes)
        committed = p.with_note_edits(edits)
        for identity, change in changes.items():
            ghost = p.score_editor.geometry(identity, p.note_patches.get(identity, {}), change)
            self.assertEqual(ghost, {k: committed.notes[identity][k] for k in ('start', 'end', 'pitch')})
        return committed

    def test_both_edges_and_multi_move_clamp_without_pitch_block(self):
        first, second, third, _ = self.ids
        p = self.gesture([first], 'resize', 1.1)
        self.assertEqual(p.notes[first]['end'], p.notes[second]['start'])
        self.assertGreaterEqual(p.notes[second]['end'] - p.notes[second]['start'], .025 - 1e-9)
        p = self.gesture([second], 'resize_left', .1, 62)
        self.assertEqual(p.notes[second]['start'], p.notes[first]['end'])
        self.assertGreaterEqual(p.notes[first]['end'] - p.notes[first]['start'], .025 - 1e-9)
        # Wave T2 open editing allows free multi-move past adjacent notes while preserving spacing & pitch.
        p = self.gesture([first, second], 'move', 5, 63)
        self.assertAlmostEqual(p.notes[first]['start'], 5.0, places=6)
        self.assertAlmostEqual(p.notes[second]['start'], 5.5, places=6)
        self.assertAlmostEqual(p.notes[second]['end'], 5.8, places=6)
        self.assertEqual(p.notes[first]['pitch'], 63)
        self.assertEqual(p.notes[second]['pitch'], 65)
        # Overlapping move into an adjacent note auto-trims the neighbor cleanly without overlap.
        p = self.gesture([first, second], 'move', .65, 63)
        self.assertAlmostEqual(p.notes[second]['end'], p.notes[third]['start'], places=6)
        self.assertEqual(p.notes[first]['pitch'], 63)
        self.assertEqual(p.notes[second]['pitch'], 65)
        p = self.gesture([first], 'move', -3, 61)
        self.assertEqual(p.notes[first]['start'], 0)
        self.assertEqual(p.notes[first]['pitch'], 61)

    def test_alt_push_is_atomic_and_preserves_neighbor_minimum(self):
        first, second, _, _ = self.ids
        p = self.gesture([first], 'resize', 10, push=True)
        self.assertEqual(p.notes[first]['end'], p.notes[second]['start'])
        self.assertGreaterEqual(p.notes[second]['end'] - p.notes[second]['start'], .025 - 1e-9)
        p = self.gesture([second], 'resize_left', 0, 62, True)
        self.assertEqual(p.notes[first]['end'], p.notes[second]['start'])
        self.assertGreaterEqual(p.notes[first]['end'] - p.notes[first]['start'], .025 - 1e-9)

    def test_materialize_apply_export_and_split_sequential_edits(self):
        first = self.ids[0]
        editor = self.project.score_editor
        edits = editor.update([], first, {'split': {'onset': Q * 4 // 5}})
        split = self.project.with_note_edits(edits)
        child = next(i for i in split.notes if i not in self.project.notes)
        self.project = split
        resized = self.gesture([first], 'resize', .35)
        self.project = resized
        moved = self.gesture([child], 'move', .43, 63)
        self.assertEqual(moved.notes[child]['pitch'], 63)
        edits = editor.update(moved.note_edits, child, {'split': {'onset': Q * 97 // 100}})
        split_again = moved.with_note_edits(edits)
        self.assertEqual(len(split_again.notes), 6)
        output, _ = editor.materialize(self.raw, list(split_again.note_edits))
        snapshot = workflow.read_source(self.source)
        options = {'note_edits': list(split_again.note_edits), 'allow_curve_edits': True,
                   'expression_mode': 'preserve', 'track_indices': [0]}
        applied, _ = workflow.apply_snapshot(snapshot, options, cancel=lambda: None, progress=lambda _: None)
        self.assertEqual(applied, output)
        destination = self.root / 'edited.svp'
        workflow.export_current_project(self.source, snapshot.sha256, options, destination, {})
        self.assertEqual(workflow.read_source(destination).data, output)
        restored, _ = editor.materialize(self.raw, [])
        self.assertEqual(restored, self.raw)

    def test_merge_retains_both_curve_slices(self):
        edits = plan_merge_notes(self.project.score_editor, *self.ids[:2])
        output, _ = self.project.score_editor.materialize(self.raw, edits)
        before = self.raw['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points']
        values = output['tracks'][0]['mainGroup']['parameters']['pitchDelta']['points']
        after = dict(zip(values[::2], values[1::2]))
        for x, y in zip(before[::2], before[1::2]):
            self.assertEqual(after[x], y)


class QuickCurveFollowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_ghost_commit_undo_redo_and_gap_insert(self):
        with tempfile.TemporaryDirectory(prefix='vwa-quick-follow-', ignore_cleanup_errors=True) as temp:
            parent, lane, tuning = make_tuning(Path(temp))
            self.parent = parent
            self.addCleanup(tuning.close)
            self.addCleanup(lane.close)
            tuning.project = ProjectNotes.load(Path(temp) / 'song.svp', allow_curve_edits=True)
            tuning._update_notes(schedule_curves=False)
            first, second, *_ = sorted(tuning.project.notes.values(), key=lambda n: n['start'])
            tuning.selectNotes([first['id']])
            tuning._studio_plot = {'original': [{'noteId': first['id'], 'points': [[.1, 20], [.3, 30]]}], 'style': []}
            tuning._studio_expression = {'tension': [[[.1, .2], [.3, .4], [.6, .8]]]}
            before = deepcopy(tuning._studio_plot)
            with patch.object(tuning, 'deferInteractiveWork', wraps=tuning.deferInteractiveWork) as defer:
                ghost = tuning.previewNoteGeometry(first['id'], 'resize', .7, 60, True, True)
                self.assertEqual(len(ghost['notes']), 2)
                self.assertEqual(ghost['notes'][0]['end'], .7)
                revision = tuning._gpu_curve_revision
                self.assertTrue(tuning.editNoteGeometry(first['id'], 'resize', .7, 60, True, True))
                self.assertEqual(defer.call_count, 1)
                self.assertGreater(tuning._gpu_curve_revision, revision)
                self.assertEqual(tuning._curve_interaction_end, 0)
            self.assertEqual(tuning.project.notes[first['id']]['end'], .7)
            tuning.undoRegions()
            self.assertEqual(tuning.project.notes[first['id']]['end'], .5)
            tuning.redoRegions()
            self.assertEqual(tuning.project.notes[first['id']]['end'], .7)
            self.assertTrue(tuning.editNoteGeometry(first['id'], 'resize', .2, 60, True))
            self.assertTrue(tuning.insertNoteAt(.3, 1, 61), tuning.message)
            inserted = tuning.project.notes[tuning._selected_notes[0]]
            self.assertEqual(inserted['end'], tuning.project.notes[second['id']]['start'])
            self.assertTrue(before['original'])


if __name__ == '__main__':
    unittest.main()
