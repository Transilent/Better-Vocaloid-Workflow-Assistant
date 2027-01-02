"""Exercise the installed JIZURA 0.14 bridge protocol over loopback."""
import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from vwa.delivery.jizura_studio import JizuraBridgeServer


class SessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.saved = []
        self.a = dict(song_id='A', output_dir=str(self.root / 'A'), lrc_text='old')
        self.server = JizuraBridgeServer(install_dir=self.root, session=self.a,
                                         on_project_saved=self.saved.append)
        self.server.start()
        self.addCleanup(self.server.close)

    def request(self, route, data=None, token=None):
        url = f'http://127.0.0.1:{self.server.port}/api/{route}?token={token or self.server.token}'
        if data:
            url += '&kind=project&name=pv.jizura.json'
            data = json.dumps(data).encode()
        with urlopen(Request(url, data=data), timeout=5) as response:
            return json.load(response)

    def test_jizura_ae_json_never_overwrites_project(self):
        project = dict(version=1, lyrics='hello', style='noir', seed=42)
        self.request('save', project)
        plan = dict(version=2, width=1920, height=1080, cuts=[], fontTable={})
        self.request('save', plan)
        self.assertEqual(json.loads((self.root / 'A/jizura-ae.json').read_bytes()), plan)
        # Wave U4 (DP-2): non-object JSON is still rejected (400), while valid JSON objects fall back to project.
        with self.assertRaises(HTTPError) as caught:
            self.request('save', ['not', 'an', 'object'])
        self.assertEqual(caught.exception.code, 400)
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(json.loads(self.saved[0].read_bytes()), project)

    def test_zip_download_is_not_a_project(self):
        import io
        import zipfile
        body = io.BytesIO()
        with zipfile.ZipFile(body, 'w') as archive:
            archive.writestr('frame001.png', b'png')
        url = (f'http://127.0.0.1:{self.server.port}/api/save?token={self.server.token}'
               '&kind=png_zip&name=frames.zip')
        with urlopen(Request(url, data=body.getvalue()), timeout=5) as response:
            self.assertEqual(json.load(response)['filename'], 'frames.zip')
        self.assertEqual((self.root / 'A/frames.zip').read_bytes(), body.getvalue())
        self.assertFalse(self.saved)

    def test_local_browser_restore_key_is_per_session(self):
        from vwa.delivery.jizura_studio import render_offline_html
        page = self.root / 'en.html'
        page.write_text("const LS_KEY = 'jizura.project.v1';")
        first = render_offline_html(page, 'one').split(b'const LS_KEY = ')[1].split(b';')[0]
        second = render_offline_html(page, 'two').split(b'const LS_KEY = ')[1].split(b';')[0]
        self.assertNotEqual(first, second)

    def test_jizura_old_session_cannot_write_new_song(self):
        old = self.server.token
        self.server.update_session(dict(song_id='B', output_dir=str(self.root / 'B')))
        self.assertNotEqual(old, self.server.token)
        # Wave U4 (DP-2): multi-tab safety keeps Song A's session alive bound to Song A, never writing Song B.
        resp = self.request('save', dict(version=1, lyrics='song-a-save'), old)
        self.assertTrue(resp['ok'])
        self.assertTrue((self.root / 'A/pv.jizura.json').is_file())
        self.assertFalse((self.root / 'B/pv.jizura.json').exists())
        # Bucket C: unknown/forged token is still rejected with 403.
        with self.assertRaises(HTTPError) as caught:
            self.request('save', dict(version=1, lyrics='forged'), 'invalid-token')
        self.assertEqual(caught.exception.code, 403)

    def test_stale_queued_ui_callback_is_discarded(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        try:
            from vwa.ui.quick_delivery import QuickDelivery
        except ModuleNotFoundError as exc:
            if exc.name == 'PySide6':
                self.skipTest('Qt unavailable')
            raise
        panel = SimpleNamespace(job='A', _jizura_server=self.server, _jizura_inputs={'mode': 'jizura'},
                                _on_jizura_project_saved=Mock(), _on_jizura_mp4_saved=Mock(),
                                _on_jizura_ae_json_saved=Mock(), bridge=Mock(), changed=Mock())
        with patch('vwa.ui.quick_delivery.QTimer') as timer:
            for kind in ('project', 'mp4', 'ae_json'):
                panel.job = 'A'
                QuickDelivery._on_jizura_saved(panel, kind, self.root / 'A/pv.mp4', 'A',
                                               self.server.session['session_id'])
                panel.job = 'B'
                timer.singleShot.call_args.args[2]()
        panel._on_jizura_project_saved.assert_not_called()
        panel._on_jizura_mp4_saved.assert_not_called()
        panel._on_jizura_ae_json_saved.assert_not_called()
        panel.bridge.songs.refreshFiles.assert_not_called()

    def test_restore_requires_matching_inputs_or_explicit_resume(self):
        self.request('save', dict(version=1, lyrics='hello'))
        self.server.update_session(self.a)
        m1 = self.request('manifest')
        self.assertTrue(m1['has_project'])
        self.assertFalse(m1['inputs_changed'])
        # Wave U4 (DP-2): auto mode always resumes valid pv.jizura.json with inputs_changed banner; only explicit fresh resets.
        self.server.update_session(dict(self.a, lrc_text='new'))
        m2 = self.request('manifest')
        self.assertTrue(m2['has_project'])
        self.assertTrue(m2['inputs_changed'])
        self.server.update_session(dict(self.a, lrc_text='new', restore_mode='fresh'))
        self.assertFalse(self.request('manifest')['has_project'])
        self.server.update_session(dict(self.a, lrc_text='new', restore_mode='resume'))
        self.assertTrue(self.request('manifest')['has_project'])


if __name__ == '__main__':
    unittest.main()
