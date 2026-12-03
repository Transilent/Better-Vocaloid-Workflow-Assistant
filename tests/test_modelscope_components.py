import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from vwa.app import component_operations as ops
from vwa.preparation import download_sources as routes


class ModelScopeComponentsTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=ROOT / 'work')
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


if __name__ == '__main__':
    unittest.main()
