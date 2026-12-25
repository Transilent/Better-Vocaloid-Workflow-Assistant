"""Pure-Python regressions for the 5 user-reported Prep & Results UX bugs (PM-024..PM-028)."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT), str(ROOT / 'tests')]


class UserFeedbackPrepResultsTests(unittest.TestCase):
    def test_single_voice_mode_never_pairs_with_duality_karaoke(self):
        from types import SimpleNamespace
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
        prep_qml = (ROOT / 'src/quick_ui/PreparationPage.qml').read_text(encoding='utf-8')
        results_qml = (ROOT / 'src/quick_ui/ResultsPage.qml').read_text(encoding='utf-8')
        card_qml = (ROOT / 'src/quick_ui/NegotiationReceiptCard.qml').read_text(encoding='utf-8')

        # Bug #3: Redo with current settings exists both as dirty-draft CTA and in More menu
        self.assertIn('objectName: "redoPreparationWithCurrentSettings"', prep_qml)
        self.assertIn('objectName: "preparationRedoMenuItem"', prep_qml)
        self.assertIn('draftChangedAfterDone', prep_qml)

        # Bug #4: Bottom done actions uses strictly single-row RowLayout (not wrapping Flow)
        self.assertIn('RowLayout {\n                    id: preparationDoneActions', prep_qml)
        self.assertNotIn('Flow {\n                    id: preparationDoneActions', prep_qml)

        # Bug #2: NegotiationReceiptCard is left-aligned, collapsed by default, and placed inside detailScroll in ResultsPage
        self.assertIn('leftAligned: true', card_qml)
        self.assertIn('property bool expanded: false', card_qml)
        self.assertGreater(
            results_qml.index('objectName: "resultsNegotiationReceipt"'),
            results_qml.index('id: detailScroll'),
        )


if __name__ == '__main__':
    unittest.main()
