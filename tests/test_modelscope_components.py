import hashlib
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from vwa.app import component_operations as ops
from vwa.preparation import download_sources as routes


class ModelScopeComponentsTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=ROOT / 'work', ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        (self.root / 'components').mkdir()
        self.payload = b'model bytes'
        self.pin = hashlib.sha256(self.payload).hexdigest()
        self.mirror = 'https://www.modelscope.cn/datasets/Owner/Repo/resolve/' + '1' * 40 + '/weight.onnx'
        self.item = {'file': 'dependencies/models/weight.onnx', 'name': 'weight.onnx',
                     'bytes': len(self.payload), 'sha256': self.pin}
        (self.root / 'components/runtime-features.json').write_text(json.dumps({
            'component_mirrors': [{'bytes': len(self.payload), 'sha256': self.pin,
                                   'mirrors': [{'id': 'modelscope', 'url': self.mirror}]}],
        }), encoding='utf8')

    def test_exact_modelscope_route_and_hf_fallback(self):
        item = {**self.item, 'url': 'https://huggingface.co/a/b/resolve/' + '2' * 40 + '/weight.onnx'}
        with patch.object(routes, 'ROOT', self.root):
            self.assertEqual(routes.component_stations(item), ('modelscope', 'hf-mirror'))
            self.assertEqual(routes.component_download_urls(item, 'modelscope'), [
                self.mirror, item['url'].replace('huggingface.co', 'hf-mirror.com'), item['url']])
            self.assertEqual(routes.component_download_urls(item, 'direct'), [item['url']])
            self.assertNotIn('modelscope', routes.component_stations({**item, 'sha256': '0' * 64}))
            self.assertNotIn('modelscope', routes.component_stations({**item, 'url': item['url'] + '?token=private'}))

    def test_core_action_only_when_all_required_files_have_a_source(self):
        def fake(item, cache, *args, **kwargs):
            self.assertEqual(item['url'], self.mirror)
            cache.mkdir(parents=True, exist_ok=True)
            p = cache / item['name']
            p.write_bytes(self.payload)
            return p

        with patch.object(ops, 'ROOT', self.root), patch.dict(ops._CORE_FILES, {'uvr_inst': (self.item['file'],)}), \
                patch.object(ops, 'dependency_manifest', return_value={'entries': [self.item]}), \
                patch.object(ops.optional_components, 'download', side_effect=fake):
            self.assertTrue(ops._core_row('uvr_inst')['can_install'])
            self.assertTrue(ops.install('uvr_inst', source='modelscope')['ready'])
            self.assertEqual((self.root / self.item['file']).read_bytes(), self.payload)
            self.assertFalse(ops._core_row('uvr_inst')['can_install'])
            (self.root / self.item['file']).unlink()
            with patch.object(ops, 'dependency_manifest', return_value={'entries':[dict(self.item, sha256='0' * 64)]}):
                self.assertFalse(ops._core_row('uvr_inst')['can_install'])

    def test_standalone_pack_repairs_without_core_or_private_cache(self):
        good = self.root / 'component-only.zip'
        with zipfile.ZipFile(good, 'w') as archive:
            archive.writestr('VWA/' + self.item['file'], self.payload)
        contents = good.read_bytes()
        sha = hashlib.sha256(contents).hexdigest()
        pack = {'name': good.name, 'url': self.mirror, 'bytes': len(contents), 'sha256': sha,
                'mirrors': [{'id': 'modelscope', 'url': self.mirror}]}
        reg = self.root / 'components/runtime-features.json'
        inventory = ops._core_inventory_pin([self.item])
        legacy = {**pack, 'name': 'full-core.zip', 'bytes': len(contents) * 50}
        legacy_row = {'asset': legacy, 'component_pins': {'ffmpeg': inventory}}
        reg.write_text(json.dumps({
            'core_repair_packs': {'ffmpeg': {'asset': pack, 'inventory_sha256': inventory}},
            'core_repair_archive': legacy_row,
        }), encoding='utf8')

        def download(asset, cache, *args, **kwargs):
            self.assertEqual(asset['name'], good.name)
            self.assertTrue(asset['standalone_repair'])
            target = cache / asset['name']
            target.write_bytes(contents)
            return target

        with patch.object(ops, 'ROOT', self.root), \
                patch.dict(ops._CORE_FILES, {'ffmpeg': (self.item['file'],)}), \
                patch.object(ops, 'dependency_manifest', return_value={'entries': [self.item]}), \
                patch.object(ops.optional_components, 'download', side_effect=download) as mocked:
            row = ops._core_row('ffmpeg')
            self.assertTrue(row['can_install'])
            self.assertEqual(row['download_bytes'], len(contents))
            self.assertTrue(ops.install('ffmpeg', source='modelscope')['ready'])
            mocked.assert_called_once()
            self.assertEqual((self.root / self.item['file']).read_bytes(), self.payload)
            self.assertFalse(ops._core_row('ffmpeg')['can_install'])
            self.assertIsNone(ops._archive_item('ffmpeg', [dict(self.item, sha256='0' * 64)]))
            reg.write_text(json.dumps({'core_repair_archive': legacy_row}), encoding='utf8')
            self.assertFalse(ops._archive_item('ffmpeg', [self.item])['standalone_repair'])



if __name__ == '__main__':
    unittest.main()
