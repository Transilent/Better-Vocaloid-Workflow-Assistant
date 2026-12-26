"""Release metadata, launcher metadata and split-part boundary tests."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

APP = Path(__file__).resolve().parents[1]
POWERSHELL = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
sys.path.insert(0, str(APP))
from tools import build_windows_launcher as launcher
from tools.build_update_catalog import build as build_catalog

VERSION = '9.9.9'
RUNTIME = 'dependencies/export/libresvip/__init__.py'
IDENTITY = {'desktop_frontend': 'quick', 'qt_version': '6.10.3'}


def record(name, data):
    return {'file': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_catalog_binding_and_archive_fail_closed():
    with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='delivery-catalog-', ignore_cleanup_errors=True) as directory:
        root = Path(directory)
        target_data = json.dumps({'format': 1, 'entries': [record(RUNTIME, b'new engine')]}).encode()
        target = root / 'verified-manifest.json'
        target.write_bytes(target_data)
        target_sha = hashlib.sha256(target_data).hexdigest()
        for case in ('valid', 'missing-member', 'extra-member', 'duplicate-member', 'tampered-bytes',
                     'removed-target', 'removed-traversal', 'removed-bad-hash', 'target-not-bound'):
            folder = root / case
            folder.mkdir()
            files = {
                'version.json': json.dumps({'version': VERSION, **IDENTITY}).encode(),
                'dependencies/manifest.json': target_data,
                RUNTIME: b'new engine',
            }
            source_sha = 'b' * 64
            plan = {'version': VERSION, **IDENTITY, 'entries': [record(k, v) for k, v in files.items()],
                    'source_runtime_sha256': source_sha, 'target_runtime_sha256': target_sha, 'removed': []}
            if case == 'missing-member':
                files.pop(RUNTIME)
            elif case == 'extra-member':
                files['src/vwa/app/extra.py'] = b'extra'
            elif case == 'tampered-bytes':
                files[RUNTIME] = b'bad engine'
            elif case == 'removed-target':
                plan['removed'] = [record(RUNTIME, b'new engine')]
            elif case == 'removed-traversal':
                plan['removed'] = [record('../outside.bin', b'outside')]
            elif case == 'removed-bad-hash':
                plan['removed'] = [dict(record('src/vwa/app/retired.py', b'old'), sha256='x' * 64)]
            elif case == 'target-not-bound':
                plan['target_runtime_sha256'] = 'c' * 64
            archive = folder / 'VWA-Runtime-Patch.zip'
            with zipfile.ZipFile(archive, 'w') as zipped:
                for name, data in files.items():
                    zipped.writestr(name, data)
                if case == 'duplicate-member':
                    import warnings
                    with warnings.catch_warnings():
                        warnings.simplefilter('ignore', UserWarning)
                        zipped.writestr(RUNTIME, files[RUNTIME])
                zipped.writestr('runtime-patch.json', json.dumps(plan))
            item = record(archive.name, archive.read_bytes())
            item['name'] = item.pop('file')
            item.update(IDENTITY, source_runtime_sha256=source_sha, target_runtime_sha256=target_sha)
            if case == 'valid':
                catalog = build_catalog(folder, VERSION, runtime_patches=[item], target_manifest=target)
                assert catalog['target_runtime_sha256'] == target_sha
                assert catalog['runtime_patches'] == [item]
            else:
                try:
                    build_catalog(folder, VERSION, runtime_patches=[item], target_manifest=target)
                except (ValueError, KeyError):
                    pass
                else:
                    raise AssertionError('Catalog accepted malformed case: ' + case)
                assert not (folder / 'release-assets.json').exists()


def test_launcher_metadata_is_rendered_from_version_json():
    version = json.loads((APP / 'packaging/version.json').read_text(encoding='utf-8'))['version']
    expected = launcher.assembly_version(version)
    template = (APP / 'tools/windows/Launcher.cs').read_text(encoding='utf-8')
    rendered = launcher.render_launcher_source(template, version)
    assert launcher.ASSEMBLY_VERSION_TOKEN not in rendered
    assert launcher.INFORMATIONAL_VERSION_TOKEN not in rendered
    assert 'AssemblyVersion("%s")' % expected in rendered
    assert 'AssemblyFileVersion("%s")' % expected in rendered
    assert launcher.assembly_version('1.2.3-rc.1') == '1.2.3.0'
    try:
        launcher.render_launcher_source('[assembly: AssemblyVersion("0.4.0.0")]', version)
    except ValueError:
        pass
    else:
        raise AssertionError('Hardcoded launcher source was accepted as a template')

    compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    if not compiler.is_file():
        return
    with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='delivery-launcher-', ignore_cleanup_errors=True) as directory:
        scratch = Path(directory)
        source = scratch / 'Launcher.generated.cs'
        executable = scratch / 'Launcher.version-test.exe'
        source.write_text(rendered, encoding='utf-8')
        subprocess.run([
            str(compiler), '/nologo', '/target:winexe', '/platform:x64', '/optimize+',
            '/reference:System.Windows.Forms.dll', '/utf8output', '/codepage:65001',
            '/out:' + str(executable), str(source),
        ], check=True, capture_output=True, timeout=60)
        escaped = str(executable).replace("'", "''")
        query = ("$v=[Diagnostics.FileVersionInfo]::GetVersionInfo('%s');"
                 "Write-Output ($v.FileVersion + '|' + $v.ProductVersion)" % escaped)
        result = subprocess.run(
            [str(POWERSHELL), '-NoProfile', '-Command', query],
            capture_output=True, text=True, timeout=30, check=True)
        file_version, product_version = result.stdout.strip().split('|', 1)
        assert file_version == expected
        assert product_version == version


def test_portable_parts_stay_in_release_folder():
    if os.name != 'nt':
        return
    script = APP / 'tools/Merge-PortableParts.ps1'
    with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='delivery-parts-', ignore_cleanup_errors=True) as directory:
        release = Path(directory)
        archive_name = 'BVWA-Windows-x64.zip'
        archive_data = b'portable archive bytes for merge test'
        chunks = (archive_data[:13], archive_data[13:])
        parts = []
        for number, data in enumerate(chunks, 1):
            path = release / ('%s.%03d' % (archive_name, number))
            path.write_bytes(data)
            parts.append({'name': path.name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
        metadata = {
            'archive': {'name': archive_name, 'bytes': len(archive_data),
                        'sha256': hashlib.sha256(archive_data).hexdigest()},
            'parts': parts,
        }
        inventory = release / 'release-assets.json'
        inventory.write_text(json.dumps(metadata), encoding='utf-8')

        def run_merge(output, merge_script=script):
            return subprocess.run([
                str(POWERSHELL), '-NoProfile', '-ExecutionPolicy', 'Bypass',
                '-File', str(merge_script), '-FirstPart', str(release / (archive_name + '.001')),
                '-Output', str(output),
            ], capture_output=True, text=True, timeout=60)

        output = release / 'merged.zip'
        result = run_merge(output)
        assert result.returncode == 0, result.stderr + result.stdout
        assert output.read_bytes() == archive_data

        # Inject another writer exactly at the publication boundary. A failed
        # non-overwriting move must only clean our temporary file.
        race_script = release / 'merge-race.ps1'
        source = script.read_text(encoding='utf-8-sig')
        boundary = '    [IO.File]::Move($temporaryPath, $outputPath)'
        assert source.count(boundary) == 1
        race_script.write_text(source.replace(boundary,
            "    [IO.File]::WriteAllText($outputPath, 'concurrent output')\n" + boundary), encoding='utf-8-sig')
        race_output = release / 'concurrent.zip'
        result = run_merge(race_output, race_script)
        assert result.returncode != 0
        assert race_output.read_text(encoding='utf-8-sig') == 'concurrent output'
        assert not list(release.glob('.bvwa-merge-*.tmp'))

        for bad_name in ('..\\outside.bin', 'C:\\outside.bin',
                         archive_name + '.001:stream', 'nested/' + archive_name + '.001'):
            bad = dict(metadata)
            bad['parts'] = [dict(parts[0], name=bad_name), dict(parts[1])]
            inventory.write_text(json.dumps(bad), encoding='utf-8')
            rejected = release / ('rejected-' + str(abs(hash(bad_name))) + '.zip')
            result = run_merge(rejected)
            assert result.returncode != 0, bad_name
            assert not rejected.exists()

        inventory.write_text(json.dumps(metadata), encoding='utf-8')
        first = release / (archive_name + '.001')
        backup = first.read_bytes()
        outside = release / 'outside.bin'
        outside.write_bytes(backup)
        first.unlink()
        try:
            os.symlink(outside, first)
        except OSError:
            first.write_bytes(backup)
        else:
            rejected = release / 'linked.zip'
            result = run_merge(rejected)
            assert result.returncode != 0, 'Linked part was accepted'
            assert not rejected.exists()
            first.unlink()
            first.write_bytes(backup)

        metadata['archive'] = dict(metadata['archive'], sha256='f' * 64)
        inventory.write_text(json.dumps(metadata), encoding='utf-8')
        rejected = release / 'bad-final.zip'
        result = run_merge(rejected)
        assert result.returncode != 0
        assert not rejected.exists(), 'Incomplete output was retained after checksum failure'
        assert not list(release.glob('.bvwa-merge-*.tmp'))


if __name__ == '__main__':
    test_catalog_binding_and_archive_fail_closed()
    test_launcher_metadata_is_rendered_from_version_json()
    test_portable_parts_stay_in_release_folder()
    print('PASS: runtime catalog, launcher metadata and portable part path integrity')
