"""Unit tests for Track D3a declarative dispatch registries and modular helper exports."""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

_HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None


class ChorusAgentOpsDispatchTests(unittest.TestCase):
    def test_declarative_op_and_mutation_registries_complete(self):
        from vwa.chorus import chorus_agent_handlers, chorus_agent_ops

        expected_ops = {
            'get_changes', 'init', 'undo', 'checkpoint', 'list_checkpoints', 'restore',
            'status', 'scan_recordings', 'detect_artifacts', 'measure_rendered', 'find_takes',
            'inspect_window', 'diff_report', 'find_issues', 'report_accuracy',
            'render_clip', 'render_ab_matrix', 'export_stems', 'batch',
        }
        expected_mutations = {
            'select_take', 'repair_region', 'protect_region', 'nudge_pitch',
            'add_track', 'update_track', 'import_score', 'set_lane_binding',
            'set_pitch_engine', 'split_note', 'merge_notes', 'shift_notes',
            'set_note_target', 'snap_notes', 'reset_notes', 'lock_original',
            'set_pitch_curve', 'set_timing_edit', 'set_gain_curve', 'clear_region',
            'level_phrases', 'transpose_region', 'harmony_region', 'auto_tune_region',
        }
        self.assertEqual(set(chorus_agent_ops._OP_HANDLERS), expected_ops)
        self.assertEqual(set(chorus_agent_ops._MUTATION_HANDLERS), expected_mutations)
        self.assertTrue(set(chorus_agent_handlers.PROJECT_OP_HANDLERS).issubset(expected_ops))
        for name, fn in chorus_agent_ops._OP_HANDLERS.items():
            self.assertTrue(callable(fn), f'_OP_HANDLERS[{name!r}] is not callable')
        for name, fn in chorus_agent_ops._MUTATION_HANDLERS.items():
            self.assertTrue(callable(fn), f'_MUTATION_HANDLERS[{name!r}] is not callable')

    def test_apply_mutation_rejects_unknown_action_and_preserves_exports(self):
        from vwa.chorus import chorus_agent_ops
        from vwa.chorus.chorus_project import ChorusProject

        project = ChorusProject.fresh('test-dispatch')
        with self.assertRaisesRegex(ValueError, '不支持的操作'):
            chorus_agent_ops._apply_mutation(project, 'nonexistent_op', {}, {})

        for sym in (
            'dispatch_op', 'infer_pitch', '_extract_curve', '_apply_mutation',
            '_dispatch_op_unlocked', '_resolve_track', '_resolve_tracks',
            '_track_summary', '_project_status', '_note_err_stats',
            '_validate_track_gain_keys', '_is_harmonized_note', '_safe_label',
            '_audition_path', '_quick_note_rms_db', '_inferred_scale_set',
        ):
            self.assertTrue(hasattr(chorus_agent_ops, sym), f'Missing export {sym}')

    def test_dispatch_and_mutation_functions_are_concise(self):
        path = SRC / 'vwa' / 'chorus' / 'chorus_agent_ops.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        fns = {node.name: node.end_lineno - node.lineno + 1
               for node in tree.body if isinstance(node, ast.FunctionDef)}
        self.assertLessEqual(fns['_apply_mutation'], 20)
        self.assertLessEqual(fns['_dispatch_op_unlocked'], 40)


class ProjectConvertWorkerDispatchTests(unittest.TestCase):
    def test_source_loaders_registry_and_backward_exports(self):
        from vwa.formats import project_convert_stages as stages
        from vwa.formats import project_convert_worker as worker

        expected_routes = {'vpr', 'mid', 'svip3', 'ccs', 'ustx', 'musicxml', 'vprx'}
        self.assertEqual(set(stages.SOURCE_LOAD_HANDLERS), expected_routes)
        self.assertIs(worker._SOURCE_LOADERS, stages.SOURCE_LOAD_HANDLERS)

        for sym in (
            '_bootstrap_libresvip', '_get_converter', '_MidiConverter', '_VprConverter',
            '_VprxConverter', '_VsqxConverter', '_LegacySvipConverter',
            '_load_svip3', '_load_ccs', '_load_ustx_source', '_load_with_converter',
            '_load_high_fidelity_project', '_normalize_project_pitch', '_strip_project_pitch',
            '_build_input_options', '_build_output_options', '_duration_from_project',
            '_verify_legacy_svip_channels', '_verify_vocaloid_timing',
            '_verify_checked_output_timing', '_ustx_written_timing', '_ccs_instrumentals',
            '_dump_acep2', '_dump_and_verify_one', '_convert_acep_to_ufdata_native',
            '_write_ustx_expressions', '_handle_inspect', '_handle_convert', '_run_conversion',
            'main',
        ):
            self.assertTrue(hasattr(worker, sym), f'Missing export {sym}')

    def test_load_conversion_source_precedence(self):
        from vwa.formats import project_convert_stages as stages

        sentinel_proj = SimpleNamespace(tag='default')
        hf_proj = SimpleNamespace(tag='hf')
        ctx_default = stages.SourceLoadContext(
            source_path=Path('dummy.svp'),
            source_format='svp',
            target_format='ustx',
            target_spec=SimpleNamespace(supports_pitch=True, supports_instrumental=True),
            options={'pitch_mode': 'strip', 'include_instrumental': False},
            payload={},
            selected_vocal_indices={0},
            audio_dir=None,
            use_hf=False,
            load_with_converter=Mock(return_value=sentinel_proj),
            load_ustx_source=Mock(),
        )
        with patch.object(stages, '_get_converter', return_value=object()):
            res_default = stages.load_conversion_source(ctx_default)
        self.assertIs(res_default.project, sentinel_proj)
        self.assertEqual(res_default.reader_engine, 'libresvip')

        ctx_hf = stages.SourceLoadContext(**{**ctx_default.__dict__, 'use_hf': True})
        with patch.object(stages, '_load_high_fidelity_project', return_value=hf_proj):
            res_hf = stages.load_conversion_source(ctx_hf)
        self.assertIs(res_hf.project, hf_proj)
        self.assertEqual(res_hf.reader_engine, 'vwa_high_fidelity')


class QuickSupportHelpersTests(unittest.TestCase):
    def test_audio_probe_enforces_epoch_seek_and_full_write_verification(self):
        from vwa.ui.quick_support_audio import run_audio_output_probe

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            fake_dll = Path(tmp) / 'vwa_native_output.dll'
            fake_dll.write_bytes(b'stub')

            stop = Mock()
            stop.is_set.return_value = False
            stop.wait.return_value = False

            good_out = Mock()
            good_out.write.return_value = 24000
            with patch('vwa.mixdown.audio_device_recovery.make_wasapi_output') as factory:
                factory.return_value.__enter__.return_value = good_out
                run_audio_output_probe(stop, resolve_path=lambda _rel: fake_dll)
            good_out.seek.assert_called_once_with(0, epoch=1)
            good_out.mark_end.assert_called_once_with(24000, epoch=1)
            good_out.set_playing.assert_called_once_with()
            good_out.raise_if_device_failed.assert_called_once_with()

            partial_out = Mock()
            partial_out.write.return_value = 321
            with patch('vwa.mixdown.audio_device_recovery.make_wasapi_output') as factory:
                factory.return_value.__enter__.return_value = partial_out
                with self.assertRaisesRegex(RuntimeError, '321.*24000'):
                    run_audio_output_probe(stop, resolve_path=lambda _rel: fake_dll)
            partial_out.mark_end.assert_not_called()
            partial_out.set_playing.assert_not_called()

    def test_updates_and_audio_pure_helpers(self):
        from vwa.ui.quick_support_audio import operation_label
        from vwa.ui.quick_support_updates import can_start_silent_download

        self.assertEqual(operation_label('tuning-apply'), '调音')
        self.assertEqual(operation_label('update-download'), '更新下载')

        self.assertTrue(can_start_silent_download(
            silent_lane_kind='',
            worker_kind='',
            update_plan=None,
            installed_quick=True,
            release={'available': True, 'update': {'version': '4.4.0'}},
            auto_download=True,
        ))
        self.assertFalse(can_start_silent_download(
            silent_lane_kind='',
            worker_kind='',
            update_plan=None,
            installed_quick=True,
            release={'available': True, 'update': {'version': '4.4.0'}},
            auto_download=False,
            force=False,
        ))

    @unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 required')
    def test_quick_support_exports_slots_and_presets_mixin(self):
        from vwa.ui import quick_support
        from vwa.ui.quick_support_presets import (
            build_storage_cleaned_update,
            build_storage_scanned_update,
            dedupe_storage_paths,
            format_preset_finished_message,
            preset_error_parts,
        )

        self.assertEqual(dedupe_storage_paths([' a ', 'b', 'a', '', 'b ']), ['a', 'b'])

        scanned = build_storage_scanned_update(
            {'rows': [{'protected': 'in-use'}, {'protected': ''}], 'free': 1024, 'free_label': '1 KB'},
            generation=2,
        )
        self.assertEqual(scanned['generation'], 3)
        self.assertTrue(scanned['scanned'])
        self.assertIn('2 项', scanned['message'])

        cleaned = build_storage_cleaned_update({'freed': 2048, 'skipped_locked': 1}, generation=3)
        self.assertEqual(cleaned['generation'], 4)
        self.assertIn('已跳过 1 项', cleaned['message'])

        err = ValueError('conflict')
        err.code = 'preset_version_conflict'
        code, text = preset_error_parts(err)
        self.assertEqual(code, 'preset_version_conflict')
        self.assertIn('同一 ID 与版本已有不同内容', text)

        self.assertIn('已复制为本机预设：Demo', format_preset_finished_message('copy', 'ok', {}, {'name': 'Demo'}))

        for sym in (
            'QuickSupport', '_new_preset_library', '_preset_preview', '_scan_storage',
            '_operation_label', '_view_busy', '_existing_directory', 'resolve_component_path',
        ):
            self.assertTrue(hasattr(quick_support, sym), f'Missing quick_support export {sym}')
        for method in (
            'testAudioOutput', 'testConnection', 'checkForUpdates', 'downloadUpdate',
            'applyUpdate', 'cancelUpdate', 'startFullMigration', 'refreshStorage',
            'cleanStorage', 'refreshPresetLibrary', 'inspectPreset', 'copyDiagnosticsWhenReady',
            'exportDiagnosticsBundle',
        ):
            self.assertTrue(hasattr(quick_support.QuickSupport, method), f'Missing QuickSupport.{method}')


if __name__ == '__main__':
    unittest.main()
