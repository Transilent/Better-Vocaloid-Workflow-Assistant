import QtQuick

Item {
    id: timeline
    clip: true

    required property QtObject timelineTheme
    property bool showPlayhead: false
    property bool enableAudioTransport: false
    property real playheadTime: NaN
    property bool renderPlayhead: true
    property bool renderRuler: true
    property real timeStart: 0
    property real timeSpan: 12
    property real timeOrigin: 0
    property real timeLimit: 120
    property real minTimeSpan: 0.5
    property real timeInset: 0
    property real timeRight: width
    property real timeRulerHeight: 26
    property var barMarks: []
    property real bpm: 0
    property int beatsPerBar: 4
    property int snapDivision: 0
    property bool interactionEnabled: true
    property bool undoEnabled: false
    property bool redoEnabled: false
    property bool findEnabled: false
    property bool deleteEnabled: false
    property bool escapeEnabled: false
    property bool transportEnabled: true
    signal timeViewportRequested(real start, real span)
    signal pitchScrollRequested(real delta)
    signal undoRequested()
    signal redoRequested()
    signal findRequested()
    signal deleteRequested()
    signal escapeRequested()
    signal transportRequested()

    readonly property color referenceCurveColor: timelineTheme.dark ? "#ead59d" : "#896424"
    readonly property color originalCurveColor: timelineTheme.dark ? "#b9bfd1" : "#666d80"
    readonly property color currentCurveColor: timelineTheme.accent
    readonly property color drawnCurveColor: timelineTheme.dark ? "#5cebdd" : "#007c75"
    readonly property color midiCurveColor: timelineTheme.dark ? "#57dca1" : "#167a53"
    readonly property var referenceCurveDash: [5, 4]
    readonly property var midiCurveDash: [4, 3]
    readonly property real timeWidth: Math.max(1, timeRight - timeInset)

    function timeClamp(value, first, last) {
        return Math.min(Math.max(first, last), Math.max(first, value))
    }

    function timePixel(seconds) {
        return timeInset + (seconds - timeStart) / Math.max(.001, timeSpan) * timeWidth
    }

    function timeAt(pixel) {
        return timeStart + timeClamp((pixel - timeInset) / timeWidth, 0, 1) * timeSpan
    }

    function requestViewport(first, span) {
        const total = Math.max(.001, timeLimit - timeOrigin)
        const next = timeClamp(span, Math.min(total, minTimeSpan), total)
        timeViewportRequested(timeClamp(first, timeOrigin, timeLimit - next), next)
    }

    function zoomTime(factor, anchor) {
        const total = Math.max(.001, timeLimit - timeOrigin)
        const next = timeClamp(timeSpan * factor, Math.min(total, minTimeSpan), total)
        const ratio = timeClamp((anchor - timeStart) / Math.max(.001, timeSpan), 0, 1)
        requestViewport(anchor - next * ratio, next)
    }

    function dragTimeViewport(first, delta, span) {
        requestViewport(first - delta * span / timeWidth, span)
    }

    function trackWheel(event, pixel) {
        const dy = event.pixelDelta.y || event.angleDelta.y
        const dx = event.pixelDelta.x || event.angleDelta.x
        if (!dx && !dy)
            return false
        if ((event.modifiers & Qt.ControlModifier) && dy)
            zoomTime(Math.pow(.82, dy / (event.pixelDelta.y ? 48 : 120)), timeAt(pixel))
        else if ((event.modifiers & Qt.ShiftModifier) || Math.abs(dx) > Math.abs(dy))
            dragTimeViewport(timeStart, (Math.abs(dx) > Math.abs(dy) ? dx : dy)
                * (event.pixelDelta.x || event.pixelDelta.y ? 1 : timeWidth / 1000), timeSpan)
        else if (dy)
            pitchScrollRequested(dy > 0 ? 1 : -1)
        return true
    }

    function snapAllowed(modifiers) {
        return !(modifiers & Qt.AltModifier)
    }

    function snapToGrid(seconds, modifiers) {
        if (!snapAllowed(modifiers) || snapDivision <= 0 || bpm <= 0)
            return seconds
        const step = 60 / bpm * 4 / snapDivision
        return timeOrigin + Math.round((seconds - timeOrigin) / step) * step
    }

    function paintPitchCurve(ctx, count, project, ink, lineWidth, dash) {
        ctx.save()
        ctx.strokeStyle = ink
        ctx.lineWidth = lineWidth
        ctx.lineCap = "round"
        ctx.lineJoin = "round"
        ctx.setLineDash(dash)
        ctx.beginPath()
        let pending = true
        for (let i = 0; i < count; ++i) {
            const point = project(i)
            if (!point) {
                pending = true
            } else {
                if (pending)
                    ctx.moveTo(point.x, point.y)
                else
                    ctx.lineTo(point.x, point.y)
                pending = false
            }
        }
        ctx.stroke()
        ctx.restore()
    }

    function paintTimeRuler(ctx, height, gridBottom) {
        const color = timelineTheme.muted
        ctx.save()
        ctx.font = Math.max(12, Math.round(12 * (timelineTheme.scale || 1))) + "px sans-serif"
        ctx.textBaseline = "middle"
        let labelEnd = timeInset
        function tick(seconds, major, label, alpha) {
            const x = Math.round(timePixel(seconds))
            if (x < timeInset || x >= timeRight)
                return
            const h = major ? 7 : 3
            ctx.globalAlpha = alpha
            ctx.fillStyle = timelineTheme.line
            ctx.fillRect(x, height - h, 1, Math.max(h, gridBottom - height + h))
            ctx.globalAlpha = 1
            if (label && x >= labelEnd) {
                const end = x + 5 + ctx.measureText(label).width
                if (end <= timeRight) {
                    ctx.fillStyle = color
                    ctx.fillText(label, x + 5, height / 2)
                    labelEnd = end + 12
                }
            }
        }
        if (barMarks.length) {
            for (const mark of barMarks)
                tick(mark[0], mark[1] === 2,
                    mark[1] === 2 ? String(mark[2]) + (mark[3] ? "  " + mark[3] : "") : "",
                    mark[1] === 2 ? 1 : .58)
        } else {
            const desired = Math.max(.001, timeSpan) * 82 / timeWidth
            const unit = Math.pow(10, Math.floor(Math.log10(desired)))
            const ratio = desired / unit
            const step = bpm > 0 ? 60 / bpm * beatsPerBar
                : (ratio <= 1 ? 1 : ratio <= 2 ? 2 : ratio <= 5 ? 5 : 10) * unit
            const origin = bpm > 0 ? timeOrigin : 0
            const first = Math.max(bpm > 0 ? 0 : -Infinity,
                Math.ceil((timeStart - origin) / (step / 2)))
            const last = Math.floor((timeStart + timeSpan - origin) / (step / 2))
            const digits = Math.max(0, Math.min(3, -Math.floor(Math.log10(step))))
            for (let i = first; i <= last; ++i) {
                const seconds = origin + i * step / 2
                const major = i % 2 === 0
                const label = major ? (bpm > 0 ? String(i / 2 + 1) : seconds.toFixed(digits) + "s") : ""
                tick(seconds, major, label, major ? 1 : .5)
            }
        }
        ctx.fillStyle = timelineTheme.line
        ctx.fillRect(timeInset, height - 1, timeWidth, 1)
        ctx.restore()
    }

    Canvas {
        id: ruler
        objectName: "coreTimelineRuler"
        z: 3
        visible: timeline.renderRuler
        width: timeline.width
        height: timeline.timeRulerHeight
        onVisibleChanged: if (visible) requestPaint()
        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            ctx.fillStyle = timeline.timelineTheme.bgRaised
            ctx.fillRect(timeline.timeInset, 0, timeline.timeWidth, height)
            timeline.paintTimeRuler(ctx, height, height)
        }
    }
    onTimeStartChanged: ruler.requestPaint()
    onTimeSpanChanged: ruler.requestPaint()
    onTimeInsetChanged: ruler.requestPaint()
    onTimeRightChanged: ruler.requestPaint()
    onBarMarksChanged: ruler.requestPaint()
    onBpmChanged: ruler.requestPaint()
    onBeatsPerBarChanged: ruler.requestPaint()
    Connections {
        target: timeline.timelineTheme
        function onDarkChanged() { ruler.requestPaint() }
    }

    Rectangle {
        objectName: "coreTimelinePlayhead"
        z: 4
        x: isFinite(timeline.playheadTime) ? timeline.timePixel(timeline.playheadTime) : 0
        width: 1
        height: timeline.height
        color: timeline.currentCurveColor
        visible: timeline.renderPlayhead && timeline.showPlayhead && isFinite(timeline.playheadTime)
            && x >= timeline.timeInset && x < timeline.timeRight
    }

    WheelHandler {
        enabled: timeline.interactionEnabled
        onWheel: event => event.accepted = timeline.trackWheel(event, point.position.x)
    }
    DragHandler {
        enabled: timeline.interactionEnabled
        acceptedButtons: Qt.MiddleButton
        target: null
        property real start
        property real span
        onActiveChanged: if (active) { start = timeline.timeStart; span = timeline.timeSpan }
        onActiveTranslationChanged: if (active) timeline.dragTimeViewport(start, activeTranslation.x, span)
    }

    Shortcut {
        objectName: "timelineUndoShortcut"
        sequence: "Ctrl+Z"
        autoRepeat: false
        enabled: timeline.undoEnabled
        onActivated: timeline.undoRequested()
    }
    Shortcut {
        objectName: "timelineRedoShortcut"
        sequences: ["Ctrl+Y", "Ctrl+Shift+Z"]
        autoRepeat: false
        enabled: timeline.redoEnabled
        onActivated: timeline.redoRequested()
    }
    Shortcut {
        sequence: "Ctrl+F"
        enabled: timeline.findEnabled
        onActivated: timeline.findRequested()
    }
    Shortcut {
        sequences: ["Delete", "Backspace"]
        autoRepeat: false
        enabled: timeline.deleteEnabled
        onActivated: timeline.deleteRequested()
    }
    Shortcut {
        sequence: "Esc"
        autoRepeat: false
        enabled: timeline.escapeEnabled
        onActivated: timeline.escapeRequested()
    }
    Shortcut {
        sequence: "Space"
        enabled: timeline.enableAudioTransport && timeline.transportEnabled
        onActivated: timeline.transportRequested()
    }
}
