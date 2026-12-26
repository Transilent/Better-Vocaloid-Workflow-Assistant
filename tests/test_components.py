"""Download failure/resume integrity and safe component extraction."""
import unittest
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import tempfile
import zipfile
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
from vwa.app import common, component_operations, feature_components
from vwa.app import optional_components as components


class ComponentsTests(unittest.TestCase):
    def test_download_resume_integrity_and_archive_boundaries(self):
        def config(*args, **kwargs):
            return {'download_workers': 1, 'python': sys.executable}

        self.enterContext(patch.object(components, 'load_config', config))
        self.enterContext(patch.object(common, 'load_config', config))
        (APP / 'work').mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='component-tests-', dir=APP / 'work', ignore_cleanup_errors=True)
        SCRATCH = Path(temporary.name)
        DATA = bytes(range(256)) * 10001
        ranges = []


        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                header = self.headers.get('Range')
                ranges.append((self.path, header))
                if self.path == '/unavailable':
                    self.send_error(503)
                    return
                offset = int(header.split('=')[1].split('-')[0]) if header else 0
                if self.path in ('/ignore', '/ignore-drop'):
                    offset = 0
                self.send_response(206 if offset else 200)
                if offset:
                    actual = offset + 1 if self.path == '/wrong-range' else offset
                    self.send_header('Content-Range', f'bytes {actual}-{len(DATA)-1}/{len(DATA)}')
                self.send_header('Content-Length', str(len(DATA) - offset))
                self.end_headers()
                self.wfile.write(DATA[:8192] if self.path == '/ignore-drop' else DATA[offset:])

            def log_message(self, *args):
                pass


        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        passed = []
        try:
            for endpoint in ('resume', 'ignore'):
                item = {'name': endpoint + '.whl', 'url': base + '/' + endpoint,
                        'sha256': hashlib.sha256(DATA).hexdigest(), 'bytes': len(DATA)}
                (SCRATCH / (item['name'] + '.partial')).write_bytes(DATA[:123456])
                path = components.download(item, SCRATCH, lambda *args: None)
                assert path.read_bytes() == DATA
                assert ('/' + endpoint, 'bytes=123456-') in ranges
                passed.append(endpoint)
            item = {'name': 'bad-range.whl', 'url': base + '/wrong-range',
                    'sha256': hashlib.sha256(DATA).hexdigest(), 'bytes': len(DATA)}
            (SCRATCH / (item['name'] + '.partial')).write_bytes(DATA[:123456])
            try:
                components.download(item, SCRATCH, lambda *args: None)
                raise AssertionError('Invalid Range was accepted')
            except ValueError:
                passed.append('invalid-range-rejected')
            item = {'name': 'bad-sha.whl', 'url': base + '/resume', 'sha256': '0' * 64, 'bytes': len(DATA)}
            try:
                components.download(item, SCRATCH, lambda *args: None)
                raise AssertionError('Invalid SHA was accepted')
            except ValueError:
                assert not (SCRATCH / item['name']).exists()
                passed.append('sha-mismatch-rejected')
            item = {'name': 'cancel.whl', 'url': base + '/resume', 'sha256': hashlib.sha256(DATA).hexdigest(), 'bytes': len(DATA)}
            cancel = [False]
            def progress(done, total, text):
                if done >= 1024 * 1024:
                    cancel[0] = True
            try:
                components.download(item, SCRATCH, progress, lambda: cancel[0])
                raise AssertionError('Cancellation ignored')
            except InterruptedError:
                assert (SCRATCH / 'cancel.whl.partial').stat().st_size >= 1024 * 1024
            cancel[0] = False
            assert components.download(item, SCRATCH, lambda *args: None).read_bytes() == DATA
            passed.append('cancel-then-resume')
            item = {'name': 'fallback.whl', 'url': base + '/unavailable',
                    'sha256': hashlib.sha256(DATA).hexdigest(), 'bytes': len(DATA)}
            (SCRATCH / (item['name'] + '.partial')).write_bytes(DATA[:123456])
            # All configured routes must be reachable in the single-connection path,
            # including a fourth fallback after switching networks with a partial file.
            routes = [base + '/unavailable'] * 3 + [base + '/resume']
            with patch.object(components, 'ranked_download_urls', return_value=routes):
                assert components.download(item, SCRATCH, lambda *args: None).read_bytes() == DATA
            assert ('/unavailable', 'bytes=123456-') in ranges
            assert ('/resume', 'bytes=123456-') in ranges
            passed.append('alternate-source-preserves-range-and-hash')
            item = {'name': 'ignore-drop.whl', 'url': base + '/ignore-drop',
                    'sha256': hashlib.sha256(DATA).hexdigest(), 'bytes': len(DATA)}
            (SCRATCH / (item['name'] + '.partial')).write_bytes(DATA[:123456])
            with patch.object(components, 'ranked_download_urls', return_value=[base + '/ignore-drop', base + '/resume']):
                assert components.download(item, SCRATCH, lambda *args: None).read_bytes() == DATA
            assert ('/resume', 'bytes=123456-') in ranges
            assert not (SCRATCH / (item['name'] + '.restart.partial')).exists()
            passed.append('range-ignoring-disconnect-keeps-longer-prefix')

            item['name'] = 'unavailable.whl'
            item['url'] = base + '/unavailable'
            try:
                components.download(item, SCRATCH, lambda *args: None)
                raise AssertionError('Network failure was accepted')
            except OSError as error:
                assert 'unavailable.whl' in str(error) and '127.0.0.1' in str(error) and 'HTTP 503' in str(error)
        finally:
            server.shutdown()
            server.server_close()

        wheel = SCRATCH / 'escaping.whl'
        with zipfile.ZipFile(wheel, 'w') as archive:
            archive.writestr('../escaped.py', 'invalid')
        try:
            components.extract_wheel(wheel, SCRATCH / 'packages')
            raise AssertionError('Escaping archive was accepted')
        except ValueError:
            assert not (SCRATCH / 'escaped.py').exists()
            passed.append('archive-traversal-rejected')
        outside = SCRATCH / 'outside'
        outside.mkdir(exist_ok=True)
        try:
            components.remove_owned_tree(outside, SCRATCH / 'owned')
            raise AssertionError('Out-of-scope cleanup accepted')
        except ValueError:
            assert outside.is_dir()
            passed.append('cleanup-boundary')
        assert components.status(SCRATCH / 'never-installed') == {
            'ready': False, 'runtime': None,
            'installed_runtimes': [],
            'runtimes': {'cuda': 'missing', 'cpu': 'missing'},
            'verification': {'level': 'metadata', 'content_verified': False,
                             'sha256_checked': False, 'state': 'not_ready'},
        }
        # A Qwen uninstall only removes pinned files and shares the installer lock.
        with tempfile.TemporaryDirectory(dir=SCRATCH, ignore_cleanup_errors=True) as temp:
            root = Path(temp).resolve()
            revision = 'c' * 40
            target = root / 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml/model.onnx'
            target.parent.mkdir(parents=True)
            target.write_bytes(b'qwen')
            neighbor = target.with_name('user-notes.txt')
            neighbor.write_text('keep', encoding='utf-8')
            item = {'file': target.relative_to(root).as_posix(), 'bytes': 4,
                    'sha256': hashlib.sha256(b'qwen').hexdigest(),
                    'url': f'https://huggingface.co/example/model/resolve/{revision}/{target.name}'}
            spec = {'revision': revision, 'files': [item], 'bytes': item['bytes']}
            with patch.object(feature_components, 'ROOT', root), patch.object(
                    feature_components, 'specification', return_value=spec), patch.object(
                    feature_components, 'dependency_manifest', return_value={'entries': [item]}):
                assert feature_components.status('chinese')['ready']
                component_operations.uninstall('chinese')
                assert feature_components.status('chinese')['state'] == 'missing'
                assert neighbor.read_text(encoding='utf-8') == 'keep'
                assert not target.exists()
                component_operations.uninstall('chinese')
            passed.append('optional-model-uninstall-is-scoped-and-repeatable')
        print(json.dumps({'state': 'passed', 'checks': passed}))


if __name__ == '__main__':
    unittest.main()
