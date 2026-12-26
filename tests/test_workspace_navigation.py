"""Workspace navigation regression tests."""
from __future__ import annotations

import unittest
from pathlib import Path
import tempfile

APP = Path(__file__).resolve().parents[1]
from test_architecture_guards import assert_no_qt_loaded
from vwa.state.workspace_controller import WorkspaceController


class WorkspaceControllerTests(unittest.TestCase):
    def test_cross_page_ownership_and_operation_identity(self):
        controller = WorkspaceController({'roformer': 'mirror', 'expression': 'modelscope'})
        rows = [
            {'id': 'builtin', 'title': 'Karaoke 2', 'summary': '', 'status_text': '已就绪',
             'status': 'ready', 'model': 'dual', 'can_use': True, 'can_install': False, 'can_verify': False},
            {'id': 'roformer', 'title': 'BS-RoFormer', 'summary': '', 'status_text': '已就绪',
             'status': 'ready', 'health': {'ready_runtime': 'cpu'},
             'model': 'roformer', 'can_use': True, 'can_install': True, 'can_verify': True,
             'download_sources': [('自动', 'auto'), ('直连', 'direct'), ('魔搭', 'modelscope')]},
            {'id': 'expression', 'title': 'WORLD', 'summary': '', 'status_text': '未安装',
             'status': 'missing', 'can_use': False, 'can_install': True, 'can_verify': False,
             'download_sources': [('自动', 'auto'), ('直连', 'direct'), ('清华', 'pypi-tuna')]},
        ]
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as folder:
            music = Path(folder) / '素材 example.wav'
            music.write_bytes(b'test source')
            assert controller.set_music(str(music))
            assert controller.set_preparation_field('expression_tier', 'full_reference')
            draft = controller.draft
            assert controller.navigate('components') and controller.draft == draft
            assert controller.set_catalog('cpu', rows)
            assert 'expression' in controller.component_plan['missingIds']
            assert not controller.source_options and controller.source == 'auto'
            assert controller.select('expression') and controller.source == 'auto'
            assert not controller.set_download_source('modelscope')
            saved = []
            assert controller.set_download_source('pypi-tuna', save=saved.append)
            assert saved == [{'roformer': 'mirror', 'expression': 'pypi-tuna'}]
            assert controller.set_query('roformer')
            assert controller.select('roformer')
            assert controller.source == 'modelscope'
            assert controller.use_component()
            assert controller.route == 'processing'
            assert controller.draft.music_path == str(music)
            assert controller.draft.separator_model == 'roformer'
            assert controller.draft.roformer_device == 'cpu'
            assert controller.draft.revision == draft.revision + 1
            assert controller.navigate('components')
            assert controller.query == 'roformer' and controller.selected_id == 'roformer'
            assert controller.set_runtime('cuda')
            assert not controller.use_component()
            assert controller.begin('install') is None
            assert not controller.set_catalog('cpu', rows)
            assert controller.set_catalog('cuda', rows)
            assert controller.set_download_source('direct')
            install = controller.begin('install', force=True)
            assert (install.component_id, install.runtime, install.source, install.force) == ('roformer', 'cuda', 'direct', True)
            assert not controller.set_runtime('cpu')
            assert controller.return_to_preparation()
            assert controller.active == install
            assert controller.progress(install.operation_id, 1, 3, '下载')
            assert controller.cancel()
            assert controller.progress(install.operation_id, 2, 3, '迟到的进度')
            assert controller.operation['state'] == 'cancelling'
            assert '取消' in controller.operation['message']
            assert not controller.complete('old-id', 'succeeded', '旧操作')
            assert controller.complete(install.operation_id, 'cancelled', '已取消')
            assert controller.active is None and controller.draft.music_path == str(music)
            assert controller.navigate('components')
            retry = controller.begin('verify')
            assert retry.operation_id != install.operation_id
            assert not controller.progress(install.operation_id, 3, 3, '旧操作')
            assert not controller.complete(install.operation_id, 'succeeded', '旧操作')
            assert controller.complete(retry.operation_id, 'succeeded', '校验通过')

            # Browsing a different install target cannot change what the draft needs.
            controller.draft = controller.draft.edit('recognize_lyrics', False)
            cpu_on_cuda_tab = {**rows[1], 'status': 'missing', 'can_use': False}
            assert controller.set_catalog('cuda', [rows[0], cpu_on_cuda_tab])
            assert controller.component_plan['missingIds'] == []
            assert not controller.use_builtin_component()
            controller.draft = controller.draft.edit('roformer_device', 'cuda').edit('lyrics', '保留歌词')
            assert controller.component_plan['missingIds'] == ['roformer']
            assert controller.query == 'roformer'
            assert controller.use_builtin_component() and controller.route == 'processing'
            assert controller.draft.music_path == str(music)
            assert controller.draft_view['lyrics'] == '保留歌词'
            assert controller.draft_view['separator_model'] == 'dual'
        assert_no_qt_loaded()
        print('PASS: draft and selection across navigation, frozen commands, cancel, retry and stale event rejection')


from vwa.state import workspace_routes


class WorkspaceRoutesTests(unittest.TestCase):
    def test_stable_routes_without_qt(self):
        assert_no_qt_loaded()

        expected = {
            'processing': (0, None, None),
            'components': (1, None, None),
            'results': (2, None, None),
            'publishing': (3, None, None),
            'updates': (4, None, None),
            'workflow': (5, 'processing', None),
            'storage': (6, 'updates', None),
            'subtitles': (7, 'processing', 'subtitles'),
            'video_mixdown': (8, None, None),
            'tuning': (9, None, None),
            'audio_mixdown': (10, None, None),
            'tuning_workshop': (11, 'tuning', None),
            'chorus': (12, None, None),
            'project_convert': (13, None, None),
        }
        actual = {
            spec.page_id: (spec.legacy_index, spec.target, spec.focus_step)
            for spec in workspace_routes.PAGE_SPECS
        }
        assert actual == expected
        assert [spec.legacy_index for spec in workspace_routes.PAGE_SPECS] == list(range(14))
        orders = [spec.sidebar_order for spec in workspace_routes.PAGE_SPECS
                  if spec.sidebar_order is not None]
        assert len(orders) == len(set(orders))
        sidebar = sorted((spec for spec in workspace_routes.PAGE_SPECS if spec.sidebar_order is not None),
                         key=lambda spec: spec.sidebar_order)
        assert [spec.page_id for spec in sidebar][1:3] == ['tuning', 'chorus']
        for spec in workspace_routes.PAGE_SPECS:
            if spec.target:
                destination = next(item for item in workspace_routes.PAGE_SPECS
                                   if item.page_id == spec.target)
                assert destination.target is None
        print('PASS: route registry is Qt-free and stable IDs, indices and alias targets are verified')


if __name__ == '__main__':
    unittest.main()
