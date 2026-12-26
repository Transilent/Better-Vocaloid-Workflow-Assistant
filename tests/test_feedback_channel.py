"""Unit tests for online feedback URL construction, privacy redaction, and QuickSupport wiring."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' if (ROOT / 'src').is_dir() else ROOT
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vwa.app.support_info import (
    DIAGNOSTIC_BUNDLE_SCHEMA_VERSION,
    FEEDBACK_AREAS,
    FEEDBACK_BASE_URL,
    FEEDBACK_CATEGORIES,
    FEEDBACK_SCHEMA_VERSION,
    FEEDBACK_URL,
    WEBSITE_URL,
    build_feedback_url,
    build_structured_failure_title,
    compact_os_tag,
    feedback_category_for_failure,
    infer_feedback_area,
    infer_feedback_host,
    normalize_feedback_backend,
    sanitize_feedback_title,
)

try:
    from PySide6.QtCore import QCoreApplication, QObject
    from PySide6.QtGui import QGuiApplication
    _HAS_PYSIDE6 = True
except ImportError:
    _HAS_PYSIDE6 = False


class FeedbackChannelTests(unittest.TestCase):
    def test_constants_and_default_url(self):
        self.assertEqual(WEBSITE_URL, 'https://vwa.transilent.dev')
        self.assertEqual(FEEDBACK_BASE_URL, 'https://vwa.transilent.dev/feedback')
        self.assertEqual(FEEDBACK_URL, FEEDBACK_BASE_URL)
        url = build_feedback_url()
        parsed = urlparse(url)
        self.assertEqual(f'{parsed.scheme}://{parsed.netloc}{parsed.path}', FEEDBACK_BASE_URL)
        self.assertEqual(
            parse_qs(parsed.query),
            {'schema': [str(FEEDBACK_SCHEMA_VERSION)], 'category': ['bug']},
        )
        self.assertEqual(DIAGNOSTIC_BUNDLE_SCHEMA_VERSION, 2)
        self.assertIn('help', FEEDBACK_CATEGORIES)
        self.assertIn('preparation', FEEDBACK_AREAS)

    def test_version_prefix_backend_normalization_and_encoding(self):
        url = build_feedback_url(
            version='4.2.1',
            backend='NVIDIA CUDA · RTX 4060 Ti',
            host='ACE Studio',
            category='compat',
            area='preparation',
            install='velopack',
            os_tag='Win11-26200',
            lang='zh-CN',
            source='app_diagnostics',
            op_id='3edcf82a9ae6',
            error_code='child_exit',
            title='[Exports] 导出工程 失败',
        )
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        self.assertEqual(qs['schema'], ['1'])
        self.assertEqual(qs['source'], ['app_diagnostics'])
        self.assertEqual(qs['category'], ['compat'])
        self.assertEqual(qs['area'], ['preparation'])
        self.assertEqual(qs['version'], ['v4.2.1'])
        self.assertEqual(qs['install'], ['velopack'])
        self.assertEqual(qs['os'], ['Win11-26200'])
        self.assertEqual(qs['backend'], ['cuda'])
        self.assertEqual(qs['host'], ['ACE Studio'])
        self.assertEqual(qs['lang'], ['zh-CN'])
        self.assertEqual(qs['op'], ['3edcf82a9ae6'])
        self.assertEqual(qs['code'], ['child_exit'])
        self.assertEqual(qs['title'], ['[Exports] 导出工程 失败'])

        # Existing v prefix is not doubled and unknown area/source/install are omitted.
        qs2 = parse_qs(urlparse(build_feedback_url(
            version='v4.2.1',
            backend='DirectML (AMD)',
            area='unknown_area',
            source='unknown_src',
            install='unknown_inst',
            category='help',
        )).query)
        self.assertEqual(qs2['version'], ['v4.2.1'])
        self.assertEqual(qs2['backend'], ['directml'])
        self.assertEqual(qs2['category'], ['help'])
        self.assertNotIn('area', qs2)
        self.assertNotIn('source', qs2)
        self.assertNotIn('install', qs2)

    def test_invalid_category_fallback_and_length_truncation(self):
        url = build_feedback_url(
            version='4.2.1' + 'x' * 50,
            host='HostName' * 20,
            category='unknown_enum',
            title='A' * 300,
        )
        qs = parse_qs(urlparse(url).query)
        self.assertEqual(qs['category'], ['bug'])
        self.assertLessEqual(len(qs['version'][0]), 32)
        self.assertLessEqual(len(qs['host'][0]), 64)
        self.assertLessEqual(len(qs['title'][0]), 140)

    def test_title_sanitization_strips_paths_usernames_emails_and_tokens(self):
        raw = (
            r'Failed reading C:\Users\Alice\Desktop\secret_song.wav '
            r'and \\nas\share\private.svp or /Users/bob/music.wav '
            r'contact alice@example.com ghp_1234567890abcdef123456'
        )
        clean = sanitize_feedback_title(raw, extra_terms=('Alice', 'secret_song'))
        self.assertNotIn('Alice', clean)
        self.assertNotIn('bob', clean)
        self.assertNotIn('secret_song', clean)
        self.assertNotIn('alice@example.com', clean)
        self.assertNotIn('ghp_1234567890abcdef123456', clean)
        self.assertIn('<PATH>', clean)
        self.assertIn('<EMAIL>', clean)
        self.assertIn('<REDACTED>', clean)

        url = build_feedback_url(
            version='4.2.1',
            title=r'Error at C:\Users\DevWind\song.svp',
            extra_terms=('DevWind',),
        )
        self.assertNotIn('DevWind', url)

    def test_backend_host_and_failure_classification_helpers(self):
        self.assertEqual(normalize_feedback_backend('NVIDIA CUDA'), 'cuda')
        self.assertEqual(normalize_feedback_backend('DirectML · Radeon RX'), 'directml')
        self.assertEqual(normalize_feedback_backend('WebGPU'), 'webgpu')
        self.assertEqual(normalize_feedback_backend('CPU'), 'cpu')
        self.assertEqual(normalize_feedback_backend('vwa-mcp'), 'mcp')
        self.assertEqual(normalize_feedback_backend(''), '')

        self.assertEqual(infer_feedback_host('svp', svp_version='sv1_compat'), 'Synthesizer V')
        self.assertEqual(infer_feedback_host('svp', svp_version='sv2_native'), 'Synthesizer V 2')
        self.assertEqual(infer_feedback_host('acep'), 'ACE Studio')
        self.assertEqual(infer_feedback_host('ustx'), 'OpenUtau')
        self.assertEqual(infer_feedback_host('tlpx'), 'TuneLab')
        self.assertEqual(infer_feedback_host('vsqx'), 'VOCALOID')

        self.assertEqual(feedback_category_for_failure('preparation', 'separation', 'memory'), 'perf')
        self.assertEqual(feedback_category_for_failure('preparation', 'midi', 'asr_timeout'), 'perf')
        self.assertEqual(feedback_category_for_failure('tuning-exporting', '', 'invalid_input'), 'compat')
        self.assertEqual(feedback_category_for_failure('preparation', 'exports', 'child_exit'), 'bug')

        self.assertEqual(infer_feedback_area(kind='preparation', phase='exports'), 'preparation')
        self.assertEqual(infer_feedback_area(kind='tuning-exporting'), 'tuning')
        self.assertEqual(infer_feedback_area(kind='chorus-import'), 'chorus')
        self.assertEqual(infer_feedback_area(route='audio_mixdown'), 'mixdown')
        self.assertEqual(infer_feedback_area(route='updates'), 'startup_update')
        self.assertTrue(bool(compact_os_tag()))

        title = build_structured_failure_title({
            'kind': 'preparation',
            'phase': 'exports',
            'code': 'child_exit',
            'exit_code': 1,
        })
        self.assertEqual(title, '[preparation/exports] child_exit (exit_code=1)')

    @unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 required for QuickSupport test')
    def test_quick_support_open_feedback_and_website_in_testing_mode(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        old_testing = os.environ.get('VWA_TESTING')
        os.environ['VWA_TESTING'] = '1'
        try:
            app = QCoreApplication.instance() or QGuiApplication([])
            self.assertIsNotNone(app)
            from unittest.mock import MagicMock
            from vwa.ui.quick_support import QuickSupport

            class _FakeJournal:
                session = 'sess01'
                available = True
                def latest_failure(self, dismissed=None):
                    return {
                        'id': 'op1234',
                        'kind': 'preparation',
                        'phase': 'exports',
                        'code': 'child_exit',
                        'exit_code': 1,
                    }

            owner = MagicMock()
            owner.journal = _FakeJournal()
            owner.audio_focus = None
            owner.shellStatus = {'accelerator': 'NVIDIA CUDA · RTX 4060 Ti'}
            owner.preparation = {'project_formats': ['svp'], 'svp_version': 'sv2_native', 'music_path': ''}
            owner.songs.current = {'title': 'PrivateTitle'}
            owner.loaded_panel.return_value = None
            owner.latestOperationIssue = owner.journal.latest_failure()

            worker = MagicMock()
            sources = (('自动', 'auto'), ('魔搭', 'modelscope'), ('GitHub', 'github'))
            real_owner = QObject()
            for attr in ('journal', 'audio_focus', 'shellStatus', 'preparation', 'songs', 'loaded_panel', 'latestOperationIssue', 'pushToast'):
                setattr(real_owner, attr, getattr(owner, attr))

            support = QuickSupport(real_owner, worker, sources)
            try:
                support.openWebsite()
                self.assertEqual(support._last_opened_url, WEBSITE_URL)

                support.openFeedback('bug', '', 'app_settings')
                qs = parse_qs(urlparse(support._last_opened_url).query)
                self.assertEqual(qs['schema'], ['1'])
                self.assertEqual(qs['source'], ['app_settings'])
                self.assertEqual(qs['category'], ['bug'])
                self.assertEqual(qs['backend'], ['cuda'])
                self.assertEqual(qs['host'], ['Synthesizer V 2'])
                self.assertTrue(qs['version'][0].startswith('v'))

                support.openFailureFeedback('app_diagnostics')
                qs_fail = parse_qs(urlparse(support._last_opened_url).query)
                self.assertEqual(qs_fail['source'], ['app_diagnostics'])
                self.assertEqual(qs_fail['area'], ['preparation'])
                self.assertEqual(qs_fail['op'], ['op1234'])
                self.assertEqual(qs_fail['code'], ['child_exit'])
                self.assertEqual(qs_fail['category'], ['bug'])
                self.assertEqual(qs_fail['title'], ['[preparation/exports] child_exit (exit_code=1)'])
                self.assertNotIn('PrivateTitle', support._last_opened_url)
            finally:
                support.deleteLater()
        finally:
            if old_testing is None:
                os.environ.pop('VWA_TESTING', None)
            else:
                os.environ['VWA_TESTING'] = old_testing


if __name__ == '__main__':
    unittest.main()
