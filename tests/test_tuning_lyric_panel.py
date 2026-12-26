"""The fill-lyrics side panel shares the existing safe score edit transaction."""
from __future__ import annotations
import os
from pathlib import Path
import shutil
import tempfile
from time import monotonic
import unittest

from PySide6.QtCore import QCoreApplication, QEvent, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from test_delivery_history_presentation import visual_items
from vwa.tuning.tuning_timeline import split_batch_lyrics
from vwa.ui.quick_app import create_workspace


def wait(check, timeout=30):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if check():
            return True
        QTest.qWait(50)
    return False


class TuningLyricPanelTests(unittest.TestCase):
    def test_explicit_english_tokens_do_not_change_japanese_track_language(self):
        self.assertEqual(split_batch_lyrics("Don't, well-known!", 'en-words', language='ja'),
                         ["Don't", 'well-known'])

    def test_sv_style_split_by_char_and_space_modes(self):
        self.assertEqual(
            split_batch_lyrics('tai chu 你好', 'auto', split_by_char=True),
            ['tai', 'chu', '你', '好'],
        )
        self.assertEqual(
            split_batch_lyrics('tai chu 你好', 'auto', split_by_char=False),
            ['tai', 'chu', '你好'],
        )
        self.assertEqual(
            split_batch_lyrics('tai chu - + br', 'space', split_by_char=True),
            ['tai', 'chu', '-', '+', 'br'],
        )

    def test_sv_style_overflow_underflow_repeat_and_large_track(self):
        from vwa.tuning.tuning_timeline import ProjectNotes
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            notes = [
                {'position': i * 240, 'duration': 200, 'tone': 60 + (i % 7), 'lyric': 'a'}
                for i in range(180)
            ]
            score = {
                'name': 'large-fill',
                'ustx_version': '0.6',
                'resolution': 480,
                'tempos': [{'position': 0, 'bpm': 120.0}],
                'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
                'tracks': [{'singer': 'test', 'phonemizer': 'OpenUtau.Core.DefaultPhonemizer'}],
                'voice_parts': [{'name': 'Lead', 'track_no': 0, 'position': 0, 'notes': notes}],
                'wave_parts': [],
            }
            import yaml
            path = Path(temp) / 'large.ustx'
            path.write_text(yaml.safe_dump(score, sort_keys=False, allow_unicode=True), encoding='utf-8')
            project = ProjectNotes.load(path)
            track = project.editable[0]
            all_notes = project.visible((track,), 0.0, 1000.0)
            self.assertEqual(len(all_notes), 180)

            # 1. Whole-track (>128 notes) with no selection works out of the box and underflow keeps trailing notes
            rows, extra = project.lyric_batch(track, 0.0, 0.0, 'tai chu tai i')
            self.assertEqual(len(rows), 180)
            self.assertEqual(extra, [])
            self.assertEqual([r['after'] for r in rows[:5]], ['tai', 'chu', 'tai', 'i', 'a'])
            self.assertFalse(any(r.get('blocked') for r in rows))
            self.assertEqual(sum(r['changed'] for r in rows), 4)

            # 2. Repeat fill loops tokens across all 180 notes
            rows_rep, extra_rep = project.lyric_batch(track, 0.0, 0.0, 'la lu', repeat=True)
            self.assertEqual(extra_rep, [])
            self.assertEqual([r['after'] for r in rows_rep[:4]], ['la', 'lu', 'la', 'lu'])
            self.assertEqual(sum(r['changed'] for r in rows_rep), 180)

            # 3. Single-note selection fills forward from that note
            start_id = all_notes[10]['id']
            rows_fwd, extra_fwd = project.lyric_batch(track, 0.0, 0.0, '夜风轻', selected=(start_id,))
            self.assertEqual(len(rows_fwd), 170)
            self.assertEqual([r['after'] for r in rows_fwd[:4]], ['夜', '风', '轻', 'a'])
            self.assertEqual(extra_fwd, [])

            # 4. Multi-note selection with overflow ignores extra without blocking
            pair = (all_notes[0]['id'], all_notes[1]['id'])
            rows_ov, extra_ov = project.lyric_batch(track, 0.0, 0.0, '夜风轻吹', selected=pair)
            self.assertEqual([r['after'] for r in rows_ov], ['夜', '风'])
            self.assertEqual(extra_ov, ['轻', '吹'])
            self.assertFalse(any(r.get('blocked') for r in rows_ov))

    def test_real_roll_pairing_keeps_scope_undo_and_source(self):
        source = Path(os.environ.get('VWA_TEST_LYRIC_USTX',
                                    'C:/vwa/work/fixtures/e2e-suite/cat3_heavy_projects/real_lead.ustx'))
        if not source.is_file():
            self.skipTest('Provide VWA_TEST_LYRIC_USTX for the real-score check.')
        app = QGuiApplication.instance() or QGuiApplication([])
        engine, window, bridge, _ = create_workspace(app, root=Path.cwd(), show=True, viewport=(1080, 680), scale=100)
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
                test_source = Path(shutil.copy2(source, Path(temp) / 'fill.ustx'))
                expected_bytes = test_source.read_bytes()
                bridge.navigate('tuning', skip_song_apply=True)
                panel = bridge.tuning
                panel.chooseProject(QUrl.fromLocalFile(str(test_source)))
                self.assertTrue(wait(lambda: panel.project is not None and not panel.worker.kind), panel.message)
                by_key = {note['id']: note for note in panel.project.notes.values()}
                track = sorted((n for n in by_key.values() if n['trackId'] == panel._active),
                               key=lambda n: n['start'])
                holds = {'-', '+', '+~', 'br', 'R', ''}
                if os.environ.get('VWA_TEST_LYRIC_USTX'):
                    active = [n for n in track if not n['lyricReason'] and n['lyric'] not in holds]
                    scope_notes = next((a, b) for a, b in zip(active, active[1:]) if a['end'] <= b['start'])
                else:
                    scope_notes = next((a, b, c) for a, b, c in zip(track, track[1:], track[2:])
                                       if a['end'] <= b['start'] and b['end'] <= c['start']
                                       and not any(n['lyricReason'] for n in (a, c))
                                       and a['lyric'] not in holds and c['lyric'] not in holds
                                       and b['lyric'] == '+~')
                selected = [n for n in scope_notes if n['lyric'] not in holds]
                chosen = [n['id'] for n in scope_notes]
                editable = [n['id'] for n in selected]
                held = [n for n in scope_notes if n['id'] not in editable]
                panel.selectNotes(chosen)
                def item(name):
                    hits = list(visual_items(window.contentItem(), name))
                    self.assertEqual(len(hits), 1, name)
                    return hits[0]
                self.assertTrue(wait(lambda: any(button.isVisible() for button in
                                               visual_items(window.contentItem(), 'tuningLyricPanelOpen'))))
                item('tuningLyricPanelOpen').clicked.emit()
                self.assertTrue(wait(lambda: item('tuningLyricBatchDialog').property('visible')))
                self.assertFalse(item('tuningInspectorPanel').property('visible'))
                self.assertEqual(panel.lyricBatch['fillableCount'], 2)
                self.assertEqual(panel.lyricBatch['preservedCount'], len(held))
                words = item('tuningLyricBatchText')
                preview = item('tuningLyricBatchPreview')
                apply = item('tuningLyricBatchApply')
                repeat_box = item('tuningLyricBatchRepeat')
                # Overflow ("夜风轻" into 2 notes): reports extra words, does NOT block Apply
                words.setProperty('text', '夜风轻')
                preview.clicked.emit()
                self.assertTrue(wait(lambda: bool(panel.lyricBatch.get('extra'))))
                self.assertTrue(apply.property('enabled'))
                # Underflow ("夜" into 2 notes, repeat off): keeps 2nd note intact, does NOT block Apply
                words.setProperty('text', '夜')
                preview.clicked.emit()
                self.assertTrue(wait(lambda: panel.lyricBatch.get('changes') == 1 and not panel.lyricBatch.get('blocked')))
                self.assertTrue(apply.property('enabled'))
                # Repeat fill ("夜" into 2 notes, repeat on): fills both notes
                repeat_box.setProperty('checked', True)
                preview.clicked.emit()
                self.assertTrue(wait(lambda: panel.lyricBatch.get('changes') == 2))
                self.assertTrue(apply.property('enabled'))
                repeat_box.setProperty('checked', False)
                words.setProperty('text', '夜风')
                preview.clicked.emit()
                self.assertTrue(wait(lambda: bool(apply.property('enabled'))))
                self.assertEqual(panel.project.notes[editable[0]]['lyric'], selected[0]['lyric'])
                item('tuningLyricBatchLocate_0').clicked.emit()
                self.assertTrue(item('tuningLyricBatchDialog').property('visible'))
                self.assertTrue(apply.property('enabled'))
                panel.selectNotes(chosen[:1])
                self.assertFalse(apply.property('enabled'))
                panel.selectNotes(chosen)
                preview.clicked.emit()
                self.assertTrue(wait(lambda: bool(apply.property('enabled'))))
                apply.clicked.emit()
                self.assertFalse(item('tuningLyricBatchDialog').property('visible'))
                self.assertEqual([panel.project.notes[k]['lyric'] for k in editable], list('夜风'))

                def structure(project):
                    return {k: (n['pitch'], n['start'], n['end'], n['trackId']) for k, n in project.notes.items()}
                self.assertEqual(structure(panel.project),
                                 {k: (n['pitch'], n['start'], n['end'], n['trackId']) for k, n in by_key.items()})
                for k in by_key.keys() - set(editable):
                    self.assertEqual(panel.project.notes[k]['lyric'], by_key[k]['lyric'])
                panel.undoRegions()
                self.assertEqual([panel.project.notes[k]['lyric'] for k in editable],
                                 [n['lyric'] for n in selected])
                panel.redoRegions()
                output = Path(temp) / 'filled.ustx'
                panel.exportStudioProject(QUrl.fromLocalFile(str(output)))
                self.assertTrue(wait(lambda: output.is_file() and not panel.worker.kind), panel.studioNotice)
                self.assertEqual(test_source.read_bytes(), expected_bytes)
                panel.chooseProject(QUrl.fromLocalFile(str(output)))
                self.assertTrue(wait(lambda: str(output).lower() in panel._display_source.lower() and not panel.worker.kind))
                for note, text in zip(selected, '夜风'):
                    self.assertTrue(any(n['lyric'] == text and n['pitch'] == note['pitch'] and
                                        abs(n['start'] - note['start']) < 1e-7 for n in panel.project.notes.values()))
                for note in held:
                    self.assertTrue(any(n['lyric'] == note['lyric'] and n['pitch'] == note['pitch'] and
                                        abs(n['start'] - note['start']) < 1e-7 for n in panel.project.notes.values()))
        finally:
            bridge.close()
            window.close()
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()


if __name__ == '__main__':
    unittest.main()
