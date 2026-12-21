"""Isolated M6C alignment and external prediction checks."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from vwa.analysis.alignment_benchmark import (
    alignment_metrics, parse_gtsinger_gold, parse_textgrid, run_benchmark,
)

SHORT = '''File type = "ooTextFile short"
"TextGrid"
0 1 <exists> 3
"TextTier" "marks" 0 1 1
0.5 "marker"
"IntervalTier" "words" 0 1 1
0 1 "say ""hi"""
"IntervalTier" "phones" 0 1 2
0 .2 "M"
.2 1 "IY1"
'''
LONG = '''File type = "ooTextFile"
Object class = "TextGrid"
xmin = 0
xmax = 1
tiers? <exists>
size = 1
item []:
    item [1]:
        class = "IntervalTier"
        name = "phone"
        xmin = 0
        xmax = 1
        intervals: size = 2
        intervals [1]:
            xmin = 0
            xmax = 2e-1
            text = "M"
        intervals [2]:
            xmin = .2
            xmax = 1
            text = "IY1"
'''


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        rows = [dict(word='me', start_time=0, end_time=1, ph=['M', 'IY1'], ph_start=[0, .2],
                     ph_end=[.2, 1], note=[60], note_start=[0], note_end=[1])]
        for i, label in enumerate(['<AP>', '<SP>'], 1):
            rows.append(dict(word=label, start_time=i, end_time=i+1, ph=[label], ph_start=[i],
                             ph_end=[i+1], note=[0], note_start=[i], note_end=[i+1]))
        self.path = self.root / 'gold.json'
        self.path.write_text(json.dumps(rows), encoding='utf-8')
        self.gold = parse_gtsinger_gold(self.path)

    def test_gold_and_grid(self):
        self.assertEqual(self.gold['notes'], [(0, 1, 60)])
        self.assertEqual(self.gold['words'][1:], [(1, 2, '<AP>'), (2, 3, '<SP>')])
        self.assertEqual(self.gold['phonemes'][2:], self.gold['words'][1:])
        path = self.root / 'sample.TextGrid'
        for source in (SHORT, LONG):
            path.write_text(source, encoding='utf-8')
            grid = parse_textgrid(path)
            self.assertEqual(grid['phonemes'], self.gold['phonemes'][:2])
            if source == SHORT:
                self.assertEqual(grid['words'][0][2], 'say "hi"')
        path.write_text(LONG[:-15], encoding='utf-8')
        with self.assertRaises(ValueError):
            parse_textgrid(path)

    def test_exact_and_shifted(self):
        exact = alignment_metrics([(self.gold, self.gold)])
        self.assertEqual(exact['phonemes']['gold'], 2)
        self.assertEqual(exact['notes']['conp_f1'], 1)
        self.assertEqual(exact['words']['median_ms'], 0)
        # Space adjacent onsets beyond twice the largest matching window.
        self.gold['phonemes'][:2] = [(0, .4, 'M'), (.4, 1, 'IY1')]
        for ms in (20, 50, 100, 101):
            pred = {k: [(a + ms / 1000, b, v) for a, b, v in spans] for k, spans in self.gold.items()}
            scores = alignment_metrics([(self.gold, pred)])
            for key in ('words', 'phonemes'):
                self.assertAlmostEqual(scores[key]['mae_ms'], ms)
                for limit in (20, 50, 100):
                    self.assertEqual(scores[key][f'hit_{limit}ms'], int(ms <= limit))
            for limit in (20, 50):
                self.assertEqual(scores['phonemes'][f'f1_{limit}ms'], int(ms <= limit))
            self.assertEqual(scores['notes']['con_f1'], int(ms <= 50))

    def test_mismatched_inventory_and_empty(self):
        pred = dict(phonemes=[(.2, 1, 'i')], words=[], notes=[(.05, .9, 60.51)])
        scores = alignment_metrics([(self.gold, pred)])
        self.assertAlmostEqual(scores['phonemes']['f1_20ms'], 2/3)
        self.assertEqual(scores['phonemes']['p90_ms'], 0)
        self.assertEqual(scores['phonemes']['hit_100ms'], .5)
        self.assertIsNone(scores['words']['median_ms'])
        self.assertEqual(scores['notes']['con_f1'], 1)
        self.assertEqual(scores['notes']['conp_f1'], 0)
        self.assertAlmostEqual(scores['notes']['offset_mae_ms'], 100)
        json.dumps(scores, allow_nan=False)

    def test_maximum_matching_and_clip_isolation(self):
        a = {'notes': [(0, .1, 60), (.06, .2, 61)]}
        b = {'notes': [(.04, .1, 60.5), (.1, .2, 61)]}
        self.assertEqual(alignment_metrics([(a, b)])['notes']['conp_f1'], 1)
        empty = {'notes': []}
        self.assertEqual(alignment_metrics([(a, empty), (empty, a)])['notes']['con_f1'], 0)

    def test_external_comparison(self):
        import soundfile as sf
        import numpy as np

        sf.write(self.root / 'test.wav', np.zeros(24000), 8000)
        (self.root / 'a.TextGrid').write_text(SHORT, encoding='utf-8')
        (self.root / 'b.TextGrid').write_text(LONG.replace('xmin = .2', 'xmin = .3'), encoding='utf-8')
        clip = dict(audio='test.wav', gold='gold.json', textgrid='a.TextGrid', sofa_textgrid='b.TextGrid')
        config = dict(backends=['textgrid', 'sofa_textgrid', 'sofa_onnx'],
                      clips=[dict(clip, id=lang, language=lang) for lang in ['ja', 'en']])
        path = self.root / 'manifest.json'
        path.write_text(json.dumps(config), encoding='utf-8')
        result = run_benchmark(output_dir=self.root, manifest=path)
        self.assertEqual(len(result['languages']), 4)
        a, b = result['overall']
        self.assertIsNone(a['rtf'])
        self.assertEqual(a['phonemes']['f1_50ms'], 1)
        self.assertEqual(b['phonemes']['f1_50ms'], .5)
        self.assertNotIn('words', b)
        self.assertIn('config.yaml', result['unavailable'][0]['reason'])

    def test_cli_smoke(self):
        tool = Path(__file__).resolve().parents[1] / 'tools/benchmark_alignment_gold.py'
        subprocess.run([sys.executable, '-B', str(tool), '--synthetic-smoke', '--output-dir', str(self.root)],
                       check=True)
        result = json.loads((self.root / 'alignment_metrics.json').read_bytes())
        self.assertEqual(result['overall'][0]['phonemes']['f1_20ms'], .5)
        self.assertIn('## Languages', (self.root / 'alignment_report.md').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
