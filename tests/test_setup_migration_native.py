"""Exercise native Setup migration with VWA_SETUP_TEST_EXE pointing to a local build."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import tempfile
import unittest

SETUP = os.environ.get('VWA_SETUP_TEST_EXE')


def native(path):
    return Path('\\\\?\\' + str(path))


@unittest.skipUnless(os.name == 'nt' and SETUP, 'requires an explicit native Setup test executable')
class NativeSetupMigrationTests(unittest.TestCase):
    def setUp(self):
        parent = Path(tempfile.gettempdir()).resolve()
        root = Path(tempfile.mkdtemp(prefix='vwa-mig-', dir=parent)).resolve()
        self.assertEqual(root.parent, parent)
        self.assertTrue(root.name.startswith('vwa-mig-'))
        self.addCleanup(shutil.rmtree, native(root))
        self.old, self.new = root / 'Old VWA', root / 'New VWA'
        for target, version in ((self.old, '3.0.0'), (self.new, '4.0.0-beta.1')):
            target.mkdir()
            (target / 'VWA.exe').write_bytes(b'fixture')
            (target / 'version.json').write_text(json.dumps({'version': version}), encoding='utf8')
        (self.old / 'config.json').write_text(json.dumps({
            'last_job': str(self.old / 'jobs' / 'normal.json'),
        }), encoding='utf8')

    def migrate(self, mode='copy', source=None, target=None):
        return subprocess.run(
            [SETUP, '--headless', '--migrate', '--source', str(source if source is not None else self.old),
             '--target', str(target if target is not None else self.new), '--mode', mode, '--lang', 'en',
             '--no-launch', '--no-shortcuts'],
            capture_output=True, timeout=60,
        )

    def source_file(self, rel, data):
        file = native(self.old / rel)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return file

    def test_copy_maximum_filename_and_deep_unicode_path_then_retry(self):
        max_name = 'x' * 250 + '.vsqx'
        self.assertEqual(255, len(max_name))
        rels = [
            Path('jobs/normal.json'),
            Path('jobs') / max_name,
            Path('jobs').joinpath(*[str(i) + 'a' * 61 for i in range(4)], '\u6b4c\u8bcd.vsqx'),
        ]
        self.assertGreater(len(str(self.new / rels[-1])), 260)
        before = {}
        for idx, rel in enumerate(rels):
            data = ('project-data-' + str(idx)).encode()
            self.source_file(rel, data)
            before[rel] = hashlib.sha256(data).hexdigest()
        first = self.migrate()
        self.assertEqual(0, first.returncode, first.stderr)
        for rel, digest in before.items():
            self.assertEqual(digest, hashlib.sha256(native(self.new / rel).read_bytes()).hexdigest())
            self.assertEqual(digest, hashlib.sha256(native(self.old / rel).read_bytes()).hexdigest())
            self.assertEqual([], list(native((self.new / rel).parent).glob('.vwa-*.tmp')))
        cfg = json.loads((self.new / 'config.json').read_text(encoding='utf8'))
        self.assertEqual(cfg['last_job'], str(self.new / rels[0]))
        changed = native(self.new / rels[0])
        changed.write_bytes(b'target edit')
        second = self.migrate()
        self.assertEqual(0, second.returncode, second.stderr)
        self.assertEqual(changed.read_bytes(), b'target edit')
        self.assertTrue((self.new / 'cache/updates/migration-receipt.json').is_file())

    def test_failed_transfer_names_the_item_and_cleans_its_stage(self):
        rel = Path('jobs/blocked.txt')
        source = self.source_file(rel, b'keep source')
        blocker = self.new / rel
        blocker.mkdir(parents=True)
        result = self.migrate()
        self.assertNotEqual(0, result.returncode)
        self.assertIn(b'blocked.txt', result.stderr)
        self.assertEqual(source.read_bytes(), b'keep source')
        self.assertTrue(blocker.is_dir())
        self.assertEqual([], list(blocker.parent.glob('.vwa-*.tmp')))
        self.assertFalse((self.new / 'cache/updates/migration-receipt.json').exists())

    def test_migrate_with_explorer_copy_as_path(self):
        rel = Path('jobs/quoted-path.json')
        source = self.source_file(rel, b'copy this project')
        result = self.migrate(source=f'  "{self.old}"  ', target=f'"{self.new}"')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(source.read_bytes(), (self.new / rel).read_bytes())

    def test_invalid_path_identifies_old_or_new_selection_before_copying(self):
        invalid = 'C:\\invalid"folder'
        rel = Path('jobs/test.json')
        source = self.source_file(rel, b'keep source only')
        for side, args in (('old', {'source': invalid}), ('new', {'target': invalid})):
            with self.subTest(side=side):
                result = self.migrate(**args)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f'The {side} VWA folder path is invalid'.encode(), result.stderr)
                self.assertEqual(source.read_bytes(), b'keep source only')
                self.assertFalse((self.new / rel).exists())

    def test_same_drive_move_keeps_maximum_name(self):
        rel = Path('jobs') / ('y' * 250 + '.vsqx')
        source = self.source_file(rel, b'move fixture')
        result = self.migrate('move')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(source.exists())
        self.assertEqual(native(self.new / rel).read_bytes(), b'move fixture')


if __name__ == '__main__':
    unittest.main()
