"""Qt6 offscreen test for TuningPage tone-clash review filter & actions."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest

from tests.qt_harness import has_qt6, visual_items, wait_until

ROOT = Path(__file__).resolve().parents[1]


def _write_tone_svp(path: Path) -> Path:
    blick = 705_600_000
    notes = [
        {'onset': 0, 'duration': round(0.6 * blick), 'pitch': 60, 'lyrics': 'chun1', 'phonemes': ''},
        {'onset': round(0.6 * blick), 'duration': round(0.6 * blick), 'pitch': 64, 'lyrics': 'shui3', 'phonemes': ''},
        {'onset': round(1.2 * blick), 'duration': round(0.6 * blick), 'pitch': 62, 'lyrics': 'liu2', 'phonemes': ''},
    ]
    doc = {
        'version': 135,
        'time': {'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
                 'tempo': [{'position': 0, 'bpm': 120.0}]},
        'library': [],
        'tracks': [{
            'name': 'Lead', 'dispColor': 'ff7db235', 'dispOrder': 0, 'renderEnabled': True,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {'name': 'main', 'uuid': 'main-0', 'parameters': {}, 'notes': notes},
            'mainRef': {'groupID': 'main-0', 'blickOffset': 0, 'pitchOffset': 0, 'isInstrumental': False},
            'groups': [],
        }],
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    return path


@unittest.skipUnless(has_qt6(), 'Requires Qt 6')
class TuningToneReviewTests(unittest.TestCase):
    def test_review_tone_clash_filter_locate_and_dismiss(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        os.environ.setdefault('QT_QUICK_BACKEND', 'software')
        from PySide6.QtCore import QObject, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest
        from vwa.state.project_state import update_project
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        old = qInstallMessageHandler(lambda kind, context, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, old)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'tone_job'
            job.mkdir()
            svp = _write_tone_svp(job / 'tone_clash.svp')
            update_project(job, {'title': 'ToneClash', 'language': 'zh'})

            engine, window, bridge, _ = create_workspace(app, root=ROOT, show=True, viewport=(1280, 800), scale=100)
            try:
                bridge.navigate('tuning', skip_song_apply=True)
                tuning = bridge.tuning
                tuning.load_song_project(str(svp), str(job))
                wait_until(
                    lambda: tuning.project is not None and not tuning.worker.kind
                    and (p := window.findChild(QObject, 'tuningPage')) is not None and p.isVisible(),
                    10, 'tuning page load', fatal=warnings,
                )

                # Controller automatically appended tone-clash review item
                tone_items = [row for row in tuning.reviewItems if row['group'] == 'tone_clash']
                self.assertEqual(len(tone_items), 1, tuning.reviewItems)
                self.assertEqual(tone_items[0]['category'], 'tone3_high_peak')
                self.assertIn('+4', tone_items[0]['reason'])

                # Open review drawer and click the tone_clash filter pill
                tuning.setReviewPanelOpen(True)

                def find_pill():
                    panel = window.findChild(QObject, 'tuningReviewPanel')
                    return next(visual_items(panel, 'reviewFilter_tone_clash'), None) if panel else None

                wait_until(lambda: find_pill() is not None, 8, 'reviewFilter_tone_clash', fatal=warnings)
                pill = find_pill()
                self.assertIsNotNone(pill)
                pill.clicked.emit()
                wait_until(lambda: tuning.reviewCategoryFilter == 'tone_clash', 2, 'tone filter', fatal=warnings)
                self.assertEqual(len(tuning.reviewItems), 1)

                item = tuning.reviewItems[0]
                self.assertTrue(item['canFix'], item)
                self.assertEqual(item['fixLabel'], '曲线救字')
                note = tuning.project.notes[item['note_id']]
                original = note.get('drawReason', '')
                note['drawReason'] = 'locked'
                blocked_row = tuning.reviewItems[0]
                self.assertFalse(blocked_row['canFix'])
                self.assertEqual(blocked_row['fixBlockReason'], 'locked')
                self.assertNotEqual(blocked_row['reason'], 'locked')
                note['drawReason'] = original
                self.assertTrue(tuning.applyReviewFix(item['id']))
                self.assertEqual(len(tuning.project.pitch_strokes), 1)
                self.assertEqual(len(tuning.project.pitch_strokes[0]['points']), 4)
                self.assertEqual(tuning.reviewItems, [])
                tuning.undo()
                self.assertEqual(tuning.project.pitch_strokes, ())
                self.assertEqual(tuning.reviewItems[0]['id'], item['id'])
                QTest.qWait(50)

                # Locate & dismiss
                item_id = tuning.reviewItems[0]['id']
                tuning.focusReviewItem(item_id)
                self.assertEqual(tuning.reviewActiveId, item_id)
                self.assertTrue(tuning.dismissReviewItem(item_id))
                self.assertEqual(tuning.reviewItems, [])
                self.assertEqual(warnings, [])
            finally:
                bridge.close()
                window.hide()
                engine.deleteLater()
                QTest.qWait(100)


class DualTrackMidiOnlyHandoffTests(unittest.TestCase):
    def _write_single_ustx(self, path: Path, *, pitch: int, lyric: str, track_name: str = 'Track1'):
        import yaml
        doc = {
            'name': path.stem,
            'ustx_version': '0.7',
            'resolution': 480,
            'bpm': 120.0,
            'beat_per_bar': 4,
            'beat_unit': 4,
            'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
            'tempos': [{'position': 0, 'bpm': 120.0}],
            'tracks': [{
                'phonemizer': 'OpenUtau.Core.DefaultPhonemizer',
                'renderer_settings': {},
                'track_name': track_name,
                'track_color': 'Blue',
                'mute': False,
                'solo': False,
                'volume': 0,
                'pan': 0,
                'track_expressions': [],
                'voice_color_names': [''],
            }],
            'voice_parts': [{
                'duration': 1920,
                'name': path.stem,
                'comment': '',
                'track_no': 0,
                'position': 0,
                'notes': [{
                    'position': 480,
                    'duration': 480,
                    'tone': pitch,
                    'lyric': lyric,
                    'pitch': {'data': [{'x': -40, 'y': 0, 'shape': 'io'}, {'x': 40, 'y': 0, 'shape': 'io'}], 'snap_first': True},
                    'vibrato': {'length': 0, 'period': 175, 'depth': 25, 'in': 10, 'out': 10, 'shift': 0, 'drift': 0, 'vol_link': 0},
                }],
                'curves': [],
            }],
            'wave_parts': [],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding='utf-8')

    def test_rename_merge_studio_targets_and_balanced_review_items(self):
        import json
        from vwa.app.common import file_hash
        from vwa.formats.midi_io import merge_voice_review_items
        from vwa.formats.ustx_adapter import Layout, merge_voice_ustx, read_ustx, rename_default_track
        from vwa.state import task_contract
        from vwa.tuning.tuning_timeline import ProjectNotes
        from vwa.tuning.tuning_workflow import job_projects, prepared_reference_handoff
        from vwa.ui.quick_media_handoff import studio_targets

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'dual_midi_only'
            (job / 'audio').mkdir(parents=True)
            (job / 'exports').mkdir(parents=True)
            (job / 'request.json').write_text(json.dumps({
                'voice_mode': 'dual',
                'project_formats': ['mid'],
                'audio_formats': ['wav'],
            }), encoding='utf-8')
            for wav_name in ('vocals.wav', 'lead.wav', 'backing.wav', 'instrumental.wav'):
                (job / 'audio' / wav_name).write_bytes(b'RIFF0000WAVEfmt ')

            lead_ustx = job / 'midi/lead/lead.ustx'
            backing_ustx = job / 'midi/backing/backing.ustx'
            self._write_single_ustx(lead_ustx, pitch=60, lyric='hello')
            self._write_single_ustx(backing_ustx, pitch=64, lyric='ooh')

            # 1. Generic Track1 is renamed; custom names are preserved
            self.assertTrue(rename_default_track(lead_ustx, '主唱'))
            self.assertEqual(read_ustx(lead_ustx)['tracks'][0]['track_name'], '主唱')
            self.assertFalse(rename_default_track(lead_ustx, '其他名字'))
            self.assertTrue(rename_default_track(backing_ustx, '和声'))

            # 2. Pure-Python USTX merge builds a valid 2-track midi/voices.ustx
            merged = merge_voice_ustx(
                [('主唱', lead_ustx), ('和声', backing_ustx)],
                job / 'midi/voices.ustx',
                job=job,
            )
            self.assertIsNotNone(merged)
            voices_ustx = job / 'midi/voices.ustx'
            doc = read_ustx(voices_ustx)
            layout = Layout(doc)
            self.assertEqual([t['track_name'] for t in doc['tracks']], ['主唱', '和声'])
            self.assertEqual(len(layout.tracks), 2)
            loaded = ProjectNotes.load(voices_ustx)
            self.assertEqual(sorted(t['name'] for t in loaded.tracks.values()), ['主唱', '和声'])

            # 3. Task contract + studio_targets pick midi/voices.ustx (NOT midi/lead/lead.ustx)
            (job / 'midi/voices.mid').write_bytes(b'MThd')
            (job / 'exports/voices.mid').write_bytes(b'MThd')
            (job / 'midi/lead/report.json').write_text(json.dumps({
                'native_sha256': {'ustx': file_hash(lead_ustx)},
                'output_sha256': {'ustx': file_hash(lead_ustx)},
            }), encoding='utf-8')
            (job / 'midi/backing/report.json').write_text(json.dumps({
                'native_sha256': {'ustx': file_hash(backing_ustx)},
                'output_sha256': {'ustx': file_hash(backing_ustx)},
            }), encoding='utf-8')
            (job / 'midi/report.json').write_text(json.dumps({
                'merged_sha256': file_hash(job / 'midi/voices.mid'),
                'merged_ustx_sha256': merged['sha256'],
            }), encoding='utf-8')

            task_contract.index_voice(job, 'lead', replace=True)
            task_contract.index_voice(job, 'backing', replace=True)
            task_contract.index_stage(job, 'midi', ['midi/voices.mid', 'midi/report.json'], replace=True)
            task_contract.index_export(job, {'file': 'exports/voices.mid', 'sha256': file_hash(job / 'exports/voices.mid')}, replace=True)

            rows = task_contract.inspect(job)
            targets = studio_targets(job, rows)
            by_id = {row['id']: Path(row['path']).resolve() for row in rows}
            tuning_paths = [by_id[item_id] for item_id in targets.get('tuning', ())]
            self.assertEqual(tuning_paths, [voices_ustx.resolve()])
            self.assertNotIn(lead_ustx.resolve(), tuning_paths)
            self.assertNotIn(backing_ustx.resolve(), tuning_paths)

            # 4. prepared_reference_handoff & job_projects both support midi/voices.ustx
            handoff = prepared_reference_handoff(job, voices_ustx, (0, 1))
            self.assertEqual(handoff['sources'][0]['voice'], 'lead')
            self.assertEqual(handoff['sources'][1]['voice'], 'backing')
            self.assertTrue(any(Path(p['path']).resolve() == voices_ustx.resolve() for p in job_projects(job)))

            # 5. Balanced review item merging prevents noisy backing from starving lead
            lead_items = [{'id': f'l{i}', 'start': 1.0 + i * 0.2, 'tier': 'high', 'severity': 'high'} for i in range(18)]
            backing_items = [{'id': f'b{i}', 'start': 0.5 + i * 0.1, 'tier': 'high', 'severity': 'high'} for i in range(90)]
            selected, truncated = merge_voice_review_items(
                {'lead': {'review_items': lead_items}, 'backing': {'review_items': backing_items}},
                limit=60,
            )
            self.assertTrue(truncated)
            self.assertEqual(len(selected), 60)
            self.assertEqual(sum(1 for item in selected if item['voice'] == 'lead'), 18)
            self.assertEqual(sum(1 for item in selected if item['voice'] == 'backing'), 42)

            # 6. Legacy v4.2.3 MIDI-only job (missing midi/voices.ustx) auto-heals on demand
            voices_ustx.unlink()
            legacy_report = json.loads((job / 'midi/report.json').read_text(encoding='utf-8'))
            legacy_report.pop('merged_ustx_sha256', None)
            (job / 'midi/report.json').write_text(json.dumps(legacy_report), encoding='utf-8')
            from vwa.preparation.pipeline import ensure_merged_review_ustx
            healed = ensure_merged_review_ustx(job)
            self.assertEqual(healed, voices_ustx.resolve())
            self.assertTrue(voices_ustx.is_file())
            healed_rows = task_contract.inspect(job)
            healed_by_id = {row['id']: Path(row['path']).resolve() for row in healed_rows}
            healed_targets = [healed_by_id[i] for i in studio_targets(job, healed_rows).get('tuning', ())]
            self.assertEqual(healed_targets, [voices_ustx.resolve()])

    def test_three_vocal_tracks_map_extra_voice_review_items_to_own_track(self):
        import json
        import tempfile
        from unittest.mock import Mock
        import numpy as np
        import soundfile as sf
        from vwa.formats.midi_io import merge_voice_review_items
        from vwa.preparation.pipeline import ensure_merged_review_ustx
        from vwa.tuning.tuning_timeline import ProjectNotes
        from vwa.tuning.tuning_workflow import prepared_reference_handoff

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp)
            voices = ('lead', 'backing', 'vocal_3')
            (job / 'audio').mkdir()
            (job / 'request.json').write_text(json.dumps({
                'voice_mode': 'import',
                'project_formats': ['mid'],
                'imported_stems': {v: str(job / 'audio' / f'{v}.wav') for v in voices},
            }), encoding='utf-8')
            for idx, voice in enumerate(voices):
                sf.write(job / 'audio' / f'{voice}.wav', np.zeros((4800, 2)), 44100)
                self._write_single_ustx(job / 'midi' / voice / f'{voice}.ustx', pitch=60 + idx, lyric='la')

            merged = ensure_merged_review_ustx(job)
            self.assertIsNotNone(merged)
            handoff = prepared_reference_handoff(job, merged, (0, 1, 2))
            self.assertEqual([(i, handoff['sources'][i]['voice']) for i in (0, 1, 2)],
                             [(0, 'lead'), (1, 'backing'), (2, 'vocal_3')])

            try:
                from vwa.ui.quick_tuning_review import QuickTuningReviewMixin
            except ImportError:
                return

            class _FakeReview(QuickTuningReviewMixin):
                stopReviewAudio = Mock()
                _phrases = Mock()
                _append_tone_review_items = Mock()
                reviewChanged = reviewFocusChanged = reviewAudioChanged = Mock()
                _review_draft_resolutions = Mock(return_value={})

            rev = _FakeReview()
            rev.project = ProjectNotes.load(merged)
            rev._prepared_reference = handoff
            track_map = rev._review_tracks()
            self.assertEqual(set(track_map), {'lead', 'backing', 'vocal_3'})
            self.assertEqual(len(set(track_map.values())), 3)

            notes_by_track = {n['trackId']: n for n in rev.project.notes.values()}
            raw_by_voice = {
                v: {'review_items': [{
                    'id': f'item_{v}',
                    'start': notes_by_track[track_map[v]]['start'],
                    'end': notes_by_track[track_map[v]]['start'] + 0.2,
                    'pitch': notes_by_track[track_map[v]]['pitch'],
                    'category': 'ghost_note',
                }]}
                for v in voices
            }
            items, _ = merge_voice_review_items(raw_by_voice)
            rev._install_review({'review_items': items}, {})
            for v in voices:
                row = rev._review_items[f'item_{v}']
                self.assertEqual(row['voice'], v)
                self.assertEqual(row['trackId'], track_map[v])
                self.assertEqual(row['note_id'], notes_by_track[track_map[v]]['id'])


if __name__ == '__main__':
    unittest.main()
