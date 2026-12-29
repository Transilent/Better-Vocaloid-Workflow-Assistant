"""Pure download-source routing tests; no GUI, model download or user state."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError
from urllib.parse import urlsplit

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from vwa.preparation import download_sources as sources
from vwa.app import updater


GITHUB_RELEASE = 'https://github.com/acme/tool/releases/download/v1.2.3/tool.zip'
GITHUB_RAW = 'https://raw.githubusercontent.com/acme/tool/main/README.md'
GITHUB_ARCHIVE = 'https://github.com/acme/tool/archive/refs/tags/v1.2.3.zip'
HF_RESOLVE = 'https://huggingface.co/acme/tool/resolve/0123/config.json'
PYPI_WHEEL = 'https://files.pythonhosted.org/packages/bc/4e/0c39ecb4c2e8b76a20364a112e332aaa198b50a11fe1b9d3a871ea836b48/pymss-2.1.8-py3-none-any.whl'
PYTORCH_CUDA = 'https://download.pytorch.org/whl/cu128/torch-2.7.1%2Bcu128-cp312-cp312-win_amd64.whl'
API_METADATA = 'https://api.github.com/repos/acme/tool/releases/latest'


class _Response(io.BytesIO):
    def __init__(self, data=b'{}', status=200, content_length=None):
        super().__init__(data)
        self.status = status
        self.headers = {}
        if content_length is not None:
            self.headers['Content-Length'] = str(content_length)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class DownloadSourceTests(unittest.TestCase):
    def test_public_options_and_legacy_modes(self):
        self.assertEqual(sources.SOURCE_OPTIONS[0][1], 'auto')
        self.assertEqual(sources.SOURCE_OPTIONS[1][1], 'direct')
        self.assertEqual(sources.SOURCE_OPTIONS[2][1], 'mirror')
        self.assertEqual(sources.SOURCE_OPTIONS[:3], (
            ("自动选择", "auto"), ("官方源直连", "direct"), ("优先加速源", "mirror")))
        self.assertEqual(sources.SOURCES, tuple(value for _, value in sources.SOURCE_OPTIONS))
        for source in sources.SOURCES:
            self.assertIn(source, sources.SOURCES)
            self.assertEqual(len(sources.source_options()), len(sources.SOURCES))
        self.assertEqual(sources.normalize_source('official'), 'direct')
        self.assertEqual(sources.normalize_source('ghproxy'), 'gh-proxy')
        self.assertEqual(sources.legacy_source('mirror'), 'mirror')
        self.assertEqual(sources.legacy_source('ghfast'), 'mirror')
        for alias in ('modelscope', 'modelscope.cn', 'www.modelscope.cn'):
            self.assertEqual(sources.normalize_source(alias), 'modelscope')
        with self.assertRaises(ValueError):
            sources.normalize_source('unknown')

    def test_old_single_route_api_is_unchanged(self):
        self.assertEqual(
            sources.accelerated_url(GITHUB_RELEASE),
            'https://api.gitproxy.dev/github.com/acme/tool/releases/download/v1.2.3/tool.zip')
        hf = HF_RESOLVE + '?download=true'
        self.assertEqual(
            sources.accelerated_url(hf),
            'https://hf-mirror.com/acme/tool/resolve/0123/config.json?download=true')
        self.assertEqual(len(sources.download_urls('https://github.com/a/b', 'auto')), 2)
        self.assertEqual(len(sources.download_urls('https://github.com/a/b', 'direct')), 1)

    def test_github_multi_route_order_and_explicit_sources(self):
        routes = sources.download_urls(GITHUB_RELEASE, 'auto')
        self.assertEqual(routes[0], GITHUB_RELEASE)
        self.assertIn('https://api.gitproxy.dev/github.com/acme/tool/releases/download/v1.2.3/tool.zip', routes)
        self.assertIn('https://gh-proxy.com/' + GITHUB_RELEASE, routes)
        self.assertFalse(any('ghfast.top' in url for url in routes))
        mirror = sources.download_urls(GITHUB_RELEASE, 'mirror')
        self.assertTrue(mirror[0].startswith('https://api.gitproxy.dev/'))
        self.assertIn(GITHUB_RELEASE, mirror)
        self.assertTrue(sources.download_urls(GITHUB_RELEASE, 'gh-proxy')[0].startswith('https://gh-proxy.com/'))
        self.assertEqual(sources.download_urls(GITHUB_RELEASE, 'ghfast'), mirror)
        self.assertEqual(sources.download_urls(GITHUB_RELEASE, 'hf-mirror'), [GITHUB_RELEASE])

    def test_huggingface_mirror_and_whitelisted_kinds(self):
        self.assertEqual(sources.public_download_kind(GITHUB_RELEASE), 'github-release')
        self.assertEqual(sources.public_download_kind(GITHUB_RAW), 'github-raw')
        self.assertEqual(sources.public_download_kind(GITHUB_ARCHIVE), 'github-archive')
        self.assertEqual(sources.public_download_kind(HF_RESOLVE), 'hf-resolve')
        auto = sources.download_urls(HF_RESOLVE, 'auto')
        self.assertEqual(auto, [HF_RESOLVE, 'https://hf-mirror.com/acme/tool/resolve/0123/config.json'])
        self.assertEqual(
            sources.download_urls(HF_RESOLVE, 'hf-mirror')[0],
            'https://hf-mirror.com/acme/tool/resolve/0123/config.json')

    def test_public_metadata_remains_direct(self):
        for source in sources.SOURCES:
            self.assertEqual(sources.download_urls(API_METADATA, source), [API_METADATA])

    def test_secrets_and_non_download_pages_are_never_rewritten(self):
        unsafe = (
            'https://user:pass@github.com/acme/tool/releases/download/v1/file.zip',
            'http://github.com/acme/tool/releases/download/v1/file.zip',
            GITHUB_RELEASE + '?token=secret',
            HF_RESOLVE + '?signature=private',
            'https://github.com/acme/tool/tree/main',
            'https://github.com/acme/tool/archive/refs/heads/%2E%2E/secret.zip',
            'https://files.pythonhosted.org/packages/aa/bb/readme.txt',
            'https://download.pytorch.org/whl/cu128/readme.txt',
        )
        for url in unsafe:
            for source in sources.SOURCES:
                routes = sources.download_urls(url, source)
                self.assertEqual(routes, [url], (source, url))
        self.assertEqual(sources.accelerated_url(GITHUB_RELEASE + '?token=secret'), GITHUB_RELEASE + '?token=secret')
        safe = HF_RESOLVE + '?download=true'
        self.assertIn('https://hf-mirror.com/', sources.download_urls(safe, 'mirror')[0])

    def test_source_names(self):
        self.assertEqual(sources.source_name('https://api.gitproxy.dev/github.com/a/b'), 'GitProxy')
        self.assertEqual(sources.source_name('https://gh-proxy.com/https://github.com/a/b'), 'GH-Proxy')
        self.assertEqual(sources.source_name('https://hf-mirror.com/a/b'), 'HF-Mirror')

    def test_read_small_retries_and_preserves_bounds(self):
        calls = []

        def opener(request, timeout):
            calls.append((request.full_url, request.headers, timeout))
            if len(calls) == 1:
                raise URLError('unavailable')
            return _Response(b'{"version":"1.0.0"}')

        data = sources.read_small(GITHUB_ARCHIVE, 'mirror', limit=1024, opener=opener)
        self.assertEqual(data, b'{"version":"1.0.0"}')
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][2], 12)
        self.assertNotIn('Authorization', calls[0][1])
        self.assertNotIn('Cookie', calls[0][1])

    def test_read_small_rejects_all_oversized_responses(self):
        def opener(_request, timeout):
            return _Response(b'x' * 17, content_length=17)

        with self.assertRaises(ValueError):
            sources.read_small(HF_RESOLVE, 'direct', limit=16, opener=opener)

    def test_read_small_reports_network_failure(self):
        opener = Mock(side_effect=URLError('offline'))
        with self.assertRaises(OSError):
            sources.read_small(GITHUB_RELEASE, 'direct', opener=opener)


    def test_stable_updater_explicit_source_prefers_published_inventory(self):
        calls = []

        def reader(url, source):
            calls.append((url, source))
            return json.dumps({'version': '9.9.9', 'release_notes': 'notes'}).encode()

        with patch.object(updater, 'is_newer', return_value=True), \
             patch.object(updater, 'compatible_update', return_value=None):
            result = updater.check_release('gh-proxy', reader, channel='stable')
        self.assertEqual(result['version'], '9.9.9')
        self.assertTrue(calls and calls[0][0].endswith('/release-assets.json'))
        self.assertEqual(calls[0][1], 'gh-proxy')
        self.assertTrue(all('api.github.com' not in url for url, _ in calls))

    def test_stable_updater_auto_starts_with_direct_metadata(self):
        calls = []

        def reader(url, source):
            calls.append((url, source))
            if url in (updater.MODELSCOPE_CHANNELS_URL, updater.CHANNELS_URL):
                raise OSError('channels unavailable')
            if url == updater.API:
                return json.dumps({'tag_name': 'v9.9.9', 'draft': False,
                                   'prerelease': False, 'body': 'notes'}).encode()
            return json.dumps({'version': '9.9.9'}).encode()

        with patch.object(updater, 'is_newer', return_value=True), \
             patch.object(updater, 'compatible_update', return_value=None):
            updater.check_release('auto', reader, channel='stable')
        self.assertEqual(calls[0][0], updater.MODELSCOPE_CHANNELS_URL)
        self.assertTrue(any(u.endswith('/latest/download/release-assets.json') for u, _ in calls))
        self.assertTrue(all(source == 'auto' for _, source in calls))

        # Verify fallback to official REST API when channels & static inventory are unavailable.
        fallback_calls = []
        def fallback_reader(url, source):
            fallback_calls.append((url, source))
            if url in (updater.MODELSCOPE_CHANNELS_URL, updater.CHANNELS_URL) or url.endswith('/latest/download/release-assets.json'):
                raise OSError('static inventory unavailable')
            if url == updater.API:
                return json.dumps({'tag_name': 'v9.9.9', 'draft': False,
                                   'prerelease': False, 'body': 'notes'}).encode()
            return json.dumps({'version': '9.9.9'}).encode()

        with patch.object(updater, 'is_newer', return_value=True), \
             patch.object(updater, 'compatible_update', return_value=None):
            res = updater.check_release('auto', fallback_reader, channel='stable')
        self.assertEqual(res['version'], '9.9.9')
        self.assertIn((updater.API, 'auto'), fallback_calls)


    def test_pypi_tuna_and_aliyun_mirror_routes(self):
        self.assertEqual(sources.public_download_kind(PYPI_WHEEL), 'pypi-wheel')
        auto = sources.download_urls(PYPI_WHEEL, 'auto')
        self.assertEqual(auto[0], PYPI_WHEEL)
        self.assertIn(
            'https://mirrors.tuna.tsinghua.edu.cn/pypi/web/packages/bc/4e/0c39ecb4c2e8b76a20364a112e332aaa198b50a11fe1b9d3a871ea836b48/pymss-2.1.8-py3-none-any.whl',
            auto)
        self.assertIn(
            'https://mirrors.aliyun.com/pypi/packages/bc/4e/0c39ecb4c2e8b76a20364a112e332aaa198b50a11fe1b9d3a871ea836b48/pymss-2.1.8-py3-none-any.whl',
            auto)
        self.assertTrue(sources.download_urls(PYPI_WHEEL, 'pypi-tuna')[0].startswith(
            'https://mirrors.tuna.tsinghua.edu.cn/pypi/web/packages/'))
        self.assertTrue(sources.download_urls(PYPI_WHEEL, 'pypi-aliyun')[0].startswith(
            'https://mirrors.aliyun.com/pypi/packages/'))
        self.assertEqual(sources.download_urls(PYPI_WHEEL, 'direct'), [PYPI_WHEEL])
        self.assertEqual(sources.download_urls(PYPI_WHEEL, 'ghfast'), sources.download_urls(PYPI_WHEEL, 'mirror'))
        self.assertEqual(sources.download_urls(GITHUB_RELEASE, 'pypi-tuna'), [GITHUB_RELEASE])
        self.assertEqual(sources.accelerated_url(PYPI_WHEEL), PYPI_WHEEL)
        self.assertEqual(sources.source_name(
            'https://mirrors.tuna.tsinghua.edu.cn/pypi/web/packages/x'), 'TUNA PyPI')
        self.assertEqual(sources.source_name(
            'https://mirrors.aliyun.com/pypi/packages/x'), 'Aliyun PyPI')

    def test_sjtu_pytorch_channel_mirror(self):
        self.assertEqual(sources.public_download_kind(PYTORCH_CUDA), 'pytorch-wheel')
        self.assertIsNone(sources.public_download_kind('https://download.pytorch.org/whl/cu128/torch-2.7.0%2Bcu128-cp312-cp312-win_amd64.whl'))
        auto = sources.download_urls(PYTORCH_CUDA, 'auto')
        self.assertEqual(auto[0], PYTORCH_CUDA)
        self.assertEqual(auto[1],
            'https://mirror.sjtu.edu.cn/pytorch-wheels/cu128/'
            'torch-2.7.1%2Bcu128-cp312-cp312-win_amd64.whl')
        mirror = sources.download_urls(PYTORCH_CUDA, 'mirror')
        self.assertTrue(mirror[0].startswith('https://mirror.sjtu.edu.cn/pytorch-wheels/cu128/'))
        self.assertEqual(sources.download_urls(PYTORCH_CUDA, 'pytorch-sjtu')[0],
            'https://mirror.sjtu.edu.cn/pytorch-wheels/cu128/'
            'torch-2.7.1%2Bcu128-cp312-cp312-win_amd64.whl')
        self.assertEqual(sources.download_urls(GITHUB_RELEASE, 'pytorch-sjtu'), [GITHUB_RELEASE])
        self.assertEqual(sources.accelerated_url(PYTORCH_CUDA), PYTORCH_CUDA)
        self.assertEqual(
            sources.accelerated_url(PYTORCH_CUDA, 'pytorch-sjtu'),
            'https://mirror.sjtu.edu.cn/pytorch-wheels/cu128/'
            'torch-2.7.1%2Bcu128-cp312-cp312-win_amd64.whl')
        self.assertEqual(sources.source_name(
            'https://mirror.sjtu.edu.cn/pytorch-wheels/cpu/torch.whl'), 'SJTU PyTorch')


class PinnedComponentRoutes(unittest.TestCase):
    def test_roformer_routes_are_pinned_and_independent(self):
        spec = json.loads((APP / 'components/roformer.json').read_text(encoding='utf-8'))
        weight, config = spec['weights']
        for source, first_hosts in {
            'modelscope': ('modelscope.cn', 'www.modelscope.cn'),
            'github-release': ('github.com', 'github.com'),
            'pypi-aliyun': ('modelscope.cn', 'www.modelscope.cn'),
            'pytorch-sjtu': ('modelscope.cn', 'www.modelscope.cn'),
        }.items():
            for item, first in zip((weight, config), first_hosts):
                with self.subTest(source=source, file=item['name']):
                    routes = sources.component_download_urls(item, source)
                    hosts = [urlsplit(url).hostname for url in routes]
                    self.assertEqual(hosts[0], first)
                    self.assertEqual('huggingface.co' in hosts, source not in ('modelscope', 'github-release'))
                    self.assertNotIn('hf-mirror.com', hosts)
                    self.assertIn('gh-proxy.com', hosts)
                    self.assertEqual(sources.component_download_urls(item, 'direct'), [item['url']])
        self.assertEqual(urlsplit(sources.component_download_urls(weight, 'auto')[0]).hostname, 'modelscope.cn')
        for field, value in [('bytes', weight['bytes'] + 1), ('sha256', '0' * 64),
                             ('url', weight['url'] + '?download=1')]:
            routes = sources.component_download_urls(dict(weight, **{field: value}), 'modelscope')
            route_hosts = [urlsplit(url).hostname or '' for url in routes]
            self.assertFalse(any(
                host == 'github.com' or host == 'modelscope.cn' or host.endswith('.modelscope.cn')
                for host in route_hosts
            ))
        for runtime in ('cpu', 'cuda'):
            torch = spec['torch_wheels'][runtime]
            self.assertEqual(urlsplit(sources.component_download_urls(torch, 'modelscope')[0]).hostname,
                             'mirror.sjtu.edu.cn')
            for item in spec['shared_wheels']:
                self.assertEqual(urlsplit(sources.component_download_urls(item, 'pypi-ustc')[0]).hostname,
                                 'mirrors.ustc.edu.cn')

    def test_update_settings_offer_modelscope(self):
        self.assertEqual([value for _, value in sources.update_source_options()],
                         ['auto', 'direct', 'mirror', 'gitproxy', 'gh-proxy', 'modelscope'])
        for source in ('github-release', 'pypi-ustc'):
            with self.assertRaises(ValueError):
                sources.download_urls(GITHUB_RELEASE, source)

    def test_shared_file_downloader_honors_the_update_source(self):
        routes = sources.component_download_urls({'url': GITHUB_RELEASE}, 'ghfast')
        self.assertEqual(routes, sources.download_urls(GITHUB_RELEASE, 'ghfast'))


class ManifestMirrorTests(unittest.TestCase):
    def test_mirrored_download_enables_safe_redirects_through_default_transport(self):
        from vwa.app import common, optional_components

        mirror_url = 'https://modelscope.cn/datasets/example/vwa/resolve/main/tool.zip'
        payload = b'official mirror bytes'
        item = {
            'name': 'tool.zip', 'url': GITHUB_RELEASE, 'bytes': len(payload),
            'sha256': hashlib.sha256(payload).hexdigest(),
            'mirrors': [{'id': 'modelscope', 'url': mirror_url}],
        }
        response = _Response(payload)
        response.geturl = lambda: mirror_url
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            with patch.object(common.vwa_net, 'direct_urlopen', return_value=response) as transport:
                path = optional_components.download(
                    item, folder, lambda *_: None, workers=1, health_root=folder,
                )
            self.assertEqual(path.read_bytes(), payload)
            self.assertEqual(transport.call_args.args[0].full_url, mirror_url)
            self.assertIs(transport.call_args.kwargs['public_download'], True)

    def test_public_provider_order_deduplicates_and_keeps_pins(self):
        github = 'https://github.com/acme/tool/releases/download/v1.2.3/tool.zip'
        model = 'https://modelscope.cn/datasets/example/vwa/resolve/main/tool.zip'
        r2 = 'https://cdn.example.org/v1/tool.zip'
        proxy = 'https://ghfast.top/mirror/tool.zip'
        item = {'name': 'tool.zip', 'url': github, 'bytes': 23, 'sha256': 'd'*64,
                'mirrors': [{'id': 'ghfast', 'url': proxy, 'priority': 0},
                            {'id': 'github-release', 'url': github, 'priority': 2},
                            {'id': 'modelscope', 'url': model, 'region': 'cn', 'priority': 100}],
                'mirror_bases': [{'id': 'r2', 'base_url': 'https://cdn.example.org/v1/', 'priority': 1}]}
        for strategy in ('auto', 'mirror'):
            candidates = sources.component_download_urls(item, strategy)
            self.assertEqual(candidates[:3], [model, r2, github])
            self.assertNotIn(proxy, candidates)
            self.assertEqual(candidates, sources.ranked_download_urls(item, strategy))
            self.assertEqual(candidates.count(github), 1)
        self.assertEqual(sources.component_download_urls(item, 'direct'), [github])
        self.assertEqual(sources.component_download_urls(item, 'r2')[0], r2)
        self.assertEqual(sources.source_name(model), 'ModelScope')
        self.assertEqual(sources.source_name('https://pub-example.r2.dev/file.zip'), 'Cloudflare R2')
        resolved = sources.mirrored_asset(item)
        self.assertEqual((resolved['bytes'], resolved['sha256']), (23, 'd'*64))
        self.assertEqual([r['url'] for r in resolved['mirrors']], [model, r2, github])

    def test_invalid_manifest_urls_rejected_without_echo(self):
        for value in ('http://cdn.example.org/file', 'https://192.168.0.1/file', 'https://[::1]/file',
                      'https://mylab.internal/file', 'https://localhost.example.org/file',
                      'https://cdn.example.org/a/%2e%2e/file', 'https://cdn.example.org/%252e%252e/file',
                      'https://cdn.example.org/a%5cb', 'https://cdn.example.org/file?x=1',
                      'https://identity@cdn.example.org/file', 'https://cdn.example.org:8443/file'):
            with self.subTest(value=value), self.assertRaises(ValueError) as failure:
                sources.mirror_records([{'id': 'r2', 'url': value}])
            self.assertNotIn(value, str(failure.exception))
        with self.assertRaises(ValueError):
            sources.mirror_records([{'id': 'r2', 'url': 'https://example.org/file', 'sha256': 'f'*64}])

    def test_modelscope_dry_run_checks_scatter_parts_and_reconstruction(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            def record(name, data):
                (root/name).write_bytes(data)
                return {'name': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
            pieces = [record('fixture.bin.001', b'one'), record('fixture.bin.002', b'two')]
            standalone = {'archive': record('fixture.bin', b'onetwo'), 'parts': pieces}
            patch = record('scatter.bin', b'patch')
            manifest = {'portable_variants': {'full': standalone}, 'program_update': patch}
            metadata = root/'delivery-fixture.json'
            metadata.write_text(json.dumps(manifest), encoding='utf-8')
            command = [sys.executable, '-B', str(APP/'tools/sync_modelscope_mirror.py'), str(metadata), '--dry-run',
                       '--base-url', 'https://www.modelscope.cn/datasets/example/vwa/resolve/main']
            def run():
                return subprocess.run(command, capture_output=True, text=True, encoding='utf-8', timeout=15)
            result = run()
            self.assertEqual(result.returncode, 0, result.stderr)
            plan = json.loads(result.stdout)
            self.assertEqual(set(plan['assets']), {'fixture.bin', 'fixture.bin.001', 'fixture.bin.002', 'scatter.bin'})
            self.assertEqual(plan['mirror_bases'][0]['id'], 'modelscope')
            self.assertEqual(plan['assets']['scatter.bin']['sha256'], patch['sha256'])
            self.assertTrue(plan['assets']['fixture.bin.002']['mirrors'][0]['url'].endswith('/fixture.bin.002'))
            standalone['parts'].reverse()
            metadata.write_text(json.dumps(manifest), encoding='utf-8')
            result = run()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('do not reconstruct', result.stderr)
            standalone['parts'].reverse()
            metadata.write_text(json.dumps(manifest), encoding='utf-8')
            (root/'scatter.bin').write_bytes(b'wrong')
            result = run()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('checksum mismatch', result.stderr)


if __name__ == '__main__':
    unittest.main()
