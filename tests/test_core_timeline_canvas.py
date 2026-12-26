"""Exercise the shared timeline in a standalone Quick window."""

import unittest
import os
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / 'src' / 'quick_ui'
FIXTURE = b'''
import QtQuick
import VwaTheme
import "core"

Window {
    id: window
    width: 1920
    height: 1080
    visible: true
    color: theme.bgBase
    readonly property QtObject theme: VwaTheme
    property bool dark: true
    onDarkChanged: VwaTheme.dark = dark
    Component.onCompleted: VwaTheme.dark = dark
    property alias leftTime: timeline.timeStart
    property alias span: timeline.timeSpan
    property alias transport: timeline.enableAudioTransport
    property alias showPlayhead: timeline.showPlayhead
    property real snapped: -1
    property int undoCount: 0
    property int transportCount: 0
    CoreTimelineCanvas {
        id: timeline
        anchors.fill: parent
        anchors.margins: 24
        timelineTheme: theme
        timeStart: 4
        timeSpan: 12
        bpm: 120
        snapDivision: 8
        playheadTime: 9
        undoEnabled: true
        onTimeViewportRequested: (first, span) => { timeStart = first; timeSpan = span }
        onUndoRequested: window.undoCount++
        onTransportRequested: window.transportCount++
        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton
            onClicked: mouse => window.snapped =
                timeline.snapToGrid(timeline.timeAt(mouse.x), mouse.modifiers)
        }
        Canvas {
            id: plot
            anchors.fill: parent
            anchors.topMargin: timeline.timeRulerHeight
            onPaint: {
                const ctx = getContext("2d")
                ctx.reset()
                const y = i => height * (.47 - Math.floor(i / 28) * .04 + .009 * Math.sin(i / 3))
                const xx = i => timeline.timePixel(6 + i * .038)
                timeline.paintPitchCurve(ctx, 135, i => Qt.point(xx(i), y(i) - 16),
                    timeline.referenceCurveColor, 2, timeline.referenceCurveDash)
                timeline.paintPitchCurve(ctx, 135, i => Qt.point(xx(i), y(i) + 16),
                    timeline.originalCurveColor, 2, [])
                timeline.paintPitchCurve(ctx, 135, i => Qt.point(xx(i), y(i)),
                    timeline.currentCurveColor, 3, [])
                timeline.paintPitchCurve(ctx, 32, i => Qt.point(xx(i + 54), y(i + 54) - 3),
                    timeline.drawnCurveColor, 4, [])
                ctx.strokeStyle = timeline.midiCurveColor
                ctx.setLineDash(timeline.midiCurveDash)
                ctx.strokeRect(xx(28), y(30) - 11, xx(56) - xx(28), 22)
            }
        }
        onTimeStartChanged: plot.requestPaint()
        onTimeSpanChanged: plot.requestPaint()
        Connections {
            target: theme
            function onDarkChanged() { plot.requestPaint() }
        }
    }
}
'''


class CoreTimelineCanvasTests(unittest.TestCase):
    def test_zoom_pan_snapping_transport_and_themes(self):
        from PySide6.QtCore import QPoint, QPointF, Qt, QUrl
        from PySide6.QtGui import QGuiApplication, QWheelEvent
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        from PySide6.QtTest import QTest
        from PySide6.QtQuick import QQuickWindow
        from vwa.ui.quick_app import apply_ui_font


        app = QGuiApplication.instance() or QGuiApplication([])
        apply_ui_font(app)
        engine = QQmlEngine()
        engine.addImportPath(str(SOURCE))
        component = QQmlComponent(engine)
        component.setData(FIXTURE, QUrl.fromLocalFile(str(SOURCE / 'TimelineSmoke.qml')))
        window = component.create()
        assert window is not None, component.errorString()
        self.assertIsInstance(window, QQuickWindow)
        QTest.qWait(100)
        center = QPointF(989, 440)
        wheel = QWheelEvent(center, center, QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.ControlModifier, Qt.ScrollPhase.ScrollUpdate, False)
        app.sendEvent(window, wheel)
        assert abs(window.property('span') - 9.84) < .001
        assert abs(window.property('leftTime') + window.property('span') / 2 - 10) < .001
        first = window.property('leftTime')
        QTest.mousePress(window, Qt.MouseButton.MiddleButton, pos=QPoint(850, 300))
        QTest.mouseMove(window, QPoint(880, 300), delay=25)
        QTest.mouseMove(window, QPoint(955, 300), delay=25)
        QTest.mouseRelease(window, Qt.MouseButton.MiddleButton, pos=QPoint(955, 300))
        assert window.property('leftTime') < first
        point = QPoint(713, 430)
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)
        snapped = window.property('snapped')
        assert abs(snapped * 4 - round(snapped * 4)) < .001
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.AltModifier, point)
        assert abs(window.property('snapped') - snapped) > .001
        QTest.keyClick(window, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert window.property('undoCount') == 1
        QTest.keyClick(window, Qt.Key.Key_Space)
        assert window.property('transportCount') == 0
        window.setProperty('transport', True)
        window.setProperty('showPlayhead', True)
        QTest.keyClick(window, Qt.Key.Key_Space)
        assert window.property('transportCount') == 1
        out = os.environ.get('VWA_TEST_SCREENSHOT_DIR')
        if out:
            directory = Path(out)
            directory.mkdir(parents=True, exist_ok=True)
        for width, height in ((1440, 900), (1920, 1080), (2560, 1440)):
            window.resize(width, height)
            for dark in (True, False):
                window.setProperty('dark', dark)
                QTest.qWait(180)
                screenshot = window.grabWindow()
                assert (screenshot.width(), screenshot.height()) == (width, height)
                assert screenshot.pixelColor(24, 25) != screenshot.pixelColor(4, 25)
                assert screenshot.pixelColor(31, 55) != screenshot.pixelColor(31, 77), 'piano keys lack contrast'
                assert screenshot.pixelColor(170, 55) != screenshot.pixelColor(170, 77), 'keyboard stripes missing'
                if out:
                    assert screenshot.save(str(directory / f'timeline-{width}-{ "dark" if dark else "light"}.png'))
        window.close()
        print('PASS shared timeline zoom, pan, snapping, undo and transport in both themes', flush=True)


if __name__ == '__main__':
    unittest.main()
