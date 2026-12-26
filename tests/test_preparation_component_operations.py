import hashlib
import json
import tempfile
from unittest.mock import patch
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from vwa.app import component_operations as ops


class ComponentOperationsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.ids = ('builtin', 'uvr_inst', 'game', 'rmvpe')
        self.items = {key: [dict(file=name + ('model' if name.endswith('/') else ''),
                                 bytes=1, sha256=hashlib.sha256(b'x').hexdigest())
                            for name in ops._CORE_FILES[key]] for key in self.ids}
        self.enterContext(patch.object(ops, 'ROOT', self.root))
        for name in ('effective_components_root', 'effective_data_root'):
            self.enterContext(patch.object(ops, name, return_value=self.root))
        self.enterContext(patch.object(ops, 'dependency_manifest',
                                       return_value={'entries': sum(self.items.values(), [])}))
        self.enterContext(patch.object(ops, '_core_download_items', return_value=()))
        registry = self.root / 'components/runtime-features.json'
        registry.parent.mkdir()
        packs = {}
        for key, items in self.items.items():
            url = f'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/main/{key}.zip'
            asset = dict(name=key + '.zip', bytes=123, sha256='a' * 64, url=url,
                         mirrors=[dict(id='modelscope', url=url)])
            packs[key] = dict(asset=asset, inventory_sha256=ops._core_inventory_pin(items))
        registry.write_text(json.dumps({'core_repair_packs': packs}), encoding='utf8')

    def populate(self, key):
        for item in self.items[key]:
            path = self.root / item['file']
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b'x')

    def test_portable_preflight_and_repair_matrix(self):
        variants = json.loads((ROOT / 'packaging/migration-rules.json').read_text(encoding='utf8'))['portable_variants']
        groups = dict(builtin='separation', uvr_inst='separation', game='transcription', rmvpe='pitch')
        for variant in ('core', 'jpn', 'full'):
            profile = variants[variant]
            for key, group in groups.items():
                if group in profile['model_groups']:
                    self.populate(key)
            ready = variant != 'core'
            with self.subTest(variant=variant), patch.object(ops.dependency_profiles, 'status',
                    return_value={'core': {'ready': ready}}), patch.object(ops.check_dependencies, 'check',
                    return_value={'state': 'passed' if ready else 'failed'}), patch.object(
                    ops, '_chinese_row', return_value=ops._row('chinese', 'ready' if profile['include_qwen']
                                                              else 'missing', detail='')):
                rows = {r['id']: r for r in ops.catalog()}
                preflight = ops.preparation_catalog((*self.ids, 'chinese', 'game'))
                self.assertEqual(len(preflight), 5)
                self.assertEqual(preflight[-1]['status'], 'ready' if variant == 'full' else 'missing')
                for item in preflight[:-1]:
                    key = item['id']
                    self.assertEqual(item['status'], 'ready' if ready else 'missing')
                    self.assertFalse(item['can_install'])
                    self.assertEqual(rows[key]['status'], item['status'])
                    self.assertEqual(rows[key]['can_install'], not ready)
                    self.assertEqual(rows[key]['download_bytes'], 0 if ready else 123)
                    self.assertEqual(ops.verify(key)['verified'], ready)

    def test_builtin_model_present_but_inst_missing(self):
        self.populate('builtin')
        with patch.object(ops.dependency_profiles, 'status', return_value={'core': {'state': 'partial'}}), \
                patch.object(ops.check_dependencies, 'check', return_value={'state': 'failed'}):
            self.assertEqual(ops._core_row('builtin')['status'], 'ready')
            rows = ops.preparation_catalog(self.ids)
            self.assertEqual([r['status'] for r in rows], ['partial', 'missing', 'missing', 'missing'])
            self.assertFalse(rows[0]['can_use'])

    def test_inventory_is_order_independent_and_pack_is_pinned(self):
        for key, items in self.items.items():
            expected = ''.join(f"{r['file']}|1|{r['sha256']}\n" for r in sorted(items, key=lambda r: r['file']))
            self.assertEqual(ops._core_inventory_pin(items[::-1]), hashlib.sha256(expected.encode()).hexdigest())
            self.assertTrue(ops._archive_item(key, items)['standalone_repair'])
            self.assertIsNone(ops._archive_item(key, [dict(items[0], bytes=2), *items[1:]]))

    def test_low_disk_blocks_archive_before_network(self):
        with patch.object(ops.shutil, 'disk_usage') as usage, patch.object(ops.optional_components, 'download') as fetch:
            usage.return_value.free = 32 * 1024**2
            with self.assertRaises(OSError):
                ops.install('game', source='modelscope')
            usage.assert_called_with(self.root)
            fetch.assert_not_called()

    def test_verify_detects_same_size_damage_and_install_short_circuits(self):
        self.populate('rmvpe')
        self.assertTrue(ops.install('rmvpe')['ready'])
        (self.root / self.items['rmvpe'][0]['file']).write_bytes(b'y')
        self.assertEqual(ops._core_row('rmvpe')['status'], 'ready')
        self.assertEqual(ops.verify('rmvpe')['state'], 'corrupt')


if __name__ == '__main__':
    unittest.main()
