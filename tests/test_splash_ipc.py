"""Launcher progress transport and native rendering contracts."""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import build_windows_launcher
from vwa.app import splash_ipc as ipc

PIPE = r'\\.\pipe\vwa-splash-123-abc01234'
CSC = Path(os.environ.get('WINDIR', '')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'


class SplashTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, VWA_SPLASH_PIPE=PIPE))
        self.enterContext(patch.object(ipc, '_fd', None))

    def test_disabled_or_invalid_destination(self):
        with patch.object(os, 'open') as opening:
            for destination in ('', 'config.json', r'\\server\pipe\vwa-splash-123-abc01234'):
                os.environ['VWA_SPLASH_PIPE'] = destination
                self.assertFalse(ipc.splash_active())
                self.assertFalse(ipc.report_splash(18, 'Loading'))
                self.assertFalse(ipc.close_splash())
            os.environ.pop('VWA_SPLASH_PIPE')
            self.assertFalse(ipc.report_splash(18, 'Loading'))
            opening.assert_not_called()

    def test_json_lines_and_close_once(self):
        with patch.object(os, 'open', return_value=42) as opening, \
                patch.object(os, 'write', side_effect=lambda fd, data: len(data)) as write, \
                patch.object(os, 'close') as close:
            self.assertTrue(ipc.splash_active())
            self.assertTrue(ipc.report_splash(58, '読込\n"config"'))
            self.assertTrue(ipc.splash_active())
            self.assertNotIn('VWA_SPLASH_PIPE', os.environ)
            self.assertTrue(ipc.report_splash(110, 'Ready'))
            self.assertTrue(ipc.close_splash())
            self.assertFalse(ipc.close_splash())
            self.assertFalse(ipc.splash_active())
            self.assertFalse(ipc.report_splash(0, 'Late'))
            opening.assert_called_once_with(PIPE, os.O_WRONLY | getattr(os, 'O_BINARY', 0))
            close.assert_called_once_with(42)
            lines = [call.args[1] for call in write.call_args_list]
            self.assertTrue(all(line.endswith(b'\n') and line.count(b'\n') == 1 for line in lines))
            self.assertIn('読込'.encode(), lines[0])
            self.assertEqual(list(map(json.loads, lines)), [
                {'cmd': 'progress', 'pct': 58, 'text': '読込\n"config"'},
                {'cmd': 'progress', 'pct': 100, 'text': 'Ready'},
                {'cmd': 'ready', 'pct': 100, 'text': ''},
            ])

    def test_disconnected(self):
        with patch.object(os, 'open', side_effect=TimeoutError()):
            self.assertFalse(ipc.report_splash(18, 'Loading'))
            self.assertFalse(ipc.splash_active())
        os.environ['VWA_SPLASH_PIPE'] = PIPE
        with patch.object(os, 'open', return_value=42), \
                patch.object(os, 'write', side_effect=BrokenPipeError()), \
                patch.object(os, 'close', side_effect=OSError()) as close:
            self.assertFalse(ipc.report_splash(35, 'Loading'))
            self.assertFalse(ipc.close_splash())
            close.assert_called_once_with(42)

    @unittest.skipUnless(os.name == 'nt' and CSC.is_file(), 'Windows Framework compiler required')
    def test_framework_preview(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            exe = root / 'VWA.exe'
            build_windows_launcher.build(exe)
            (root / 'assets').mkdir()
            for name in ('app.png', 'moonlight-background.png'):
                shutil.copyfile(build_windows_launcher.ROOT / 'assets' / name, root / 'assets' / name)
            png = root / 'splash.png'
            subprocess.run([str(exe), '--splash-preview-capture', str(png)], timeout=15, check=True,
                           env=dict(os.environ, VWA_DATA_DIR=folder))
            data = png.read_bytes()
            self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n')
            width, height = struct.unpack('>II', data[16:24])
            self.assertGreaterEqual(width, 540)
            self.assertAlmostEqual(width / height, 1.8, places=2)


if __name__ == '__main__':
    unittest.main()
