"""Check the JSON migration policy against the Python and standalone tools."""
import ast
import json
from pathlib import Path
import re
import tempfile
import unittest

from tools.build_migrator_bridge import render_embedded_bridge_entry
from vwa.app import full_package_migrator as migrator


ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / 'packaging'
RULES = json.loads((PACKAGING / 'migration-rules.json').read_text(encoding='utf-8'))
CSHARP = (PACKAGING / 'MigrationRules.cs').read_text(encoding='utf-8')
CS_STRING = r'"(?:\\.|[^"\\])*"'


def csharp_strings(source):
    return [json.loads(token).replace('\\', '/') for token in re.findall(CS_STRING, source)]


def csharp_string(name):
    return csharp_strings(re.search(rf'\b{name}\s*=\s*({CS_STRING})\s*;', CSHARP).group(1))[0]


def csharp_array(name):
    declaration = re.search(rf'\b{name}\s*=.*?\{{(.*?)\}};', CSHARP, re.DOTALL).group(1)
    return csharp_strings(declaration)


class MigrationRulesTests(unittest.TestCase):
    def test_runtime_feature_and_standalone_sources_share_the_rules(self):
        self.assertEqual(migrator.MIGRATION_RULES, RULES)
        runtime = json.loads((ROOT / 'components/runtime-features.json').read_text(encoding='utf-8'))
        expected_weights = [entry['file'] for entry in runtime['features']['chinese']['files']]
        self.assertEqual(len(expected_weights), 3)
        self.assertEqual(RULES['qwen_weight_files'], expected_weights)
        self.assertEqual(csharp_array('QwenWeightFiles'), expected_weights)

        self.assertEqual(csharp_string('VersionFile'), RULES['version_probe']['file'])
        self.assertEqual(csharp_string('VersionKey'), RULES['version_probe']['key'])
        self.assertEqual([csharp_string(name) for name in ('Jobs', 'Presets', 'Publish', 'Accounts', 'Optional')],
                         list(RULES['directories'].values()))
        self.assertEqual(csharp_array('UserStateJsonFiles'), RULES['state_json'])
        self.assertEqual(csharp_string('ConfigFile'), RULES['config']['file'])
        self.assertEqual(csharp_string('ConfigExampleFile'), RULES['config']['example_file'])
        self.assertEqual(csharp_string('InternalPathPrefix'), RULES['config']['relative_prefix'])
        self.assertEqual(csharp_string('RewriteMode'), RULES['config']['rewrite_mode'])
        self.assertEqual(csharp_array('ProtectedConfigKeys'), RULES['config']['protected_keys'])

        mapping = RULES['v3_to_v4']
        self.assertEqual((csharp_string('LegacyVersion'), csharp_string('TargetVersion')),
                         (mapping['source_version'], mapping['target_version']))
        self.assertEqual(csharp_string('ProjectFile'), mapping['project']['target'])
        self.assertEqual(csharp_array('LegacyProjectFiles'), mapping['project']['read_candidates'])
        self.assertEqual(csharp_string('UiStateFile'), mapping['ui_state']['target'])
        self.assertEqual(csharp_array('LegacyUiStateFiles'), mapping['ui_state']['read_candidates'])
        for folder, file in (('online-installer', 'DownloadEngine.cs'), ('data-migrator', 'MigrationEngine.cs')):
            source = (PACKAGING / folder / file).read_text(encoding='utf-8')
            for required in ('VersionFile', 'VersionKey', 'QwenWeightFiles', 'ConfigFile',
                             'ProtectedConfigKeys', 'RewritePaths', 'MigrateStateFiles'):
                self.assertIn('MigrationRules.' + required, source)
        for program in ('build_online_installer.ps1', 'build_data_migrator.ps1'):
            self.assertIn('MigrationRules.cs', (ROOT / 'tools' / program).read_text(encoding='utf-8'))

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
