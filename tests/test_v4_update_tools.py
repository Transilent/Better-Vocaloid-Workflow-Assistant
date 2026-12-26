"""Exercise the v4 program update through its normal builder, stager and applier."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import build_portable, build_update_catalog as catalog, update_apply as update
from vwa.app import updater

ROOT = Path(__file__).resolve().parents[1]
IDENTITY = {'desktop_frontend': 'quick', 'qt_version': '6.10.3'}


def record(name, data):
    return {'file': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


class V4UpdateTests(unittest.TestCase):
    def test_core_full_metadata_and_v4_floor(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            folder = Path(temp)
            runtime = folder / 'manifest.json'
            runtime.write_text('{"entries":[]}', encoding='utf-8')
            variants = {}
            for variant in ('core', 'jpn', 'full'):
                name = build_portable.portable_archive_name(variant)
                content = variant.encode()
                (folder / name).write_bytes(content)
                item = record(name, content)
                item['name'] = item.pop('file')
                variants[variant] = {'variant': variant, 'archive': item, 'layout_root': 'VWA'}
            result = catalog.build(folder, '4.0.0', portable_variants=variants, target_manifest=runtime)
            self.assertEqual(set(result['portable_variants']), {'core', 'jpn', 'full'})
            catalog.verify_catalog_assets(result, folder, target_manifest=runtime)
            with self.assertRaises(ValueError):
                catalog.verify_catalog_assets({**result, 'updates': []}, folder, target_manifest=runtime)
            with self.assertRaises(ValueError):
                catalog.build(folder, '3.0.0', target_manifest=runtime)

    def test_program_update_stages_and_preserves_user_state(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            home = Path(temp)
            install = home / 'installed'
            install.mkdir()
            base = install / 'dependencies/manifest.json'
            base.parent.mkdir()
            base.write_text('{"entries":[]}', encoding='utf-8')
            runtime_sha = update.sha(base)
            version_path = install / 'version.json'
            version_path.write_text(json.dumps({'version': '3.0.0', **IDENTITY}), encoding='utf-8')
            (install / 'config.json').write_bytes(b'user settings')
            job = install / 'jobs' / 'song'
            job.mkdir(parents=True)
            (job / 'project.vwa.json').write_bytes(b'project')
            bytecode = install / 'cache/pycache'
            bytecode.mkdir(parents=True)
            (bytecode / 'old.pyc').write_bytes(b'cached bytecode')
            archive = home / 'VWA-Program-Update.zip'
            files = {name: b'canonical fixture' for name in update.QUICK_PROGRAM_REQUIRED}
            files['version.json'] = json.dumps({'version': '4.0.1', **IDENTITY}).encode()
            with zipfile.ZipFile(archive, 'w') as zipped:
                for name, content in files.items():
                    zipped.writestr(name, content)
                zipped.writestr('update-inventory.json', json.dumps(
                    {'version': '4.0.1', 'runtime_sha256': runtime_sha, **IDENTITY,
                     'entries': [record(name, data) for name, data in files.items()]}))
            info = {'name': archive.name, 'bytes': archive.stat().st_size,
                    'sha256': update.sha(archive), 'runtime_sha256': runtime_sha, **IDENTITY}
            catalog.build(home, '4.0.1', program_update=info, target_manifest=base)
            release = {'version': '4.0.1', 'program_update': info}
            self.assertIsNone(updater.compatible_update(release, root=install))
            with self.assertRaisesRegex(ValueError, '在线安装器'):
                update.prepare_program_update('4.0.1', info, install,
                                              downloader=lambda *_: self.fail('download started for legacy source'))
            version_path.write_text(json.dumps({'version': '4.0.0-beta.1', **IDENTITY}), encoding='utf-8')
            self.assertIsNone(updater.compatible_update({**release, 'min_inplace_version': '4.0.0'}, root=install))
            self.assertEqual(updater.compatible_update({**release, 'min_inplace_version': '4.0.0-beta.1'}, root=install), info)
            plan = update.prepare_program_update('4.0.1', info, install, downloader=lambda *_: archive)
            with patch.object(update, 'installation_busy', return_value=False):
                result = update.apply_update(plan)
            self.assertEqual(result['state'], 'passed')
            self.assertFalse(bytecode.exists())
            self.assertEqual(json.loads(version_path.read_text())['version'], '4.0.1')
            self.assertEqual((install / 'src/vwa/app/launch.py').read_bytes(), b'canonical fixture')
            self.assertEqual((install / 'config.json').read_bytes(), b'user settings')
            self.assertEqual((job / 'project.vwa.json').read_bytes(), b'project')
            with self.assertRaises(ValueError):
                update.validate_file(record('launch.py', b'legacy program'))

    def test_portable_plan_keeps_full_weights_and_omits_core_weights(self):
        _full_sources, full, full_omitted = build_portable.package_selection('full')
        _jpn_sources, jpn, jpn_omitted = build_portable.package_selection('jpn')
        _core_sources, core, core_omitted = build_portable.package_selection('core')
        self.assertEqual(full_omitted, [])
        self.assertEqual(len(jpn_omitted), 22)
        self.assertTrue(set(core) < set(jpn) < set(full))
        self.assertEqual({entry['file'] for entry in core_omitted}, set(full) - set(core))
        self.assertEqual(build_portable.portable_archive_name('core'), 'VWA-Windows-x64-Core.zip')


if __name__ == '__main__':
    unittest.main()
