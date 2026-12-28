import QtQuick
import VwaTheme

Item {
    id: timeline
    clip: true

    required property QtObject timelineTheme
    property bool showPlayhead: false
    property string transportKey: "Space"
    property var transportKeys: [transportKey]
    property var undoKeys: ["Ctrl+Z"]
    property var redoKeys: ["Ctrl+Y", "Ctrl+Shift+Z"]
    property var findKeys: ["Ctrl+F"]
    property var deleteKeys: ["Del", "Backspace"]
    property bool enableAudioTransport: false
    property real playheadTime: NaN
    property bool renderPlayhead: true
    property bool renderRuler: true
    property real timeStart: 0
    property real timeSpan: 12
    property real timeOrigin: 0
    property real timeLimit: 120
    property real minTimeSpan: 0.5
    property bool renderPianoGrid: true
    property real pianoTopMidi: 87
    property real pianoRowHeight: 22
    property real timeInset: renderPianoGrid ? 58 : 0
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
    signal pitchZoomRequested(real delta, real anchorY)
    signal undoRequested()
    signal redoRequested()
    signal findRequested()
    signal deleteRequested()
    signal escapeRequested()
    signal transportRequested()

    readonly property color referenceCurveColor: timelineTheme.curveReference !== undefined ? timelineTheme.curveReference : (timelineTheme.dark ? "#ead59d" : "#896424")
    readonly property color originalCurveColor: timelineTheme.curveOriginal !== undefined ? timelineTheme.curveOriginal : (timelineTheme.dark ? "#b9bfd1" : "#666d80")
    readonly property color currentCurveColor: timelineTheme.curveCurrent !== undefined ? timelineTheme.curveCurrent : timelineTheme.accent
    readonly property color drawnCurveColor: timelineTheme.curveDrawn !== undefined ? timelineTheme.curveDrawn : (timelineTheme.dark ? "#5cebdd" : "#007c75")
    readonly property color midiCurveColor: timelineTheme.curveMidi !== undefined ? timelineTheme.curveMidi : (timelineTheme.dark ? "#57dca1" : "#167a53")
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

    function trackWheel(event, pixel, anchorY) {
        const dy = event.pixelDelta.y || event.angleDelta.y
        const dx = event.pixelDelta.x || event.angleDelta.x
        if (!dx && !dy)
            return false
        if ((event.modifiers & Qt.AltModifier) && dy)
            pitchZoomRequested(dy > 0 ? 1 : -1, anchorY !== undefined ? anchorY : (event.y || 0))
        else if ((event.modifiers & Qt.ControlModifier) && dy)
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

    function paintPianoGrid(ctx, gutter, right, top, bottom, high, low, rowHeight, yForPitch, activePitch) {
        if (rowHeight <= 0 || bottom <= top)
            return
        const labels = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        const black = [false, true, false, true, false, false, true, false, true, false, true, false]
        ctx.save()
        ctx.beginPath()
        ctx.rect(0, top, right, bottom - top)
        ctx.clip()
        ctx.textBaseline = "middle"
        for (let pitch = Math.min(127, Math.floor(high)); pitch >= Math.max(0, Math.floor(low)); --pitch) {
            const row = yForPitch(pitch)
            if (row >= bottom)
                break
            const name = (pitch + 120) % 12
            const octave = name === 0
            const sharp = black[name]
            ctx.fillStyle = sharp ? timelineTheme.pitchBlack : timelineTheme.pitchWhite
            ctx.fillRect(gutter, row, right - gutter, rowHeight)
            ctx.fillStyle = timelineTheme.pianoWhite
            ctx.fillRect(0, row, gutter, rowHeight)
            if (sharp) {
                ctx.fillStyle = timelineTheme.pianoBlack
                ctx.fillRect(0, row + 1, Math.round(gutter * .81), Math.max(0, rowHeight - 2))
            }
            if (pitch === activePitch) {
                ctx.fillStyle = timelineTheme.accent
                ctx.globalAlpha = .16
                ctx.fillRect(0, row, right, rowHeight)
                ctx.globalAlpha = 1
            }
            ctx.fillStyle = octave ? timelineTheme.gridBar : timelineTheme.gridSub
            ctx.fillRect(0, Math.round(row), right, 1)
            const baseline = row + rowHeight / 2
            if (gutter >= 24 && baseline >= top + 7 && baseline <= bottom - 7
                    && (octave || rowHeight >= 16 || pitch === activePitch)) {
                ctx.font = (octave ? "bold " : "") + "12px '" + timelineTheme.uiFont + "'"
                ctx.fillStyle = pitch === activePitch ? timelineTheme.accent : timelineTheme.text
                ctx.fillText(labels[name] + (Math.floor(pitch / 12) - 1), 7, baseline)
            }
        }
        ctx.fillStyle = timelineTheme.gridBeat
        ctx.fillRect(gutter - 1, top, 1, bottom - top)
        ctx.restore()
    }

    function forEachTimeMark(draw) {
        if (barMarks.length) {
            const first = timeStart - 0.001
            const last = timeStart + timeSpan + 0.001
            let lo = 0, hi = barMarks.length
            while (lo < hi) {
                const mid = (lo + hi) >> 1
                if (barMarks[mid][0] < first) lo = mid + 1
                else hi = mid
            }
            for (let i = lo; i < barMarks.length; ++i) {
                const mark = barMarks[i]
                if (mark[0] > last) break
                draw(mark[0], mark[1],
                    mark[1] === 2 ? String(mark[2]) + (mark[3] ? "  " + mark[3] : "") : "")
            }
            return
        }
        const desired = Math.max(.001, timeSpan) * 82 / timeWidth
        const unit = Math.pow(10, Math.floor(Math.log10(desired)))
        const ratio = desired / unit
        const majorStep = bpm > 0 ? 60 / bpm * beatsPerBar
            : (ratio <= 1 ? 1 : ratio <= 2 ? 2 : ratio <= 5 ? 5 : 10) * unit
        const divisions = bpm > 0 ? beatsPerBar * Math.max(2, snapDivision / 4) : 4
        const minorStep = majorStep / divisions
        const pixelStep = minorStep / Math.max(.001, timeSpan) * timeWidth
        const origin = bpm > 0 ? timeOrigin : 0
        const first = Math.max(bpm > 0 ? 0 : -Infinity, Math.ceil((timeStart - origin) / minorStep))
        const last = Math.floor((timeStart + timeSpan - origin) / minorStep)
        const decimals = Math.max(0, Math.min(3, -Math.floor(Math.log10(majorStep))))
        // Iterate bars at wide zoom levels, even when a fast tempo makes subdivisions microscopic.
        const stride = pixelStep < 2 ? divisions : 1
        for (let i = Math.ceil(first / stride) * stride; i <= last; i += stride) {
            const seconds = origin + i * minorStep
            const beatStride = bpm > 0 ? divisions / beatsPerBar : 2
            const level = i % divisions === 0 ? 2 : i % beatStride === 0 ? 1 : 0
            const label = level === 2 ? (bpm > 0 ? String(i / divisions + 1) : seconds.toFixed(decimals) + "s") : ""
            draw(seconds, level, label)
        }
    }

    function paintTimeGrid(ctx, top, bottom, xOffset) {
        const colors = [timelineTheme.gridSub, timelineTheme.gridBeat, timelineTheme.gridBar]
        forEachTimeMark((seconds, level) => {
            const x = Math.round(timePixel(seconds)) + xOffset
            if (x < timeInset + xOffset || x >= timeRight + xOffset)
                return
            ctx.fillStyle = colors[level]
            ctx.fillRect(x, top, 1, Math.max(0, bottom - top))
        })
    }

    function paintTimeRuler(ctx, height, gridBottom) {
        const colors = [timelineTheme.gridSub, timelineTheme.gridBeat, timelineTheme.gridBar]
        ctx.save()
        ctx.font = "12px '" + timelineTheme.uiFont + "'"
        ctx.textBaseline = "middle"
        let labelEnd = timeInset
        if (gridBottom > height)
            paintTimeGrid(ctx, height, gridBottom, 0)
        forEachTimeMark((seconds, level, label) => {
            const x = Math.round(timePixel(seconds))
            if (x < timeInset || x >= timeRight)
                return
            const tick = [3, 5, 8][level]
            ctx.fillStyle = colors[level]
            ctx.fillRect(x, height - tick, 1, tick)
            if (label && x >= labelEnd) {
                const end = x + 5 + ctx.measureText(label).width
                if (end <= timeRight) {
                    ctx.fillStyle = timelineTheme.muted
                    ctx.fillText(label, x + 5, height / 2)
                    labelEnd = end + 12
                }
            }
        })
        ctx.fillStyle = timelineTheme.lineSubtle
        ctx.fillRect(0, height - 1, timeRight, 1)
        ctx.restore()
    }

    function repaintTime() {
        if (ruler.visible) ruler.requestPaint()
        if (piano.visible) piano.requestPaint()
    }

    Canvas {
        id: piano
        objectName: "corePianoGrid"
        renderTarget: Canvas.FramebufferObject
        anchors.fill: parent
        z: -1
        visible: timeline.renderPianoGrid
        onVisibleChanged: if (visible) requestPaint()
        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            const pitch = timeline.pianoTopMidi
            const row = timeline.pianoRowHeight
            const top = timeline.timeRulerHeight
            timeline.paintPianoGrid(ctx, timeline.timeInset, width, top, height,
                pitch, pitch - Math.ceil((height - top) / row), row,
                key => top + (pitch - key) * row, -1)
            timeline.paintTimeGrid(ctx, top, height, 0)
        }
    }

    Canvas {
        id: ruler
        objectName: "coreTimelineRuler"
        renderTarget: Canvas.FramebufferObject
        z: 3
        visible: timeline.renderRuler
        width: timeline.width
        height: timeline.timeRulerHeight
        onVisibleChanged: if (visible) requestPaint()
        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            ctx.fillStyle = timeline.timelineTheme.bgRaised
            ctx.fillRect(0, 0, width, height)
            timeline.paintTimeRuler(ctx, height, height)
        }
    }
    onTimeStartChanged: repaintTime()
    onTimeSpanChanged: repaintTime()
    onTimeInsetChanged: repaintTime()
    onTimeRightChanged: repaintTime()
    onBarMarksChanged: repaintTime()
    onBpmChanged: repaintTime()
    onBeatsPerBarChanged: repaintTime()
    onSnapDivisionChanged: repaintTime()
    onTimeRulerHeightChanged: repaintTime()
    onPianoTopMidiChanged: piano.requestPaint()
    onPianoRowHeightChanged: piano.requestPaint()
    Connections {
        target: timeline.timelineTheme
        function onDarkChanged() { timeline.repaintTime() }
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
        onWheel: event => event.accepted = timeline.trackWheel(event, point.position.x, point.position.y)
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
        sequences: timeline.undoKeys
        autoRepeat: false
        enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && timeline.undoEnabled
        onActivated: timeline.undoRequested()
    }
    Shortcut {
        objectName: "timelineRedoShortcut"
        sequences: timeline.redoKeys
        autoRepeat: false
        enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && timeline.redoEnabled
        onActivated: timeline.redoRequested()
    }
    Shortcut {
        sequences: timeline.findKeys
        enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && timeline.findEnabled
        onActivated: timeline.findRequested()
    }
    Shortcut {
        sequences: timeline.deleteKeys
        autoRepeat: false
        enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && timeline.deleteEnabled
        onActivated: timeline.deleteRequested()
    }
    Shortcut {
        sequence: "Esc"
        autoRepeat: false
        enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && timeline.escapeEnabled
        onActivated: timeline.escapeRequested()
    }
    Shortcut {
        sequences: timeline.transportKeys
        enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && timeline.enableAudioTransport && timeline.transportEnabled
        onActivated: timeline.transportRequested()
    }
}
