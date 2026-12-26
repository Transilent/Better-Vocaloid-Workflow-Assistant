"""Unit tests for capability & language component bundles and queue projection."""
import os
from pathlib import Path
import sys
import unittest

APP = Path(__file__).resolve().parents[1]
if str(APP / 'src') not in sys.path:
    sys.path.insert(0, str(APP / 'src'))

from vwa.app import component_bundles as bundles
from vwa.app import component_operations as ops


def _row(cid, status='missing', *, download=100, installed=0, required=200,
         free=10_000_000_000, can_install=True, title=None):
    return {
        'id': cid,
        'title': title or cid,
        'status': status,
        'status_text': '已就绪' if status == 'ready' else '未安装' if status == 'missing' else '需要修复',
        'download_bytes': download,
        'installed_bytes': installed,
        'required_bytes': required,
        'reserve_space': required,
        'free_space': free,
        'can_install': can_install,
    }


class ComponentBundlesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert os.environ.get('BVWA_TESTING') == '1'

    def test_all_bundle_members_exist_in_component_catalog(self):
        known = set(ops.COMPONENT_IDS)
        for spec in bundles.BUNDLES:
            self.assertTrue(spec.components)
            for cid in spec.components:
                self.assertIn(cid, known, f'Bundle {spec.id} references unknown component {cid}')

    def test_jpn_edition_projection_marks_ja_ready_and_deduplicates_webgpu_wheel(self):
        rows = [
            _row('duality_kara2', 'missing', download=260_000_000, required=520_000_000),
            _row('dereverb_foxjoy', 'missing', download=67_000_000, required=200_000_000),
            _row('roformer_onnx', 'missing', download=160_000_000, required=320_000_000),
            _row('chinese', 'missing', download=4_700_000_000, required=4_800_000_000),
            _row('romaji_asr', 'ready', download=0, can_install=False),
            _row('kashi_g2p', 'ready', download=0, can_install=False),
            _row('tifa', 'ready', download=0, can_install=False),
            _row('game', 'ready', download=0, can_install=False),
            _row('rmvpe', 'ready', download=0, can_install=False),
        ]
        projected = {b['id']: b for b in bundles.project_bundles(rows, shared_wheel_bytes=27_000_000)}

        # High-quality separation bundle queues both duality_kara2 and dereverb_foxjoy
        hq = projected['hq_separation']
        self.assertEqual(hq['status'], 'missing')
        self.assertEqual(hq['installable_ids'], ['duality_kara2', 'dereverb_foxjoy'])
        self.assertEqual(hq['download_bytes'], 327_000_000)

        # Harmony refine deduplicates the shared 27 MB onnxruntime-webgpu wheel once
        hr = projected['harmony_refine']
        self.assertEqual(hr['installable_ids'], ['duality_kara2', 'roformer_onnx'])
        self.assertEqual(hr['download_bytes'], 260_000_000 + 160_000_000 - 27_000_000)

        # Chinese bundle on JPN edition only needs chinese (core models already ready & hidden from chips)
        zh = projected['lang_zh_en_yue']
        self.assertEqual(zh['status'], 'partial')
        self.assertEqual(zh['installable_ids'], ['chinese'])
        self.assertEqual([item['id'] for item in zh['items']], ['chinese'])

        # Japanese bundle on JPN edition is 100% ready
        ja = projected['lang_ja']
        self.assertEqual(ja['status'], 'ready')
        self.assertFalse(ja['can_install'])
        self.assertEqual(ja['download_bytes'], 0)

    def test_core_edition_japanese_bundle_queues_missing_core_and_checks_disk_space(self):
        rows = [
            _row('romaji_asr', 'missing', download=180_000_000, required=200_000_000, free=500_000_000),
            _row('kashi_g2p', 'missing', download=135_000_000, required=150_000_000, free=500_000_000),
            _row('tifa', 'ready', download=0, can_install=False),
            _row('game', 'missing', download=180_000_000, required=200_000_000, free=500_000_000),
            _row('rmvpe', 'missing', download=335_000_000, required=360_000_000, free=500_000_000),
        ]
        ja = next(b for b in bundles.project_bundles(rows, shared_wheel_bytes=0) if b['id'] == 'lang_ja')
        self.assertEqual(ja['status'], 'partial')
        self.assertEqual(ja['installable_ids'], ['romaji_asr', 'kashi_g2p', 'game', 'rmvpe'])
        # Total reserve 910 MB > 500 MB free -> low_space flagged upfront
        self.assertTrue(ja['low_space'])
        # Missing implicit core items surface as chips so Core users see exactly what gets fetched
        self.assertIn('game', [item['id'] for item in ja['items']])
        self.assertIn('rmvpe', [item['id'] for item in ja['items']])
        self.assertNotIn('tifa', [item['id'] for item in ja['items']])

    def test_partial_install_skips_ready_components_and_bundle_matcher(self):
        rows = [
            _row('duality_kara2', 'ready', download=260_000_000, can_install=True),
            _row('roformer_onnx', 'missing', download=133_000_000, required=266_000_000),
            _row('dereverb_foxjoy', 'damaged', download=67_000_000, required=150_000_000),
        ]
        projected = {b['id']: b for b in bundles.project_bundles(rows, shared_wheel_bytes=0)}
        self.assertEqual(projected['harmony_refine']['status'], 'partial')
        self.assertEqual(projected['harmony_refine']['installable_ids'], ['roformer_onnx'])
        self.assertEqual(projected['harmony_refine']['download_bytes'], 133_000_000)
        self.assertEqual(projected['hq_separation']['status'], 'damaged')
        self.assertEqual(projected['hq_separation']['installable_ids'], ['dereverb_foxjoy'])

        self.assertEqual(bundles.bundle_for_missing(['duality_kara2', 'roformer_onnx']), 'harmony_refine')
        self.assertEqual(bundles.bundle_for_missing(['duality_kara2', 'dereverb_foxjoy']), 'hq_separation')
        self.assertEqual(bundles.bundle_for_missing(['chinese', 'game']), 'lang_zh_en_yue')
        self.assertEqual(bundles.bundle_for_missing(['romaji_asr', 'kashi_g2p']), 'lang_ja')
        self.assertEqual(bundles.bundle_for_missing(['duality_kara2']), '')


if __name__ == '__main__':
    unittest.main()
