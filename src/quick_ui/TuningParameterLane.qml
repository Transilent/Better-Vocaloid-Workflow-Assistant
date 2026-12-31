import QtQuick
import "core"
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts
import Vwa.Tuning 1.0

UiG2Rect {
    id: lane
    objectName: "tuningParameterLane"
    required property QtObject theme
    required property QtObject controller
    required property Item roll
    required property var view
    property bool studioMode: false
    property bool manualDrawEnabled: true
    readonly property real uiScale: theme.scale || 1
    readonly property var plot: visible ? studioMode ? controller.studioPitch : controller.parameterPlot : ({})
    readonly property var manual: visible ? roll.manualCurves : []
    readonly property color originalColor: theme.muted
    readonly property color styleColor: theme.accent
    readonly property color manualColor: roll.handColor
    readonly property bool standaloneLane: studioMode && !roll.visible
    readonly property real leftInset: standaloneLane ? Math.round(44 * uiScale) : (roll.x + roll.plotLeft)
    readonly property real rightInset: standaloneLane
        ? Math.max(leftInset + 40, lane.width - Math.round(12 * uiScale))
        : (roll.x + roll.plotRight)
    readonly property bool canEdit: manualDrawEnabled && !view.busy && !String(view.pitchEditReason || "")
    readonly property bool hasStrokes: Number(controller.editStatus.pitchStrokeCount || 0) > 0
    readonly property bool rangeTool: tool === "freehand" || tool === "erase"
    readonly property var brushWindows: rangeTool && canEdit
        ? roll.visibleNotes.filter(note => !note.drawReason) : []
    readonly property real pitchLimit: Number(view.pitchMaxCents || 1200)
    readonly property real extent: plotExtent()
    readonly property real inspectionTime: visible && isFinite(pointerTime) ? pointerTime : Number.NaN
    property bool showOriginal: true
    property bool showStyle: true
    property bool showManual: true
    property string tool: "line"
    property var gesture: null
    property var segment: []
    readonly property string anchorNote: roll.selection.noteId || ""
    readonly property var knots: tool === "sparse" && anchorNote && !view.busy
        ? controller.sparseAnchors(anchorNote, roll.visibleStart, roll.visibleStart + roll.visibleSpan) : []

    property var pointer: null
    property real pointerTime: Number.NaN
    property var hoverNote: null
    property var hoverNode: null
    property var menuNode: null

    fillColor: theme.base
    radius: VwaTheme.radiusSm
    borderColor: theme.line
    borderWidth: 1
    implicitHeight: Math.round(150 * uiScale)
    clip: true

    component ParameterTexture: TuningCurvePaintItem {
        anchors.fill: parent
        projection: [lane.roll.visibleStart, lane.roll.visibleSpan, 0, width,
            lane.yForValue(0), (lane.yForValue(1) - lane.yForValue(-1)) / 2]
    }

    function label(text) { return roll.vwaTr(text) }

    function plotExtent() {
        let peak = lane.manualDrawEnabled ? pitchLimit : 25
        if (tool !== "inspect" && canEdit)
            return peak
        const layers = [showOriginal ? plot.original || [] : [], showStyle ? plot.style || [] : []]
        for (const rows of layers)
            for (const row of rows)
                for (const point of row.points)
                    if (point && isFinite(point[1]) && (!standaloneLane ||
                            (point[0] >= roll.visibleStart && point[0] <= roll.visibleStart + roll.visibleSpan)))
                        peak = Math.max(peak, Math.abs(point[1]))
        const step = peak < 100 ? 25 : 100
        return Math.ceil(peak / step) * step
    }

    function xForTime(seconds) {
        if (standaloneLane) {
            const span = Math.max(0.001, roll.visibleSpan)
            return leftInset + (seconds - roll.visibleStart) / span * Math.max(1, rightInset - leftInset)
        }
        return roll.x + roll.xForTime(seconds)
    }
    function timeForX(x) {
        if (standaloneLane) {
            const w = Math.max(1, rightInset - leftInset)
            return roll.visibleStart + ((x - leftInset) / w) * Math.max(0.001, roll.visibleSpan)
        }
        return roll.timeForPlotX(x - leftInset)
    }

    function yForValue(cents) {
        const pad = 10 * uiScale
        return pad + (extent - cents) / (2 * extent) * Math.max(1, graph.height - 2 * pad)
    }

    function noteAt(seconds) {
        const candidates = roll.visibleNotes.filter(
            note => note.start <= seconds && seconds < note.end)
        return candidates.length === 1 ? candidates[0]
            : candidates.find(note => note.id === roll.selection.noteId) || null
    }

    function pointAt(x, y, modifiers, note) {
        const raw = timeForX(roll.clamp(x, leftInset, rightInset))
        const pad = 10 * uiScale
        const snap = view.snapEnabled && !(modifiers & Qt.AltModifier)
        const step = snap ? 10 : 1
        const edge = note ? Math.min(Number(view.pitchEdgeSeconds || .018), (note.end - note.start) * .2) : 0
        const low = note ? note.start + edge : roll.origin
        const high = note ? note.end - edge : roll.fullEnd
        const seconds = roll.clamp(raw, low, high)
        const cents = extent * (1 - 2 * (y - pad) / Math.max(1, graph.height - 2 * pad))
        return [seconds, roll.clamp(Math.round(cents / step) * step, -pitchLimit, pitchLimit)]
    }

    function nodeAt(x, y) {
        if (!showManual)
            return null
        let best = null
        let threshold = Math.pow(8 * uiScale, 2)
        for (const row of manual) {
            for (let i = 0; i < row.offsets.length; ++i) {
                const pair = row.offsets[i]
                const dx = xForTime(pair[0]) - x
                const dy = yForValue(pair[1]) - y
                if (dx * dx + dy * dy <= threshold) {
                    threshold = dx * dx + dy * dy
                    best = {row: row, index: i}
                }
            }
        }
        return best
    }

    function strokeAt(x, y) {
        const raw = timeForX(x)
        for (const row of manual) {
            const points = row.offsets
            if (raw <= points[0][0] || raw >= points[points.length - 1][0])
                continue
            const next = points.findIndex(pair => pair[0] > raw)
            const a = points[next - 1], b = points[next]
            const cents = a[1] + (b[1] - a[1]) * (raw - a[0]) / (b[0] - a[0])
            if (Math.abs(yForValue(cents) - y) <= 7 * uiScale)
                return {row: row, index: -1, pair: [raw, cents]}
        }
        return null
    }

    function resetPointer() {
        gesture = null
        pointer = null
        pointerTime = Number.NaN
        hoverNote = hoverNode = null
    }

    function switchTool(value) {
        resetPointer()
        tool = value
        if (value !== "inspect")
            showManual = true
    }

    function startEdit(mouse) {
        graph.forceActiveFocus(Qt.MouseFocusReason)
        if (mouse.button === Qt.MiddleButton) {
            gesture = {pan: roll.beginPan(mouse.x, mouse.y)}
            return
        }
        if (mouse.x < leftInset || mouse.x > rightInset)
            return
        const raw = timeForX(mouse.x)
        const hit = tool === "nodes" ? nodeAt(mouse.x, mouse.y) || strokeAt(mouse.x, mouse.y) : null
        const note = hit ? roll.visibleNotes.find(entry => entry.id === hit.row.noteId) : noteAt(raw)
        if (mouse.button === Qt.RightButton) {
            if (canEdit && hit && hit.index >= 0 && note && !note.drawReason) {
                menuNode = hit
                nodeMenu.x = mouse.x
                nodeMenu.y = graph.y + controls.y + mouse.y
                nodeMenu.open()
            }
            return
        }
        if (canEdit && tool !== "inspect") controller.deferInteractiveWork()
        if (note) roll.selectNote(note)
        if (!canEdit || tool === "inspect" || (!rangeTool && (!note || note.drawReason)))
            return
        const pair = pointAt(mouse.x, mouse.y, mouse.modifiers, rangeTool ? null : note)
        if (tool === "nodes") {
            if (hit) gesture = {note: note, kind: tool, hit: hit, x: mouse.x, y: mouse.y,
                initial: hit.index >= 0 ? hit.row.offsets[hit.index] : hit.pair}
        } else {
            gesture = {note: rangeTool ? null : note, kind: tool, track: roll.activeTrack,
                x: mouse.x, y: mouse.y, first: pair, points: [pair]}
        }
        pointer = gesture && gesture.initial ? gesture.initial : pair
    }

    function dragPoint(current, mouse) {
        if (current.kind !== "nodes" || current.hit.index < 0)
            return pointAt(mouse.x, mouse.y, mouse.modifiers, current.note)
        const idx = current.hit.index
        const points = current.hit.row.offsets
        const x = xForTime(current.initial[0]) + mouse.x - current.x
        const y = yForValue(current.initial[1]) + mouse.y - current.y
        const pair = pointAt(x, y, mouse.modifiers, current.note)
        const low = idx === 0 ? current.note.start : points[idx - 1][0] + .000001
        const high = idx === points.length - 1 ? current.note.end : points[idx + 1][0] - .000001
        if ((mouse.modifiers & Qt.ShiftModifier) || Math.abs(mouse.x - current.x) < 2 * uiScale)
            pair[0] = current.initial[0]
        if (Math.abs(mouse.y - current.y) < 2 * uiScale) pair[1] = current.initial[1]
        pair[0] = roll.clamp(pair[0], low, high)
        return pair
    }

    function trackPointer(mouse) {
        if (gesture && gesture.pan) {
            roll.movePan(gesture.pan, mouse.x, mouse.y)
            return
        }
        if (!gesture && (mouse.x < leftInset || mouse.x > rightInset)) {
            resetPointer()
            return
        }
        pointerTime = timeForX(mouse.x)
        if (gesture) {
            controller.deferInteractiveWork()
            pointer = dragPoint(gesture, mouse)
            if (gesture.kind === "freehand") {
                const points = gesture.points
                const last = points[points.length - 1]
                if (Math.abs(xForTime(pointer[0]) - xForTime(last[0])) >= 2 * uiScale
                        || Math.abs(pointer[1] - last[1]) >= 4) {
                    if (points.length < 2047) points.push(pointer)
                    else points[points.length - 1] = pointer
                }
            }
        } else {
            hoverNote = noteAt(pointerTime)
            hoverNode = tool === "nodes" ? nodeAt(mouse.x, mouse.y) : null
        }
    }

    function finishEdit(mouse) {
        const current = gesture
        gesture = null
        if (!current)
            return
        if (current.pan) {
            roll.movePan(current.pan, mouse.x, mouse.y)
            return
        }
        const moved = Math.hypot(mouse.x - current.x, mouse.y - current.y) >= 3 * uiScale
        const pair = dragPoint(current, mouse)
        if (current.kind === "nodes") {
            const hit = current.hit
            if ((hit.index < 0 && !moved) || (hit.index >= 0 && moved)) {
                const value = hit.index < 0 ? hit.pair : pair
                controller.editPitchNode(current.note.id, hit.row.spanStart, hit.index, value[0], value[1])
            }
        } else if (current.kind === "erase") {
            controller.brushPitch(current.track, "erase", moved ? [current.first, pair] : [current.first])
        } else if (moved) {
            const samples = current.kind === "line" ? [current.first, pair] : [...current.points, pair]
            const times = samples.map(point => point[0])
            if (Math.max(...times) > Math.min(...times)) {
                if (current.kind === "line")
                    controller.drawPitchLine(current.note.id, current.first[0], current.first[1], pair[0], pair[1])
                else
                    controller.brushPitch(current.track, "draw", samples)
            }
        }
    }

    onStudioModeChanged: if (studioMode && tool === "line") switchTool("freehand")
    Component.onCompleted: if (studioMode) switchTool("freehand")
    Connections {
        target: lane
        function onViewChanged() {
            if (lane.studioMode) {
                if (lane.view.pitchTool === "draw" && lane.tool !== "freehand" && lane.tool !== "line" && lane.tool !== "nodes")
                    lane.switchTool("freehand")
                else if (lane.view.pitchTool === "erase" && lane.tool !== "erase")
                    lane.switchTool("erase")
            }
        }
    }
    onHasStrokesChanged: if (!hasStrokes && (tool === "nodes" || tool === "erase")) switchTool("line")
    onShowManualChanged: if (!showManual) switchTool("inspect")
    onCanEditChanged: if (!canEdit) resetPointer()
    onVisibleChanged: if (!visible) resetPointer()

    Connections {
        target: lane.roll
        function onSourceKeyChanged() { lane.switchTool("line") }
        function onActiveTrackChanged() { lane.resetPointer() }
        function onVisibleStartChanged() { if (!lane.gesture || !lane.gesture.pan) lane.resetPointer() }
        function onVisibleSpanChanged() { lane.resetPointer() }
    }

    component LaneButton: UiButton {
        theme: lane.theme
        implicitHeight: Math.round(25 * lane.uiScale)
        leftPadding: Math.round(6 * lane.uiScale)
        rightPadding: leftPadding
        topPadding: 0
        bottomPadding: 0
        quiet: true
    }

    component CurveToggle: LaneButton {
        id: toggle
        required property color tint
        Accessible.checkable: true
        Accessible.checked: selected
        Rectangle {
            anchors.bottom: parent.bottom
            anchors.horizontalCenter: parent.horizontalCenter
            height: Math.max(1, Math.round(lane.uiScale))
            width: Math.round(16 * lane.uiScale)
            color: toggle.tint
            opacity: toggle.selected ? 1 : 0.25
        }
    }

    UiMenu {
        id: nodeMenu
        theme: lane.theme
        UiMenuItem {
            objectName: "tuningDeletePitchNode"
            text: lane.label("删除节点")
            onTriggered: {
                const node = lane.menuNode
                if (node) lane.controller.removePitchNode(node.row.noteId, node.row.spanStart, node.index)
            }
        }
        onClosed: lane.menuNode = null
    }

    ColumnLayout {
        id: controls
        anchors.fill: parent
        anchors.margins: Math.round(5 * lane.uiScale)
        spacing: Math.round(3 * lane.uiScale)

        RowLayout {
            Layout.fillWidth: true
            spacing: Math.round(4 * lane.uiScale)

            Text {
                visible: !lane.studioMode
                text: lane.label("音高")
                color: lane.theme.text
                font.pixelSize: Math.round(12 * lane.uiScale)
                font.weight: Font.DemiBold
            }
            Repeater {
                model: [
                    {id: "Inspect", tool: "inspect", title: "查看", hint: "查看曲线全幅。"},
                    {id: "Freehand", tool: "freehand", title: "曲线笔", hint: "拖动绘制平滑音高曲线，可一笔跨多个音符。按 Alt 细调。"},
                    {id: "Line", tool: "line", title: "直线", hint: "在一个音符内拖动，画出两点之间的直线。"},
                    {id: "Nodes", tool: "nodes", title: "节点", hint: "点击线条插入节点。拖动调整，按 Shift 锁定时间，右键删除。"},
                    {id: "Sparse", tool: "sparse", title: "控制点", hint: "选中音符后，双击插入控制点，拖动调整，右键删除。"},
                    {id: "Erase", tool: "erase", title: "橡皮", hint: "单击擦除整段手绘，拖动按时间擦除，可跨音符。"}
                ]
                LaneButton {
                    required property var modelData
                    objectName: "tuningParameter" + modelData.id
                    text: lane.label(modelData.title)
                    visible: lane.manualDrawEnabled && (modelData.tool !== "sparse" || lane.view.format === "svp")
                    enabled: modelData.tool === "inspect" || (lane.canEdit
                        && ((modelData.tool !== "nodes" && modelData.tool !== "erase") || lane.hasStrokes))
                    selected: lane.tool === modelData.tool
                    Accessible.checkable: true
                    Accessible.checked: selected
                    ToolTip.visible: hovered || visualFocus
                    ToolTip.text: lane.label(modelData.hint)
                    onClicked: lane.switchTool(modelData.tool)
                }
            }
            UiComboBox {
                visible: !lane.studioMode
                objectName: "tuningBeatDivision"
                theme: lane.theme
                implicitHeight: Math.round(25 * lane.uiScale)
                Layout.preferredWidth: Math.round(126 * lane.uiScale)
                leftPadding: Math.round(6 * lane.uiScale)
                rightPadding: Math.round(17 * lane.uiScale)
                font.pixelSize: Math.round(12 * lane.uiScale)
                readonly property var divisions: [0, 4, 8, 16]
                model: [
                    {label: lane.label("拍点关"), value: 0},
                    {label: "1/4", value: 4},
                    {label: "1/8", value: 8},
                    {label: "1/16", value: 16}
                ]
                currentIndex: Math.max(0, divisions.indexOf(Number(lane.view.beatDivision || 0)))
                enabled: !!lane.view.canUseBeatGrid
                fieldLabel: lane.label("音乐网格")
                onActivated: index => lane.controller.setBeatDivision(divisions[index])
            }
            Item { Layout.fillWidth: true }
            CurveToggle {
                objectName: "tuningParameterOriginal"
                text: lane.label("工程线")
                selected: lane.showOriginal
                tint: lane.originalColor
                ToolTip.visible: hovered || visualFocus
                ToolTip.text: lane.label("查看工程音高偏移、音符弯音和当前微调与颤音。")
                onClicked: lane.showOriginal = !lane.showOriginal
            }
            CurveToggle {
                objectName: "tuningParameterStyle"
                text: lane.label("风格线")
                selected: lane.showStyle
                tint: lane.styleColor
                ToolTip.visible: hovered || visualFocus
                ToolTip.text: lane.label("风格线随预览更新。")
                onClicked: lane.showStyle = !lane.showStyle
            }
            CurveToggle {
                objectName: "tuningParameterManual"
                text: lane.label("手绘")
                selected: lane.showManual
                tint: lane.manualColor
                onClicked: lane.showManual = !lane.showManual
            }

        }

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            Item {
                id: graph
                objectName: "tuningParameterGraph"
                // The control lane and the piano roll share their physical x origin.
                x: -parent.x - controls.x
                width: lane.width
                height: parent.height
                activeFocusOnTab: true
                Accessible.name: lane.label("音高参数轨")

                function stroke(ctx, points, color, nodes) {
                    ctx.strokeStyle = color
                    ctx.lineWidth = 1.5 * lane.uiScale
                    ctx.lineCap = "round"
                    ctx.lineJoin = "round"
                    ctx.beginPath()
                    let started = false
                    for (const p of points) {
                        if (!p) {
                            started = false
                            continue
                        }
                        const x = lane.xForTime(p[0]), y = lane.yForValue(p[1])
                        if (started) ctx.lineTo(x, y)
                        else ctx.moveTo(x, y)
                        started = true
                    }
                    ctx.stroke()
                    if (!nodes)
                        return
                    ctx.fillStyle = color
                    for (const p of points) {
                        if (!p)
                            continue
                        const x = lane.xForTime(p[0])
                        if (x < lane.leftInset || x > lane.rightInset)
                            continue
                        ctx.beginPath()
                        ctx.arc(x, lane.yForValue(p[1]), 2.7 * lane.uiScale, 0, 2 * Math.PI)
                        ctx.fill()
                    }
                }

                Repeater {
                    model: [lane.extent, 0, -lane.extent]
                    Item {
                        required property real modelData
                        x: 0
                        y: lane.yForValue(modelData)
                        Rectangle {
                            x: lane.leftInset
                            width: Math.max(0, lane.rightInset - x)
                            height: 1
                            color: lane.theme.line
                        }
                        Text {
                            x: 7 * lane.uiScale
                            y: -height / 2
                            text: parent.modelData > 0 ? "+" + parent.modelData : String(parent.modelData)
                            color: lane.theme.muted
                            font.pixelSize: Math.round(10 * lane.uiScale)
                        }
                    }
                }

                Item {
                    x: lane.leftInset
                    width: Math.max(0, lane.rightInset - x)
                    height: parent.height
                    clip: true

                    Rectangle {
                        visible: lane.roll.selectionEnd > lane.roll.selectionStart
                        x: visible ? lane.xForTime(lane.roll.selectionStart) - lane.leftInset : 0
                        width: visible ? lane.xForTime(lane.roll.selectionEnd) - lane.leftInset - x : 0
                        height: parent.height
                        color: lane.theme.accent
                        opacity: .1
                    }

                    ParameterTexture {
                        objectName: "tuningParameterBeatGrid"
                        visible: lane.visible
                        curveSource: lane.controller
                        curveChannel: "beats"
                        curveRevision: lane.controller.gpuCurveRevision
                        layerStyle: ({ lineColor: String(lane.theme.line) })
                    }

                    ParameterTexture {
                        objectName: "tuningParameterCurves"
                        visible: lane.visible
                        curveSource: lane.controller
                        curveChannel: "param_base"
                        curveRevision: lane.controller.gpuCurveRevision
                        layerStyle: ({
                            scale: lane.uiScale,
                            studioMode: lane.studioMode,
                            showOriginal: lane.showOriginal,
                            showStyle: lane.showStyle,
                            showNodes: lane.tool === "nodes",
                            originalColor: String(lane.originalColor),
                            styleColor: String(lane.styleColor)
                        })
                    }
                    Rectangle {
                        visible: !!(lane.gesture && lane.gesture.note)
                        x: visible ? lane.xForTime(lane.gesture.note.start) - lane.leftInset : 0
                        width: visible ? lane.xForTime(lane.gesture.note.end) - lane.leftInset - x : 0
                        height: parent.height
                        color: lane.theme.accent
                        opacity: .09
                    }
                    ParameterTexture {
                        objectName: "tuningParameterManualCurves"
                        visible: lane.visible && lane.showManual && lane.manual.length > 0
                        curveSource: lane.controller
                        curveChannel: "param_manual"
                        curveRevision: lane.controller.gpuCurveRevision
                        layerStyle: {
                            const hit = lane.gesture && lane.gesture.hit
                            const moving = hit && hit.index >= 0 ? hit.row : null
                            return {
                                scale: lane.uiScale,
                                showManual: lane.showManual,
                                showNodes: lane.tool === "nodes",
                                excludeNoteId: moving ? moving.noteId : "",
                                manualColor: String(lane.manualColor)
                            }
                        }
                    }
                }

                Item {
                    id: liveGraph
                    objectName: "tuningParameterLiveInk"
                    x: lane.leftInset
                    width: Math.max(0, lane.rightInset - x)
                    height: parent.height
                    clip: true
                    readonly property var liveState: {
                        if (lane.segment.length) return {kind: "curve", points: lane.segment, nodes: false}
                        const g = lane.gesture
                        const ptr = lane.pointer
                        if (!g || !ptr)
                            return null
                        if (g.kind === "nodes" && g.hit && g.hit.index >= 0 && lane.showManual) {
                            const points = g.hit.row.offsets.slice()
                            points[g.hit.index] = ptr
                            return {kind: "curve", points: points, nodes: true}
                        }
                        if (g.kind === "line")
                            return {kind: "curve", points: [g.first, ptr], nodes: true}
                        if (g.kind === "freehand")
                            return {kind: "curve", points: [...g.points, ptr], nodes: false}
                        if (g.kind === "erase")
                            return {kind: "erase", first: g.first[0], last: ptr[0]}
                        return null
                    }

                    ParameterTexture {
                        visible: !!(liveGraph.liveState && liveGraph.liveState.kind === "curve"
                                    && liveGraph.liveState.points.length >= 2)
                        layers: visible ? [{
                            rows: [{points: liveGraph.liveState.points}],
                            color: String(lane.manualColor),
                            width: 2.2 * lane.uiScale,
                            dash: [],
                            nodeWidth: liveGraph.liveState.nodes ? 6.5 * lane.uiScale : 0
                        }] : []
                    }

                    Rectangle {
                        visible: !!(liveGraph.liveState && liveGraph.liveState.kind === "erase")
                        readonly property real xA: visible ? lane.xForTime(liveGraph.liveState.first) - lane.leftInset : 0
                        readonly property real xB: visible ? lane.xForTime(liveGraph.liveState.last) - lane.leftInset : 0
                        x: Math.min(xA, xB)
                        y: 0
                        width: Math.max(2, Math.abs(xB - xA))
                        height: parent.height
                        color: lane.theme.error
                        opacity: .28
                    }
                }

                Rectangle {
                    visible: lane.controller.referencePlaying && isFinite(lane.controller.referencePlayhead)
                        && x >= lane.leftInset && x < lane.rightInset
                    x: isFinite(lane.controller.referencePlayhead) ? Math.round(lane.xForTime(lane.controller.referencePlayhead)) : 0
                    width: 1
                    height: parent.height
                    color: lane.theme.accent
                }

                Rectangle {
                    visible: isFinite(lane.roll.cursorTime) && x >= lane.leftInset && x < lane.rightInset
                    x: isFinite(lane.roll.cursorTime) ? lane.xForTime(lane.roll.cursorTime) : 0
                    width: 1
                    height: parent.height
                    color: lane.theme.accent
                }

                Repeater {
                    model: lane.knots
                    delegate: Rectangle {
                        required property var modelData
                        width: 9; height: 9; radius: width / 2
                        color: lane.manualColor
                        x: lane.xForTime(modelData.seconds) - 4
                        y: lane.yForValue(modelData.value) - 4
                    }
                }
                MouseArea {
                    anchors.fill: parent
                    acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
                    preventStealing: true
                    hoverEnabled: true
                    cursorShape: lane.gesture && lane.gesture.pan ? Qt.ClosedHandCursor
                        : lane.hoverNode ? Qt.SizeAllCursor
                        : !lane.canEdit || lane.tool === "inspect" ? Qt.ArrowCursor
                        : lane.hoverNote && lane.hoverNote.drawReason ? Qt.ForbiddenCursor : Qt.CrossCursor
                    ToolTip.visible: containsMouse && !pressed && (!!lane.view.pitchEditReason
                        || (lane.hoverNote && !!lane.hoverNote.drawReason))
                    ToolTip.delay: 600
                    ToolTip.text: lane.label(lane.view.pitchEditReason || (lane.hoverNote ? lane.hoverNote.drawReason : ""))
                    property bool draggingAnchor: false
                    onPressed: mouse => {
                        if (lane.tool !== "sparse") return lane.startEdit(mouse)
                        const hit = lane.knots.find(k => Math.abs(lane.xForTime(k.seconds) - mouse.x) < 7
                            && Math.abs(lane.yForValue(k.value) - mouse.y) < 7)
                        if (!hit) return
                        if (mouse.button === Qt.RightButton) lane.controller.deleteSparseAnchor(lane.anchorNote, hit.index)
                        else draggingAnchor = lane.controller.beginCurveGesture(lane.anchorNote, hit.index)
                    }
                    onDoubleClicked: mouse => {
                        if (lane.tool !== "sparse" || draggingAnchor || !lane.anchorNote) return
                        const p = lane.pointAt(mouse.x, mouse.y, mouse.modifiers, null)
                        lane.controller.insertSparseAnchor(lane.anchorNote, p[0], p[1])
                    }
                    onPositionChanged: mouse => {
                        if (lane.tool !== "sparse") return lane.trackPointer(mouse)
                        if (!draggingAnchor) return
                        const p = lane.pointAt(mouse.x, mouse.y, mouse.modifiers, null)
                        lane.segment = lane.controller.updateCurveGesturePreview(p[0], p[1])
                    }
                    onReleased: mouse => {
                        if (lane.tool !== "sparse") return lane.finishEdit(mouse)
                        if (draggingAnchor && lane.segment.length) {
                            const p = lane.pointAt(mouse.x, mouse.y, mouse.modifiers, null)
                            lane.controller.commitCurveGesture(p[0], p[1])
                        }
                        draggingAnchor = false
                        lane.segment = []
                    }
                    onCanceled: { draggingAnchor = false; lane.segment = []; lane.resetPointer() }
                    onExited: if (!pressed) lane.resetPointer()
                    onWheel: wheel => wheel.accepted = pressed || lane.roll.viewportWheel(wheel, wheel.x - lane.leftInset)
                }
            }
        }
    }
}
