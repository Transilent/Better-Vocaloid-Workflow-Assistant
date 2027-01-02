"""Split installation, portable relocation and component ownership contracts."""
import ast
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / 'src'), str(REPO)]

from vwa import resolve_layout_roots
from vwa.app import vwa_paths as paths

LAYOUT = dict(schema=2, product='Transilent.VWA', mode='portable', app='app',
              components='components-data', data='data', jobs='jobs', maintenance='.vwa',
              launcher='VWA.exe', setup='VWA-Setup.exe')


def put(path, content='x'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return path


class SplitLayoutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=REPO / 'work', ignore_cleanup_errors=True)
        self.base = Path(self.enterContext(temp)).resolve()
        self.install = self.base / 'portable'
        self.marker = put(self.install / 'layout.json', json.dumps(LAYOUT))
        self.app = self.install / 'app'
        self.app.mkdir()
        self.comp = self.install / 'components-data'
        self.data = self.install / 'data'
        layout = resolve_layout_roots(self.app, {})
        self.enterContext(patch.multiple(paths, ROOT=self.app, DATA_ROOT=self.data,
                                         COMPONENTS_ROOT=self.comp, LAYOUT=layout,
                                         DEFAULT_JOBS_ROOT=layout.default_jobs_root,
                                         MAINTENANCE_ROOT=layout.maintenance_root))

    def test_user_jobs_and_pack_root_override(self):
        put(self.marker, json.dumps(dict(LAYOUT, mode='user')))
        env = {'VWA_INSTALL_ROOT': str(self.install), 'USERPROFILE': str(self.base / 'profile')}
        put(self.install / 'jobs/song/input.wav')
        self.assertEqual(resolve_layout_roots(env=env).default_jobs_root, self.install / 'jobs')
        declared = self.base / 'project-library'
        put(self.install / '.vwa/install.json', json.dumps({'effective_jobs_root': str(declared)}))
        self.assertEqual(resolve_layout_roots(env=env).default_jobs_root, declared)
        put(self.marker, json.dumps(LAYOUT))
        self.assertEqual(resolve_layout_roots(env=env).default_jobs_root, self.install / 'jobs')
        with self.assertRaises(ValueError):
            resolve_layout_roots(env={'VWA_INSTALL_ROOT': str(self.base)})

    def test_layout_relocation_and_precedence(self):
        for drive in ('USB-E', 'USB-F'):
            moved = self.base / drive
            shutil.copytree(self.install, moved)
            layout = resolve_layout_roots(moved, {})
            self.assertEqual(layout, resolve_layout_roots(moved / 'app', {}))
            self.assertEqual(layout.mode, 'split_portable')
            self.assertEqual(layout.install_root, moved)
            self.assertEqual(layout.app_root, moved / 'app')
            self.assertEqual(layout.components_root, moved / 'components-data')
            self.assertEqual(layout.data_root, moved / 'data')
            self.assertEqual(layout.default_jobs_root, moved / 'jobs')
            self.assertEqual(layout.maintenance_root, moved / '.vwa')
        put(self.marker, json.dumps(dict(LAYOUT, mode='user')))
        profile = self.base / 'profile'
        installed = resolve_layout_roots(self.app, {'USERPROFILE': str(profile)})
        self.assertEqual(installed.mode, 'split_installed')
        self.assertEqual(installed.default_jobs_root, profile / 'Documents/VWA/jobs')
        env = {'VWA_' + key.upper() + '_DIR': str(self.base / key) for key in ('components', 'jobs', 'data')}
        alternate = resolve_layout_roots(self.install, env)
        self.assertEqual(alternate.data_root, self.base / 'data')
        self.assertEqual(alternate.components_root, self.base / 'components')
        self.assertEqual(alternate.default_jobs_root, self.base / 'jobs')
        self.assertFalse(self.data.exists())

    def test_invalid_layout_fails_closed(self):
        for raw in ('{', 'null', '[]', '{}', json.dumps(dict(LAYOUT, product='wrong')),
                    json.dumps(dict(LAYOUT, schema='2')), json.dumps(dict(LAYOUT, mode='auto'))):
            put(self.marker, raw)
            with self.assertRaisesRegex(ValueError, 'layout.json'):
                resolve_layout_roots(self.app, {})
        for value in ('C:/out', 'C:out', '//host/share', '/out', '..', '../data', 'data:ads', 'app', '.vwa'):
            put(self.marker, json.dumps(dict(LAYOUT, data=value)))
            with self.assertRaises(ValueError):
                resolve_layout_roots(self.install, {})
        self.assertFalse(self.data.exists())

    def test_reparse_escape(self):
        # Wave U1 (I-3): User junctions for data/components-data/jobs are allowed,
        # while immutable code/maintenance roots (app / .vwa) still reject junctions/symlinks.
        outside = self.base / 'external'
        outside.mkdir()
        try:
            self.data.symlink_to(outside, target_is_directory=True)
        except OSError:
            if os.name != 'nt':
                raise
            subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(self.data), str(outside)],
                           check=True, capture_output=True)
        resolved = resolve_layout_roots(self.app, {})
        self.assertEqual(resolved.data_root, self.data)
        maint = self.install / '.vwa'
        outside_maint = self.base / 'external-maint'
        outside_maint.mkdir()
        try:
            maint.symlink_to(outside_maint, target_is_directory=True)
        except OSError:
            if os.name != 'nt':
                raise
            subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(maint), str(outside_maint)],
                           check=True, capture_output=True)
        with self.assertRaises(ValueError):
            resolve_layout_roots(self.app, {})

    def test_split_bootstrap_combinations(self):
        # Exercise the real source entry with a stand-in for the GUI event loop.
        source = self.app / 'src'
        (source / 'vwa/app').mkdir(parents=True)
        for name in ('launch.py', 'vwa/__init__.py', 'vwa/app/vwa_paths.py'):
            shutil.copyfile(REPO / 'src' / name, source / name)
        put(source / 'vwa/app/launch.py', """
from vwa import APP_ROOT, DATA_ROOT, COMPONENTS_ROOT, INSTALL_ROOT
from vwa.app.vwa_paths import app_resource, component_directory
import sys

def run():
    assert APP_ROOT == INSTALL_ROOT / 'app'
    assert DATA_ROOT == INSTALL_ROOT / 'data'
    assert COMPONENTS_ROOT == INSTALL_ROOT / 'components-data'
    assert sys.pycache_prefix == str(DATA_ROOT / 'cache/pycache')
    assert app_resource('dependencies/vocal2midi2/inference').is_dir()
    for key, flag in [('rmvpe', 1), ('kashi_g2p', 2), ('chinese', 4)]:
        assert component_directory(key, require_complete=False).is_dir() == bool(int(sys.argv[1]) & flag)
""")
        (self.app / 'dependencies/vocal2midi2/inference').mkdir(parents=True)
        put(self.app / 'components/runtime-features.json', json.dumps({
            'features': {'chinese': {'files': [{'file': 'weights', 'bytes': 1}]}}}))
        env = {k: v for k, v in os.environ.items() if not k.startswith(('VWA_', 'BVWA_', 'PYTHON'))}
        for mask in range(8):
            moved = self.base / f'packs-{mask}'
            shutil.copytree(self.install, moved)
            comp = moved / 'components-data'
            if mask & 1:
                put(comp / 'dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx')
            if mask & 2:
                for file in ('model.onnx', 'lexicon.txz'):
                    put(comp / 'dependencies/vocal2midi2/models/kashi-g2p-onnx' / file)
            if mask & 4:
                put(comp / 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml/weights')
            run = subprocess.run([sys.executable, '-B', str(moved / 'app/src/launch.py'), str(mask)],
                                 cwd=moved, env=env, capture_output=True, timeout=20)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertFalse((moved / 'app/cache').exists())

    def test_namespaces(self):
        for name, root in [('app', self.app), ('data', self.data), ('components', self.comp),
                           ('jobs', self.install / 'jobs')]:
            saved = '@' + name + '/sample'
            self.assertEqual(paths.saved_path(root / 'sample'), saved)
            self.assertEqual(paths.app_path(saved), root / 'sample')
            with self.assertRaises(ValueError):
                paths.app_path('@' + name + '/../data/config.json')
        self.assertEqual(paths.app_path('@/cache/a'), self.data / 'cache/a')
        self.assertEqual(paths.maintenance_path('log'), self.install / '.vwa/log')
        self.assertEqual(paths.jobs_path('song'), self.install / 'jobs/song')
        with self.assertRaises(ValueError):
            paths.app_resource('../data')

    def test_container_sentinel(self):
        forbidden = {'dependencies/vocal2midi2', 'dependencies/vocal2midi/experiments', 'dependencies/vocal2midi'}
        for module in (REPO / 'src/vwa').rglob('*.py'):
            for node in ast.walk(ast.parse(module.read_bytes())):
                if isinstance(node, ast.Call) and node.args and (
                        getattr(node.func, 'id', None) == 'resolve_component_path'
                        or getattr(node.func, 'attr', None) == 'resolve_component_path'):
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant):
                        self.assertNotIn(str(arg.value).replace('\\', '/').rstrip('/'), forbidden, str(module))

    def test_leaf_resolution_across_workers(self):
        from vwa.analysis import vocal_analyzer
        from vwa.app import runtime_deps, v2m_runtime, vwa_io
        from vwa.chorus import chorus_speech
        from vwa.formats import conversion_registry, midi_bridge, vocaloid_english, vpr_adapter
        from vwa.tuning import tuning_timeline

        code = self.app / 'dependencies/vocal2midi2'
        (code / 'inference').mkdir(parents=True)
        tifa = self.comp / 'dependencies/vocal2midi2/models/tifa-1.0-onnx'
        for name in chorus_speech.TIFA_FILES:
            put(tifa / name)
        self.assertEqual(paths.app_resource('dependencies/vocal2midi2'), code)
        self.assertEqual(paths.component_directory('tifa'), tifa)
        self.assertEqual(paths.component_file('tifa', 'model.onnx'), tifa / 'model.onnx')
        self.assertEqual(chorus_speech._alignment_files()[0], tifa)
        self.assertEqual(vocaloid_english.resolve_dictionary_path(), tifa / 'dictionaries/ds_cmudict-07b.txt')
        dictionary = put(code / 'resources/dictionaries/ds_cmudict-07b.txt')
        self.assertEqual(vocaloid_english.resolve_dictionary_path(), dictionary)
        kashi = code / 'models/kashi-g2p-onnx'
        put(kashi / 'model.onnx')
        put(kashi / 'lexicon.txz')
        put(self.comp / 'dependencies/vocal2midi2/models/kashi-g2p-onnx/model.onnx')
        self.assertEqual(midi_bridge._alignment_paths(), dict(tifa_model_path=str(tifa),
                                                              kashi_g2p_model_path=str(kashi)))
        converter = Mock()
        converter.return_value.analyze_lyric_text.return_value = (['a'], ['a'])
        with patch.dict(sys.modules, {'inference.LyricFA.tools.JaG2p': SimpleNamespace(JaG2p=converter)}), \
                patch.object(sys, 'path', sys.path.copy()):
            tuning_timeline.split_batch_lyrics('\u3042', mode='ja-kana')
            converter.assert_called_once_with(model_dir=str(kashi))
            self.assertIn(str(code), sys.path)
        pitch = put(self.app / 'dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx')
        with patch.object(vocal_analyzer, '_model_key', return_value='key') as key:
            vocal_analyzer._estimate({}, self.data, lambda: None, None)
            key.assert_called_once_with(pitch)
        track = SimpleNamespace(path='a', name='a', sha='x', rate=1, frames=1, offset=0, check_source=lambda: None)
        put(self.data / 'results.json', '[{}]')
        with patch('vwa.app.model_batch.model_batch', return_value=nullcontext(self.data)) as batch:
            chorus_speech.speech_batch([chorus_speech.SpeechClip(track, 0, 1, 'ja')], 'asr',
                                       self.data, lambda: None, None)
            spec = batch.call_args.args[1]
            self.assertEqual(spec['runtime'], str(code))
            self.assertEqual(spec['models']['kashi_g2p'], str(kashi))
        qwen = 'dependencies/vocal2midi/inference/qwen3asr_dml/bin'
        put(self.app / qwen / 'partial.dll')
        put(self.app / 'components/runtime-features.json', json.dumps({
            'features': {'chinese': {'runtime_files': [{'file': qwen + '/llama.dll', 'bytes': 1}]}}}))
        put(self.comp / qwen / 'llama.dll')
        self.assertEqual(v2m_runtime.qwen_bin(code), self.comp / qwen)
        (self.comp / 'dependencies/export').mkdir()
        with patch.dict(os.environ, {'VWA_EXPORT_RUNTIME': ''}):
            for base in (self.app, self.comp):
                folder = base / 'dependencies/export'
                for package in ('libresvip', 'pydantic', 'vwa_export_fixture'):
                    put(folder / package / '__init__.py', '')
                put(folder / 'libresvip/core/lyric_phoneme/chinese/vocaloid_xsampa.py',
                    "table = {'a': '" + base.name + "'}")
                self.assertEqual(runtime_deps.export_runtime_dir(self.app), folder)
                self.assertEqual(conversion_registry.export_runtime(self.app), folder)
                self.assertEqual(paths.component_directory('export_engine'), folder)
                self.assertEqual(vpr_adapter._score_phone_table(self.app, 'chinese', 'table'), {'a': base.name})
                with patch.dict(sys.modules):
                    vwa_io.bundled_export_module.cache_clear()
                    module = vwa_io.bundled_export_module(self.app, 'vwa_export_fixture')
                    self.assertEqual(Path(module.__file__).parent.parent, folder)
        vwa_io.bundled_export_module.cache_clear()

    def test_update_receipts_use_data_with_app_identity(self):
        from tools import update_apply
        from vwa.app import updater

        layout = resolve_layout_roots(self.install, {})
        put(self.app / 'src/vwa/__init__.py', '')
        plan = put(self.data / 'cache/updates/stage-test/plan.json',
                   json.dumps({'root': str(self.app), 'version': '9.9.9'}))
        with patch.object(update_apply, '_application_root', return_value=self.app), \
                patch('vwa.LAYOUT', layout), patch.object(updater, 'ROOT', self.app):
            self.assertEqual(update_apply._read_plan(plan)[0], self.app)
            updater._write_cache_json(self.app, 'last-notice.json', {'notes': 'test'})
            self.assertTrue((self.data / 'cache/updates/last-notice.json').is_file())
            self.assertFalse((self.app / 'cache').exists())
            with patch.object(update_apply, 'cleanup_stale_stages', return_value=0) as cleanup:
                updater.cleanup_stale_updates(self.app)
                cleanup.assert_called_once_with(self.data)

    def test_ort_runtime_survives_uninstall(self):
        from vwa.app import component_operations as ops
        from vwa.preparation import ort_webgpu_runtime as ort, roformer_onnx_component as onnx

        shared = self.comp / 'dependencies/runtimes/ort-webgpu'
        owner = self.comp / 'dependencies/optional/bs-roformer-onnx'
        duality = owner.parent / 'duality-kara2-onnx'
        with patch.multiple(ort, RUNTIME_ROOT=shared, COMPONENTS_ROOT=self.comp,
                            MANIFEST=REPO / 'components/roformer-onnx.json'), \
                patch.multiple(onnx, COMPONENT=owner, DUALITY_COMPONENT=duality), patch.object(ops, 'ROOT', self.app):
            legacy = owner / 'current-fp16'
            for name in ort.REQUIRED_FILES:
                put(legacy / name)
                put(shared / 'current' / name)
            self.assertEqual(ort.packages_dir(), legacy / 'packages')
            put(shared / 'current/installed.json', json.dumps({
                'wheel_sha256': ort.wheel_spec()['sha256'],
                'critical_files': [{'file': f, 'bytes': 1} for f in ort.REQUIRED_FILES]}))
            expected = shared / 'current/packages'
            put(duality / 'current/model.onnx')
            spec = json.loads((REPO / 'components/roformer-onnx.json').read_text(encoding='utf-8'))
            manifest = put(self.app / 'components/roformer-onnx.json', json.dumps(spec))
            with patch.object(onnx, 'MANIFEST', manifest):
                for precision in onnx.PRECISIONS:
                    directory = owner / ('current-' + precision)
                    for item in (spec['weights'][precision], spec['config']):
                        with put(directory / item['name']).open('wb') as stream:
                            stream.truncate(item['bytes'])
                    put(directory / 'installed.json', json.dumps({
                        'manifest_sha256': onnx.file_hash(manifest), 'precision': precision,
                        'critical_files': [], 'shared_runtime': True}))
                    self.assertTrue(onnx.status(precision=precision)['ready'])
                ops.uninstall('roformer_onnx', precision='fp16')
                self.assertEqual(ort.packages_dir(), expected)
                ops.uninstall('duality_kara2')
                self.assertTrue(onnx.status(precision='fp16_10s')['ready'])
                self.assertEqual(ort.packages_dir(), expected)


class PackagingTests(unittest.TestCase):
    def test_pack_ownership(self):
        from tools import build_portable as portable
        from tools.build_core_repair_packs import repair_items, repair_pin

        policy = json.loads((REPO / 'packaging/pack-policy.json').read_text(encoding='utf-8'))
        registry = json.loads((REPO / 'components/runtime-features.json').read_text(encoding='utf-8'))
        entries = json.loads((REPO / 'dependencies/manifest.json').read_text(encoding='utf-8'))['entries']
        inventory = portable.pack_policy_inventory()
        names = [name for files in inventory.values() for name in files]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), {row['file'] for row in entries} | set(portable.package_sources())
                         | {portable.CORE_DICTIONARY})
        sources, pure, omitted = portable.package_selection('pure_core')
        self.assertEqual(set(sources) | set(pure), set(inventory['core']))
        self.assertTrue(portable.WORLD_RUNTIME_FILES <= pure.keys())
        self.assertEqual(pure[portable.CORE_DICTIONARY]['sha256'],
                         next(row['sha256'] for row in omitted if row['file'] == portable.DICTIONARY_INPUT))
        self.assertFalse(any(portable.model_group(name) for name in pure))
        for key, pack in registry['core_repair_packs'].items():
            items = repair_items(key, entries)
            self.assertEqual(repair_pin(key, items), pack['inventory_sha256'], key)
        policy['packs']['pack_optional']['components'].append('game')
        with self.assertRaises(ValueError):
            portable.pack_policy_inventory(policy=policy)
        with self.assertRaises(ValueError):
            portable.pack_policy_inventory(['unregistered.bin'])

    def test_runtime_evidence(self):
        from tools import audit_runtime_closure as closure

        self.assertEqual(closure.python_imports(
            'import sklearn.utils, joblib\nfrom win32crypt import CryptProtectData\n'
            'from . import local\nimportlib.import_module("pyworld")'),
            {'sklearn', 'joblib', 'win32crypt', 'pyworld'})
        normal = 'Entry d 0000000000000000 00000000 Delay Import Directory\nDLL Name: Qt6OpenGL.dll'
        self.assertEqual(closure.parse_objdump(normal)['imports'], ['Qt6OpenGL.dll'])
        with self.assertRaises(ValueError):
            closure.parse_objdump(normal.replace('00000000 Delay', '00000020 Delay'))
        directory = [SimpleNamespace(Size=1)] * 14
        fake = Mock(OPTIONAL_HEADER=SimpleNamespace(DATA_DIRECTORY=directory),
                    DIRECTORY_ENTRY_IMPORT=[SimpleNamespace(dll=b'Qt6Network.dll')],
                    DIRECTORY_ENTRY_DELAY_IMPORT=[SimpleNamespace(dll=b'delay.dll')])
        with patch.dict(sys.modules, {'pefile': SimpleNamespace(PE=lambda *a, **kw: nullcontext(fake))}):
            self.assertEqual(closure.pe_imports('fixture.pyd'),
                             {'imports': ['Qt6Network.dll'], 'delay_imports': ['delay.dll']})


if __name__ == '__main__':
    unittest.main()
