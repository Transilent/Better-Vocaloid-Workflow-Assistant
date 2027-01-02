import os
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from tests import qt_harness
from vwa.analysis.phrase_segmenter import segment_vocal_phrases
from vwa.preparation import lyrics_sources, preparation_commands

_HAS_PYSIDE6 = os.environ.get('BVWA_TEST_CI_L0') != '1' and qt_harness.has_qt6()


class SourceHelpersTests(unittest.TestCase):
    def test_phrase_order_and_pause(self):
        notes = [dict(id=i, start=t, end=t+.2, lyric='la') for i, t in enumerate([3., 0., .25])]
        groups = segment_vocal_phrases(notes)
        self.assertEqual([p.note_ids for p in groups], [(1, 2), (0,)])

    def test_local_lrc_requires_timed_text(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            path = Path(tmp) / 'song.LRC'
            # Wave U3 (PF-5): untimed .lrc is accepted cleanly as plain reference lyrics.
            path.write_text('[ti:title]\nuntimed', encoding='utf8')
            self.assertEqual(lyrics_sources.preparation_lrc(path).display_text.splitlines(), ['untimed'])
            path.write_text('[00:02.00]late\n[00:01.00]early', encoding='utf8')
            self.assertEqual(lyrics_sources.preparation_lrc(path).display_text.splitlines(), ['late', 'early'])

    def test_reject_ambiguous_bv(self):
        # Multiple distinct BVs remain ambiguous and rejected; ?p=N subpage links are now supported (Wave U3 PF-2).
        with self.assertRaises(ValueError):
            preparation_commands.bilibili_draft_bv(SimpleNamespace(view=dict(input_mode='bilibili', source='BV1xx411c7mD BV17x411w7KC')))
        self.assertEqual(
            preparation_commands.bilibili_draft_bv(SimpleNamespace(view=dict(input_mode='bilibili', source='https://www.bilibili.com/video/BV1xx411c7mD?p=2'))),
            'BV1xx411c7mD',
        )


@unittest.skipUnless(_HAS_PYSIDE6, 'Requires Qt6 offscreen')
class QuickSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_phrase_selection_filters_duplicates_and_invalid_rows(self):
        from vwa.ui.quick_tuning_phrases import PhraseDirectory, load_phrase_data
        self.assertEqual(load_phrase_data(None), ((), {}))
        self.assertEqual(PhraseDirectory._format_phrase_ranges([0, 1, 3]), '1\u20132\u30014')
        root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.parent, lane, tuning = qt_harness.make_tuning(root)
        self.addCleanup(tuning.close)
        phrases = tuning.phrases
        phrases.items = tuple(range(5))
        phrases.selectIndices([3, 2, 3, -1, 5])
        self.assertEqual((phrases.index, phrases.anchor, phrases.selected), (2, 2, {2, 3}))
        phrases.selectIndices([-1])
        self.assertEqual(phrases.selected, {2, 3})

    def test_local_urls_and_stale_inspection(self):
        from PySide6.QtCore import QUrl
        from vwa.ui.quick_preparation_sources import QuickPreparationSources as Sources
        self.assertTrue(Sources.isLocalLrc(None, QUrl.fromLocalFile(str(ROOT / 'song.LRC'))))
        for url in ('https://example.org/song.lrc', 'file://server/song.lrc', 'file:///song.wav'):
            self.assertFalse(Sources.isLocalLrc(None, QUrl(url)))
        draft = SimpleNamespace(view=dict(input_mode='bilibili', source='BV1xx411c7mD'))
        owner = SimpleNamespace(worker=SimpleNamespace(kind=''), draft=draft, _start=Mock(), _checked_bv='')
        Sources.inspectVideo(owner)
        accept = owner._start.call_args.args[-1]
        draft.view['source'] = 'BV17x411w7KC'
        accept(([{'job': 'old', 'label': 'older'}], {}))
        self.assertEqual(owner._downloads, [])
        self.assertFalse(Sources.selectDownload(owner, 'old'))
        draft.view['source'] = 'BV1xx411c7mD'
        accept(([], {'title': 'fresh'}))
        self.assertEqual(owner._source_preview['title'], 'fresh')


if __name__ == '__main__':
    unittest.main()
