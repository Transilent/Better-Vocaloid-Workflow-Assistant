"""Offscreen preparation-to-review handoff and bounded original audio audition."""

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


if __name__ == '__main__':
    unittest.main()
