"""Tests for local-only 2026 Creative Recap and one-time 2027 New Year greeting."""
import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from vwa.state import year_recap


class YearRecapDomainTests(unittest.TestCase):
    def test_date_windows_and_one_time_greeting(self):
        self.assertFalse(year_recap.is_new_year_greeting_window(dt.date(2026, 12, 30)))
        self.assertTrue(year_recap.is_new_year_greeting_window(dt.date(2026, 12, 31)))
        self.assertTrue(year_recap.is_new_year_greeting_window(dt.date(2027, 1, 3)))
        self.assertFalse(year_recap.is_new_year_greeting_window(dt.date(2027, 1, 4)))

        self.assertFalse(year_recap.is_recap_banner_window(dt.date(2026, 12, 30)))
        self.assertTrue(year_recap.is_recap_banner_window(dt.date(2026, 12, 31)))
        self.assertTrue(year_recap.is_recap_banner_window(dt.date(2027, 1, 10)))
        self.assertFalse(year_recap.is_recap_banner_window(dt.date(2027, 1, 11)))

        with tempfile.TemporaryDirectory(prefix='vwa-ny-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            self.assertEqual(
                year_recap.consume_new_year_greeting(root, today=dt.date(2026, 12, 30)),
                '',
            )
            first = year_recap.consume_new_year_greeting(root, today=dt.date(2026, 12, 31))
            self.assertEqual(first, year_recap.NEW_YEAR_GREETING_TEXT)
            # Second call within the window must not fire again.
            self.assertEqual(
                year_recap.consume_new_year_greeting(root, today=dt.date(2027, 1, 1)),
                '',
            )

    def test_build_year_recap_aggregates_real_exports_and_redacts_paths(self):
        with tempfile.TemporaryDirectory(prefix='vwa-recap-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job1 = root / 'Local_20261112-221500'
            (job1 / 'exports').mkdir(parents=True)
            (job1 / 'exports/report.json').write_text(json.dumps({
                'projects': {
                    'tracks': [{'voice': 'lead', 'notes': 320}, {'voice': 'backing', 'notes': 110}],
                    'outputs': [{'file': 'exports/voices.svp'}],
                },
                'audio': [{'file': 'audio/lead.wav'}, {'file': 'audio/instrumental.wav'}],
            }), encoding='utf-8')

            job2 = root / 'Local_20261231-233000'
            (job2 / 'exports').mkdir(parents=True)
            (job2 / 'exports/report.json').write_text(json.dumps({
                'projects': {
                    'tracks': [{'voice': 'lead', 'notes': 280}],
                    'outputs': [{'file': 'exports/voices.svp'}, {'file': 'exports/voices.ustx'}],
                },
                'audio': [{'file': 'audio/lead.wav'}],
            }), encoding='utf-8')

            rows = [
                {
                    'title': '旧年曲目',
                    'path': root / 'old',
                    'state': 'done',
                    'created': '2025-12-25T20:00:00',
                    'modified': 0,
                    'request': {'language': 'zh', 'project_formats': ['vsqx']},
                },
                {
                    'title': 'C:\\Users\\Secret\\Music\\晚风.wav',
                    'path': job1,
                    'state': 'done',
                    'created': '2026-11-12T22:15:00',
                    'modified': 0,
                    'request': {'language': 'zh', 'voice_mode': 'dual', 'project_formats': ['svp']},
                },
                {
                    'title': '跨年星河',
                    'path': job2,
                    'state': 'done',
                    'created': '2026-12-31T23:30:00',
                    'modified': 0,
                    'request': {'language': 'zh', 'voice_mode': 'dual', 'project_formats': ['svp', 'ustx']},
                },
            ]

            recap = year_recap.build_year_recap(rows, year=2026)
            self.assertTrue(recap['has_data'])
            self.assertEqual(recap['song_count'], 2)
            self.assertEqual(recap['completed_count'], 2)
            self.assertEqual(recap['active_days'], 2)
            self.assertEqual(recap['total_notes'], 710)
            self.assertEqual(recap['exported_files'], 6)
            self.assertEqual(recap['top_format'], 'svp')
            self.assertEqual(recap['top_format_name'], 'SynthV')
            self.assertEqual(recap['persona_key'], 'evening')
            self.assertEqual(recap['latest_song_title'], '跨年星河')
            self.assertEqual(recap['latest_song_date'], '12月31日')
            self.assertNotIn('Secret', recap['share_text'])
            self.assertNotIn('C:\\', recap['share_text'])
            self.assertIn(year_recap.NEW_YEAR_GREETING_TEXT, recap['share_text'])

    def test_build_year_recap_empty_state(self):
        recap = year_recap.build_year_recap([], year=2026)
        self.assertFalse(recap['has_data'])
        self.assertEqual(recap['song_count'], 0)
        self.assertEqual(recap['greeting'], year_recap.NEW_YEAR_GREETING_TEXT)
        self.assertIn(year_recap.NEW_YEAR_GREETING_TEXT, recap['share_text'])


class YearRecapOffscreenQmlTests(unittest.TestCase):
    def test_open_year_recap_dialog_and_copy_share(self):
        from tests.qt_harness import find_item, has_qt6

        if not has_qt6():
            self.skipTest('Qt6 offscreen runtime unavailable')
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        os.environ['VWA_TESTING'] = '1'
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest
        from vwa.ui import quick_app

        app = QGuiApplication.instance() or QGuiApplication(['vwa-test'])
        sample = year_recap.build_year_recap([
            {
                'title': '星光与夜色',
                'path': None,
                'state': 'done',
                'created': '2026-12-31T21:10:00',
                'modified': 0,
                'request': {'language': 'zh', 'voice_mode': 'dual', 'project_formats': ['svp']},
            },
        ], year=2026)

        with patch('vwa.state.year_recap.build_year_recap', return_value=sample):
            engine, window, bridge, _ = quick_app.create_workspace(
                app, show=True, viewport=(1280, 820), defer_song_apply=True,
            )
            try:
                QTest.qWait(60)
                bridge.openYearRecap()
                for _ in range(40):
                    QTest.qWait(25)
                    dialog = find_item(window, 'yearRecapDialog')
                    if dialog is not None and bool(dialog.property('visible')) and bool(bridge.yearRecap.get('loaded')):
                        break
                dialog = find_item(window, 'yearRecapDialog')
                self.assertIsNotNone(dialog)
                self.assertTrue(bool(dialog.property('visible')))
                self.assertTrue(bool(dialog.property('hasData')))
                self.assertTrue(bridge.copyYearRecapShare())
                self.assertIn('星光与夜色', QGuiApplication.clipboard().text())
                self.assertIn(year_recap.NEW_YEAR_GREETING_TEXT, QGuiApplication.clipboard().text())
            finally:
                window.setProperty('allowClose', True)
                window.close()
                bridge.close()
                engine.deleteLater()
                app.processEvents()


if __name__ == '__main__':
    unittest.main()
