"""Fault injection against the real portable preflight using tiny disposable inputs."""
from copy import deepcopy
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

APP = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(APP), str(APP / 'src')]
from tools import build_portable as builder
from tools import verify_packaging_safety as gate

QWEN = 'components/runtime-features.json'
MANIFEST = 'dependencies/manifest.json'
TI_FA = gate.V2 + 'models/tifa-1.0-onnx/model.onnx'
KASHI = gate.V2 + 'models/kashi-g2p-onnx/model.onnx'


def record(name, data):
    return {'file': name, 'bytes': len(data), 'sha256': sha256(data).hexdigest()}


class PackagingSafetyTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix='vwa-packaging-safety-', ignore_cleanup_errors=True))
        self.root = Path(folder).resolve()
        self.enterContext(patch.object(builder, 'ROOT', self.root))
        rules = deepcopy(builder.RELEASE_POLICY)
        self.rules = self.enterContext(patch.object(builder, 'RELEASE_POLICY', rules))
        self.enterContext(patch.object(builder, 'PORTABLE_VARIANTS', rules['portable_variants']))

        names = set(gate.BASE_FILES)
        for group, folders in gate.MODEL_FILES.items():
            for prefix, leaves in zip(builder.MODEL_GROUPS[group], folders, strict=True):
                names.update(prefix + file for file in leaves)
        self.entries = []
        for name in sorted(names):
            content = ('fixture:' + name).encode('utf-8')
            self.write(name, content)
            self.entries.append({**record(name, content), 'source': 'https://example.invalid/pinned'})
        self.manifest()
        qwen = [{key: row[key] for key in ('file', 'bytes', 'sha256')} for name in rules['qwen_weight_files']
                for row in self.entries if row['file'] == name]
        qwen_rt = [{key: row[key] for key in ('file', 'bytes', 'sha256')} for name in rules.get('qwen_runtime_files', ())
                   for row in self.entries if row['file'] == name]
        self.write_json(QWEN, {'features': {'chinese': {
            'files': qwen,
            'bytes': sum(row['bytes'] for row in qwen),
            'runtime_files': qwen_rt,
            'runtime_bytes': sum(row['bytes'] for row in qwen_rt),
        }}})
        self.write_json('packaging/migration-rules.json', rules)
        self.write_json('packaging/config.example.json', json.loads((APP / 'packaging/config.example.json').read_text()))
        self.write_json('packaging/version.json', {'version': '4.0.0', 'desktop_frontend': 'quick', 'qt_version': '6.10.3'})
        self.build_sources()

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def write_json(self, name, data):
        self.write(name, json.dumps(data).encode('utf-8'))

    def manifest(self):
        self.write_json(MANIFEST, {'format': 1, 'entries': self.entries})

    def build_sources(self):
        names = {'src/launch.py', 'src/quick_ui/Main.qml', 'src/vwa/__init__.py', 'VWA.exe'}
        for module in gate.IMPORTS:
            parts = module.split('.')
            names.add('src/' + '/'.join(parts) + '.py')
            for stop in range(2, len(parts)):
                names.add('src/' + '/'.join(parts[:stop]) + '/__init__.py')
        for name in names:
            self.write(name, b'# synthetic source\n')
        for name in gate.ROOT_NOTICES:
            self.write(name, '\n'.join(gate.NOTICE_TERMS).encode())
        for dll, receipt in gate.NATIVE.items():
            data = b'synthetic native input'
            self.write(dll, data)
            source = f'src/native/{Path(dll).stem}.cpp'
            self.write(source, data)
            self.write_json(receipt, {'dll_sha256': sha256(data).hexdigest(),
                                      'sources_sha256': {source: sha256(data).hexdigest()}})
            names.update((dll, receipt))
        sources = {name: name for name in names | set(gate.ROOT_NOTICES) | {MANIFEST, QWEN}}
        sources.update({'config.json': 'packaging/config.example.json', 'version.json': 'packaging/version.json'})
        self.write_json('packaging/portable-files.json', {
            'entries': [{'file': name, 'source': source} for name, source in sources.items()],
        })

    def add_declaration(self, name):
        row = record(name, b'unreviewed')
        self.entries.append(row)
        self.manifest()
        return row

    def assert_rejected(self, key, message, **options):
        report = gate.audit(**options)
        self.assertEqual(report['status'], 'failed', report)
        self.assertFalse(report['build_ready'])
        self.assertEqual(report['gates'][key]['status'], 'failed', report)
        self.assertIn(message, report['gates'][key]['error'])

    def qt_fixture(self):
        lock = (APP / 'packaging/requirements-quick.lock.txt').read_text(encoding='utf-8')
        self.write('packaging/requirements-quick.lock.txt', lock.encode('utf-8'))
        wheels = [{'project': name, 'sha256': digest} for name, digest in re.findall(
            r'^([\w-]+)==[^ ]+ --hash=sha256:([a-f0-9]{64})$', lock, re.M)]
        notice = gate.QT_PREFIX + 'component.dist-info/licenses/LICENSE.txt'
        members = {gate.QT_PREFIX + name: b'qt fixture' for name in gate.REQUIRED_QT_FILES}
        members[notice] = b'notice'
        members[gate.QT_PREFIX + 'WHEELS.json'] = json.dumps(
            {'version': '6.10.3', 'wheels': wheels, 'license_files': [notice]}).encode()
        rows = []
        for name, data in members.items():
            self.write(name, data)
            row = record(name, data)
            rows.append({'target': row.pop('file'), **row})
        self.write_json('quick-candidate.json', {'files': rows})
        return members

    def test_clean_plan_and_physical_fixture_pass(self):
        plan = gate.audit()
        self.assertEqual(plan['status'], 'passed', plan)
        self.assertFalse(plan['build_ready'])
        self.assertEqual(set(plan['variants']), {'core', 'jpn', 'full'})
        qt = self.qt_fixture()
        strict = gate.require_safe('full', runtime=self.root)
        self.assertTrue(strict['build_ready'])
        self.assertEqual(strict['gates']['inventories_sha256']['physical_hashes_checked'],
                         len(self.entries) + len(qt) + len(gate.NATIVE))

    def test_native_receipts_reject_changed_sources(self):
        for dll in gate.NATIVE:
            with self.subTest(dll=dll):
                name = f'src/native/{Path(dll).stem}.cpp'
                self.write(name, b'changed')
                self.assertIn('Native source SHA-256 mismatch', str(gate.audit()))
                self.write(name, b'synthetic native input')

    def test_01_missing_tifa_or_kashi_weight(self):
        entries = self.entries
        for missing in (TI_FA, KASHI):
            with self.subTest(missing=missing):
                self.entries = [row for row in entries if row['file'] != missing]
                self.manifest()
                self.assert_rejected('required_assets', missing)

    def test_02_retired_browser_hubert_and_v1(self):
        for name in ('dependencies/browser/chrome.exe',
                     'dependencies/vocal2midi/experiments/1218_hfa_model_new_dict/weight.bin',
                     'dependencies/vocal2midi/application/pipeline.py'):
            with self.subTest(name=name):
                row = self.add_declaration(name)
                self.assert_rejected('forbidden_assets', name)
                self.entries.remove(row)

    def test_03_private_account_and_credentials(self):
        for name in ('cache/accounts/session.json', 'assets/access_token.json', 'assets/nested/.env'):
            with self.subTest(name=name):
                row = self.add_declaration(name)
                self.assert_rejected('forbidden_assets', name)
                self.entries.remove(row)

    def test_04_wrong_size_or_hash_and_builder_refusal(self):
        chinese = next(row for row in self.entries if row['file'] == self.rules['qwen_weight_files'][0])
        original = chinese.copy()
        for mutation in ({'bytes': chinese['bytes'] + 1}, {'sha256': '0' * 64}):
            with self.subTest(mutation=mutation):
                chinese.update(mutation)
                self.manifest()
                self.assert_rejected('inventories_sha256', chinese['file'])
                chinese.update(original)
        self.manifest()
        self.qt_fixture()
        # Keep the file length so only the byte-for-byte digest catches it.
        original_weight = (self.root / TI_FA).read_bytes()
        self.write(TI_FA, b'x' * len(original_weight))
        self.assert_rejected('inventories_sha256', 'SHA-256 mismatch: ' + TI_FA,
                             variants=('full',), runtime=self.root)
        target = self.root / 'never-created.zip'
        with patch.object(builder.zipfile, 'ZipFile', side_effect=AssertionError('Archive opened before preflight')):
            with self.assertRaisesRegex(ValueError, r'Packaging safety check failed: .*SHA-256 mismatch'):
                builder.build(target, self.root)
        self.assertFalse(target.exists())

    def test_05_traversal_windows_aliases_and_actual_link(self):
        for name in ('assets/../escape.bin', 'assets/name. /x', 'assets/aux.txt', 'assets/file:stream'):
            with self.subTest(name=name):
                row = self.add_declaration(name)
                self.assert_rejected('forbidden_assets', name)
                self.entries.remove(row)
        self.manifest()
        source = self.root / 'src/vwa'
        target = self.root / 'separate'
        source.rename(target)
        try:
            source.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, 'winerror', None) not in (5, 1314):
                raise
            # Restricted Windows runners cannot create OS links. Inject the
            # real reparse attribute at the filesystem boundary in that case.
            lstat = Path.lstat
            def junction(path):
                if path == Path(gate.native_path(source)):
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
                return lstat(path)
            with patch.object(Path, 'lstat', junction):
                self.assert_rejected('forbidden_assets', 'Symbolic link or junction: src/vwa/')
        else:
            self.assert_rejected('forbidden_assets', 'Symbolic link or junction: src/vwa/')

    def test_06_tier_budget_and_unregistered_weight(self):
        self.rules['portable_variants']['core']['max_uncompressed_mib'] = 1
        self.write_json('packaging/migration-rules.json', self.rules)
        self.assert_rejected('tier_policy_budget', 'core uncompressed budget exceeded')
        self.rules['portable_variants']['core']['max_uncompressed_mib'] = 1792
        self.write_json('packaging/migration-rules.json', self.rules)
        extra = gate.PYTHON + 'Lib/unreviewed.onnx'
        self.add_declaration(extra)
        self.assert_rejected('tier_policy_budget', extra)

    def test_archive_reuse_rejects_tampered_member_and_symlink(self):
        path = 'runtime/qt6/QtCore.pyd'
        data = b'original'
        origin = record(path, data)
        for symlink in (False, True):
            with self.subTest(symlink=symlink):
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, 'w') as archive:
                    archive.writestr('VWA/release-inventory.json', json.dumps({'format': 1, 'entries': [origin]}))
                    info = zipfile.ZipInfo('VWA/' + path)
                    if symlink:
                        info.create_system = 3
                        info.external_attr = (stat.S_IFLNK | 0o777) << 16
                    archive.writestr(info, b'tampered')
                with zipfile.ZipFile(buffer) as archive:
                    if symlink:
                        with self.assertRaisesRegex(ValueError, 'Invalid base ZIP member'):
                            gate.read_archive(archive)
                    else:
                        layout, rows = gate.read_archive(archive)
                        with self.assertRaisesRegex(ValueError, 'Base ZIP SHA-256 mismatch'):
                            gate.verify_archive_member(archive, layout, path, rows[path])


if __name__ == '__main__':
    unittest.main()
