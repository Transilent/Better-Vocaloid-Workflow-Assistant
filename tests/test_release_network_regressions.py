"""Offline regression coverage for release discovery, transfers and metadata stamping."""
from functools import partial
import hashlib
from http.client import IncompleteRead
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request
import zipfile

from tools import build_runtime_patch, build_update_catalog, update_apply
from vwa.app import full_package_migrator as migrator, mirror_probe, operation_diagnostics as diag
from vwa.app import optional_components, parallel_download, updater, vwa_config, vwa_net
from vwa.preparation import download_sources


VERSION = '4.1.0-beta.3'
ORIGIN = updater.asset_url(VERSION, 'release-assets.json')
MODEL_BASE = 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/' + 'a' * 40 + '/v' + VERSION
BASE = {'id': 'modelscope', 'base_url': MODEL_BASE}
R2 = {'id': 'r2', 'base_url': 'https://release.r2.dev/v' + VERSION}
CDN = 'https://public_cdn.oss.aliyuncs.com/files/a%2525b/?signature=opaque'


class Response(io.BytesIO):
    def __init__(self, data=b'', *, status=200, url=ORIGIN, **headers):
        super().__init__(data)
        self.status, self.url, self.headers = status, url, headers

    def geturl(self):
        return self.url


class ReleaseNetworkRegressionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_default_custom_and_legacy_proxy(self):
        with patch.object(vwa_net, 'ROOT', self.root):
            self.assertEqual(vwa_net._proxy_preferences(), ('system', ''))
            with patch('urllib.request.getproxies', return_value={'https': 'http://system.example.org:8080'}), \
                 patch('urllib.request.build_opener') as build:
                vwa_net.direct_urlopen(ORIGIN, public_download=True)
                self.assertEqual(build.call_args.args[0].proxies, {'https': 'http://system.example.org:8080'})
                vwa_net.direct_urlopen(ORIGIN, allow_system_proxy=False)
                self.assertEqual(build.call_args.args[0].proxies, {})
            config = self.root / 'config.json'
            for key in ('proxy_url', 'network_proxy_url'):
                config.write_text(json.dumps({'network_proxy_mode': 'custom', key: 'http://legacy.example.org:8080'}))
                self.assertEqual(vwa_net._proxy_preferences(), ('custom', 'http://legacy.example.org:8080'))
            vwa_config.save_config_changes({'network_proxy_url': 'http://saved.example.org:8080',
                                            'download_source': 'ghfast'}, self.root)
            network = json.loads(config.read_text())['network_storage']
            self.assertEqual(network['preferred_mirror'], 'mirror')
            self.assertEqual(network['proxy_url'], 'http://saved.example.org:8080')

    def test_read_small_direct_uses_custom_proxy_and_mirror_metadata_uses_pinned_route(self):
        with patch.object(vwa_net, '_proxy_preferences', return_value=('custom', 'http://proxy.example.org:8080')), \
             patch('urllib.request.build_opener') as build:
            build.return_value.open.side_effect = lambda *_a, **_kw: Response(b'{}')
            self.assertEqual(download_sources.read_small(ORIGIN, 'direct', mirror_bases=[BASE]), b'{}')
            self.assertEqual(build.call_args.args[0].proxies['https'], 'http://proxy.example.org:8080')
            self.assertEqual(build.return_value.open.call_args.args[0].full_url, ORIGIN)
            download_sources.read_small(ORIGIN, 'modelscope', mirror_bases=[R2, BASE])
            self.assertEqual(build.return_value.open.call_args.args[0].full_url, MODEL_BASE + '/release-assets.json')

    def test_trace_composes_proxy_safe_redirect_and_existing_hook(self):
        journal = Mock()
        hook = Mock()
        token = diag.bind(journal, {'id': 'aabbccddeeff'})
        self.addCleanup(diag.unbind, token)
        opener = partial(vwa_net.direct_urlopen, public_download=True, on_redirect=hook)
        trace = diag.DownloadTrace(opener, ORIGIN, {'name': 'VWA-Windows-x64-Core.zip'}, 'single')

        def open_with_handlers(proxy, redirects):
            self.assertEqual(proxy.proxies['https'], 'http://proxy.example.org:8080')

            def open_redirect(request, timeout):
                follow = redirects.redirect_request(request, None, 302, '', {'Location': CDN}, CDN)
                return Response(url=follow.full_url)

            return Mock(open=open_redirect)

        with patch.object(vwa_net, '_proxy_preferences', return_value=('custom', 'http://proxy.example.org:8080')), \
             patch('urllib.request.build_opener', side_effect=open_with_handlers):
            with trace.open(Request(ORIGIN), timeout=3) as response:
                self.assertEqual(response.geturl(), CDN)
        self.assertEqual(trace.redirects, ['public_cdn.oss.aliyuncs.com'])
        hook.assert_called_once_with(CDN)
        redirect = vwa_net._PublicDownloadRedirects(hook)
        for unsafe in ('http://cdn.example.org/file', 'https://127.0.0.1/file', 'https://192.168.1.2/file',
                       'https://host.internal/file', 'https://user@cdn.example.org/file',
                       'https://cdn.example.org/a%255cb', 'https://cdn.example.org/a%250ab',
                       'https://cdn.example.org/%252e%252e/file', 'https://cdn.example.org/file#', '../file'):
            with self.subTest(unsafe=unsafe), self.assertRaises(OSError):
                redirect.redirect_request(Request(ORIGIN), None, 302, '', {'Location': unsafe}, unsafe)
        hook.assert_called_once()
        for catalog_url in (CDN.split('?')[0], 'https://cdn.example.org/a%2525b'):
            with self.assertRaises(ValueError):
                vwa_net.public_mirror_url(catalog_url, base=True)

    def test_channel_discovery_fallback_preserves_only_immutable_modelscope_bases(self):
        manifest = {'schema': 1, 'channels': {'beta': {'version': VERSION, 'mirror_bases': [
            {**BASE, 'base_url': MODEL_BASE.replace('a' * 40, 'master')}, BASE]}}}
        calls = []

        def reader(url, source, **options):
            calls.append((url, source, options))
            if url == updater.CHANNELS_URL:
                raise OSError('GitHub unavailable')
            return json.dumps(manifest if url == updater.MODELSCOPE_CHANNELS_URL else {'version': VERSION}).encode()

        with patch.object(updater, 'is_newer', return_value=True), \
             patch.object(updater, 'compatible_update', return_value=None) as compatible:
            self.assertEqual(updater.check_release('auto', reader, channel='beta')['version'], VERSION)
        pinned = [{**BASE, 'priority': 100, 'region': 'global'}]
        self.assertEqual([call[0] for call in calls], [updater.CHANNELS_URL, updater.MODELSCOPE_CHANNELS_URL, ORIGIN])
        self.assertEqual(calls[-1][2]['mirror_bases'], pinned)
        self.assertEqual(compatible.call_args.args[0]['mirror_bases'], pinned)

    def test_migrator_merges_mirror_tiers_and_checks_content_range(self):
        (self.root / 'config.json').write_text(json.dumps({'download_source': 'direct', 'network_storage': {
            'preferred_mirror': 'modelscope', 'proxy_mode': 'custom', 'proxy_url': 'http://proxy.example.org:8080',
            'max_parallel_downloads': 7}}))
        self.assertEqual(migrator.load_network_preferences(self.root), {'source': 'modelscope', 'proxy_mode': 'custom',
                         'proxy_url': 'http://proxy.example.org:8080', 'workers': 7})
        name = 'VWA-Windows-x64-Core.zip'
        payload = b'archive'
        asset = {'name': name, 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        meta = {'version': VERSION, 'variant': 'core', 'runtime_sha256': 'a' * 64,
                'portable_metadata': {'mirror_bases': [R2]},
                'archive': {**asset, 'mirrors': [{'id': 'modelscope', 'url': MODEL_BASE + '/' + name, 'priority': 1}]},
                'parts': [{**asset, 'name': name + '.001'}]}
        reader = Mock(return_value={'version': VERSION, 'mirror_bases': [R2], 'portable_variants': {'core': meta}})
        plan = migrator.fetch_portable_plan(VERSION, 'core', source='modelscope', reader=reader, mirror_bases=[BASE])
        reader.assert_called_once_with(ORIGIN, 'modelscope', mirror_bases=[BASE])
        part = plan['parts'][0]
        self.assertEqual([row['url'] for row in part['mirrors']],
                         [MODEL_BASE + '/' + part['name'], R2['base_url'] + '/' + part['name']])

        def opening(request, timeout):
            self.assertEqual(request.get_header('Accept-encoding'), 'identity')
            return Response(payload[1:], status=206, **{'Content-Range': 'bytes 0-5/7'})

        partial_file = self.root / 'archive.part'
        partial_file.write_bytes(payload[:1])
        with self.assertRaisesRegex(OSError, 'Content-Range'):
            migrator._download_stream([ORIGIN], partial_file, len(payload), opener=Mock(open=opening),
                                      progress_cb=lambda *_: None, check_cancel=None)
        self.assertEqual(partial_file.read_bytes(), payload[:1])

    def test_mirror_cooldown_recovery_and_403(self):
        url = MODEL_BASE + '/asset.zip'
        mirror_probe.demote_host(url, throughput_bps=25, root=self.root, now=1000)
        bare = url.replace('www.modelscope.cn', 'modelscope.cn')
        mirror_probe.record_host_result(bare, ok=True, root=self.root, now=1010)
        self.assertTrue(mirror_probe.load_health_cache(root=self.root, now=1899)['modelscope.cn']['demoted'])
        self.assertEqual(mirror_probe.load_health_cache(root=self.root, now=1901), {})
        mirror_probe.record_host_result(bare, ok=True, throughput_bps=500000, root=self.root, now=1020)
        self.assertNotIn('demoted', mirror_probe.load_health_cache(root=self.root, now=1021)['modelscope.cn'])
        with patch.object(mirror_probe, 'direct_urlopen', side_effect=HTTPError(url, 403, '', {}, None)) as opening:
            self.assertFalse(mirror_probe._default_head_probe(url)[0])
        self.assertIs(opening.call_args.kwargs['allow_system_proxy'], True)
        self.assertIs(opening.call_args.kwargs['public_download'], True)

    def test_multiroute_transient_retry_and_weak_etag(self):
        data = b'x' * 1024
        item = {'name': 'asset.bin', 'url': ORIGIN, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
        requests = []

        def opener(request, timeout):
            requests.append(request.full_url)
            self.assertEqual(request.full_url, ORIGIN)
            if request.get_header('Range') == 'bytes=0-0':
                return Response(data[:1], status=206, **{'Content-Range': 'bytes 0-0/1024', 'ETag': 'W/"weak"'})
            self.assertIsNone(request.get_header('If-range'))
            if len(requests) == 2:
                raise IncompleteRead(b'', len(data))
            return Response(data, status=206, **{'Content-Range': 'bytes 0-1023/1024'})

        mirror_probe.demote_host(ORIGIN, throughput_bps=0, root=self.root)
        path = parallel_download.download(item, self.root, lambda *_: None, source='modelscope', workers=1,
                                          opener=opener, routes=[ORIGIN, CDN], segment_bytes=1024, health_root=self.root)
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual(requests, [ORIGIN] * 3)
        self.assertNotIn('demoted', mirror_probe.load_health_cache(root=self.root)['github.com'])

    def test_diagnostics_allowlisted_failure_and_public_assets(self):
        name = diag.ROOT / 'src/vwa/app/download_fixture.py'
        try:
            exec(compile('raise ValueError()', str(name), 'exec'), {})
        except ValueError as error:
            self.assertEqual(diag.failure_fields(error)['frames'], [[name.name, 1]])
        sensitive = r'C:\Users\Fixture\private lyrics and secret_token password'
        error = subprocess.CalledProcessError(-9, ['fixture'], stderr=f'OSError: {sensitive}\nWinError 32')
        fields = diag.failure_fields(error, phase='download')
        self.assertEqual((fields['exit_code'], fields['phase']), (-9, 'download'))
        self.assertEqual(fields['stderr_tail'], 'OSError\nWinError 32')
        self.assertNotIn('Fixture', json.dumps(fields))
        self.assertLessEqual(len(diag.failure_fields(stderr_tail='PermissionError ' * 500)['stderr_tail'].encode()), 2048)
        for name in ('VWA-App-Update-v4.0.0-beta.3.zip', 'VWA-Windows-x64-Core.zip.001',
                     'VWA-Repair-native-audio-1234567890abcedf.zip', 'VWA-Repair-kashi_g2p-31b5cd2c6c11c256.zip',
                     'onnxruntime_webgpu-1.0-cp312-win_amd64.whl',
                     'UVR_MDXNET_Main.onnx', 'mdx-model-data.json'):
            self.assertEqual(diag.download_file({'name': name}), name)

    def test_two_phase_stamping_updates_all_metadata_and_checksum_listing(self):
        manifest = self.root / 'runtime.json'
        manifest.write_text('{"entries": []}')
        name = 'VWA-Windows-x64-Core.zip'
        payload = b'already built'
        (self.root / name).write_bytes(payload)
        metadata = {'version': VERSION, 'variant': 'core', 'runtime_sha256': update_apply.sha(manifest),
                    'archive': {'name': name, 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}}
        channels = self.root / 'channels.json'
        metadata_file = self.root / 'portable-metadata-core.json'
        metadata_file.write_text(json.dumps({**metadata, 'portable_downloads': {'core': metadata}}))
        build_update_catalog.build(self.root, VERSION, portable_variants={'core': metadata},
                                   target_manifest=manifest, channels_manifest=channels)
        build_update_catalog.update_channels_manifest(channels, version='4.0.1')
        sums = self.root / 'SHA256SUMS.txt'
        sums.write_text('old checksum list')
        original = {path: path.read_bytes() for path in (self.root / 'release-assets.json', metadata_file, channels, sums)}
        replace = build_update_catalog.os.replace

        def replace_metadata(source, destination):
            if destination == metadata_file:
                raise PermissionError('fixture locked metadata')
            replace(source, destination)

        with patch.object(build_update_catalog.os, 'replace', side_effect=replace_metadata), self.assertRaises(PermissionError):
            build_update_catalog.stamp_mirrors(self.root, VERSION, [BASE], target_manifest=manifest)
        self.assertEqual({path: path.read_bytes() for path in original}, original)
        catalog = build_update_catalog.stamp_mirrors(self.root, VERSION, [BASE], target_manifest=manifest)
        bases = catalog['mirror_bases']
        self.assertEqual(catalog['portable_variants']['core']['mirror_bases'], bases)
        self.assertEqual(catalog['portable_downloads']['core']['mirror_bases'], bases)
        stamped = json.loads(metadata_file.read_text())
        self.assertEqual(stamped['mirror_bases'], bases)
        self.assertEqual(stamped['portable_downloads']['core']['mirror_bases'], bases)
        rows = json.loads(channels.read_text())['channels']
        self.assertEqual(rows['stable']['version'], '4.0.1')
        self.assertEqual(rows['beta']['mirror_bases'], bases)
        for path in (metadata_file, channels, self.root / 'release-assets.json', self.root / name):
            self.assertIn(f'{update_apply.sha(path)}  {path.name}', sums.read_text())
        self.assertEqual((self.root / name).read_bytes(), payload)

    def test_runtime_patch_removal_and_wheel_static_libraries(self):
        dependencies = self.root / 'dependencies'
        dependencies.mkdir()
        manifest = dependencies / 'manifest.json'
        manifest.write_text('{"entries": []}')
        source = self.root / 'old.json'
        source.write_text(json.dumps({'entries': [{'file': 'dependencies/ffmpeg/unused.dll',
                                                   'bytes': 1, 'sha256': 'a' * 64}]}))
        removed = {'file': 'src/vwa/app/discontinued.py', 'bytes': 7, 'sha256': 'b' * 64}
        previous = self.root / 'previous.json'
        previous.write_text(json.dumps({'entries': [removed]}))
        names = sorted(update_apply.QUICK_PROGRAM_REQUIRED)
        portable = self.root / 'portable-files.json'
        portable.write_text(json.dumps({'entries': [{'file': name, 'source': name} for name in names]}))
        version = self.root / 'version.json'
        version.write_text(json.dumps({'version': VERSION, 'desktop_frontend': 'quick', 'qt_version': '6.10.3'}))
        output = self.root / update_apply.RUNTIME_PATCH_NAME
        with patch.object(build_runtime_patch, 'inventory_path', side_effect=lambda name: self.root / name):
            build_runtime_patch.build(output, source, target_root=self.root, previous_inventory=previous)
        with zipfile.ZipFile(output) as archive:
            self.assertIn(removed, json.loads(archive.read('runtime-patch.json'))['removed'])

        wheel = self.root / 'torch.whl'
        with zipfile.ZipFile(wheel, 'w') as archive:
            archive.writestr('torch/lib/torch.lib', b'development archive')
            archive.writestr('torch.data/platlib/torch/lib/torch_cuda.LIB', b'import archive')
            archive.writestr('torch/lib/torch.dll', b'runtime')
        output = self.root / 'packages'
        optional_components.extract_wheel(wheel, output)
        self.assertEqual([path.name for path in (output / 'torch/lib').iterdir()], ['torch.dll'])

    def test_update_apply_retains_proxy_for_modelscope_and_reads_beta_catalog(self):
        payload = b'program archive fixture'
        item = {'version': VERSION, 'name': 'VWA-Program-Update.zip', 'mirror_bases': [BASE],
                'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        progress = Mock()
        with patch.object(vwa_net, 'direct_urlopen', return_value=Response(payload)) as opening:
            target = update_apply._artifact_download(item, self.root, progress, None, 'modelscope', runtime=False)
        self.assertEqual(target.read_bytes(), payload)
        self.assertEqual(opening.call_args.args[0].full_url, MODEL_BASE + '/' + item['name'])
        self.assertIs(opening.call_args.kwargs['allow_system_proxy'], True)
        self.assertIn('ModelScope', progress.call_args.args[-1])
        catalog = update_apply.read_release_catalog('direct', opener=Mock(return_value=Response(
            json.dumps({'version': VERSION}).encode())))
        self.assertEqual(catalog['version'], VERSION)

    def test_locked_rollback_file_does_not_block_later_files(self):
        blocked, writable = self.root / 'blocked', self.root / 'writable'
        saved = self.root / 'saved'
        saved.write_text('original')
        copy = update_apply.shutil.copy2

        def restore(source, destination):
            if destination == blocked:
                raise PermissionError('fixture locked file')
            return copy(source, destination)

        with patch.object(update_apply.shutil, 'copy2', side_effect=restore), self.assertLogs('tools.update_apply'):
            update_apply._rollback_files([(writable, saved, True), (blocked, saved, True)])
        self.assertEqual(writable.read_text(), 'original')


if __name__ == '__main__':
    unittest.main()
