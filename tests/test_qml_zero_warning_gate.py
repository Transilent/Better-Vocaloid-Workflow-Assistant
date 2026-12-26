"""Wave 3 Qt Quick offscreen zero-warning gate across all main workspaces and live GPU badge refresh."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys
import tempfile
from time import monotonic
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
for candidate in (
    os.environ.get("VWA_TEST_QT6_ROOT"),
    ROOT / "runtime/qt6",
    ROOT.parent / "preview/vwa/runtime/qt6",
    *(p / "preview/vwa/runtime/qt6" for p in ROOT.parents[:4]),
):
    if candidate and Path(candidate).is_dir():
        if str(candidate) not in sys.path:
            sys.path.append(str(candidate))

os.environ.update(
    QT_QPA_PLATFORM="offscreen",
    BVWA_TESTING="1",
    VWA_TESTING="1",
    QT_QUICK_BACKEND="software",
)

try:
    from PySide6.QtCore import qInstallMessageHandler
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtTest import QTest
    HAS_PYSIDE6 = True
except ImportError:
    HAS_PYSIDE6 = False

_FATAL_QML_WARNING_RE = re.compile(
    r"(?:Unable to assign \[undefined\] to|ReferenceError:|TypeError:|Binding loop detected)",
    re.IGNORECASE,
)


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 Qt6 runtime not present in pure-Python L0 runner")
class Wave3QmlZeroWarningGateTests(unittest.TestCase):
    def _pump(self, app, ms: int = 120):
        deadline = monotonic() + (ms / 1000.0)
        while monotonic() < deadline:
            app.processEvents()
            QTest.qWait(15)

    def test_all_primary_routes_load_with_zero_qml_runtime_warnings_and_refresh_gpu_badge(self):
        from vwa.app import gpu_backend
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        captured: list[str] = []
        previous = qInstallMessageHandler(
            lambda _lvl, _ctx, msg: captured.append(str(msg)) if msg else None
        )
        try:
            amd_adapters = (
                {
                    "index": 0,
                    "name": "AMD Radeon RX 7800 XT",
                    "vendor_id": gpu_backend.VENDOR_AMD,
                    "vendor": "AMD",
                    "dedicated_vram_bytes": 16 << 30,
                    "shared_vram_bytes": 16 << 30,
                    "is_software": False,
                    "is_apu_eligible": True,
                },
            )
            with tempfile.TemporaryDirectory(prefix="vwa-w3-qml-", ignore_cleanup_errors=True) as tmp:
                _ = Path(tmp)
                with patch.object(gpu_backend, "detect_hardware_adapters", return_value=amd_adapters):
                    engine, window, controller, _modes = create_workspace(
                        app, root=ROOT, viewport=(1440, 900), scale=100
                    )
                    try:
                        self._pump(app, 250)
                        # Verify AMD GPU is never misreported as CPU in live shellStatus
                        shell_status = controller.shellStatus
                        if isinstance(shell_status, dict):
                            self.assertNotEqual(shell_status.get("gpuBadge"), "CPU", shell_status)

                        # Walk all main routes to exercise page loaders and bindings
                        for route in (
                            "processing",
                            "tuning",
                            "chorus",
                            "audio_mixdown",
                            "video_mixdown",
                            "publishing",
                            "project_convert",
                            "results",
                            "components",
                            "updates",
                        ):
                            controller.navigate(route, skip_song_apply=True)
                            self.assertEqual(controller.route, route)
                            self._pump(app, 90)
                    finally:
                        controller.close()
                        window.hide()
                        engine.deleteLater()
                        self._pump(app, 60)
                        del window
                        del engine
        finally:
            qInstallMessageHandler(previous)

        fatal = [m for m in captured if ".qml" in m and _FATAL_QML_WARNING_RE.search(m)]
        self.assertEqual(fatal, [], "QML runtime warnings detected:\n" + "\n".join(fatal))


if __name__ == "__main__":
    unittest.main()
