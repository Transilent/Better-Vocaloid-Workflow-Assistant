"""Capture up-to-date VWA 4.x Qt Quick screenshots offscreen (run once before a release, not on every edit).

Inspired by TuneLab's tools/ScreenshotBot. Uses QT_QPA_PLATFORM=offscreen and software/default Qt Quick
backend against an isolated temporary workspace root so your real jobs/config are never modified.

Usage:
  C:\\vwa\\VWA.ps1 py -B tools\\capture_manual_screenshots.py
  C:\\vwa\\VWA.ps1 py -B tools\\capture_manual_screenshots.py --out docs\\images\\v4 --width 1280 --height 800
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
for candidate in (
    os.environ.get("VWA_TEST_QT6_ROOT"),
    ROOT / "runtime/qt6",
    ROOT.parent / "preview/vwa/runtime/qt6",
    *(p / "preview/vwa/runtime/qt6" for p in ROOT.parents[:4]),
):
    if candidate and Path(candidate).is_dir() and str(candidate) not in sys.path:
        sys.path.append(str(candidate))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ["BVWA_TESTING"] = "1"
os.environ["VWA_TESTING"] = "1"
if not os.environ.get("VWA_EXPORT_RUNTIME"):
    for _exp in (
        ROOT / "dependencies/export",
        ROOT.parent / "preview/vwa/dependencies/export",
        *(p / "preview/vwa/dependencies/export" for p in ROOT.parents[:4]),
    ):
        if _exp.is_dir():
            os.environ["VWA_EXPORT_RUNTIME"] = str(_exp)
            break

SHOTS: tuple[tuple[str, str], ...] = (
    ("processing", "preparation.png"),
    ("tuning", "tuning.png"),
    ("chorus", "chorus.png"),
    ("audio_mixdown", "mixdown.png"),
    ("video_mixdown", "delivery.png"),
    ("project_convert", "convert.png"),
    ("updates", "settings.png"),
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "images" / "manual")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=800)
    parser.add_argument("--scale", type=int, default=100)
    args = parser.parse_args(argv)

    from PySide6.QtGui import QGuiApplication
    from PySide6.QtTest import QTest
    from vwa.ui.quick_app import create_workspace

    def pump(app, ms: int = 180) -> None:
        deadline = monotonic() + (ms / 1000.0)
        while monotonic() < deadline:
            app.processEvents()
            QTest.qWait(15)

    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    app = QGuiApplication.instance() or QGuiApplication([])
    saved: list[str] = []

    with tempfile.TemporaryDirectory(prefix="vwa-shots-", ignore_cleanup_errors=True):
        engine, window, controller, _modes = create_workspace(
            app, root=ROOT, viewport=(args.width, args.height), scale=args.scale
        )
        try:
            window.setProperty("showWindow", True)
            window.show()
            pump(app, 300)
            for route, filename in SHOTS:
                controller.navigate(route, skip_song_apply=True)
                pump(app, 220)
                img = window.grabWindow()
                target = out_dir / filename
                if not img.isNull() and img.save(str(target), "PNG"):
                    saved.append(f"{filename} ({img.width()}x{img.height()}, {target.stat().st_size} B)")
                else:
                    print(f"WARN: failed to grab {route} -> {target}", file=sys.stderr)
            # Capture the in-app QuickStart manual dialog on top of the preparation page
            controller.navigate("processing", skip_song_apply=True)
            pump(app, 180)
            if hasattr(controller, "showUserManual"):
                controller.showUserManual()
                pump(app, 220)
                img = window.grabWindow()
                target = out_dir / "user-manual.png"
                if not img.isNull() and img.save(str(target), "PNG"):
                    saved.append(f"user-manual.png ({img.width()}x{img.height()}, {target.stat().st_size} B)")
        finally:
            window.close()
            pump(app, 60)
            del window
            del engine

    print(f"Captured {len(saved)} screenshots into {out_dir}:")
    for row in saved:
        print("  -", row)
    return 0 if saved else 1


if __name__ == "__main__":
    raise SystemExit(main())
