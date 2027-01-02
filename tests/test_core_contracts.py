"""L0 tests for typed core boundary contracts, SSOT suffix registries, and Pyright config."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' if (ROOT / 'src').is_dir() else ROOT
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vwa.app import capability_inventory, capability_registry, contracts, operation_diagnostics
from vwa.formats import (
    acep_adapter,
    conversion_registry,
    host_capabilities,
    score_contract,
    svp_adapter,
    ustx_adapter,
    vsqx_adapter,
)
from vwa.preparation import separation_registry, separator_registry
from vwa.state import project_state, task_contract, ui_state


class CoreContractsTests(unittest.TestCase):
    def test_contracts_module_is_pure_leaf_and_concise(self):
        path = SRC / 'vwa' / 'app' / 'contracts.py'
        text = path.read_text(encoding='utf-8')
        self.assertLessEqual(len(text.splitlines()), 350)

        tree = ast.parse(text, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith('vwa'), f'contracts.py must be a leaf: {alias.name}')
                    self.assertNotIn(alias.name.split('.')[0], ('PySide6', 'PyQt6', 'PyQt5', 'torch', 'numpy'))
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertFalse(node.module.startswith('vwa'), f'contracts.py must be a leaf: {node.module}')
                self.assertNotIn(node.module.split('.')[0], ('PySide6', 'PyQt6', 'PyQt5', 'torch', 'numpy'))

        for name in (
            'CapabilityProvider',
            'CapabilityStatusRecord',
            'DiagnosticMatch',
            'DiagnosticRuleProtocol',
            'PVExportResult',
            'PVExportTargetProtocol',
            'ScoreFormatAdapter',
            'ScoreFormatSpecProtocol',
            'SeparationEngineSpec',
        ):
            self.assertTrue(hasattr(contracts, name), f'Missing contract export: {name}')

    def test_live_format_specs_and_adapters_satisfy_protocols(self):
        self.assertGreater(len(conversion_registry.FORMAT_SPECS), 0)
        for spec in conversion_registry.FORMAT_SPECS:
            self.assertIsInstance(spec, contracts.ScoreFormatSpecProtocol)

        for adapter in (
            svp_adapter,
            ustx_adapter,
            vsqx_adapter,
            acep_adapter.ACEP,
            acep_adapter.UFDATA,
        ):
            self.assertIsInstance(adapter, contracts.ScoreFormatAdapter)

    def test_live_capability_registry_and_inventory_satisfy_protocols(self):
        self.assertIsInstance(capability_registry.DEFAULT_CAPABILITY_REGISTRY, contracts.CapabilityProvider)
        self.assertIsInstance(capability_registry.CapabilityRegistry(), contracts.CapabilityProvider)

        sample_row: contracts.CapabilityStatusRecord = {
            'id': 'ffmpeg',
            'status': 'ready',
            'installed_bytes': 1024,
            'download_bytes': 0,
            'required_bytes': 1024,
            'can_install': True,
        }
        inv = capability_inventory.inventory_from_rows([sample_row])
        self.assertEqual(inv['ffmpeg'].state, 'ready')

        # Regression guard: jizura_pv probe must call jizura_studio.jizura_status() (caught by Pyright).
        from vwa.delivery import jizura_studio

        fake_status = {
            'id': 'jizura_pv',
            'ready': False,
            'installed_bytes': 0,
            'download_bytes': 4096,
            'missing': ['en.html'],
        }
        with patch.object(jizura_studio, 'jizura_status', return_value=fake_status):
            health = capability_inventory.probe_component_health('jizura_pv')
        self.assertEqual(health.component_id, 'jizura_pv')
        self.assertEqual(health.state, 'missing')
        self.assertEqual(health.missing_bytes, 4096)

    def test_live_separation_models_and_separators_satisfy_protocols(self):
        # Low-level separation model entries satisfy contracts.SeparationEngineSpec;
        # high-level SeparatorSpec workflow engines satisfy separator_registry.SeparatorEngine.
        self.assertGreater(len(separation_registry.MODELS), 0)
        for model_spec in separation_registry.MODELS.values():
            self.assertIsInstance(model_spec, contracts.SeparationEngineSpec)

        specs = separator_registry.DEFAULT_SEPARATOR_REGISTRY.list()
        self.assertGreater(len(specs), 0)
        for spec in specs:
            self.assertIsInstance(spec, separator_registry.SeparatorSpec)
            self.assertIsInstance(spec, separator_registry.SeparatorEngine)

    def test_live_diagnostic_rules_satisfy_protocol(self):
        self.assertGreater(len(operation_diagnostics._FAILURE_RULES), 0)
        for rule in operation_diagnostics._FAILURE_RULES:
            self.assertIsInstance(rule, operation_diagnostics.DiagnosticRule)
            self.assertIsInstance(rule, contracts.DiagnosticRuleProtocol)
            self.assertEqual(rule.rule_id, rule.code)

        mem_rule = next(r for r in operation_diagnostics._FAILURE_RULES if r.code == 'memory')
        self.assertEqual(
            mem_rule.match(MemoryError('oom'), phase='separation'),
            {'code': 'memory', 'phase': 'separation'},
        )
        self.assertIsNone(mem_rule.match(ValueError('unrelated'), phase='separation'))

    def test_diagnostic_rule_and_pv_export_protocols(self):
        class SampleDiagnosticRule:
            rule_id = 'sample-oom'
            code = 'memory'

            def match(
                self,
                error: BaseException | None = None,
                *,
                raw: str = '',
                exit_code: int | None = None,
                phase: str = '',
            ) -> contracts.DiagnosticMatch | None:
                if isinstance(error, MemoryError) or 'out of memory' in raw.lower():
                    return {'code': self.code, 'phase': phase or 'runtime'}
                return None

        class SamplePVTarget:
            target_id = 'sample_editor'
            label = 'Sample Editor'
            required_components = ()

            def is_available(self) -> bool:
                return True

            def export(
                self,
                stage_dir: str | Path,
                clip: object,
                **options: object,
            ) -> contracts.PVExportResult | None:
                return {
                    'target_id': self.target_id,
                    'output_path': str(Path(stage_dir) / 'sample.json'),
                    'files': ['sample.json'],
                    'warnings': [],
                    'experimental': False,
                }

        rule = SampleDiagnosticRule()
        target = SamplePVTarget()
        self.assertIsInstance(rule, contracts.DiagnosticRuleProtocol)
        self.assertIsInstance(target, contracts.PVExportTargetProtocol)
        self.assertEqual(rule.match(MemoryError('oom'), phase='separation'), {'code': 'memory', 'phase': 'separation'})
        res = target.export(Path('stage'), object())
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res['target_id'], 'sample_editor')

    def test_extension_ssot_consistency_across_state_and_formats(self):
        self.assertEqual(
            score_contract.SCORE_SUFFIXES,
            ('.mid', '.midi', '.svp', '.ustx', '.vpr', '.vprx', '.vsqx', '.acep', '.ufdata'),
        )
        self.assertEqual(project_state.PREPARATION_SCORE_SUFFIXES, conversion_registry.PROJECT_PRIMARY_SUFFIXES)
        self.assertEqual(ui_state.VOCAL_PROJECT_EXTS, conversion_registry.NATIVE_INSPECT_SUFFIXES)
        self.assertEqual(ui_state.EXTENDED_PROJECT_EXTS, conversion_registry.EXTENDED_PROJECT_SUFFIXES)
        self.assertEqual(ui_state.MIDI_EXTS, conversion_registry.MIDI_SUFFIXES)
        self.assertIn('.tlpx', ui_state.EXTENDED_PROJECT_EXTS)
        self.assertIn('.tlp', ui_state.EXTENDED_PROJECT_EXTS)
        self.assertNotIn('.xml', ui_state.EXTENDED_PROJECT_EXTS)
        self.assertEqual(task_contract._EDITOR_PROJECT_SUFFIXES, conversion_registry.EDITOR_PROJECT_SUFFIXES)
        self.assertEqual(task_contract._MIDI_SUFFIXES, conversion_registry.MIDI_SUFFIXES)
        self.assertEqual(task_contract._NATIVE_INSPECT_SUFFIXES, conversion_registry.NATIVE_INSPECT_SUFFIXES)
        self.assertEqual(task_contract._BINDABLE_PROJECT_SUFFIXES, conversion_registry.BINDABLE_PROJECT_SUFFIXES)

        caps = host_capabilities.inspect_project_capabilities({'version': 200, 'tracks': []}, 'svp')
        self.assertEqual(caps.host_variant, 'sv2')
        report = host_capabilities.negotiate_expression({'loudness': True}, caps)
        self.assertEqual(report['summary']['direct_count'], 1)

    def test_pyright_contracts_config_is_valid_and_paths_exist(self):
        config_path = ROOT / 'pyrightconfig.contracts.json'
        self.assertTrue(config_path.is_file(), f'Missing {config_path}')
        cfg = json.loads(config_path.read_text(encoding='utf-8'))
        self.assertEqual(cfg['pythonVersion'], '3.12')
        self.assertEqual(cfg['typeCheckingMode'], 'basic')
        self.assertIn('src', cfg['extraPaths'])
        self.assertEqual(cfg['reportMissingImports'], 'none')

        includes = cfg.get('include')
        self.assertIsInstance(includes, list)
        self.assertGreaterEqual(len(includes), 19)
        for rel in includes:
            target = ROOT / rel
            self.assertTrue(target.is_file(), f'Pyright include path does not exist: {rel}')

        expected_targets = {
            'src/vwa/app/contracts.py',
            'src/vwa/app/capability_registry.py',
            'src/vwa/app/capability_inventory.py',
            'src/vwa/app/endpoints.py',
            'src/vwa/app/operation_diagnostics.py',
            'src/vwa/delivery/choreography_sources.py',
            'src/vwa/formats/score_contract.py',
            'src/vwa/formats/host_capabilities.py',
            'src/vwa/formats/conversion_registry.py',
            'src/vwa/formats/export_receipts.py',
            'src/vwa/formats/score_model.py',
            'src/vwa/preparation/separator_registry.py',
            'src/vwa/state/project_state.py',
            'src/vwa/state/task_contract.py',
            'src/vwa/state/ui_state.py',
            'src/vwa/state/workspace_settings.py',
            'src/vwa/tuning/edit_policy.py',
            'src/vwa/tuning/note_field_specs.py',
            'src/vwa/tuning/score_edit_engine.py',
        }
        self.assertTrue(expected_targets <= set(includes))


if __name__ == '__main__':
    unittest.main()
