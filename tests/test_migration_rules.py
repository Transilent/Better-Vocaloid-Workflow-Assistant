"""Check the JSON migration policy against the Python and standalone tools."""
import ast
import json
from pathlib import Path
import tempfile
import unittest

from tools.build_migrator_bridge import render_embedded_bridge_entry
from vwa.app import full_package_migrator as migrator


ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / 'packaging'
RULES = json.loads((PACKAGING / 'migration-rules.json').read_text(encoding='utf-8'))
CSHARP = (PACKAGING / 'MigrationRules.cs').read_text(encoding='utf-8')
class MigrationRulesTests(unittest.TestCase):
    def test_runtime_feature_and_standalone_sources_share_the_rules(self):
        self.assertEqual(migrator.MIGRATION_RULES, RULES)
        runtime = json.loads((ROOT / 'components/runtime-features.json').read_text(encoding='utf-8'))
        expected_weights = [entry['file'] for entry in runtime['features']['chinese']['files']]
        self.assertEqual(len(expected_weights), 3)
        self.assertEqual(RULES['qwen_weight_files'], expected_weights)
        self.assertEqual(set(RULES['portable_variants']), {'core', 'jpn', 'full'})
        version = json.loads((PACKAGING / 'version.json').read_text(encoding='utf-8'))['version']
        self.assertEqual(version, RULES['v3_to_v4']['target_version'])
        self.assertIn('GetManifestResourceStream(Resource)', CSHARP)
        self.assertIn(f'AssemblyInformationalVersion("{version}")', CSHARP)
        self.assertIn('Paths(Policy, "qwen_weight_files")', CSHARP)
        self.assertIn('Paths(Policy, "base_model_directories")', CSHARP)
        self.assertIn('Paths(Policy, "v4_delta_model_directories")', CSHARP)
        self.assertIn('Paths(Config, "protected_keys")', CSHARP)
        migration_source = (PACKAGING / 'online-installer/MigrationEngine.cs').read_text(encoding='utf-8')
        for required in ('VersionFile', 'VersionKey', 'QwenWeightFiles', 'BaseModelDirectories',
                         'V4DeltaModelDirectories', 'ConfigFile', 'ProtectedConfigKeys',
                         'RewritePaths', 'MigrateStateFiles'):
            self.assertIn('MigrationRules.' + required, migration_source)
        download_source = (PACKAGING / 'online-installer/DownloadEngine.cs').read_text(encoding='utf-8')
        self.assertIn('MigrationEngine.MigrateForUpgrade(', download_source)
        setup_script = (ROOT / 'tools/build_setup.ps1').read_text(encoding='utf-8')
        self.assertIn('MigrationRules.cs', setup_script)
        self.assertIn('migration-rules.json', setup_script)
        self.assertIn('VwaMigration.Rules.json', setup_script)
        self.assertIn('MigrationEngine.cs', setup_script)
        self.assertIn('InstallerWindow.Migration.cs', setup_script)

    def test_legacy_bridge_embeds_the_same_manifest(self):
        tree = ast.parse(render_embedded_bridge_entry('4.0.0'))
        assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(t, ast.Name) and t.id == '_EMBEDDED_MIGRATION_RULES'
                                  for t in node.targets))
        self.assertEqual(ast.literal_eval(assignment.value), RULES)

    def test_v3_state_is_copied_and_target_config_paths_remain_protected(self):
        with tempfile.TemporaryDirectory() as folder:
            old, new = Path(folder) / 'v3', Path(folder) / 'v4'
            for directory, version in ((old, '3.0.0'), (new, '4.0.0')):
                (directory / 'cache').mkdir(parents=True)
                (directory / 'version.json').write_text(json.dumps({'version': version}), encoding='utf-8')
            old_setting = {'Python': str(old / 'python.exe'),
                           'links': [str(old / 'jobs' / 'song'), '@/cache/model', str(Path(folder) / 'outside')]}
            (old / 'config.json').write_text(json.dumps(old_setting), encoding='utf-8')
            (new / 'config.example.json').write_text(json.dumps({'python': 'bundled.exe'}), encoding='utf-8')
            (old / 'cache/workspace.json').write_text(json.dumps({'asset': str(old / 'jobs' / 'song')}), encoding='utf-8')
            (old / 'cache/ui-state.json').write_text('{"old": true}', encoding='utf-8')
            (new / 'cache/ui-state.json').write_text('{"existing": true}', encoding='utf-8')

            receipt = migrator.migrate_user_data(old, new)
            config = json.loads((new / 'config.json').read_text(encoding='utf-8'))
            self.assertEqual(config['python'], 'bundled.exe')
            self.assertNotIn('Python', config)
            self.assertEqual(config['links'], [str(new / 'jobs' / 'song'), *old_setting['links'][1:]])
            copied = json.loads((new / 'cache/workspace.json').read_text(encoding='utf-8'))
            self.assertEqual(copied['asset'], str(new / 'jobs' / 'song'))
            self.assertEqual((new / 'cache/ui-state.json').read_text(encoding='utf-8'), '{"existing": true}')
            self.assertEqual(receipt['summary']['state_files_migrated'], 1)
            self.assertEqual((receipt['source_version'], receipt['target_version']), ('3.0.0', '4.0.0'))


if __name__ == '__main__':
    unittest.main()
