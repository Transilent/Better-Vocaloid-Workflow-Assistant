"""Update discovery, hash validation, state preservation and transaction rollback."""
import unittest
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import subprocess
from unittest.mock import patch
import zipfile

APP = Path(__file__).resolve().parents[1]
from vwa.app import updater
from vwa.preparation.download_sources import accelerated_url, download_urls
from tools import update_apply as ua
from tools.update_apply import apply_update


class UpdatesTests(unittest.TestCase):
    def test_version_ordering_and_mirror_routing(self):
        assert updater.is_newer('0.3.0', '0.3.0-preview.1')
        assert not updater.is_newer('0.2.0', '0.3.0-preview.1')
        assert updater.is_newer('0.3.0-preview.10', '0.3.0-preview.2')
        assert accelerated_url('https://github.com/a/b/releases/download/v1/x.zip') == 'https://api.gitproxy.dev/github.com/a/b/releases/download/v1/x.zip'
        assert accelerated_url('https://huggingface.co/a/b/resolve/commit/x.bin?download=true') == 'https://hf-mirror.com/a/b/resolve/commit/x.bin?download=true'
        for url in ('https://github.com.evil.test/file', 'https://user:password@github.com/file', 'http://github.com/file', 'https://download.pytorch.org/a.whl'):
            assert accelerated_url(url) == url
        assert len(download_urls('https://github.com/a/b', 'auto')) == 2
        assert len(download_urls('https://github.com/a/b', 'direct')) == 1

    def test_archive_inventory_boundaries(self):
        # Validate the future archive inventory without creating a distributable package.
        inventory = json.loads((APP / 'packaging/portable-files.json').read_text(encoding='utf-8'))['entries']
        from vwa.app.common import file_hash
        from tools.update_apply import validate_file
        for entry in inventory:
            if entry['file'] == 'config.json' or entry['file'].startswith(('dependencies/', 'models/', 'vendor/')):
                continue
            source = APP / entry['source']
            if not source.is_file() and entry['file'].startswith('components/native-audio/'):
                runtime_key = {'vwa_native_output.dll': 'VWA_MIXDOWN_NATIVE_DLL',
                               'vwa_chorus_pitch.dll': 'VWA_CHORUS_PITCH_DLL'}.get(source.name)
                source = Path(os.environ.get(runtime_key, str(source))) if runtime_key else source
            if source.is_file():
                validate_file({'file': entry['file'], 'bytes': source.stat().st_size, 'sha256': file_hash(source)})
            else:
                assert entry['file'] == 'VWA.exe' or entry['file'].startswith(('components/native-audio/', 'runtime/qt6/')), entry
                validate_file({'file': entry['file'], 'bytes': 1, 'sha256': '0' * 64})
        # The current MCP implementation is part of the canonical program tree.
        mcp = APP / 'src/vwa/mcp/server.py'
        validate_file({'file': 'src/vwa/mcp/server.py', 'bytes': mcp.stat().st_size, 'sha256': file_hash(mcp)})
        for forbidden in ('docs', 'docs/', 'docs/AgentMCP.zh-CN.md.bak', 'docs/Other.md',
                          'packaging', 'packaging/', 'packaging/agent-mcp.example.json.bak',
                          'tools', 'tools/', 'tools/Setup-AgentMCP.ps1.bak',
                          'assets/agent-mcp/evil.svg'):
            try:
                validate_file({'file': forbidden, 'bytes': 1, 'sha256': '0' * 64})
                raise AssertionError('Directory-wide or unlisted MCP update destination accepted: ' + forbidden)
            except ValueError:
                pass
        for script, name in (('build_app_update.py', 'BVWA-App-Update.zip'), ('build_portable.py', 'gate-test.zip')):
            target = APP / 'work' / name
            assert not target.exists()
            result = subprocess.run([sys.executable, '-B', str(APP / 'tools' / script), '--output', str(target)],
                                    capture_output=True, timeout=20)
            assert result.returncode == 2 and b'Local user testing must be confirmed' in result.stderr
            assert not target.exists(), 'Archive creation must wait for user testing confirmation'

    def test_staged_verification_rollback_and_hash_rejection(self):
        from vwa.app.common import file_hash
        IDENTITY = {'desktop_frontend': 'quick', 'qt_version': '6.10.3'}
        with tempfile.TemporaryDirectory(prefix='app-update-', dir=APP / 'work', ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            (root / 'dependencies').mkdir()
            (root / 'dependencies/manifest.json').write_bytes(b'fixed-runtime')
            runtime = hashlib.sha256(b'fixed-runtime').hexdigest()
            kept = {'config.json': b'user settings', 'jobs/song.mid': b'user song',
                    'user-presets/library.json': b'private preset library',
                    'user-presets/documents/user-preset.json': b'private preset work',
                    'cache/browser-profile/session': b'private login',
                    'dependencies/optional/model.bin': b'installed optional model'}
            for name, data in kept.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            (root / 'src/vwa/app').mkdir(parents=True)
            (root / 'src/vwa/app/launch.py').write_bytes(b'OLD APP')
            (root / 'version.json').write_text(json.dumps({'version': '4.0.0', **IDENTITY}), encoding='utf-8')

            def package(files, version='9.9.9'):
                files = {**dict.fromkeys(ua.QUICK_PROGRAM_REQUIRED, b'canonical fixture'), **files}
                files['version.json'] = json.dumps({'version': version, **IDENTITY}).encode()
                buffer = io.BytesIO()
                entries = [{'file': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                           for name, data in files.items()]
                with zipfile.ZipFile(buffer, 'w') as zipped:
                    for name, data in files.items():
                        zipped.writestr(name, data)
                    zipped.writestr('update-inventory.json', json.dumps({'version': version,
                                      'runtime_sha256': runtime, 'entries': entries, **IDENTITY}))
                data = buffer.getvalue()
                release = {'version': version, 'available': True, 'update': {'name': updater.UPDATE_NAME,
                           'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(), 'runtime_sha256': runtime, **IDENTITY}}
                def download(item, target, progress, check, source):
                    assert item['sha256'] == hashlib.sha256(data).hexdigest()
                    target.mkdir(parents=True, exist_ok=True)
                    archive = target / item['name']
                    archive.write_bytes(data)
                    return archive
                return release, download

            files = {'src/vwa/app/launch.py': b'NEW APP', 'version.json': json.dumps({'version': '9.9.9', **IDENTITY}).encode(),
                     'assets/app.png': b'<png/>'}
            release, download = package(files)
            plan = updater.prepare_update(release, root=root, downloader=download)
            assert (root / 'src/vwa/app/launch.py').read_bytes() == b'OLD APP', 'Downloading must not install or overwrite the running app'
            assert updater.pending_update(root)['version'] == '9.9.9'
            with patch.object(ua, 'installation_busy', return_value=False):
                assert apply_update(plan)['state'] == 'passed'
            assert all((root / n).read_bytes() == data for n, data in files.items())
            assert all((root / n).read_bytes() == data for n, data in kept.items())
            assert updater.pending_update(root) is None

            # A preserved plan must never replay an older or same program version, and
            # rejection must not delete its stage or another pending task.
            release_next, download_next = package({'src/vwa/app/launch.py': b'NEXT APP', 'version.json': b'{"version":"10.0.0"}'}, '10.0.0')
            next_plan = updater.prepare_update(release_next, root=root, downloader=download_next)
            pending = root / 'cache/updates/pending.json'
            verified_receipt = pending.read_text(encoding='utf-8')
            def receipt_for(plan, version):
                return json.dumps({'plan': str(plan), 'version': version, 'plan_sha256': file_hash(plan)})
            staged_app = next_plan.parent / 'files/src/vwa/app/launch.py'
            staged_bytes = staged_app.read_bytes()
            installed_bytes = (root / 'version.json').read_bytes()
            for installed in ('10.0.0', '10.0.1'):
                (root / 'version.json').write_text(json.dumps({'version': installed, **IDENTITY}), encoding='utf-8')
                pending.write_text(verified_receipt, encoding='utf-8')
                assert updater.pending_update(root) is None, 'Old or same pending must not be recovered'
                assert not pending.exists()
                diagnostic = json.loads((root / 'cache/updates/pending-rejected.json').read_text(encoding='utf-8'))
                assert diagnostic['reason'] == 'target_not_newer' and diagnostic['installed_version'] == installed
                assert next_plan.is_file() and staged_app.read_bytes() == staged_bytes

            other_plan = root / 'cache/updates/stage-version-other/plan.json'
            other_plan.parent.mkdir(parents=True)
            other_plan.write_text(json.dumps({'root': str(root), 'version': '99.0.0', 'entries': []}), encoding='utf-8')
            pending.write_text(json.dumps({'plan': str(other_plan), 'version': '99.0.0'}), encoding='utf-8')
            with patch.object(Path, 'replace') as replace:
                try:
                    apply_update(next_plan)
                    raise AssertionError('Old program plan applied')
                except ValueError as error:
                    assert '不高于当前安装版本' in str(error)
                replace.assert_not_called()
            assert json.loads(pending.read_text())['plan'] == str(other_plan), 'A different pending task must survive rejection'
            assert (root / 'src/vwa/app/launch.py').read_bytes() == b'NEW APP'
            assert next_plan.is_file() and staged_app.read_bytes() == staged_bytes

            pending.write_text(verified_receipt, encoding='utf-8')
            try:
                apply_update(next_plan)
                raise AssertionError('Same/old program plan applied')
            except ValueError:
                pass
            assert not pending.exists(), 'Only the rejected matching receipt is cleared'
            assert next_plan.is_file() and staged_app.read_bytes() == staged_bytes

            legacy_plan = root / 'cache/updates/stage-legacy-plan/plan.json'
            legacy_plan.parent.mkdir(parents=True)
            legacy_plan.write_text(json.dumps({'root': str(root), 'runtime_sha256': runtime, 'entries': [], **IDENTITY}), encoding='utf-8')
            pending.write_text(receipt_for(legacy_plan, '10.1.0'), encoding='utf-8')
            assert updater.pending_update(root) is None, 'A plan without its own version is not executable'
            assert not pending.exists() and legacy_plan.is_file()
            diagnostic = json.loads((root / 'cache/updates/pending-rejected.json').read_text(encoding='utf-8'))
            assert diagnostic['reason'] == 'missing_plan_version'

            mismatch_plan = root / 'cache/updates/stage-version-mismatch/plan.json'
            mismatch_plan.parent.mkdir(parents=True)
            mismatch_plan.write_text(json.dumps({'root': str(root), 'version': '10.2.0', 'entries': [], **IDENTITY}), encoding='utf-8')
            pending.write_text(receipt_for(mismatch_plan, '10.3.0'), encoding='utf-8')
            assert updater.pending_update(root) is None
            assert not pending.exists() and mismatch_plan.is_file()
            assert json.loads((root / 'cache/updates/pending-rejected.json').read_text(encoding='utf-8'))['reason'] == 'version_mismatch'

            wrong_root_plan = root / 'cache/updates/stage-wrong-root/plan.json'
            wrong_root_plan.parent.mkdir(parents=True)
            wrong_root_plan.write_text(json.dumps({'root': str(root / 'different-app'), 'version': '10.4.0', 'entries': []}), encoding='utf-8')
            pending.write_text(json.dumps({'plan': str(wrong_root_plan), 'version': '10.4.0'}), encoding='utf-8')
            assert updater.pending_update(root) is None
            assert not pending.exists() and wrong_root_plan.is_file()
            assert json.loads((root / 'cache/updates/pending-rejected.json').read_text(encoding='utf-8'))['reason'] == 'invalid_plan'

            (root / 'version.json').write_bytes(installed_bytes)
            pending.write_text(verified_receipt, encoding='utf-8')
            assert updater.pending_update(root)['plan'] == str(next_plan)

            for forbidden in ('config.json', 'jobs/song.mid', 'user-presets/library.json',
                              '../outside.py', 'dependencies/optional/model.bin'):
                bad_release, bad_download = package(dict(files, **{forbidden: b'BAD'}), '10.0.0')
                try:
                    updater.prepare_update(bad_release, root=root, downloader=bad_download)
                    raise AssertionError('Disallowed update destination accepted')
                except ValueError:
                    pass
                assert all((root / n).read_bytes() == data for n, data in kept.items())

            release, download = package({'src/vwa/app/launch.py': b'ANOTHER APP', 'version.json': b'{"version":"10.0.0"}'}, '10.0.0')
            plan = updater.prepare_update(release, root=root, downloader=download)
            old = {name: (root / name).read_bytes() for name in ('src/vwa/app/launch.py', 'version.json')}
            replace = Path.replace
            def fail_second(path, destination):
                if path.name in ('version.json.vwa-update', 'version.json.bvwa-update'):
                    raise PermissionError('simulated locked file')
                return replace(path, destination)
            with patch.object(Path, 'replace', fail_second), patch.object(ua, 'installation_busy', return_value=False):
                try:
                    apply_update(plan)
                    raise AssertionError('Failed update was accepted')
                except PermissionError:
                    pass
            assert all((root / n).read_bytes() == data for n, data in old.items()), 'Failed update must restore all previous files'
            assert all((root / n).read_bytes() == data for n, data in kept.items())
            assert updater.pending_update(root) is None, 'Failed updates must not be offered repeatedly'
            first_backups = set(plan.parent.glob('backup-*'))
            assert len(first_backups) == 1
            with patch.object(ua, 'installation_busy', return_value=False):
                assert apply_update(plan)['state'] == 'passed', 'The same verified plan must remain retryable after rollback'
            assert len(set(plan.parent.glob('backup-*')) - first_backups) == 1
            assert all((root / name).read_bytes() == data for name, data in kept.items())

            # Invalid JSON and invalid shapes must still produce a readable failure
            # receipt and clear only the failed plan's pending record.
            from tools import update_apply as helper
            for raw in (b'{broken', b'[]', b'{"root": "wrong", "version": "9.9.9"}'):
                broken = root / 'cache/updates/stage-broken/plan.json'
                broken.parent.mkdir(exist_ok=True)
                broken.write_bytes(raw)
                pending = root / 'cache/updates/pending.json'
                pending.write_text(json.dumps({'plan': str(broken), 'version': '9.9.9'}), encoding='utf-8')
                with patch.object(sys, 'argv', ['update_apply.py', '--plan', str(broken)]), \
                     patch.object(helper.subprocess, 'Popen') as restarted:
                    assert helper.main() == 1
                    restarted.assert_not_called()  # No launcher exists in this fixture.
                result = json.loads((root / 'cache/updates/last-result.json').read_text(encoding='utf-8'))
                assert result['state'] == 'failed' and result['error'] and result['version'] == '9.9.9'
                assert not pending.exists()
                assert all((root / name).read_bytes() == data for name, data in kept.items())
            other_plan = root / 'cache/updates/stage-other/plan.json'
            pending.write_text(json.dumps({'plan': str(other_plan), 'version': '10.0.0'}), encoding='utf-8')
            helper._clear_pending(root, broken)
            assert json.loads(pending.read_text())['version'] == '10.0.0'
            for invalid in ([], None, {'plan': None, 'version': '9.9.9'}, {'plan': str(broken), 'version': []},
                            {'plan': str(broken), 'version': 'invalid'}, {'plan': str(broken.parent/'not-a-plan.json'), 'version': '9.9.9'}):
                pending.write_text(json.dumps(invalid), encoding='utf-8')
                assert updater.pending_update(root) is None, 'Malformed local metadata must not prevent startup'
            pending.unlink()

            release, download = package({'src/vwa/app/launch.py': b'FUTURE APP', 'version.json': b'{"version":"11.0.0"}'}, '11.0.0')
            release['update']['sha256'] = '0' * 64
            def corrupted(item, target, progress, check, source):
                target.mkdir(parents=True, exist_ok=True)
                archive = target / item['name']
                archive.write_bytes(b'x' * item['bytes'])
                return archive
            try:
                updater.prepare_update(release, root=root, downloader=corrupted)
                raise AssertionError('Invalid update hash accepted')
            except ValueError:
                pass

    def test_release_api_fallback_and_legacy_metadata(self):
        def reader(url, source):
            if url == updater.API:
                raise OSError('simulated unavailable GitHub API')
            assert url.endswith('/latest/download/release-assets.json') and source == 'mirror'
            return json.dumps({'version': '9.9.9', 'update': {'name': updater.UPDATE_NAME}}).encode()
        assert updater.check_release('mirror', reader, channel='stable')['version'] == '9.9.9'

        def legacy_reader(url, source):
            if url == updater.API:
                raise OSError('simulated unavailable GitHub API')
            return json.dumps({'archive': {'name': 'BVWA-Windows-x64.zip'}, 'parts': [{'name': 'part'}]}).encode()
        legacy = updater.check_release('mirror', legacy_reader, channel='stable')
        assert legacy['legacy'] and not legacy['available'] and legacy['version'] is None
        print('PASS: update source routing, API fallback, staged verification, protected data, rollback and hash rejection')


if __name__ == '__main__':
    unittest.main()
