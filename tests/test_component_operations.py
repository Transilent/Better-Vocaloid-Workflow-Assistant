"""Pure, isolated contracts for the shared component operation layer."""
import unittest
from collections import Counter
from pathlib import Path
import json
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]

from vwa.app import component_operations as operations


class ComponentOperationsTests(unittest.TestCase):
    def test_catalog_status_and_operation_permissions(self):
        BASE_MANIFEST = {
            'weights': [{'bytes': 100}],
            'shared_wheels': [{'bytes': 20}],
            'torch_wheels': {'cpu': {'bytes': 30}, 'cuda': {'bytes': 300}},
            'install_bytes': {'cpu': 200, 'cuda': 2000},
        }
        CHINESE_MANIFEST = json.loads((APP / 'components/runtime-features.json').read_text(encoding='utf-8'))['features']['chinese']
        READY = {
            'ready': True,
            'runtime': 'cuda',
            'verification': {'level': 'metadata', 'content_verified': False,
                             'sha256_checked': False, 'state': 'metadata_ready'},
        }
        CORE = {'core': {'ready': True, 'state': 'ready', 'bytes': 40,
                         'installed_bytes': 40}}
        PASSED = {'state': 'passed', 'errors': [], 'mode': 'startup'}
        CHINESE_PARTIAL = {
            'ready': False, 'state': 'partial', 'bytes': 1000,
            'complete_bytes': 250, 'complete_files': 1, 'files': 4,
            'partial_bytes': 125, 'installed': False,
        }
        EXPRESSION_MISSING = {'ready': False, 'bytes': 0, 'version': '0.3.5'}


        def catalog(runtime='cuda', *, core=CORE, check_result=PASSED,
                    roformer=None, chinese=CHINESE_PARTIAL,
                    expression=EXPRESSION_MISSING, manifest=BASE_MANIFEST,
                    roformer_root=Path('missing-roformer'),
                    expression_root=Path('missing-expression')):
            roformer = READY if roformer is None else roformer
            sample = operations._core_row
            model_ready = operations._row('builtin', 'ready', detail='Fixture', can_verify=True,
                                          installed=40, required=40)
            core_files = {'items': [{'file': 'fixture.bin', 'bytes': 40}], 'errors': [], 'installed': 40}
            with patch.object(operations, '_core_report', return_value=core_files), \
                 patch.object(operations, '_core_row', side_effect=lambda key, check=None:
                              model_ready.copy() if key == 'builtin' else sample(key, check)), \
                 patch.object(operations.dependency_profiles, 'status', return_value=core), \
                 patch.object(operations.check_dependencies, 'check', return_value=check_result), \
                 patch.object(operations.optional_components, 'status', return_value=roformer), \
                 patch.object(operations.optional_components, 'manifest', return_value=manifest), \
                 patch.object(operations.optional_components, 'COMPONENT', roformer_root), \
                 patch.object(operations.feature_components, 'status', return_value=chinese), \
                 patch.object(operations.feature_components, 'specification', return_value=CHINESE_MANIFEST), \
                 patch.object(operations.expression_component, 'status', return_value=expression), \
                 patch.object(operations.expression_component, 'SPEC', {'bytes': 70}), \
                 patch.object(operations.expression_component, 'COMPONENT', expression_root), \
                 patch.object(operations.jizura_studio, 'jizura_status', return_value={
                     'id': 'jizura_pv', 'ready': False, 'version': '', 'expected_version': '0.14.0',
                     'install_dir': 'missing-jizura/current', 'download_bytes': 3326084, 'installed_bytes': 0,
                     'missing': ['zh-hans.html'],
                 }), \
                 patch.object(operations.jizura_studio, 'COMPONENT', Path('missing-jizura')), \
                 patch.object(operations.pv_optional_components, 'status', side_effect=lambda cid, root=None: {
                     'id': cid, 'ready': False, 'version': '',
                     'expected_version': operations.pv_optional_components.spec_for(cid)['version'],
                     'install_dir': f'missing-{cid}/current',
                     'download_bytes': operations.pv_optional_components.spec_for(cid)['bytes'],
                     'installed_bytes': 0, 'missing': ['missing'],
                 }), \
                 patch.object(operations.pv_optional_components, 'component_root',
                              side_effect=lambda cid, root=None: Path(f'missing-{cid}')), \
                 patch.object(operations.pv_optional_components, 'JIANYING_COMPONENT', Path('missing-pv_jianying')), \
                 patch.object(operations.pv_optional_components, 'MIDIVISUALIZER_COMPONENT', Path('missing-pv_midivisualizer')):
                return operations.catalog(runtime)


        rows = catalog('cuda')
        assert [row['id'] for row in rows] == list(operations.COMPONENT_IDS)
        assert all(tuple(row) == operations.ROW_KEYS for row in rows)
        assert all(set(row) == set(operations.ROW_KEYS) for row in rows)
        assert all(row['status'] in operations.STATUSES for row in rows)
        assert Counter(row['category'] for row in rows) == {'separation': 5, 'lyrics': 3, 'analysis': 5, 'delivery': 3, 'runtime': 2}
        assert all(row['category_label'] == operations._CATEGORIES[row['category']] for row in rows)
        assert {row['id'] for row in rows if row['managed_kind'] == 'builtin_core'} == operations.CORE_COMPONENT_IDS
        for row in rows:
            if row['managed_kind'] == 'builtin_core':
                assert row['required_bytes'] > 0 and not row['can_remove']
                if row['id'] == 'expression':
                    assert row['can_install']
                else:
                    assert row['can_verify'] and not row['can_install']
                try:
                    operations.uninstall(row['id'])
                except ValueError as exc:
                    assert '内置核心' in str(exc)
                else:
                    raise AssertionError(f"Core component was accepted for removal: {row['id']}")
        by_id = {row['id']: row for row in rows}
        assert by_id['builtin']['status'] == 'ready' and by_id['builtin']['can_use']
        assert by_id['builtin']['download_bytes'] == 0
        assert by_id['builtin']['required_bytes'] == 40
        assert by_id['roformer']['status'] == 'ready' and by_id['roformer']['can_use']
        assert by_id['roformer']['download_bytes'] == 420
        assert by_id['roformer']['installed_bytes'] == 2000
        assert by_id['roformer']['required_bytes'] == 2420 + 512 * 1024**2
        assert by_id['chinese']['status'] == 'partial'
        assert by_id['chinese']['installed_bytes'] == 250
        assert by_id['chinese']['can_verify']
        assert by_id['expression']['status'] == 'missing'
        assert by_id['jizura_pv']['status'] == 'missing' and by_id['jizura_pv']['can_install']
        assert by_id['pv_jianying']['status'] == 'missing' and by_id['pv_jianying']['can_install']
        assert by_id['pv_midivisualizer']['status'] == 'missing' and by_id['pv_midivisualizer']['can_install']

        world = operations.expression_component
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            root = Path(temporary) / 'legacy-world'
            module = SimpleNamespace(__file__=str(Path(temporary) / 'site-packages/pyworld/__init__.py'),
                                     __version__='0.3.5')
            with patch.object(world, 'COMPONENT', root), patch.object(world.importlib, 'import_module', return_value=module), \
                    patch.object(world.importlib.util, 'find_spec', return_value=SimpleNamespace(origin=module.__file__)):
                state = world.status()
                assert state['ready'] and state['source'] == 'bundled' and world.verify() and world.load() is module
                rows = catalog(expression=state, expression_root=root)
                row = next(row for row in rows if row['id'] == 'expression')
                assert row['managed_kind'] == 'builtin_core' and not row['can_remove']
            package = root / 'current/packages/pyworld/__init__.py'
            package.parent.mkdir(parents=True)
            package.write_text('# Verified fixture', encoding='utf-8')
            (root / 'current/installed.json').write_text(json.dumps({
                'wheel_sha256': world.SPEC['sha256'],
                'files': [{'file': 'packages/pyworld/__init__.py', 'bytes': package.stat().st_size,
                           'sha256': world.file_hash(package)}],
            }), encoding='utf-8')
            with patch.object(world, 'COMPONENT', root), patch.object(world.sys, 'path', world.sys.path[:]), \
                    patch.object(world.importlib, 'import_module', return_value=module):
                state = world.status()
                assert state['ready'] and state['source'] == 'installed' and world.verify() and world.load() is module
                rows = catalog(expression=state, expression_root=root)
                assert not next(row for row in rows if row['id'] == 'expression')['can_remove']
            package.write_bytes(b'changed')
            with patch.object(world.importlib, 'import_module', side_effect=ImportError), \
                    patch.object(world.importlib.util, 'find_spec', return_value=None):
                assert world.status(root)['source'] == 'missing' and not world.verify(root)


        # Basic dependencies are checked by both the project tools and manifest scan.
        failed_core = {'core': {'ready': False, 'state': 'missing', 'bytes': 40,
                                'installed_bytes': 0}}
        builtin_missing = catalog(check_result={'state': 'failed', 'errors': []},
                                  core=failed_core)[0]
        assert builtin_missing['status'] == 'ready' and not builtin_missing['can_use']
        # The catalogue reports Karaoke 2 files separately from fallback availability.
        from vwa.state.workspace_controller import WorkspaceController
        workspace = WorkspaceController(initial_runtime='cuda')
        workspace.set_catalog('cuda', [builtin_missing])
        assert not workspace.component_plan['builtinReady']

        # The installed CPU runtime must not make the selected CUDA target look usable.
        cpu_ready = dict(READY, runtime='cpu')
        roformer_cpu = catalog('cuda', roformer=cpu_ready)[1]
        assert roformer_cpu['status'] == 'missing'
        assert roformer_cpu['status_text'] == '已装 CPU · CUDA 未装'
        assert roformer_cpu['health']['ready_runtime'] == 'cpu'
        assert roformer_cpu['installed_bytes'] == 0
        assert roformer_cpu['can_install'] and not roformer_cpu['can_verify']
        assert not roformer_cpu['can_use'] and 'CPU' in roformer_cpu['detail']

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            install_root = root / 'some-volume' / 'dependencies' / 'optional'
            install_root.parents[1].mkdir()
            with patch.object(operations.shutil, 'disk_usage', return_value=SimpleNamespace(free=0)) as disk:
                row = catalog(roformer_root=install_root)[1]
                assert row['health']['volume'] == {'path': str(install_root), 'free_bytes': 0}
                assert any(call.args == (install_root.parents[1],) for call in disk.call_args_list)
            with patch.object(operations.shutil, 'disk_usage', side_effect=PermissionError):
                assert catalog(roformer_root=install_root)[1]['health']['volume']['free_bytes'] is None

        summary = operations.verification_summary({'verified': True, 'state': 'verified',
                                                  'progress': {'sha256_checked': 3, 'files_expected': 3}})
        assert summary['checked'] == summary['expected'] == 3

        # Dispatch preserves the existing service call shapes and callbacks.
        progress = lambda done, total, text: None
        cancel = lambda: False
        sentinel = object()
        with patch.object(operations.optional_components, 'install', return_value=sentinel) as install:
            assert operations.install('roformer', runtime='cuda', source='mirror',
                                      progress=progress, check=cancel, force=True) is sentinel
            install.assert_called_once_with('cuda', progress, cancel, force=True, source='mirror')
        with patch.object(operations.feature_components, 'install', return_value=sentinel) as install:
            assert operations.install('chinese', source='direct', progress=progress,
                                      check=cancel, force=True) is sentinel
            install.assert_called_once_with('chinese', progress, cancel, source='direct')
        with patch.object(operations.expression_component, 'install', return_value=sentinel) as install:
            assert operations.install('expression', source='auto', progress=progress,
                                      check=cancel) is sentinel
            install.assert_called_once_with(progress, cancel, source='auto')

        report = {'verified': True, 'state': 'verified'}
        with patch.object(operations.optional_components, 'full_verify', return_value=report) as verify:
            assert operations.verify('roformer', progress=progress, check=cancel) is report
            verify.assert_called_once_with(progress=progress, check=cancel)
        with patch.object(operations.feature_components, 'verify', return_value=report) as verify:
            assert operations.verify('chinese', progress=progress, check=cancel) is report
            verify.assert_called_once_with('chinese', progress=progress, check=cancel)
        with patch.object(operations.expression_component, 'verify', return_value=True):
            world = operations.verify('expression')
        assert world['verified'] is True and world['state'] == 'verified'
        assert 'SHA-256' in world['scope'] and '不加载扩展' in world['scope']

        print('PASS: shared component catalog, runtime isolation, dispatch and verification contracts')


if __name__ == '__main__':
    unittest.main()
