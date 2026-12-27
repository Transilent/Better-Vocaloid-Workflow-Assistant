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
                self.assertFalse(tuning.reviewItems[0]['canFix'])
                self.assertEqual(tuning.reviewItems[0]['fixBlockReason'], 'locked')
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


if __name__ == '__main__':
    unittest.main()
