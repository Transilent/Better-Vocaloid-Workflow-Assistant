"""Unit and guarded-Qt6 tests for V2 in-app feedback submission and ticket progress tracking."""
from __future__ import annotations

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' if (ROOT / 'src').is_dir() else ROOT
for candidate in (SRC, ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from tests.mirror_http_fixture import LoopbackServer
from vwa.app import feedback_client as fc

_HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None
_POW_SECRET = b'test-pow-secret-32-bytes-minimum!'


def _make_fake_zip(path: Path) -> Path:
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('summary.txt', 'VWA: 4.2.2 (flat)\nBackend: cuda\n')
        zf.writestr('manifest.json', json.dumps({'schema': 2, 'app_version': '4.2.2'}))
    return path


class _MockFeedbackServer:
    def __init__(self, *, direct_enabled: bool = True, difficulty: int = 10):
        self.direct_enabled = direct_enabled
        self.difficulty = difficulty
        self.submitted_bodies: list[bytes] = []
        self.submitted_headers: list[dict] = []
        self.status_requests: list[dict] = []
        self.used_challenges: set[str] = set()
        self.tickets: dict[str, dict] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                return

            def _send(self, code: int, payload: dict):
                raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(raw)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path != '/api/vwa/feedback/challenge':
                    self._send(404, {'ok': False, 'error_code': 'not_found'})
                    return
                if not outer.direct_enabled:
                    self._send(503, {
                        'ok': False,
                        'error_code': 'direct_submit_disabled',
                        'message': '当前暂停应用内直传，请改用浏览器提交。',
                        'fallback_url': 'https://vwa.transilent.dev/feedback',
                    })
                    return
                cid = f'ch_test_{len(outer.used_challenges) + 1}'
                salt = 'abcdef0123456789'
                exp = 1999999999
                diff = outer.difficulty
                sig = hmac.new(
                    _POW_SECRET,
                    f'vwa-pow-v1|{cid}|{salt}|{diff}|{exp}'.encode('utf-8'),
                    hashlib.sha256,
                ).hexdigest()
                self._send(200, {
                    'ok': True,
                    'api_version': 2,
                    'challenge_id': cid,
                    'salt': salt,
                    'difficulty': diff,
                    'expires_at': exp,
                    'signature': sig,
                    'limits': {
                        'max_bundle_bytes': 5 * 1024 * 1024,
                        'max_screenshot_bytes': 5 * 1024 * 1024,
                        'max_description_chars': 4000,
                    },
                })

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length)
                if self.path == '/api/vwa/feedback/app':
                    outer.submitted_bodies.append(raw)
                    outer.submitted_headers.append(dict(self.headers.items()))
                    text = raw.decode('utf-8', 'replace')
                    if 'name="nonce"' not in text:
                        self._send(400, {'ok': False, 'error_code': 'invalid_challenge', 'message': 'missing nonce'})
                        return
                    tid = f'VWA-20261227-TEST{len(outer.tickets) + 1:02d}'
                    tok = 'SecretToken43CharsLong_0123456789abcdefABCD'
                    outer.tickets[tid] = {
                        'ticket_id': tid,
                        'token_hash': hashlib.sha256(tok.encode('ascii')).hexdigest(),
                        'status': 'open',
                        'title': '[preparation] test',
                        'category': 'bug',
                        'area': 'preparation',
                        'created_at': '2026-12-27T00:10:00Z',
                        'updated_at': '2026-12-27T00:10:00Z',
                        'public_reply': '',
                        'resolved_version': '',
                        'action_hint': '',
                        'github_issue_url': '',
                        'timeline': [{'type': 'submitted', 'at': '2026-12-27T00:10:00Z', 'summary': '已收到反馈'}],
                    }
                    self._send(201, {
                        'ok': True,
                        'ticket_id': tid,
                        'status_token': tok,
                        'track_url': fc.build_track_url(tid, tok),
                        'created_at': '2026-12-27T00:10:00Z',
                    })
                    return
                if self.path == '/api/vwa/feedback/status':
                    req_doc = json.loads(raw.decode('utf-8'))
                    outer.status_requests.append(req_doc)
                    items = []
                    for pair in req_doc.get('tickets') or ():
                        tid = str(pair.get('ticket_id') or '')
                        tok = str(pair.get('status_token') or '')
                        rec = outer.tickets.get(tid)
                        if not rec or hashlib.sha256(tok.encode('ascii')).hexdigest() != rec['token_hash']:
                            items.append({'ticket_id': tid, 'found': False})
                            continue
                        items.append({
                            'ticket_id': tid,
                            'found': True,
                            'status': rec['status'],
                            'title': rec['title'],
                            'category': rec['category'],
                            'area': rec['area'],
                            'created_at': rec['created_at'],
                            'updated_at': rec['updated_at'],
                            'public_reply': rec['public_reply'],
                            'resolved_version': rec['resolved_version'],
                            'action_hint': rec['action_hint'],
                            'github_issue_url': rec['github_issue_url'],
                            'timeline': rec['timeline'],
                        })
                    self._send(200, {'ok': True, 'api_version': 2, 'items': items})
                    return
                self._send(404, {'ok': False, 'error_code': 'not_found'})

        self.server = LoopbackServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f'http://{host}:{port}'

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class FeedbackV2ClientTests(unittest.TestCase):
    def test_pow_solver_matches_leading_zero_bit_spec(self):
        salt = 'fe3f03f7f616ea65152be423f4b3c267'
        difficulty = 12
        nonce = fc.solve_pow_challenge(salt, difficulty)
        digest = hashlib.sha256(f'{salt}:{nonce}'.encode('utf-8')).digest()
        self.assertEqual(int.from_bytes(digest, 'big') >> (256 - difficulty), 0)

    def test_semver_comparison_and_track_url_uses_fragment(self):
        self.assertTrue(fc.is_newer_version('v4.2.3', '4.2.2'))
        self.assertTrue(fc.is_newer_version('4.2.3', '4.2.3-beta.1'))
        self.assertFalse(fc.is_newer_version('v4.2.2', '4.2.2'))
        self.assertFalse(fc.is_newer_version('v4.2.1', '4.2.2'))
        self.assertFalse(fc.is_newer_version('invalid', '4.2.2'))

        url = fc.build_track_url('VWA-20261227-ABC123', 'tok_secret_value')
        self.assertIn('?ticket=VWA-20261227-ABC123#tok_secret_value', url)
        self.assertNotIn('status_token=', url)

    def test_direct_submit_status_sync_and_store_omits_token_from_public_rows(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            bundle = _make_fake_zip(root / 'diag.zip')
            preview = fc.inspect_bundle_preview(bundle)
            self.assertTrue(preview['ready'])
            self.assertEqual(preview['file_count'], 2)
            self.assertIn('VWA: 4.2.2', preview['summary_excerpt'])

            with _MockFeedbackServer(direct_enabled=True, difficulty=10) as srv:
                res = fc.submit_app_feedback(
                    {
                        'category': 'bug',
                        'version': 'v4.2.2',
                        'area': 'preparation',
                        'title': '[preparation] Core missing GAME',
                        'description': '点击开始准备失败',
                    },
                    bundle_path=bundle,
                    api_base=srv.base_url,
                    idempotency_key='idem-test-1',
                )
                self.assertTrue(res['ok'])
                tid = res['ticket_id']
                tok = res['status_token']
                self.assertTrue(any(h.get('Idempotency-Key') == 'idem-test-1' for h in srv.submitted_headers))
                self.assertIn(b'PK\x03\x04', srv.submitted_bodies[0])

                store = fc.LocalTicketStore(root)
                store.add_ticket(
                    ticket_id=tid,
                    status_token=tok,
                    title='[preparation] Core missing GAME',
                    category='bug',
                    area='preparation',
                    created_at=res['created_at'],
                    track_url=res['track_url'],
                )
                public_before = store.public_rows(current_version='4.2.2')
                self.assertEqual(len(public_before), 1)
                self.assertNotIn('status_token', public_before[0])
                self.assertFalse(public_before[0]['has_unread'])

                # Remote resolves ticket with v4.2.3 and public reply
                srv.tickets[tid].update(
                    status='resolved',
                    updated_at='2026-12-27T01:00:00Z',
                    public_reply='已在 v4.2.3 修复，请升级后一键安装缺失组件。',
                    resolved_version='v4.2.3',
                    action_hint='open_components',
                    github_issue_url='https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/46',
                )
                remote_items = fc.fetch_ticket_statuses(store.queryable_tickets(only_open=True), api_base=srv.base_url)
                changed = store.merge_remote_statuses(remote_items)
                self.assertEqual(changed, 1)

                public_after = store.public_rows(current_version='4.2.2')
                row = public_after[0]
                self.assertEqual(row['status'], 'resolved')
                self.assertTrue(row['has_unread'])
                self.assertTrue(row['can_upgrade'])
                self.assertEqual(row['action_hint'], 'check_update')
                self.assertIn('v4.2.3', row['action_label'])

                # On already-upgraded 4.2.3, action_hint falls back to server hint ('open_components')
                row_upgraded = store.public_rows(current_version='4.2.3')[0]
                self.assertFalse(row_upgraded['can_upgrade'])
                self.assertEqual(row_upgraded['action_hint'], 'open_components')

                store.mark_all_seen()
                self.assertFalse(store.public_rows(current_version='4.2.2')[0]['has_unread'])
                self.assertTrue(store.remove_ticket(tid))
                self.assertEqual(store.public_rows(current_version='4.2.2'), [])

    @patch('vwa.app.feedback_client.time.sleep')
    @patch('vwa.app.vwa_net.direct_urlopen')
    def test_retry_all_endpoints_reuses_upload(self, opener, sleep):
        from io import BytesIO
        import ssl
        from urllib.error import HTTPError, URLError

        opener.side_effect = [
            URLError(TimeoutError()), BytesIO(b'{"ok":true,"salt":"abc","difficulty":1}'),
            ssl.SSLError('read'), TimeoutError(), BytesIO(b'{"ok":true,"ticket_id":"X"}'),
            HTTPError('local', 503, 'busy', {}, BytesIO()), BytesIO(b'{"items":[{"found":true}]}'),
        ]
        messages = []
        with patch('urllib.request.urlopen', side_effect=AssertionError('proxy bypass')):
            result = fc.submit_app_feedback({'description': 'test'}, progress=messages.append)
            self.assertEqual(result['ticket_id'], 'X')
            self.assertEqual(fc.fetch_ticket_statuses([{'ticket_id': 'X', 'status_token': 'T'}]),
                             [{'found': True}])
        calls = opener.call_args_list
        self.assertEqual([c.kwargs['timeout'] for c in calls], [20, 20, 45, 45, 45, 15, 15])
        uploads = [c.args[0] for c in calls[2:5]]
        self.assertTrue(uploads[0].get_header('Idempotency-key'))
        self.assertEqual(len({req.get_header('Idempotency-key') for req in uploads}), 1)
        self.assertEqual(len({req.data for req in uploads}), 1)
        self.assertEqual(sum('重试' in msg for msg in messages), 3)
        self.assertTrue(sleep.called)

    @patch('vwa.app.feedback_client.time.sleep')
    @patch('vwa.app.vwa_net.direct_urlopen')
    def test_cancel_retry_and_permanent_error(self, opener, sleep):
        from io import BytesIO
        from urllib.error import HTTPError

        opener.side_effect = TimeoutError()
        with self.assertRaises(InterruptedError):
            fc.request_challenge(cancel_check=lambda: sleep.called)
        self.assertEqual(opener.call_count, 1)
        sleep.assert_called_once()
        opener.side_effect = HTTPError('local', 400, 'bad', {}, BytesIO(b'{"error_code":"challenge_expired"}'))
        with self.assertRaises(fc.FeedbackSubmitError) as caught:
            fc.request_challenge()
        self.assertEqual(caught.exception.error_code, 'challenge_expired')
        self.assertTrue(caught.exception.should_fallback)
        self.assertEqual(opener.call_count, 2)

    @patch('vwa.app.feedback_client.time.sleep')
    @patch('vwa.app.vwa_net.direct_urlopen')
    def test_gateway_retry_budget_and_expired_upload(self, opener, sleep):
        from io import BytesIO
        from urllib.error import HTTPError

        opener.side_effect = [HTTPError('local', status, 'busy', {}, BytesIO()) for status in (502, 503, 504)]
        with self.assertRaises(fc.FeedbackSubmitError) as caught:
            fc.request_challenge()
        self.assertEqual(caught.exception.status_code, 504)
        self.assertEqual(opener.call_count, 3)
        self.assertTrue(sleep.called)
        opener.reset_mock()
        opener.side_effect = [
            BytesIO(b'{"ok":true,"salt":"abc","difficulty":1}'), TimeoutError(),
            HTTPError('local', 400, 'expired', {}, BytesIO(b'{"error_code":"challenge_expired"}')),
        ]
        with self.assertRaises(fc.FeedbackSubmitError) as caught:
            fc.submit_app_feedback({'description': 'test'})
        self.assertEqual(caught.exception.error_code, 'challenge_expired')
        self.assertTrue(caught.exception.should_fallback)
        self.assertEqual(opener.call_count, 3)

    @patch('vwa.app.feedback_client.time.sleep')
    @patch('vwa.app.vwa_net.network_proxy_mode', return_value='custom')
    @patch('vwa.app.vwa_net.direct_urlopen')
    def test_status_ok_false_and_custom_proxy_error(self, opener, _mode, sleep):
        from io import BytesIO

        opener.return_value = BytesIO(b'{"ok":false,"message":"not available"}')
        with self.assertRaises(fc.FeedbackSubmitError) as caught:
            fc.fetch_ticket_statuses([{'ticket_id': 'X', 'status_token': 'T'}])
        self.assertIn('not available', str(caught.exception))
        self.assertEqual(opener.call_count, 1)

        opener.reset_mock()
        opener.side_effect = ValueError('请在设置中填写代理地址。')
        with self.assertRaises(fc.FeedbackSubmitError) as caught:
            fc.request_challenge()
        self.assertEqual(caught.exception.error_code, 'proxy_config_error')
        self.assertFalse(caught.exception.should_fallback)
        self.assertEqual(opener.call_count, 1)
        self.assertFalse(sleep.called)

    def test_disabled_direct_submit_triggers_graceful_fallback(self):
        with _MockFeedbackServer(direct_enabled=False) as srv:
            with self.assertRaises(fc.FeedbackSubmitError) as ctx:
                fc.submit_app_feedback(
                    {'category': 'bug', 'description': 'test fallback'},
                    api_base=srv.base_url,
                )
            self.assertEqual(ctx.exception.error_code, 'direct_submit_disabled')
            self.assertTrue(ctx.exception.should_fallback)
            self.assertTrue(ctx.exception.fallback_url.startswith('https://vwa.transilent.dev/feedback'))

    @unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 unavailable in --ci-l0')
    def test_quick_feedback_bridge_actions_and_qml_compile_cleanly(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import QCoreApplication, QObject, QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        from vwa.ui.quick_feedback import QuickFeedbackBridge

        app = QCoreApplication.instance() or QGuiApplication([])
        self.assertIsNotNone(app)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            from vwa.ui.quick_support import QuickSupport
            from vwa.ui.quick_bridge import QuickBridge

            class FakeSupport(QObject):
                def __init__(self):
                    super().__init__()
                    self.version = '4.2.2'
                    self.owner = MagicMock(spec_set=QuickBridge)
                    self.state = MagicMock(values={'ui_language': 'zh-CN'})
                    self.journal = MagicMock()

                def _install_mode(self):
                    return 'velopack'

                def _feedback_backend(self):
                    return 'cuda'

                def _feedback_host(self):
                    return 'OpenUtau'

                def _active_area(self, _issue=None):
                    return 'preparation'

                def _issue_private_terms(self):
                    return []

                def _open_external_url(self, _url):
                    return True

            support = FakeSupport()
            bridge = QuickFeedbackBridge(support, data_root=root)
            try:
                with patch.object(bridge, '_submit_lane', MagicMock(kind='')) as lane:
                    start = lane.start
                    bridge._open_with_context(category='bug', title='Test', source='app_diagnostics',
                                              issue={'code': 'device_failure', 'id': 'op-1'})
                    self.assertEqual(bridge.dialog['op'], 'op-1')
                    finish = start.call_args.args[2]
                    with patch.object(bridge._submit_lane, 'kind', 'feedback-prepare-bundle'):
                        bridge.setField('category', 'feature')
                    finish({'ready': True, 'path': 'old.zip'}, None)
                    self.assertEqual(start.call_count, 2)
                    self.assertEqual(bridge.dialog['category'], 'feature')
                    for field in ('code', 'op', 'bundlePath', 'bundleReady', 'fallbackUrl'):
                        self.assertFalse(bridge.dialog[field], field)
                    bridge.closeDialog()

                actions = {
                    'check_update': ('openSettingsTab', 'about', 'checkForUpdates'),
                    'open_components': ('navigate', 'components', None),
                    'open_storage': ('openSettingsTab', 'storage', 'refreshStorage'),
                    'open_audio_settings': ('openSettingsTab', 'hardware', None),
                    'open_diagnostics': (None, None, 'showDiagnostics'),
                }
                self.assertEqual(set(actions), fc.ALLOWED_ACTION_HINTS)
                for hint, (navigation, tab, method) in actions.items():
                    with self.subTest(hint=hint):
                        # owner is an instance attribute assigned in QuickSupport.__init__.
                        contract = MagicMock(spec_set=[*dir(QuickSupport), 'owner'])
                        contract.owner = MagicMock(spec_set=QuickBridge)
                        with patch.object(bridge, '_support', contract):
                            bridge.runTicketAction(hint, 'v4.2.3' if hint == 'check_update' else '')
                        if navigation:
                            getattr(contract.owner, navigation).assert_called_once_with(tab)
                        if method:
                            getattr(contract, method).assert_called_once_with()

                # Verify both new QML files compile cleanly under Qt6 QQmlEngine with 0 errors
                engine = QQmlEngine()
                engine.addImportPath(str(SRC / 'quick_ui'))
                try:
                    for name in ('FeedbackDialog.qml', 'FeedbackTicketsPanel.qml'):
                        comp = QQmlComponent(engine, QUrl.fromLocalFile(str(SRC / 'quick_ui' / name)))
                        errors = [e.toString() for e in comp.errors()] if comp.isError() else []
                        del comp
                        self.assertEqual(errors, [], f'{name} QML errors: {errors}')
                finally:
                    engine.clearComponentCache()
                    del engine
                    app.processEvents()
            finally:
                bridge.deleteLater()
                support.deleteLater()
                app.processEvents()
                app.processEvents()


if __name__ == '__main__':
    unittest.main()
