"""Qt6 offscreen tests for UiSlider Plan A+B (inline numeric edit + Shift/Alt wheel) and note detail defaults."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
SRC = APP / "src"
for entry in (str(APP), str(SRC)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class NoteDetailDefaultTests(unittest.TestCase):
    def test_field_views_include_real_defaults(self):
        from vwa.tuning.tuning_note_detail import field_views

        views = field_views(
            {"fine_tune": ("detune",), "velocity": ("velocity",), "vibrato_depth": ("vibrato", "depth")},
            {"fine_tune": 15.0, "velocity": 95, "vibrato_depth": 120.0},
        )
        by_key = {row["key"]: row for row in views}
        self.assertEqual(by_key["fine_tune"]["default"], 0)
        self.assertEqual(by_key["velocity"]["default"], 64)
        self.assertEqual(by_key["vibrato_depth"]["default"], 50)


class UiSliderQt6Tests(unittest.TestCase):
    def test_inline_numeric_edit_and_modifier_wheel(self):
        from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QUrl
        from PySide6.QtGui import QGuiApplication, QWheelEvent
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtQuick import QQuickItem  # noqa: F401
        from PySide6.QtTest import QTest

        app = QGuiApplication.instance() or QGuiApplication([])
        engine = QQmlApplicationEngine()
        engine.addImportPath(str(SRC / "quick_ui"))
        qml_dir = (SRC / "quick_ui").as_posix()
        qml = f"""
        import QtQuick
        import QtQuick.Window
        import "file:///{qml_dir}"

        Window {{
            id: win
            width: 520; height: 260; visible: true
            property int pctMoves: 0
            property int dbMoves: 0
            property int panMoves: 0
            QtObject {{
                id: mockTheme
                property bool dark: true
                property bool reduceMotion: true
                property real scale: 1.0
                property string uiFont: "Microsoft YaHei UI"
                property string monoFont: "Consolas"
                property color text: "#f0f0f5"
                property color muted: "#9aa0b4"
                property color accent: "#6d7cff"
                property color accentInk: "#ffffff"
                property color base: "#1b1d28"
                property color line: "#363a4f"
            }}
            UiSlider {{
                id: pctSlider
                objectName: "pctSlider"
                x: 20; y: 20; width: 460
                theme: mockTheme
                fieldLabel: "Strength"
                from: 0; to: 1; stepSize: 0.01; value: 0.4; resetValue: 0.5
                valueText: Math.round(value * 100) + "%"
                onMoved: win.pctMoves += 1
            }}
            UiSlider {{
                id: dbSlider
                objectName: "dbSlider"
                x: 20; y: 80; width: 460
                theme: mockTheme
                fieldLabel: "Gain"
                from: -60; to: 12; stepSize: 0.2; value: 0; resetValue: 0
                valueText: value.toFixed(1) + " dB"
                onMoved: win.dbMoves += 1
            }}
            UiSlider {{
                id: panSlider
                objectName: "panSlider"
                x: 20; y: 140; width: 460
                theme: mockTheme
                fieldLabel: "Pan"
                from: -1; to: 1; stepSize: 0.01; value: 0; resetValue: 0
                valueText: Math.abs(value) < 0.01 ? "C" : (value < 0 ? "L" : "R") + Math.round(Math.abs(value) * 100)
                inputScale: 100
                inputDecimals: 0
                inputParser: text => {{
                    const s = String(text || "").trim().toUpperCase()
                    if (s === "C" || s === "中") return 0
                    const m = s.match(/^([LR])\\s*(\\d+(?:\\.\\d+)?)$/)
                    if (m) return (m[1] === "L" ? -1 : 1) * Number(m[2]) / 100
                    const n = Number(s.replace(/%$/, ""))
                    return isFinite(n) ? n / 100 : NaN
                }}
                onMoved: win.panMoves += 1
            }}
        }}
        """
        engine.loadData(qml.encode("utf-8"), QUrl.fromLocalFile(str(SRC / "quick_ui" / "_slider_test.qml")))
        roots = engine.rootObjects()
        self.assertTrue(roots, "Failed to load UiSlider test window")
        win = roots[0]
        try:
            QTest.qWait(40)
            pct = win.findChild(QObject, "pctSlider")
            db = win.findChild(QObject, "dbSlider")
            pan = win.findChild(QObject, "panSlider")
            self.assertIsNotNone(pct)
            self.assertIsNotNone(db)
            self.assertIsNotNone(pan)

            # 1. Click readout on percentage slider (0..1 displayed as 0..100%) -> type "75" + Enter
            readout = pct.findChild(QObject, "uiSliderReadout")
            inp = pct.findChild(QObject, "uiSliderInlineInput")
            pos = readout.mapToScene(QPointF(readout.width() / 2, readout.height() / 2)).toPoint()
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, pos=pos)
            QTest.qWait(20)
            self.assertTrue(pct.property("editingValue"))
            self.assertEqual(inp.property("text"), "40")
            QTest.keyClick(win, Qt.Key.Key_7)
            QTest.keyClick(win, Qt.Key.Key_5)
            QTest.keyClick(win, Qt.Key.Key_Return)
            QTest.qWait(20)
            self.assertFalse(pct.property("editingValue"))
            self.assertAlmostEqual(pct.property("value"), 0.75, places=3)
            self.assertGreaterEqual(win.property("pctMoves"), 1)

            # 2. Escape cancels edit without altering value
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, pos=pos)
            QTest.qWait(20)
            self.assertTrue(pct.property("editingValue"))
            QTest.keyClick(win, Qt.Key.Key_1)
            QTest.keyClick(win, Qt.Key.Key_0)
            QTest.keyClick(win, Qt.Key.Key_Escape)
            QTest.qWait(20)
            self.assertFalse(pct.property("editingValue"))
            self.assertAlmostEqual(pct.property("value"), 0.75, places=3)

            # 2b. Up/Down arrow steps live inside inline editor
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, pos=pos)
            QTest.qWait(20)
            QTest.keyClick(win, Qt.Key.Key_Up)
            QTest.qWait(15)
            self.assertAlmostEqual(pct.property("value"), 0.76, places=3)
            QTest.keyClick(win, Qt.Key.Key_Escape)
            QTest.qWait(15)

            # 3. Unicode minus + unit suffix on dB slider ("−3.5 dB")
            db_readout = db.findChild(QObject, "uiSliderReadout")
            db_pos = db_readout.mapToScene(QPointF(db_readout.width() / 2, db_readout.height() / 2)).toPoint()
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, pos=db_pos)
            QTest.qWait(20)
            db_inp = db.findChild(QObject, "uiSliderInlineInput")
            db_inp.setProperty("text", "\u22123.5 dB")
            QTest.keyClick(win, Qt.Key.Key_Return)
            QTest.qWait(20)
            self.assertAlmostEqual(db.property("value"), -3.5, places=3)

            # 4. Pan custom parser ("L50" -> -0.5, "R25" -> 0.25, "中" -> 0)
            pan_readout = pan.findChild(QObject, "uiSliderReadout")
            pan_pos = pan_readout.mapToScene(QPointF(pan_readout.width() / 2, pan_readout.height() / 2)).toPoint()
            for token, expected in (("L50", -0.5), ("R25", 0.25), ("中", 0.0)):
                QTest.mouseClick(win, Qt.MouseButton.LeftButton, pos=pan_pos)
                QTest.qWait(15)
                pan_inp = pan.findChild(QObject, "uiSliderInlineInput")
                pan_inp.setProperty("text", token)
                QTest.keyClick(win, Qt.Key.Key_Return)
                QTest.qWait(15)
                self.assertAlmostEqual(pan.property("value"), expected, places=3)

            # 5. Wheel without modifier does NOT change value; Shift+Wheel and Alt+Wheel step value
            center = db.mapToScene(QPointF(db.width() / 2, db.height() / 2))
            before = db.property("value")
            ev_plain = QWheelEvent(
                center, center, QPoint(0, 0), QPoint(0, 120),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            QGuiApplication.sendEvent(win, ev_plain)
            QTest.qWait(15)
            self.assertAlmostEqual(db.property("value"), before, places=4)

            ev_shift = QWheelEvent(
                center, center, QPoint(0, 0), QPoint(0, 120),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.ShiftModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            QGuiApplication.sendEvent(win, ev_shift)
            QTest.qWait(15)
            after_shift = db.property("value")
            self.assertGreater(after_shift, before)

            ev_alt = QWheelEvent(
                center, center, QPoint(0, 0), QPoint(0, 120),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.AltModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            QGuiApplication.sendEvent(win, ev_alt)
            QTest.qWait(15)
            after_alt = db.property("value")
            self.assertGreater(after_alt, after_shift)
            self.assertLess(after_alt - after_shift, after_shift - before + 1e-6)
        finally:
            win.close()
            engine.deleteLater()
            QTest.qWait(20)


if __name__ == "__main__":
    unittest.main()
