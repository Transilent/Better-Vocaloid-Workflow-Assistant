"""Regression tests for v4.0.4 hotfix: lyric-only export, PBS clamp, zh-pinyin, and VSQX inserted nStyle."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import unittest

from vwa.formats import vsqx_adapter
from vwa.tuning import tuning_pitch_layer, tuning_timeline, tuning_workflow


class HotfixV404RegressionTests(unittest.TestCase):
    def test_geometry_edit_filter_skips_lyric_only_edits(self):
        self.assertFalse(tuning_workflow._is_geometry_edit({'note_id': 'n1', 'lyric': '你好'}))
        self.assertFalse(tuning_workflow._is_geometry_edit({'note_id': 'n1', 'pronunciation': 'ni'}))
        self.assertTrue(tuning_workflow._is_geometry_edit({'note_id': 'n1', 'pitch': 62}))
        self.assertTrue(tuning_workflow._is_geometry_edit({'note_id': 'n1', 'onset': 960}))
        self.assertTrue(tuning_workflow._is_geometry_edit({'note_id': 'n1', 'duration': 480}))
        self.assertTrue(tuning_workflow._is_geometry_edit({'op': 'insert', 'track_index': 0}))
        self.assertTrue(tuning_workflow._is_geometry_edit({'op': 'delete', 'note_id': 'n1'}))
        self.assertTrue(tuning_workflow._is_geometry_edit({'op': 'split', 'note_id': 'n1'}))

        handoff = {'base': (Path('dummy.svp'), 'sha'), 'measured_pitch': {0: 'm'}, 'applied': {}}
        lyric_only_opts = {
            'expression_mode': 'preserve',
            'note_edits': [{'note_id': 'n1', 'lyric': '你'}, {'note_id': 'n2', 'lyric': '好'}],
        }
        self.assertEqual(tuning_workflow._prepared_edited_pitch(handoff, lyric_only_opts), set())

    def test_vocaloid_reference_pitch_clamps_extreme_outlier_instead_of_raising(self):
        class _DummyPart:
            direct_pitch_spans = ()

        raw = {'controllers': []}
        # 3600 cents exceeds VOCALOID max PBS=24 (2400 cents)
        segments = [[(10, 0.0), (20, 3600.0), (30, -3200.0), (40, 100.0)]]
        param = tuning_pitch_layer._reference_native_pitch({}, 'vpr', _DummyPart(), raw, segments)
        self.assertEqual(param, 'pitchBend')
        by_name = {c['name']: c['events'] for c in raw['controllers']}
        self.assertEqual(by_name['pitchBendSens'][0]['value'], 24)
        vals = {e['pos']: e['value'] for e in by_name['pitchBend']}
        self.assertEqual(vals[20], 8191)
        self.assertEqual(vals[30], -8192)

    def test_vsqx4_inserted_note_includes_full_default_nstyle(self):
        sample = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<vsq4 xmlns="http://www.yamaha.co.jp/vocaloid/schema/vsq4/">'
            '<vender>Yamaha Corporation</vender><version>4.0.0.3</version>'
            '<vVoiceTable><vVoice><bs>4</bs><pc>0</pc><id>TEST</id><name>V</name></vVoice></vVoiceTable>'
            '<masterTrack><resolution>480</resolution><preMeasure>1</preMeasure>'
            '<timeSig><m>0</m><nu>4</nu><de>4</de></timeSig><tempo><t>0</t><v>12000</v></tempo></masterTrack>'
            '<vsTrack><tNo>0</tNo><name>Vocals</name><comment>T</comment>'
            '<vsPart><t>1920</t><playTime>3840</playTime><name>P</name><comment>C</comment>'
            '<singer><t>0</t><bs>4</bs><pc>0</pc></singer>'
            '<note><t>0</t><dur>480</dur><n>60</n><v>64</v><y>a</y><p>a</p>'
            '<nStyle><v id="accent">50</v><v id="bendDep">0</v><v id="bendLen">0</v>'
            '<v id="decay">50</v><v id="fallPort">0</v><v id="opening">127</v>'
            '<v id="risePort">0</v><v id="vibLen">0</v><v id="vibType">0</v></nStyle></note>'
            '</vsPart></vsTrack></vsq4>'
        )
        data = {'xml': sample}
        layout = vsqx_adapter.Layout(data)
        original = layout.sequence
        updated = deepcopy(original)
        notes = updated['tracks'][0]['parts'][0]['notes']
        notes.append({**notes[0], 'pos': 480, 'duration': 240, 'lyric': '-', 'phoneme': '-'})
        merged = vsqx_adapter.merge_sequence(data, original, updated, note_origins={(0, 0): [0, None]})
        xml_out = merged['xml']
        self.assertNotIn('<nStyle/>', xml_out)
        self.assertEqual(xml_out.count('<nStyle>'), 2)
        for attr, _ in vsqx_adapter._DEFAULT_NOTE_STYLE:
            self.assertEqual(xml_out.count(f'id="{attr}"'), 2, attr)
        vsqx_adapter.verify_sequence(merged, updated)

    def test_split_batch_lyrics_zh_pinyin(self):
        from vwa.formats.conversion_registry import export_runtime
        from vwa.app.common import ROOT

        if export_runtime(ROOT) is None:
            self.skipTest('Bundled export runtime with pypinyin not present')
        tokens = tuning_timeline.split_batch_lyrics('重要音乐绿色 hello', mode='zh-pinyin')
        self.assertEqual(tokens, ['zhong', 'yao', 'yin', 'yue', 'lv', 'se', 'hello'])


if __name__ == '__main__':
    unittest.main()
