import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Shapes
import Vwa.AudioGraphs 1.0
import Vwa.Tuning 1.0
import "core"

CoreTimelineCanvas {
    id: lane
    property bool pageActive: true
    readonly property bool drawingActive: pageActive && visible
    property bool curveDirty: true
    property bool pianoDirty: true
    property bool plotDirty: true
    property bool rebuildQueued: false
    objectName: "chorusPitchLane"
    required property QtObject theme
    required property QtObject controller
    required property var view
    required property int headerWidth
    property var editActions: null
    property int externalSnap: -1
    property var curve: ({first: 0, step: .01, midi: [], target: [], notes: [], scoreNotes: [], trackReview: ({})})
    readonly property string tool: view.pitchTool || (view.pitchDraw ? "draw" : "note")
    readonly property bool drawing: tool === "draw" && canDraw
    readonly property bool splitting: tool === "split" && hasNotes
    readonly property bool hasNotes: (curve.notes || []).length > 0
    readonly property bool hasScoreNotes: (curve.scoreNotes || []).length > 0
    readonly property bool showScoreBg: view.showScoreBackground !== false
    readonly property bool canDraw: (curve.midi || []).some(value => value >= 0) && view.take.role === "vocal"
    property real lowNote: 48
    property real highNote: 72
    property bool manualPitchRange: false
    property string lastTrackId: ""
    property int lastFocusRevision: -1
    property var stroke: []
    property var selectedKeys: []
    property bool draggingNote: false
    property real dragDeltaSemitones: 0
    property real dragAnchorMidi: 60
    property real dragMouseX: 0
    property real dragMouseY: 0
    property bool marqueeActive: false
    property real marqueeX1: 0
    property real marqueeY1: 0
    property real marqueeX2: 0
    property real marqueeY2: 0
    property real hoverX: -1
    property real hoverY: -1
    property var hoveredNote: null
    property var contextNote: null
    property real contextTime: 0
    property real curveWindowFirst: 0
    property real curveWindowSpan: 1
    property real curveWindowScale: 1
    readonly property var gridViewport: [timeStart, timeSpan, timeInset, timeRight, timeOrigin, bpm, snapDivision]
    function gridStyle(ruler) {
        return [theme.gridSub, theme.gridBeat, theme.gridBar, theme.bgRaised, theme.lineSubtle,
            theme.muted, theme.uiFont, ruler]
    }

    timelineTheme: theme
    showPlayhead: true
    enableAudioTransport: true
    renderPlayhead: false
    renderRuler: false
    renderPianoGrid: false
    interactionEnabled: false
    timeStart: Number(controller && controller.viewFirst !== undefined ? controller.viewFirst : (view.viewFirst || 0))
    timeSpan: Math.max(.01, Number(controller && controller.viewSpan !== undefined ? controller.viewSpan : (view.viewSpan || 1)))
    timeOrigin: Number(view.first || 0)
    timeLimit: Number(view.last || 0)
    timeInset: headerWidth + 1
    timeRight: width - 1
    bpm: externalSnap >= 0 ? controller.studio.tempo : snapDivision > 0 ? gridTempo.value : 0
    snapDivision: externalSnap >= 0 ? externalSnap : [0, 4, 8, 16][gridChoice.currentIndex]
    timeRulerHeight: Math.round(25 * theme.scale)
    property int pressedKeyPitch: -1
    property int hoveredKeyPitch: -1
    property int lastAuditionMidi: -999
    onPressedKeyPitchChanged: lane.paintPiano()
    onHoveredKeyPitchChanged: lane.paintPiano()
    onTimeViewportRequested: (first, span) => controller.viewport(first, span)
    onPitchScrollRequested: delta => scrollPitch(delta > 0 ? 2 : -2)
    onPitchZoomRequested: (delta, anchorY) => zoomPitch(delta > 0 ? 0.85 : 1.18, pitchAtY(anchorY))
    implicitHeight: Math.round(210 * theme.scale)
    onFindRequested: {
        noteSearch.visible = true
        noteSearch.forceActiveFocus(Qt.ShortcutFocusReason)
        noteSearch.selectAll()
    }
    function closePitchSearch() {
        noteSearch.visible = false
        lane.forceActiveFocus(Qt.OtherFocusReason)
    }
    function cancelPitchSelection() {
        selectedKeys = []
        controller.selectPitchNotes([])
    }
    function pitchAtY(y) {
        return Math.max(0, Math.min(127, highNote - Math.floor(y / Math.max(1, rowHeight()))))
    }
    function selectAllVocalNotes() {
        if (view.take.role !== "vocal")
            return false
        const notes = curve.notes || []
        const ids = notes.map(n => n.id)
        if (!ids.length)
            return false
        selectedKeys = ids
        controller.selectPitchNotes(selectedSpans())
        schedulePlotPaint()
        return true
    }
    function nudgeSelectedPitch(deltaCents) {
        if (view.take.role !== "vocal" || selectedKeys.length === 0)
            return false
        const spans = selectedSpans()
        if (!spans.length)
            return false
        controller.shiftPitchNotes(spans, deltaCents)
        if (Math.abs(deltaCents) >= 50) {
            const notes = curve.notes || []
            const first = notes.find(n => selectedKeys.includes(n.id))
            if (first)
                controller.playPianoNote(Math.round(first.targetMidi + deltaCents / 100), true)
        }
        return true
    }
    UiG2Rect {
        id: chorusPitchZoomBar
        visible: lane.externalSnap >= 0 && lane.timeInset >= 36 && lane.timeRulerHeight >= 18
        x: 1
        y: 1
        width: Math.max(0, lane.timeInset - 2)
        height: Math.max(0, lane.timeRulerHeight - 2)
        z: 6
        radius: VwaTheme.radiusSm
        fillColor: lane.theme.bgRaised
        borderColor: lane.theme.lineSubtle
        borderWidth: 1
        Row {
            anchors.fill: parent
            anchors.margins: 1
            spacing: 0
            Repeater {
                model: [
                    { name: "chorusPitchZoomOut", glyph: "\u2212", tip: lane.t("纵向缩小 (Alt+滚轮)"), action: "out" },
                    { name: "chorusPitchZoomReset", glyph: "\u2022", tip: lane.t("重置纵向缩放 (双击琴键)"), action: "reset" },
                    { name: "chorusPitchZoomIn", glyph: "+", tip: lane.t("纵向放大 (Alt+滚轮)"), action: "in" }
                ]
                Rectangle {
                    required property var modelData
                    objectName: modelData.name
                    width: Math.floor(parent.width / 3)
                    height: parent.height
                    radius: 3
                    color: chorusZoomMouse.pressed ? lane.theme.selected
                        : chorusZoomMouse.containsMouse ? lane.theme.hover : "transparent"
                    Accessible.role: Accessible.Button
                    Accessible.name: modelData.tip
                    Text {
                        anchors.centerIn: parent
                        text: modelData.glyph
                        color: lane.theme.text
                        opacity: chorusZoomMouse.containsMouse || chorusZoomMouse.pressed ? 1.0 : 0.78
                        font.family: lane.theme.uiFont
                        font.pixelSize: Math.max(12, Math.round(13 * lane.theme.scale))
                        font.weight: Font.DemiBold
                    }
                    MouseArea {
                        id: chorusZoomMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        ToolTip.visible: containsMouse && !pressed
                        ToolTip.delay: 500
                        ToolTip.text: modelData.tip
                        onClicked: {
                            const mid = (lane.lowNote + lane.highNote) / 2
                            if (modelData.action === "out")
                                lane.zoomPitch(1.18, mid)
                            else if (modelData.action === "in")
                                lane.zoomPitch(0.85, mid)
                            else
                                lane.resetPitchRange()
                        }
                    }
                }
            }
        }
    }
    UiComboBox {
        id: gridChoice
        theme: lane.theme
        visible: lane.externalSnap < 0
        z: 4
        width: Math.min(94, lane.headerWidth)
        height: 32
        font.pixelSize: Math.max(12, lane.theme.fontSm)
        fieldLabel: lane.t("网格吸附")
        model: [
            { label: lane.t("关闭吸附"), value: 0 },
            { label: "1/4", value: 4 },
            { label: "1/8", value: 8 },
            { label: "1/16", value: 16 }
        ]
    }
    UiSpinBox {
        id: gridTempo
        theme: lane.theme
        z: 4
        x: lane.timeInset + 4
        y: lane.timeRulerHeight + 3
        visible: lane.externalSnap < 0 && lane.snapDivision > 0
        width: 110
        height: 32
        value: 120
        from: 30
        to: 320
        editable: true
        font.pixelSize: Math.max(12, lane.theme.fontSm)
        Accessible.name: lane.t("每分钟拍数")
    }
    UiTextField {
        theme: lane.theme
        id: noteSearch
        z: 5
        visible: false
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.margins: 8
        width: Math.min(232, parent.width - 16)
        height: 32
        font.pixelSize: Math.max(12, lane.theme.fontBody)
        placeholderText: lane.t("搜索歌词…")
        Keys.onEscapePressed: lane.closePitchSearch()
        onAccepted: {
            const query = text.trim().toLocaleLowerCase()
            if (!query)
                return
            const matches = (lane.curve.notes || []).filter(note =>
                String(note.lyric || note.text || "").toLocaleLowerCase().includes(query))
            const note = matches.find(item => item.start > lane.controller.position + .001) || matches[0]
            if (note) {
                lane.controller.seek(note.start)
                lane.controller.viewport(note.start - lane.timeSpan * .25, lane.timeSpan)
            }
        }
    }

    function t(text) { return quickTranslation.text(text) }

    UiPopover {
        id: precise
        theme: lane.theme
        width: Math.round(296 * lane.theme.scale)
        title: lane.t("精确调整音符")
        secondaryText: lane.t("取消")
        primaryText: lane.t("完成")
        primaryEnabled: cents.acceptableInput && startMs.acceptableInput && endMs.acceptableInput
        onSecondaryTriggered: precise.reject()
        onPrimaryTriggered: precise.accept()
        contentItem: ColumnLayout {
            spacing: 6
            UiTextField {
                id: cents; Layout.fillWidth: true; theme: lane.theme; placeholderText: lane.t("音高偏移（音分）"); Accessible.name: placeholderText
                validator: DoubleValidator { bottom: -1200; top: 1200 }
                onAccepted: if (precise.primaryEnabled) precise.accept()
            }
            UiTextField {
                id: startMs; Layout.fillWidth: true; theme: lane.theme; placeholderText: lane.t("起点移动（毫秒）"); Accessible.name: placeholderText
                validator: DoubleValidator { bottom: -1000; top: 1000 }
                onAccepted: if (precise.primaryEnabled) precise.accept()
            }
            UiTextField {
                id: endMs; Layout.fillWidth: true; theme: lane.theme; placeholderText: lane.t("终点移动（毫秒）"); Accessible.name: placeholderText
                validator: DoubleValidator { bottom: -1000; top: 1000 }
                onAccepted: if (precise.primaryEnabled) precise.accept()
            }
        }
        onAccepted: if (cents.acceptableInput && startMs.acceptableInput && endMs.acceptableInput && lane.contextNote) {
            const note = lane.contextNote
            lane.controller.editStudioNote(note.takeStart, note.takeEnd, note.start, note.end,
                Number(cents.text), Number(startMs.text), Number(endMs.text))
        }
    }

    function noteName(midi) {
        const keys = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        const nearest = Math.round(midi)
        const cents = Math.round((midi - nearest) * 100)
        const label = keys[((nearest % 12) + 12) % 12] + (Math.floor(nearest / 12) - 1)
        if (cents === 0)
            return label
        return label + " " + (cents > 0 ? "+" : "") + cents + "¢"
    }

    function isSelected(note) {
        return selectedKeys.indexOf(note.id) >= 0
    }

    function selectedSpans() {
        const list = []
        const notes = curve.notes || []
        for (let i = 0; i < notes.length; i++) {
            if (isSelected(notes[i]))
                list.push({takeStart: notes[i].takeStart, takeEnd: notes[i].takeEnd})
        }
        return list
    }

    function plotWidth() {
        return Math.max(1, lane.width - lane.headerWidth - 2)
    }

    function rowHeight() {
        return plot.height / Math.max(1, highNote - lowNote + 1)
    }

    function timeToPlotX(time) {
        const span = Math.max(.01, lane.timeSpan)
        return (time - lane.timeStart) * plotWidth() / span
    }

    function plotXToTime(px) {
        const w = plotWidth()
        return lane.timeStart + Math.max(0, Math.min(1, px / w)) * lane.timeSpan
    }

    function midiToY(midi) {
        return (highNote - midi + .5) * rowHeight()
    }

    function noteBox(note) {
        const rh = rowHeight()
        const x1 = timeToPlotX(note.start)
        const x2 = timeToPlotX(note.end)
        const activeDelta = draggingNote && isSelected(note) ? dragDeltaSemitones : 0
        const centerY = midiToY(note.targetMidi + activeDelta)
        const h = Math.max(Math.round(11 * theme.scale), Math.min(rh * .86, Math.round(22 * theme.scale)))
        return {
            x: x1,
            y: centerY - h / 2,
            w: Math.max(5, x2 - x1),
            h: h,
            centerY: centerY,
        }
    }

    function noteAt(px, py) {
        const notes = curve.notes || []
        for (let i = notes.length - 1; i >= 0; i--) {
            const box = noteBox(notes[i])
            if (px >= box.x - 2 && px <= box.x + box.w + 2 && py >= box.y - 3 && py <= box.y + box.h + 3)
                return notes[i]
        }
        return null
    }

    function noteShortName(midi) {
        const keys = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        const nearest = Math.round(midi)
        return keys[((nearest % 12) + 12) % 12] + (Math.floor(nearest / 12) - 1)
    }

    function scrollPitch(semitones) {
        const span = highNote - lowNote
        const nextLow = Math.max(24, Math.min(96 - span, lowNote + semitones))
        lowNote = Math.round(nextLow)
        highNote = lowNote + span
        manualPitchRange = true
        lane.schedulePlotPaint()
    }

    function zoomPitch(factor, anchorMidi) {
        const oldSpan = Math.max(8, highNote - lowNote)
        const nextSpan = Math.max(8, Math.min(48, Math.round(oldSpan * factor)))
        if (nextSpan === oldSpan)
            return
        const ratio = Math.max(0, Math.min(1, (anchorMidi - lowNote) / oldSpan))
        const nextLow = Math.max(24, Math.min(96 - nextSpan, Math.round(anchorMidi - ratio * nextSpan)))
        lowNote = nextLow
        highNote = nextLow + nextSpan
        manualPitchRange = true
        lane.schedulePlotPaint()
    }

    function resetPitchRange() {
        manualPitchRange = false
        rebuild()
    }

    function rebuild() {
        if (!lane.drawingActive) {
            curveDirty = true
            return
        }
        curveDirty = false
        if (lastTrackId !== lane.view.selected) {
            lastTrackId = lane.view.selected || ""
            manualPitchRange = false
        }
        const curFocusRev = Number(lane.view.focusRevision || 0)
        if (curFocusRev !== lastFocusRevision) {
            lastFocusRevision = curFocusRev
            manualPitchRange = false
        }
        curveWindowScale = lane.timeSpan
        const guard = lane.timeSpan * .25
        curveWindowFirst = Math.max(lane.timeOrigin, lane.timeStart - guard)
        const windowEnd = Math.min(lane.timeLimit, lane.timeStart + lane.timeSpan + guard)
        curveWindowSpan = Math.max(lane.timeSpan, windowEnd - curveWindowFirst)
        curve = lane.controller.curveWindow(lane.view.selected, curveWindowFirst, curveWindowSpan)
        const notes = curve.notes || []
        const synced = []
        for (let i = 0; i < notes.length; i++) {
            if (notes[i].selected)
                synced.push(notes[i].id)
        }
        if (!draggingNote)
            selectedKeys = synced

        let vLow = 128, vHigh = 0
        for (const line of [curve.midi || [], curve.target || []]) {
            const first = Math.max(0, Math.ceil((timeStart - curve.first) / curve.step))
            const last = Math.min(line.length, 1 + Math.floor((timeStart + timeSpan - curve.first) / curve.step))
            for (let i = first; i < last; i++) {
                const val = line[i]
                if (val < 0)
                    continue
                vLow = Math.min(vLow, val)
                vHigh = Math.max(vHigh, val)
            }
        }
        let low = vLow, high = vHigh
        if (lane.showScoreBg) {
            for (const sn of (curve.scoreNotes || [])) {
                if (sn.end < timeStart || sn.start > timeStart + timeSpan)
                    continue
                // Only widen vertical range to MIDI notes near the vocal register (avoid squashing on unaligned octaves)
                if (vLow <= vHigh && (sn.pitch < vLow - 8 || sn.pitch > vHigh + 8))
                    continue
                low = Math.min(low, sn.pitch)
                high = Math.max(high, sn.pitch)
            }
        }
        if (low <= high && stroke.length === 0 && !draggingNote && !manualPitchRange) {
            lowNote = Math.max(0, Math.floor(low) - 2)
            highNote = Math.max(lowNote + 8, Math.ceil(high) + 2)
        }
        lane.schedulePlotPaint()
    }

    property bool _plotPaintQueued: false
    function schedulePlotPaint() {
        plotDirty = true
        if (!drawingActive || _plotPaintQueued)
            return
        _plotPaintQueued = true
        Qt.callLater(() => {
            _plotPaintQueued = false
            if (drawingActive && plotDirty) {
                plotDirty = false
                plot.requestPaint()
            }
        })
    }

    function paintPiano() {
        pianoDirty = !drawingActive
        if (drawingActive)
            pianoBackground.requestPaint()
    }

    function scheduleRebuild() {
        curveDirty = true
        if (!drawingActive || rebuildQueued)
            return
        rebuildQueued = true
        Qt.callLater(() => {
            rebuildQueued = false
            if (curveDirty)
                rebuild()
        })
    }

    function extendCurveWindow() {
        if (timeStart < curveWindowFirst - .001 ||
                timeStart + timeSpan > curveWindowFirst + curveWindowSpan + .001)
            scheduleRebuild()
    }

    onDrawingActiveChanged: {
        if (drawingActive) {
            if (curveDirty) scheduleRebuild()
            if (pianoDirty) paintPiano()
            if (plotDirty) schedulePlotPaint()
        }
    }
    Component.onCompleted: scheduleRebuild()
    onTimeStartChanged: { extendCurveWindow(); schedulePlotPaint() }
    onTimeSpanChanged: { extendCurveWindow(); schedulePlotPaint() }
    onLowNoteChanged: lane.paintPiano()
    onHighNoteChanged: lane.paintPiano()
    onShowScoreBgChanged: schedulePlotPaint(); onToolChanged: schedulePlotPaint()
    onDragDeltaSemitonesChanged: { schedulePlotPaint(); lane.paintPiano() }
    onDraggingNoteChanged: { schedulePlotPaint(); lane.paintPiano() }
    Connections {
        target: lane.controller
        function onChanged() { lane.scheduleRebuild() }
        function onViewportSettled() { lane.scheduleRebuild() }
    }

    Canvas {
        id: pianoBackground
        anchors.fill: parent
        anchors.margins: 1
        onWidthChanged: lane.paintPiano()
        onHeightChanged: lane.paintPiano()
        onVisibleChanged: if (visible) lane.paintPiano()
        Connections {
            target: lane.theme
            function onDarkChanged() { lane.paintPiano() }
        }
        onPaint: {
            if (!lane.drawingActive) { lane.pianoDirty = true; return }
            const c = getContext("2d")
            c.reset()
            const rh = lane.rowHeight()
            const active = lane.pressedKeyPitch >= 0 ? lane.pressedKeyPitch
                : lane.draggingNote ? Math.round(lane.dragAnchorMidi + lane.dragDeltaSemitones)
                : lane.hoveredKeyPitch >= 0 ? lane.hoveredKeyPitch : -999
            lane.paintPianoGrid(c, lane.headerWidth, width, 0, height,
                lane.highNote, lane.lowNote, rh, note => (lane.highNote - note) * rh, active)
        }
    }

    PitchTimeGridItem {
        y: lane.timeRulerHeight
        width: lane.width
        height: Math.max(0, lane.height - y)
        viewport: lane.gridViewport
        style: lane.gridStyle(false)
    }

    Item {
        id: plotViewport
        x: lane.timeInset
        y: 1
        width: lane.plotWidth()
        height: Math.max(1, lane.height - 2)
        clip: true
    }

    Canvas {
        id: plot
        parent: plotViewport
        // Keep the note-block backing image bounded to the visible viewport at every zoom.
        x: 0
        width: parent.width
        height: parent.height
        renderTarget: Canvas.Image
        onWidthChanged: lane.schedulePlotPaint()
        onHeightChanged: lane.schedulePlotPaint()
        onPaint: {
            if (!lane.drawingActive) { lane.plotDirty = true; return }
            const c = getContext("2d")
            c.reset()
            const source = lane.curve.midi || []
            const target = lane.curve.target || []
            const notes = lane.curve.notes || []
            const scoreNotes = lane.curve.scoreNotes || []
            const high = lane.highNote
            const rh = lane.rowHeight()

            c.save()
            c.beginPath()
            c.rect(0, 0, width, height)
            c.clip()

            function tx(t) { return lane.timeToPlotX(t) }
            function py(m) { return (high - m + .5) * rh }

            // 1b. Selection / loop range highlight
            const selA = tx(lane.view.rangeFirst)
            const selB = tx(lane.view.rangeLast)
            if (selB - selA > 1 && selB - selA < lane.plotWidth() - 1) {
                c.fillStyle = lane.theme.accent
                c.globalAlpha = .08
                c.fillRect(selA, 0, selB - selA, height)
                c.globalAlpha = .35
                c.fillRect(selA, 0, 1, height)
                c.fillRect(selB, 0, 1, height)
                c.globalAlpha = 1
            }

            // 2. Bound score lane target notes (background MIDI ghost blocks behind vocal notes)
            if (lane.showScoreBg && scoreNotes.length > 0) {
                c.font = Math.max(12, Math.round(10 * lane.theme.scale)) + "px '" + lane.theme.uiFont + "'"
                for (let i = 0; i < scoreNotes.length; i++) {
                    const sn = scoreNotes[i]
                    const sx = tx(sn.start)
                    const sw = Math.max(4, tx(sn.end) - sx)
                    const sh = Math.max(9, rh * .82)
                    const sy = py(sn.pitch) - sh / 2
                    c.fillStyle = lane.midiCurveColor
                    c.globalAlpha = .16
                    c.fillRect(sx, sy, sw, sh)
                    c.globalAlpha = .78
                    c.strokeStyle = lane.midiCurveColor
                    c.lineWidth = 1.25
                    c.setLineDash(lane.midiCurveDash)
                    c.strokeRect(sx + .5, sy + .5, Math.max(1, sw - 1), Math.max(1, sh - 1))
                    c.setLineDash([])
                    const label = sn.lyric ? sn.lyric : lane.noteShortName(sn.pitch)
                    if (label && sw > 20 * lane.theme.scale) {
                        c.fillStyle = lane.theme.success
                        c.globalAlpha = .92
                        c.fillText(label, sx + 4, sy + sh / 2)
                    }
                }
                c.globalAlpha = 1
            }

            // 3. Editable vocal note blocks
            const blockH = Math.max(Math.round(11 * lane.theme.scale), Math.min(rh * .86, Math.round(22 * lane.theme.scale)))
            for (let i = 0; i < notes.length; i++) {
                const n = notes[i]
                const sel = lane.isSelected(n)
                const activeDelta = lane.draggingNote && sel ? lane.dragDeltaSemitones : 0
                const x1 = tx(n.start)
                const x2 = tx(n.end)
                const bw = Math.max(5, x2 - x1)
                const origY = py(n.centerMidi)
                const targetY = py(n.targetMidi + activeDelta)

                // Ghost shadow at original pitch center when shifted
                if (Math.abs((n.targetMidi + activeDelta) - n.centerMidi) > .04) {
                    c.fillStyle = lane.theme.muted
                    c.globalAlpha = .16
                    c.fillRect(x1, origY - blockH * .38, bw, blockH * .76)
                    c.strokeStyle = lane.theme.muted
                    c.globalAlpha = .35
                    c.lineWidth = 1
                    c.beginPath()
                    c.moveTo(x1 + bw / 2, origY)
                    c.lineTo(x1 + bw / 2, targetY)
                    c.stroke()
                }

                // Main vocal note block with prominent severity-coded review highlight
                const isHighRisk = (n.reviewSeverity === "high" || n.reviewCategory === "transpose" || !!n.largeShift)
                const isMedRisk = !isHighRisk && (n.reviewSeverity === "medium" || !!n.matchReview || n.matchIntent === "review")
                const isRisk = isHighRisk || isMedRisk
                const riskColor = isHighRisk ? lane.theme.error : lane.theme.attention
                const harmonyColor = lane.theme.dark ? "#38bdf8" : "#0369a1"
                const by = targetY - blockH / 2
                c.fillStyle = sel ? lane.theme.accent : isHighRisk ? lane.theme.error : isMedRisk ? lane.theme.attention
                    : n.locked ? lane.theme.raised : n.manual ? lane.theme.accent : lane.theme.selected
                c.globalAlpha = sel ? .36 : isHighRisk ? .26 : isMedRisk ? .22 : n.locked ? .55 : n.manual ? .22 : .42
                c.fillRect(x1, by, bw, blockH)

                c.globalAlpha = sel ? 1.0 : isRisk ? .96 : .78
                c.strokeStyle = sel ? lane.theme.accent : isRisk ? riskColor : n.locked ? lane.theme.muted : lane.theme.selectedLine
                c.lineWidth = sel ? 2.0 : isHighRisk ? 1.8 : isMedRisk ? 1.5 : 1.1
                c.setLineDash(n.locked ? [3, 2] : [])
                c.strokeRect(x1 + .5, by + .5, Math.max(1, bw - 1), Math.max(1, blockH - 1))
                c.setLineDash([])

                // Continuous legato link tick at right edge
                if (n.linkedNext) {
                    c.fillStyle = lane.theme.accent
                    c.globalAlpha = .55
                    c.fillRect(x2 - 1, targetY - 3, 2, 6)
                }

                // Semantic indicator bar (Coral=high risk/transpose, Amber=medium review, Cyan=protected harmony, Green=melody match)
                const isHarmony = !isRisk && n.matchIntent === "harmony"
                const isMelody = !isRisk && n.matchIntent === "melody"
                if (isRisk || isHarmony || isMelody) {
                    c.fillStyle = isRisk ? riskColor : isHarmony ? harmonyColor : lane.theme.success
                    c.globalAlpha = sel ? 1.0 : .95
                    c.fillRect(x1 + 1, by + 1, Math.min(isRisk ? 4 : 3, Math.max(2, bw - 2)), Math.max(2, blockH - 2))
                }
                if (isRisk && bw >= 8) {
                    // Prominent top highlight stripe for review-flagged notes
                    c.fillStyle = riskColor
                    c.globalAlpha = .95
                    c.fillRect(x1 + 1, by + 1, Math.max(2, bw - 2), 2)
                }

                // Inline pitch / cent readout on wider note blocks
                if (bw >= Math.round(28 * lane.theme.scale)) {
                    const shownMidi = n.targetMidi + activeDelta
                    const shownOffset = Math.round(n.offsetCents + activeDelta * 100)
                    let noteText = lane.noteShortName(shownMidi)
                    if (bw >= Math.round(64 * lane.theme.scale) && Math.abs(shownOffset) >= 1)
                        noteText += " " + (shownOffset > 0 ? "+" : "") + shownOffset + "¢"
                    c.fillStyle = lane.theme.text
                    c.globalAlpha = sel ? .98 : .86
                    c.font = Math.max(12, Math.round(10 * lane.theme.scale)) + "px '" + lane.theme.uiFont + "'"
                    c.fillText(noteText, x1 + (isRisk ? 7 : 6), targetY)
                }

                // Corner badge dot for review / protected harmony
                if (isRisk || isHarmony) {
                    c.fillStyle = isRisk ? riskColor : harmonyColor
                    c.globalAlpha = 1.0
                    c.beginPath()
                    c.arc(x1 + bw - 5, by + 5, isHighRisk ? 3.5 : 3.0, 0, Math.PI * 2)
                    c.fill()
                }
            }
            c.globalAlpha = 1

            // 4. Raw vocal F0 and rendered target pitch curves are GPU-rendered by chorusGpuPitchCurves.
            c.restore()
        }
    }

    TuningCurvePaintItem {
        id: chorusGpuPitchCurves
        objectName: "chorusGpuPitchCurves"
        parent: plotViewport
        anchors.fill: parent
        z: 1
        visible: lane.drawingActive
        projection: [lane.timeStart, lane.timeSpan, 0, width,
            (lane.highNote + 0.5) * lane.rowHeight(), -lane.rowHeight()]
        layers: {
            if (!visible)
                return []
            const source = lane.curve.midi || []
            const target = lane.curve.target || []
            const notes = lane.curve.notes || []
            const first = Number(lane.curve.first || 0)
            const step = Number(lane.curve.step || 0.01)
            const dragging = lane.draggingNote && Math.abs(lane.dragDeltaSemitones) > 1e-4
            function toPoints(values, applyDrag) {
                const pts = []
                for (let i = 0; i < values.length; ++i) {
                    let v = values[i]
                    if (v < 0) {
                        pts.push(null)
                        continue
                    }
                    const at = first + i * step
                    if (applyDrag && dragging) {
                        for (let j = 0; j < notes.length; ++j) {
                            const note = notes[j]
                            if (lane.isSelected(note) && at >= note.start && at <= note.end) {
                                v += lane.dragDeltaSemitones
                                break
                            }
                        }
                    }
                    pts.push([at, v])
                }
                return pts
            }
            const guide = lane.view.take.role === "guide"
            const result = []
            if (source.length > 1) {
                result.push({
                    rows: [{ points: toPoints(source, false) }],
                    color: String(guide ? lane.referenceCurveColor : lane.originalCurveColor),
                    width: 1.1,
                    dash: guide ? lane.referenceCurveDash : []
                })
            }
            if (!guide && target.length > 1) {
                result.push({
                    rows: [{ points: toPoints(target, true) }],
                    color: String(lane.currentCurveColor),
                    width: 1.9
                })
            }
            return result
        }
    }


    PitchTimeGridItem {
        z: 3
        width: lane.width
        height: lane.timeRulerHeight
        viewport: lane.gridViewport
        style: lane.gridStyle(true)
    }

    MouseArea {
        id: chorusRulerMouse
        objectName: "chorusRulerMouse"
        x: lane.timeInset
        y: 0
        width: lane.plotWidth()
        height: lane.timeRulerHeight
        z: 4
        acceptedButtons: Qt.LeftButton
        cursorShape: Qt.PointingHandCursor
        onClicked: mouse => {
            const t = lane.timeStart + Math.max(0, Math.min(1, mouse.x / Math.max(1, width))) * lane.timeSpan
            lane.controller.seek(t)
        }
        onWheel: wheel => {
            const dy = wheel.pixelDelta.y || wheel.angleDelta.y
            if (!dy) return
            const anchor = lane.timeStart + Math.max(0, Math.min(1, wheel.x / Math.max(1, width))) * lane.timeSpan
            lane.zoomTime(Math.pow(.82, dy / (wheel.pixelDelta.y ? 48 : 120)), anchor)
            wheel.accepted = true
        }
    }

    // GPU-composited interactive overlays (zero Canvas repaints on hover/marquee)
    Rectangle {
        id: splitHoverLine
        visible: lane.splitting && lane.hoverX >= 0 && !!lane.hoveredNote
        x: lane.headerWidth + lane.hoverX
        y: 1
        width: 2
        height: Math.max(0, lane.height - 2)
        color: lane.theme.attention
        opacity: 0.85
        z: 3
    }

    Rectangle {
        id: marqueeOverlay
        visible: lane.marqueeActive
        x: lane.headerWidth + Math.min(lane.marqueeX1, lane.marqueeX2)
        y: Math.min(lane.marqueeY1, lane.marqueeY2)
        width: Math.abs(lane.marqueeX2 - lane.marqueeX1)
        height: Math.abs(lane.marqueeY2 - lane.marqueeY1)
        color: Qt.rgba(lane.theme.accent.r, lane.theme.accent.g, lane.theme.accent.b, 0.14)
        border.color: lane.theme.accent
        border.width: 1
        z: 4
    }

    UiButton {
        objectName: "chorusInspectPitch"
        anchors.centerIn: parent
        z: 6
        theme: lane.theme
        visible: lane.view.take?.role === "vocal" && !(lane.curve.midi || []).length
        enabled: !lane.view.busy
        text: lane.t("识别音高并开始修音")
        onClicked: lane.controller.inspectPitch()
    }
    Text {
        anchors.centerIn: parent
        visible: !lane.canDraw && !lane.hasScoreNotes && (lane.curve.midi || []).length > 0
        color: lane.theme.muted
        font.pixelSize: Math.round(13 * lane.theme.scale)
        text: lane.t("此处没有检测到有声音高。")
    }

    // Track-level wrong-key / transposition advisory banner right inside the piano roll
    UiG2Rect {
        id: trackReviewBanner
        objectName: "chorusTrackReviewBanner"
        readonly property var rev: lane.curve.trackReview || ({})
        visible: !!rev.reason && !lane.draggingNote
        x: lane.headerWidth + 8
        y: 6
        width: Math.min(Math.max(180, lane.width - lane.headerWidth - 16), Math.round(520 * lane.theme.scale))
        implicitHeight: trackReviewCol.implicitHeight + 12
        radius: VwaTheme.radiusSm
        fillColor: lane.theme.surface
        borderColor: lane.theme.error
        borderWidth: 1.5
        z: 6
        Column {
            id: trackReviewCol
            anchors.fill: parent
            anchors.margins: 6
            spacing: 4
            Text {
                width: parent.width
                color: lane.theme.error
                font.pixelSize: Math.max(12, Math.round(11 * lane.theme.scale))
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
                text: lane.t("整轨偏调待核对：") + (trackReviewBanner.rev.reason || "")
            }
            Text {
                width: parent.width
                visible: !!(trackReviewBanner.rev.actionHint)
                color: lane.theme.text
                font.pixelSize: Math.max(12, Math.round(10 * lane.theme.scale))
                wrapMode: Text.Wrap
                text: lane.t("建议：") + (trackReviewBanner.rev.actionHint || "")
            }
            Row {
                spacing: 6
                UiButton {
                    theme: lane.theme
                    implicitHeight: Math.round(24 * lane.theme.scale)
                    primary: true
                    visible: !!trackReviewBanner.rev.canApply
                    text: lane.t("一键移调修音")
                    onClicked: lane.controller.acceptIssueAt(trackReviewBanner.rev.id)
                }
                UiButton {
                    theme: lane.theme
                    implicitHeight: Math.round(24 * lane.theme.scale)
                    quiet: true
                    text: lane.t("忽略提示")
                    onClicked: lane.controller.keepIssueAt(trackReviewBanner.rev.id)
                }
            }
        }
    }

    // Enriched status pill for hovered vocal note (with review reason & action hint)
    UiG2Rect {
        id: hoverPill
        readonly property var n: lane.hoveredNote
        readonly property var observations: n && lane.view.selected
            ? lane.controller.pitchNoteObservations(lane.view.selected, n.takeStart, n.takeEnd) : ({})
        readonly property bool isHigh: !!n && (n.reviewSeverity === "high" || n.reviewCategory === "transpose" || !!n.largeShift)
        readonly property bool isMed: !!n && !isHigh && (n.reviewSeverity === "medium" || !!n.matchReview || n.matchIntent === "review")
        visible: !lane.draggingNote && !!n
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 6
        z: 5
        radius: VwaTheme.radiusSm
        fillColor: lane.theme.surface
        borderColor: isHigh ? lane.theme.error : isMed ? lane.theme.attention : lane.theme.line
        borderWidth: (isHigh || isMed) ? 1.5 : 1
        implicitWidth: Math.min(Math.max(140, lane.width - lane.headerWidth - 20), infoCol.implicitWidth + 16)
        implicitHeight: infoCol.implicitHeight + 10
        Column {
            id: infoCol
            anchors.fill: parent
            anchors.margins: 5
            spacing: 2
            Text {
                id: infoLabel
                width: Math.min(implicitWidth, hoverPill.implicitWidth - 10)
                color: lane.theme.text
                font.pixelSize: Math.max(12, Math.round(11 * lane.theme.scale))
                font.weight: (hoverPill.isHigh || hoverPill.isMed) ? Font.DemiBold : Font.Normal
                elide: Text.ElideRight
                text: {
                    const n = lane.hoveredNote
                    if (!n) return ""
                    let msg = lane.noteName(n.targetMidi)
                    if (Math.abs(n.offsetCents) >= 0.5)
                        msg += "  (" + (n.offsetCents > 0 ? "+" : "") + Math.round(n.offsetCents) + "¢)"
                    if (n.scorePitch >= 0)
                        msg += " · " + lane.t("参考音符") + " " + lane.noteName(n.scorePitch) + (n.scoreLyric ? " " + n.scoreLyric : "")
                    else if (n.matchReason && !n.reviewReason)
                        msg += "  ·  " + lane.t(n.matchReason)
                    return msg
                }
            }
            Text {
                objectName: "chorusPitchEvidence"
                width: Math.min(implicitWidth, Math.round(360 * lane.theme.scale))
                visible: !!hoverPill.n
                color: lane.theme.muted
                font.pixelSize: Math.max(12, Math.round(10 * lane.theme.scale))
                wrapMode: Text.Wrap
                text: {
                    const n = hoverPill.n
                    if (!n) return ""
                    const info = hoverPill.observations
                    const parts = [lane.t("原唱实唱 {0}").replace("{0}", lane.noteName(n.centerMidi))]
                    if (n.pitchSupport !== undefined && n.pitchSupport < 65)
                        parts.push(lane.t("信号偏弱"))
                    if (info.driftCents !== undefined && info.driftCents !== null && Math.abs(info.driftCents) >= 15)
                        parts.push(lane.t("尾音漂移 {0}¢").replace("{0}", info.driftCents))
                    if (info.vibrato && info.vibrato.rate)
                        parts.push(lane.t("含颤音"))
                    if (n.reattack)
                        parts.push(lane.t("重新起唱"))
                    let msg = parts.join(" · ")
                    if (n.scoreCandidates && n.scoreCandidates.length > 1)
                        msg += "\n" + lane.t("参考候选 {0}").replace("{0}", n.scoreCandidates.map(value => lane.noteName(value)).join(" / "))
                    return msg
                }
            }
            Text {
                width: Math.min(implicitWidth, Math.round(360 * lane.theme.scale))
                visible: !!(lane.hoveredNote && lane.hoveredNote.reviewReason)
                color: hoverPill.isHigh ? lane.theme.error : lane.theme.attention
                font.pixelSize: Math.max(12, Math.round(10 * lane.theme.scale))
                wrapMode: Text.Wrap
                text: lane.hoveredNote && lane.hoveredNote.reviewReason
                    ? (lane.t("原因：") + lane.t(lane.hoveredNote.reviewReason)) : ""
            }
            Text {
                width: Math.min(implicitWidth, Math.round(360 * lane.theme.scale))
                visible: !!(lane.hoveredNote && lane.hoveredNote.reviewHint)
                color: lane.theme.muted
                font.pixelSize: Math.max(12, Math.round(10 * lane.theme.scale))
                wrapMode: Text.Wrap
                text: lane.hoveredNote && lane.hoveredNote.reviewHint
                    ? (lane.t("建议：") + lane.t(lane.hoveredNote.reviewHint)) : ""
            }
        }
    }

    // Live vertical-drag pitch HUD badge
    UiG2Rect {
        visible: lane.draggingNote
        x: Math.max(lane.headerWidth + 8, Math.min(lane.width - width - 8, lane.headerWidth + lane.dragMouseX + 12))
        y: Math.max(6, Math.min(lane.height - height - 6, lane.dragMouseY - height - 8))
        radius: VwaTheme.radiusSm
        fillColor: lane.theme.surface
        borderWidth: 1
        borderColor: lane.theme.accent
        implicitWidth: dragLabel.implicitWidth + 16
        implicitHeight: dragLabel.implicitHeight + 8
        Text {
            id: dragLabel
            anchors.centerIn: parent
            color: lane.theme.text
            font.pixelSize: Math.max(12, Math.round(11 * lane.theme.scale))
            font.weight: Font.DemiBold
            text: {
                const targetM = lane.dragAnchorMidi + lane.dragDeltaSemitones
                const deltaCents = Math.round(lane.dragDeltaSemitones * 100)
                return lane.noteName(targetM) + "  (" + (deltaCents >= 0 ? "+" : "") + deltaCents + "¢)"
            }
        }
    }

    MouseArea {
        id: pianoGutterArea
        objectName: "chorusPianoGutter"
        x: 1
        y: 1
        width: lane.headerWidth
        height: Math.max(1, parent.height - 2)
        acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
        hoverEnabled: true
        ToolTip.visible: containsMouse && !pressed
        ToolTip.delay: 600
        ToolTip.text: lane.t("点按试听；滚轮滚动音域，Alt+滚轮纵向缩放，双击重置")
        cursorShape: rangeDragging ? Qt.SizeVerCursor : Qt.PointingHandCursor
        property real pressY: 0
        property real startLow: 48
        property bool rangeDragging: false
        onPressed: mouse => {
            pressY = mouse.y
            startLow = lane.lowNote
            if (mouse.button === Qt.LeftButton) {
                rangeDragging = false
                const p = lane.pitchAtY(mouse.y)
                lane.pressedKeyPitch = p
                lane.controller.playPianoNote(p, false)
            } else {
                rangeDragging = true
            }
        }
        onPositionChanged: mouse => {
            const p = lane.pitchAtY(mouse.y)
            if (!pressed) {
                lane.hoveredKeyPitch = p
                return
            }
            if (!rangeDragging) {
                if (p !== lane.pressedKeyPitch) {
                    lane.pressedKeyPitch = p
                    lane.controller.playPianoNote(p, false)
                }
                return
            }
            const deltaSemis = Math.round((mouse.y - pressY) / Math.max(6, lane.rowHeight()))
            const span = lane.highNote - lane.lowNote
            const nextLow = Math.max(24, Math.min(96 - span, startLow + deltaSemis))
            if (nextLow !== lane.lowNote) {
                lane.lowNote = nextLow
                lane.highNote = nextLow + span
                lane.manualPitchRange = true
                lane.schedulePlotPaint()
            }
        }
        onReleased: { rangeDragging = false; lane.pressedKeyPitch = -1 }
        onCanceled: { rangeDragging = false; lane.pressedKeyPitch = -1 }
        onExited: { lane.hoveredKeyPitch = -1; if (!pressed) lane.pressedKeyPitch = -1 }
        onDoubleClicked: mouse => { if (mouse.button === Qt.LeftButton) lane.resetPitchRange() }
        onWheel: wheel => {
            const dy = wheel.pixelDelta.y || wheel.angleDelta.y
            if (!dy) return
            if (wheel.modifiers & Qt.AltModifier)
                lane.zoomPitch(dy > 0 ? 0.85 : 1.18, lane.pitchAtY(wheel.y))
            else
                lane.scrollPitch(dy > 0 ? 2 : -2)
            wheel.accepted = true
        }
    }

    Item {
        x: lane.headerWidth + 1
        y: 1
        width: Math.max(1, parent.width - x - 1)
        height: Math.max(1, parent.height - 2)
        clip: true
        Shape {
            anchors.fill: parent
            visible: lane.stroke.length > 1
            ShapePath {
                strokeColor: lane.drawnCurveColor
                strokeWidth: 2.4
                capStyle: ShapePath.RoundCap
                joinStyle: ShapePath.RoundJoin
                fillColor: "transparent"
                PathPolyline {
                    path: lane.stroke.map(point => Qt.point(lane.timeToPlotX(point.time), lane.midiToY(point.note)))
                }
            }
        }
        Item {
            objectName: "chorusPitchPlayhead"
            readonly property real px: Math.round((lane.controller.position - lane.timeStart)
                * parent.width / Math.max(.01, lane.timeSpan))
            x: px
            y: 0
            width: 1
            height: parent.height
            visible: lane.showPlayhead && px >= -1 && px <= parent.width + 1
            Rectangle {
                x: 0
                y: 0
                width: 1
                height: parent.height
                color: lane.theme.accent
            }
            Rectangle {
                x: -Math.floor(width / 2)
                y: 0
                width: Math.round(7 * lane.theme.scale)
                height: Math.round(5 * lane.theme.scale)
                radius: 2
                color: lane.theme.accent
            }
        }
        MouseArea {
            id: inputArea
            objectName: "chorusPitchDrawArea"
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
            hoverEnabled: true
            cursorShape: panning ? Qt.ClosedHandCursor
                : lane.drawing ? Qt.CrossCursor
                : lane.splitting ? Qt.SplitHCursor
                : lane.draggingNote ? Qt.SizeVerCursor
                : (lane.hoveredNote && lane.tool === "note") ? Qt.OpenHandCursor
                : Qt.ArrowCursor
            preventStealing: true
            property real startTime: 0
            property real pressX: 0
            property real pressY: 0
            property var pressedNote: null
            property bool dragged: false
            property bool panning: false
            property bool rightPending: false
            property real panLastX: 0
            property real panStartY: 0
            property real panStartLow: 48

            function at(x) { return lane.timeStart + Math.max(0, Math.min(1, x / Math.max(1, width))) * lane.timeSpan }
            function dot(x, y, modifiers) {
                return {time: lane.snapToGrid(at(x), modifiers), note: lane.highNote + .5 - Math.max(0, Math.min(1, y / Math.max(1, height)))
                    * (lane.highNote - lane.lowNote + 1)}
            }
            function commitSelection(keys) {
                lane.selectedKeys = keys
                lane.controller.selectPitchNotes(lane.selectedSpans())
                lane.schedulePlotPaint()
            }

            onEntered: { lane.hoverX = mouseX; lane.hoverY = mouseY }
            onExited: { lane.hoverX = -1; lane.hoverY = -1; lane.hoveredNote = null; lane.schedulePlotPaint() }

            onWheel: wheel => wheel.accepted = lane.trackWheel(wheel, wheel.x + lane.timeInset, wheel.y)

            onPressed: mouse => {
                pressX = mouse.x
                pressY = mouse.y
                startTime = lane.snapToGrid(at(mouse.x), mouse.modifiers)
                dragged = false
                pressedNote = null
                panning = false
                rightPending = false

                if (mouse.button === Qt.MiddleButton) {
                    panning = true
                    panLastX = mouse.x
                    panStartY = mouse.y
                    panStartLow = lane.lowNote
                    lane.controller.setFollowHold(true)
                    return
                }

                if (mouse.button === Qt.RightButton) {
                    const hit = lane.noteAt(mouse.x, mouse.y)
                    lane.contextNote = hit
                    lane.contextTime = startTime
                    rightPending = true
                    panLastX = mouse.x
                    panStartY = mouse.y
                    panStartLow = lane.lowNote
                    return
                }

                lane.controller.setFollowHold(true)
                if (lane.drawing) {
                    lane.stroke = [dot(mouse.x, mouse.y, mouse.modifiers)]
                    return
                }
                if (lane.splitting) {
                    const hit = lane.noteAt(mouse.x, mouse.y)
                    if (hit)
                        lane.controller.splitPitchNote(hit.takeStart, hit.takeEnd, startTime)
                    return
                }
                const hit = lane.noteAt(mouse.x, mouse.y)
                if (hit && lane.view.take.role === "vocal") {
                    pressedNote = hit
                    const multi = !!(mouse.modifiers & (Qt.ShiftModifier | Qt.ControlModifier))
                    let next = lane.selectedKeys.slice()
                    const idx = next.indexOf(hit.id)
                    if (multi) {
                        if (idx >= 0) {
                            next.splice(idx, 1)
                            pressedNote = null
                        } else {
                            next.push(hit.id)
                        }
                    } else if (idx < 0) {
                        next = [hit.id]
                    }
                    commitSelection(next)
                    if (pressedNote) {
                        lane.dragAnchorMidi = hit.targetMidi
                        lane.dragDeltaSemitones = 0
                        lane.dragMouseX = mouse.x
                        lane.dragMouseY = mouse.y
                    }
                } else {
                    lane.marqueeX1 = mouse.x
                    lane.marqueeY1 = mouse.y
                    lane.marqueeX2 = mouse.x
                    lane.marqueeY2 = mouse.y
                }
            }

            onPositionChanged: mouse => {
                lane.hoverX = mouse.x
                lane.hoverY = mouse.y
                if (!pressed) {
                    lane.hoveredNote = lane.noteAt(mouse.x, mouse.y)
                    return
                }
                if (rightPending) {
                    if (!panning && Math.hypot(mouse.x - pressX, mouse.y - pressY) >= 4 * lane.theme.scale) {
                        panning = true
                        lane.controller.setFollowHold(true)
                    }
                    if (!panning)
                        return
                }
                if (panning) {
                    const dxPx = mouse.x - panLastX
                    panLastX = mouse.x
                    if (Math.abs(dxPx) >= 1)
                        lane.dragTimeViewport(lane.timeStart, dxPx, lane.timeSpan)
                    const deltaSemis = Math.round((mouse.y - panStartY) / Math.max(6, lane.rowHeight()))
                    const span = lane.highNote - lane.lowNote
                    const nextLow = Math.max(24, Math.min(96 - span, panStartLow + deltaSemis))
                    if (nextLow !== lane.lowNote) {
                        lane.lowNote = nextLow
                        lane.highNote = nextLow + span
                        lane.manualPitchRange = true
                        lane.schedulePlotPaint()
                    }
                    return
                }
                if (lane.drawing) {
                    lane.stroke = lane.stroke.concat([dot(mouse.x, mouse.y, mouse.modifiers)])
                    return
                }
                if (lane.splitting)
                    return
                if (pressedNote) {
                    if (!dragged && Math.abs(mouse.y - pressY) >= 4)
                        dragged = true
                    if (dragged) {
                        lane.draggingNote = true
                        lane.dragMouseX = mouse.x
                        lane.dragMouseY = mouse.y
                        const rawDelta = (pressY - mouse.y) / Math.max(1, lane.rowHeight())
                        const snap = lane.view.pitchSnap && lane.snapAllowed(mouse.modifiers)
                        lane.dragDeltaSemitones = snap
                            ? (Math.round(lane.dragAnchorMidi + rawDelta) - lane.dragAnchorMidi)
                            : rawDelta
                        const targetMidi = Math.round(lane.dragAnchorMidi + lane.dragDeltaSemitones)
                        if (targetMidi !== lane.lastAuditionMidi) {
                            lane.lastAuditionMidi = targetMidi
                            lane.controller.playPianoNote(targetMidi, true)
                        }
                    }
                } else {
                    if (!dragged && (Math.abs(mouse.x - pressX) >= 5 || Math.abs(mouse.y - pressY) >= 5))
                        dragged = true
                    if (dragged) {
                        lane.marqueeActive = true
                        lane.marqueeX2 = mouse.x
                        lane.marqueeY2 = mouse.y
                        lane.schedulePlotPaint()
                    }
                }
            }

            onReleased: mouse => {
                lane.controller.setFollowHold(false)
                if (rightPending) {
                    const wasPan = panning
                    rightPending = false
                    panning = false
                    if (!wasPan) {
                        const hit = lane.contextNote
                        if (hit && lane.view.take.role === "vocal" && !lane.isSelected(hit))
                            commitSelection([hit.id])
                        noteContextMenu.popup(mouse.x, mouse.y)
                    }
                    return
                }
                if (panning) {
                    panning = false
                    return
                }
                if (mouse.button === Qt.RightButton)
                    return
                const end = lane.snapToGrid(at(mouse.x), mouse.modifiers)
                if (lane.drawing) {
                    const captured = lane.stroke.concat([dot(mouse.x, mouse.y, mouse.modifiers)])
                    lane.stroke = []
                    lane.controller.drawPitch(captured)
                    return
                }
                if (lane.splitting)
                    return
                if (pressedNote) {
                    const wasDragging = lane.draggingNote
                    const deltaCents = lane.dragDeltaSemitones * 100
                    lane.draggingNote = false
                    lane.dragDeltaSemitones = 0
                    lane.lastAuditionMidi = -999
                    pressedNote = null
                    if (wasDragging && Math.abs(deltaCents) >= 0.5) {
                        lane.controller.shiftPitchNotes(lane.selectedSpans(), deltaCents)
                    } else if (!wasDragging && !(mouse.modifiers & (Qt.ShiftModifier | Qt.ControlModifier))) {
                        lane.controller.seek(end)
                    }
                    return
                }
                if (lane.marqueeActive) {
                    const xMin = Math.min(lane.marqueeX1, lane.marqueeX2)
                    const xMax = Math.max(lane.marqueeX1, lane.marqueeX2)
                    const yMin = Math.min(lane.marqueeY1, lane.marqueeY2)
                    const yMax = Math.max(lane.marqueeY1, lane.marqueeY2)
                    lane.marqueeActive = false
                    const picked = []
                    const notes = lane.curve.notes || []
                    for (let i = 0; i < notes.length; i++) {
                        const b = lane.noteBox(notes[i])
                        if (b.x + b.w >= xMin && b.x <= xMax && b.y + b.h >= yMin && b.y <= yMax)
                            picked.push(notes[i].id)
                    }
                    if (picked.length > 0) {
                        if (mouse.modifiers & Qt.ShiftModifier)
                            commitSelection(Array.from(new Set(lane.selectedKeys.concat(picked))))
                        else if (mouse.modifiers & Qt.ControlModifier) {
                            const nextSet = new Set(lane.selectedKeys)
                            for (const id of picked) {
                                if (nextSet.has(id)) nextSet.delete(id)
                                else nextSet.add(id)
                            }
                            commitSelection(Array.from(nextSet))
                        } else
                            commitSelection(picked)
                    } else if (!(mouse.modifiers & (Qt.ShiftModifier | Qt.ControlModifier)))
                        lane.controller.selectRange(startTime, end)
                } else {
                    if (lane.selectedKeys.length > 0)
                        commitSelection([])
                    lane.controller.seek(end)
                }
            }

            onDoubleClicked: mouse => {
                if (mouse.button !== Qt.LeftButton || lane.tool !== "note" || lane.view.take.role !== "vocal")
                    return
                const hit = lane.noteAt(mouse.x, mouse.y)
                if (hit)
                    lane.controller.snapPitchNotesToSemitone([{takeStart: hit.takeStart, takeEnd: hit.takeEnd}])
            }

            onCanceled: {
                lane.controller.setFollowHold(false)
                lane.stroke = []
                lane.draggingNote = false
                lane.dragDeltaSemitones = 0
                lane.lastAuditionMidi = -999
                lane.marqueeActive = false
                panning = false
                rightPending = false
                pressedNote = null
            }

            UiMenu {
                id: noteContextMenu
                theme: lane.theme
                UiMenuItem {
                    text: lane.t("对齐到最近半音 (Q)")
                    enabled: lane.selectedKeys.length > 0 && lane.view.take.role === "vocal"
                    onTriggered: lane.controller.snapPitchNotesToSemitone([])
                }
                UiMenuItem {
                    text: lane.t("对齐到背景 MIDI 音高")
                    visible: !!lane.view.score && !!lane.view.take.scoreLane
                    enabled: lane.selectedKeys.length > 0 && lane.view.take.role === "vocal"
                    onTriggered: lane.controller.snapPitchNotesToScore([])
                }
                UiMenuItem {
                    action: lane.editActions ? lane.editActions.split : null
                    text: action ? action.text : lane.t("在此处拆分音符")
                    enabled: action ? action.enabled : !!lane.contextNote && lane.view.take.role === "vocal"
                    onTriggered: {
                        if (!action && lane.contextNote)
                            lane.controller.splitPitchNote(lane.contextNote.takeStart, lane.contextNote.takeEnd, lane.contextTime)
                    }
                }
                UiMenuItem {
                    action: lane.editActions ? lane.editActions.merge : null
                    text: action ? action.text : lane.t("合并所选音符 (M)")
                    enabled: action ? action.enabled : lane.view.canMergeNotes && lane.view.take.role === "vocal"
                    onTriggered: if (!action) lane.controller.mergePitchNotes([])
                }
                UiMenuItem {
                    text: lane.t("循环试听选中音符")
                    enabled: lane.selectedKeys.length > 0
                    onTriggered: lane.controller.loopSelectedNotes()
                }
                UiMenuSeparator {}
                UiMenuItem {
                    text: lane.t("精确调整音高与时间…")
                    enabled: !!lane.contextNote && lane.view.take.role === "vocal"
                    onTriggered: {
                        cents.text = "0"; startMs.text = "0"; endMs.text = "0"
                        precise.open()
                    }
                }
                UiMenuItem {
                    action: lane.editActions ? lane.editActions.deleteNotes : null
                    text: action ? action.text : lane.t("还原所选音符 (Del)")
                    enabled: action ? action.enabled : lane.selectedKeys.length > 0 && lane.view.take.role === "vocal"
                    onTriggered: if (!action) lane.controller.resetPitchNotes([], false)
                }
                UiMenuItem {
                    text: lane.t("保留原音（锁定）")
                    enabled: lane.selectedKeys.length > 0 && lane.view.take.role === "vocal"
                    onTriggered: lane.controller.resetPitchNotes([], true)
                }
                UiMenuSeparator { visible: lane.manualPitchRange }
                UiMenuItem {
                    visible: lane.manualPitchRange
                    text: lane.t("自动适配纵轴音域")
                    onTriggered: lane.resetPitchRange()
                }
            }
        }
    }
}
