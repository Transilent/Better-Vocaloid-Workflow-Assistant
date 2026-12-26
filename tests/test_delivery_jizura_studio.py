import json
import tempfile
from zipfile import ZipFile
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from vwa.delivery import jizura_studio as studio


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.archive = self.root / 'studio.zip'
        self.target = studio.jizura_install_dir(self.root)

    def test_zip_cannot_escape(self):
        with ZipFile(self.archive, 'w') as archive:
            archive.writestr('../escape', 'unsafe')
        with self.assertRaises(ValueError):
            studio._safe_extract_zip(self.archive, self.root / 'out')
        self.assertFalse((self.root / 'escape').exists())

    def test_status_and_manifest_integrity(self):
        self.assertFalse(studio.jizura_status(self.root)['ready'])
        self.assertEqual(studio.full_verify(self.root)['state'], 'corrupt')
        with ZipFile(self.archive, 'w') as archive:
            for name in studio._REQUIRED_FILES:
                archive.writestr(name, 'original')
        hashes = studio._safe_extract_zip(self.archive, self.target)
        (self.target / 'component.json').write_text(json.dumps({'files': hashes}), encoding='utf8')
        self.assertTrue(studio.jizura_status(self.root)['ready'])
        self.assertTrue(studio.full_verify(self.root)['verified'])
        self.assertEqual(studio.full_verify(self.root, check=lambda: True)['state'], 'cancelled')
        member = next(iter(hashes))
        (self.target / member).write_bytes(b'changed')
        report = studio.full_verify(self.root)
        self.assertFalse(report['verified'])
        self.assertEqual([row['path'] for row in report['corrupted']], [member])


if __name__ == '__main__':
    unittest.main()
