"""Verify optional PV components (pv_jianying & pv_midivisualizer) catalog, install/verify/uninstall, and UI."""
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tests.qt_harness import QmlHarness, has_qt6
from vwa.app import component_catalog, component_operations
from vwa.delivery import pv_midivisualizer, pv_optional_components


class PvOptionalComponentsTest(unittest.TestCase):
    def test_catalog_covers_pv_optional_components_with_pinned_modelscope_mirrors(self):
        report = component_catalog.audit_mirror_coverage()
        self.assertEqual(report['missing_modelscope'], [])
        for cid in ('jizura_pv', 'pv_jianying', 'pv_midivisualizer'):
            self.assertIn(cid, report['components'])
            self.assertTrue(report['components'][cid]['modelscope_covered'], cid)
            self.assertIn(cid, component_operations.COMPONENT_IDS)
        self.assertTrue(pv_optional_components.catalog_matches('pv_jianying'))
        self.assertTrue(pv_optional_components.catalog_matches('pv_midivisualizer'))

    def test_install_verify_detect_and_uninstall_roundtrip(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            fixtures = {}
            for cid, files in (
                ('pv_jianying', {
                    'site-packages/pyJianYingDraft/__init__.py': b'__version__ = "0.3.1"\n',
                    'VERSION': b'0.3.1\n',
                    'THIRD_PARTY_LICENSES.txt': b'Apache-2.0\n',
                }),
                ('pv_midivisualizer', {
                    'MIDIVisualizer.exe': b'MZ-fixture',
                }),
            ):
                archive = root / f'{cid}.zip'
                with zipfile.ZipFile(archive, 'w') as zf:
                    for name, raw in files.items():
                        zf.writestr(name, raw)
                data = archive.read_bytes()
                fixtures[cid] = (archive, len(data), hashlib.sha256(data).hexdigest())

            for cid, (archive, size, sha) in fixtures.items():
                spec = {**pv_optional_components.spec_for(cid), 'bytes': size, 'sha256': sha}

                def fake_download(item, downloads_dir, callback, check, source='auto', _src=archive):
                    downloads_dir.mkdir(parents=True, exist_ok=True)
                    dst = downloads_dir / item['name']
                    shutil.copyfile(_src, dst)
                    return dst

                owned = root / 'components' / pv_optional_components._DEFS[cid]['rel']
                with patch.object(pv_optional_components, 'COMPONENTS_ROOT', root / 'components'), \
                     patch.object(pv_optional_components, 'download_optional_file', side_effect=fake_download), \
                     patch.dict(pv_optional_components._DEFS[cid], {'spec': spec}):
                    st0 = pv_optional_components.status(cid)
                    self.assertFalse(st0['ready'])
                    st1 = pv_optional_components.install(cid, progress=lambda *a: None, root=owned)
                    self.assertTrue(st1['ready'])
                    ver = pv_optional_components.full_verify(cid)
                    self.assertTrue(ver['verified'])
                    if cid == 'pv_midivisualizer':
                        detected = pv_midivisualizer.detect_midivisualizer('')
                        self.assertTrue(detected['available'])
                        self.assertTrue(detected['path'].endswith('MIDIVisualizer.exe'))
                    shutil.rmtree(owned / 'current')
                    self.assertFalse(pv_optional_components.status(cid)['ready'])

    @unittest.skipUnless(has_qt6(), 'Qt unavailable')
    def test_offscreen_install_buttons_visible_when_missing(self):
        os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        from PySide6.QtCore import QCoreApplication, QEvent, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from vwa.ui.quick_app import create_workspace

        type(self).app = app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        previous = qInstallMessageHandler(lambda _, ctx, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, previous)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, VWA_DATA_DIR=str(root), VWA_JOBS_DIR=str(root / 'jobs')), \
                 patch('vwa.delivery.handoff_jianying.jianying_adapter_status',
                       return_value={'available': False, 'experimental': True, 'version': '', 'reason': 'missing'}), \
                 patch('vwa.delivery.pv_midivisualizer.detect_midivisualizer',
                       return_value={'available': False, 'path': '', 'version_hint': '', 'reason': 'missing'}):
                engine, window, bridge, modes = create_workspace(app, root=Path.cwd(), show=True, viewport=(1040, 680))
                ui = QmlHarness(window, warnings)
                try:
                    bridge.navigate('video_mixdown', skip_song_apply=True)
                    panel = bridge.delivery
                    panel.edit('delivery_task', 'handoff')
                    ui.wait(lambda: ui.find('deliveryInstallJianying') and ui.find('deliveryInstallJianying').isVisible(),
                            'jianying install button')
                    panel.edit('delivery_task', 'render')
                    panel.edit('pv_mode', 'still')
                    panel.edit('pv_pianoroll_enabled', True)
                    ui.wait(lambda: ui.find('deliveryInstallMidiVisualizer')
                            and ui.find('deliveryInstallMidiVisualizer').isVisible(),
                            'midivisualizer install button')
                    self.assertFalse(warnings, warnings)
                finally:
                    window.hide()
                    modes.close()
                    bridge.close()
                    engine.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == '__main__':
    unittest.main()
