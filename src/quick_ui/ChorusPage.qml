import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"
import "ChorusWaveform.js" as Wave

Rectangle {
    id: page
    objectName: "chorusPage"
    required property QtObject theme
    required property QtObject controller
    property QtObject keyboard: null
    function shortcut(action, fallback) { return keyboard ? keyboard.shortcutKeys[action] : fallback }
    readonly property var view: controller.view
    readonly property var studio: controller.studio
    readonly property bool ready: view.count > 0
    readonly property bool canProcess: view.vocals > 0 && !view.busy
    readonly property var layers: ["pitch", "timing", "gain"]
    readonly property var actions: [t("自动修正音高"), t("自动对齐节奏"), t("自动均衡力度")]
    readonly property var issues: (view.issues || []).filter(row => row.kind === layers[currentLayer])
    readonly property var editedTrack: controller.tracks.find(row => row.id === settingsTrack) || ({})
    readonly property bool shortcutReady: {
        const focus = Window.activeFocusItem
        return visible && (!focus || focus.cursorPosition === undefined || focus.selectedText === undefined)
    }
    property int currentLayer: 0
    property int timingTool: 0
    property int gainTool: 0
    property int snapDivision: 16
    property bool applyTiming: true
    property bool applyPitch: true
    property bool applyGain: false
    property bool applyAll: true
    property bool inspectAll: false
    property bool collapsed: false
    property real trackHeight: 175
    property string settingsTrack: ""
    property string importRole: "vocal"
    property bool exportAll: true
    property int pendingIssue: -1
    color: theme.pageBackground ?? theme.bgBase
    clip: true

    function t(text) { return quickTranslation.text(text) }
    function clock(seconds) {
        const t = Math.max(0, seconds)
        return Math.floor(t / 60) + ":" + (t % 60).toFixed(1).padStart(4, "0")
    }
    function pick(role) { importRole = role; audioPicker.open() }
    function setLayer(index) { currentLayer = index; controller.setMode(index === 0 ? "pitch" : "phrase") }
    function runSuite() {
        controller.processStudio([applyTiming ? "timing" : "", applyPitch ? "pitch" : "", applyGain ? "gain" : ""]
            .filter(Boolean), applyAll ? "all" : "track")
    }
    function chooseTool(index) {
        if (currentLayer === 0) controller.setPitchTool(["note", "split", "draw"][index])
        else if (currentLayer === 1) timingTool = index
        else gainTool = index
    }
    function nextIssue() {
        if (!issues.length) {
            if (currentLayer === 0) controller.focusNextReviewNote()
            return
        }
        const found = issues.findIndex(row => row.id === pendingIssue)
        const row = issues[(found + 1) % issues.length]
        pendingIssue = row.id
        controller.focusStudioIssue(row.id)
    }
    function scoreOptions() {
        return [{label: t("不绑定"), value: ""}].concat((view.scoreLanes || []).map(row => ({label: row.name, value: row.id})))
    }

    onReadyChanged: if (ready) Qt.callLater(() => setLayer(currentLayer))
    Component.onCompleted: if (ready) setLayer(currentLayer)

    component Action: UiButton { theme: page.theme; font.pixelSize: 13 }
    component Tool: Action { quiet: true; implicitHeight: 30; topPadding: 0; bottomPadding: 0 }
    component Small: Label {
        color: page.theme.muted; font.pixelSize: 12; textFormat: Text.PlainText
        elide: Text.ElideRight
    }
    component Section: UiInspectorSection { theme: page.theme; Layout.fillWidth: true }
    component Amount: UiSlider {
        required property string key
        theme: page.theme; Layout.fillWidth: true; compact: true
        value: page.studio[key]
        onMoved: page.controller.setStudioAmount(key, value)
    }

    Shortcut { sequences: page.shortcut("chorus_pitch", ["Alt+Q"]); enabled: page.shortcutReady; onActivated: page.setLayer(0) }
    Shortcut { sequences: page.shortcut("chorus_timing", ["Alt+W"]); enabled: page.shortcutReady; onActivated: page.setLayer(1) }
    Shortcut { sequences: page.shortcut("chorus_gain", ["Alt+E"]); enabled: page.shortcutReady; onActivated: page.setLayer(2) }
    Shortcut { sequences: page.shortcut("chorus_export", ["Ctrl+E"]); enabled: page.visible && page.canProcess; onActivated: exportOptions.open() }
    Shortcut { sequences: page.shortcut("chorus_save", ["Ctrl+S"]); enabled: page.visible && page.ready; onActivated: page.view.path ? page.controller.saveProject() : projectSave.open() }
    Shortcut { sequences: page.shortcut("chorus_tool_1", ["1"]); enabled: page.shortcutReady && page.ready; onActivated: page.chooseTool(0) }
    Shortcut { sequences: page.shortcut("chorus_tool_2", ["2"]); enabled: page.shortcutReady && page.ready; onActivated: page.chooseTool(1) }
    Shortcut { sequences: page.shortcut("chorus_tool_3", ["3"]); enabled: page.shortcutReady && page.ready; onActivated: page.chooseTool(2) }
    Shortcut { sequences: page.shortcut("chorus_review", ["N"]); enabled: page.shortcutReady && page.ready; onActivated: page.nextIssue() }
    Shortcut { sequences: page.shortcut("chorus_loop", ["L"]); enabled: page.shortcutReady && page.ready; onActivated: page.controller.setLoop(!page.view.loop) }
    Shortcut { sequences: page.shortcut("chorus_follow", ["F"]); enabled: page.shortcutReady && page.ready; onActivated: page.controller.setFollowPlayhead(!page.view.followPlayhead) }
    Shortcut { sequences: page.shortcut("chorus_play", ["Space"]); enabled: page.shortcutReady && page.ready && (!pitch.visible || !pitch.activeFocus) && (!dynamics.visible || !dynamics.activeFocus); onActivated: page.controller.togglePlay() }
    Shortcut { sequences: page.shortcut("chorus_undo", ["Ctrl+Z"]); enabled: page.shortcutReady && page.view.undo && !pitch.activeFocus; onActivated: page.controller.undo() }
    Shortcut { sequences: page.shortcut("chorus_redo", ["Ctrl+Y"]); enabled: page.shortcutReady && page.view.redo && !pitch.activeFocus; onActivated: page.controller.redo() }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        Rectangle {
            Layout.fillWidth: true; Layout.preferredHeight: 44
            color: page.theme.bgSurface
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10
                spacing: 7
                UiSegmentedControl {
                    objectName: "chorusLayerTabs"
                    theme: page.theme
                    labels: [page.t("音高"), page.t("节奏"), page.t("力度")]
                    currentIndex: page.currentLayer
                    onActivated: index => page.setLayer(index)
                }
                Action {
                    leadingGlyph: "plus"; trailingGlyph: "chevron_down"
                    text: page.t("导入")
                    enabled: !page.view.busy
                    onClicked: imports.open()
                    UiMenu {
                        id: imports
                        theme: page.theme; y: parent.height + 4
                        MenuItem { text: page.t("导入人声干声 WAV…"); onTriggered: page.pick("vocal") }
                        MenuItem { text: page.t("导入伴奏参考…"); onTriggered: page.pick("backing") }
                        MenuItem { text: page.t("导入参考 MIDI / 歌姬工程…"); onTriggered: scorePicker.open() }
                        MenuItem { text: page.t("从当前歌曲准备产物带入"); onTriggered: page.controller.importPreparedSong() }
                        MenuSeparator {}
                        MenuItem { text: page.t("打开修音工程…"); onTriggered: projectOpen.open() }
                        MenuItem { text: page.t("保存修音工程…"); enabled: page.ready; onTriggered: projectSave.open() }
                    }
                }
                RowLayout {
                    spacing: 2
                    Action {
                        text: page.t("一键全套处理")
                        enabled: page.canProcess && (page.applyTiming || page.applyPitch || page.applyGain)
                        onClicked: page.runSuite()
                    }
                    Tool {
                        leadingGlyph: "chevron_down"; text: ""
                        Accessible.name: page.t("选择处理项目和范围")
                        enabled: page.canProcess
                        onClicked: scope.open()
                        Popup {
                            id: scope
                            y: parent.height + 4; width: 264; padding: 12
                            background: UiCard { theme: page.theme }
                            contentItem: ColumnLayout {
                                spacing: 6
                                UiCheckBox { theme: page.theme; text: page.actions[1]; checked: page.applyTiming; onToggled: page.applyTiming = checked }
                                UiCheckBox { theme: page.theme; text: page.actions[0]; checked: page.applyPitch; onToggled: page.applyPitch = checked }
                                UiCheckBox { theme: page.theme; text: page.actions[2]; checked: page.applyGain; onToggled: page.applyGain = checked }
                                UiDivider { theme: page.theme; Layout.fillWidth: true }
                                UiSegmentedControl {
                                    theme: page.theme; Layout.fillWidth: true
                                    labels: [page.t("仅当前轨"), page.t("全部人声轨")]
                                    currentIndex: page.applyAll ? 1 : 0
                                    onActivated: index => page.applyAll = index === 1
                                }
                            }
                        }
                    }
                }
                Item { Layout.fillWidth: true }
                Action {
                    objectName: "chorusSendMixdown"
                    text: page.t("送入混音"); trailingGlyph: "arrow_right"
                    enabled: page.studio.enabledVocals > 0 && !page.view.busy
                    onClicked: page.controller.sendStudioMix()
                }
                Action {
                    objectName: "chorusExport"
                    text: page.t("导出修后分轨 WAV"); primary: true
                    enabled: page.canProcess
                    onClicked: exportOptions.open()
                }
            }
        }
        UiDivider { theme: page.theme; Layout.fillWidth: true }
        Item {
            Layout.fillWidth: true; Layout.fillHeight: true
            visible: !page.ready
            UiEmptyState {
                anchors.centerIn: parent
                width: Math.min(440, parent.width - 24)
                theme: page.theme; glyph: "nav_chorus"
                title: page.t("先放入一条人声干声")
                detail: page.t("可一次放入多条分轨。准备好的主唱、和声和伴奏也可从当前歌曲带入。")
                actionText: page.t("导入人声干声 WAV…")
                onTriggered: page.pick("vocal")
            }
            DropArea {
                anchors.fill: parent
                onDropped: drop => { if (drop.hasUrls) page.controller.importAudio("vocal", drop.urls) }
            }
        }

        RowLayout {
            Layout.fillWidth: true; Layout.fillHeight: true; spacing: 0
            visible: page.ready
            ColumnLayout {
                id: workspace
                Layout.fillWidth: true; Layout.fillHeight: true; spacing: 0
                readonly property int gutter: width < 690 ? 154 : 192
                ChorusTimeline {
                    id: overview
                    theme: page.theme; controller: page.controller; view: page.view
                    customHeaderWidth: workspace.gutter
                    Layout.fillWidth: true; Layout.preferredHeight: page.trackHeight
                    visible: !page.collapsed
                    onTrackSettingsRequested: (id, target) => {
                        page.settingsTrack = id
                        trackSettings.x = Math.min(page.width - trackSettings.width - 8, target.mapToItem(page, 0, 0).x)
                        trackSettings.y = target.mapToItem(page, 0, target.height + 3).y
                        trackSettings.open()
                    }
                }
                Flickable {
                    visible: page.collapsed
                    Layout.fillWidth: true; Layout.preferredHeight: 32
                    contentWidth: trackTags.implicitWidth; clip: true
                    Row {
                        id: trackTags
                        spacing: 4
                        Repeater {
                            model: page.controller.tracks
                            delegate: Tool {
                                required property var modelData
                                text: modelData.name; selected: modelData.id === page.view.selected
                                onClicked: page.controller.selectTrack(modelData.id)
                            }
                        }
                    }
                }
                Item {
                    objectName: "chorusDetailSplitter"
                    Layout.fillWidth: true; Layout.preferredHeight: 6
                    Rectangle {
                        anchors.centerIn: parent
                        width: 42; height: 2; radius: 1
                        color: divider.hovered ? page.theme.accent : page.theme.line
                    }
                    HoverHandler { id: divider; cursorShape: Qt.SplitVCursor }
                    TapHandler { onDoubleTapped: page.collapsed = !page.collapsed }
                    DragHandler {
                        id: stretch
                        target: null; xAxis.enabled: false
                        property real baseHeight: 0
                        onActiveChanged: if (active) baseHeight = page.trackHeight
                        onActiveTranslationChanged: if (active) {
                            page.collapsed = false
                            page.trackHeight = Math.max(92, Math.min(workspace.height * .54, baseHeight + activeTranslation.y))
                        }
                    }
                }

                Rectangle {
                    Layout.fillWidth: true; Layout.preferredHeight: 36
                    color: page.theme.bgSurface
                    RowLayout {
                        anchors.fill: parent; anchors.leftMargin: 6; anchors.rightMargin: 6; spacing: 2
                        Repeater {
                            model: page.currentLayer === 0 ? ["音符 1", "拆分 2", "画线 3"]
                                : page.currentLayer === 1 ? ["移锚点 1", "加锚点 2", "局部拉伸 3"]
                                : ["选区增益 1", "画力度线 2", "还原 3"]
                            delegate: Tool {
                                required property int index
                                required property string modelData
                                text: page.t(modelData)
                                selected: page.currentLayer === 0 ? (page.view.pitchTool || "note") === ["note","split","draw"][index]
                                    : (page.currentLayer === 1 ? page.timingTool : page.gainTool) === index
                                enabled: page.canProcess && page.view.take.role === "vocal"
                                onClicked: page.chooseTool(index)
                            }
                        }
                        UiDivider { theme: page.theme; vertical: true; Layout.preferredHeight: 18; Layout.leftMargin: 4; Layout.rightMargin: 4 }
                        Tool {
                            text: page.t("吸附"); trailingGlyph: "chevron_down"
                            selected: page.snapDivision > 0
                            onClicked: snap.open()
                            UiMenu {
                                id: snap
                                theme: page.theme; y: parent.height + 3
                                Repeater {
                                    model: [4, 8, 16, 0]
                                    delegate: MenuItem {
                                        required property int modelData
                                        text: modelData ? "1/" + modelData : page.t("关闭吸附")
                                        checked: modelData === page.snapDivision; checkable: true
                                        onTriggered: {
                                            page.snapDivision = modelData
                                            page.controller.setPitchSnap(modelData > 0)
                                        }
                                    }
                                }
                            }
                        }
                        Tool {
                            text: page.t("参考 MIDI"); trailingGlyph: "chevron_down"
                            selected: page.view.showScoreBackground && !!page.view.score
                            onClicked: scoreMenu.open()
                            UiMenu {
                                id: scoreMenu
                                theme: page.theme; y: parent.height + 3
                                MenuItem {
                                    text: page.t("显示参考谱")
                                    enabled: !!page.view.score
                                    checkable: true; checked: page.view.showScoreBackground
                                    onTriggered: page.controller.setShowScoreBackground(checked)
                                }
                                Repeater {
                                    model: page.scoreOptions()
                                    delegate: MenuItem {
                                        required property var modelData
                                        text: modelData.label
                                        enabled: !!page.view.take.id && !!page.view.score
                                        checkable: true; checked: modelData.value === page.view.take.scoreLane
                                        onTriggered: page.controller.bindScore(page.view.take.id, modelData.value)
                                    }
                                }
                                MenuItem { text: page.t("打开参考谱…"); onTriggered: scorePicker.open() }
                            }
                        }
                        Tool {
                            text: page.t("听 MIDI")
                            selected: page.view.midiAudition
                            enabled: !!page.view.score
                            onClicked: page.controller.setMidiAudition(!page.view.midiAudition)
                        }
                        Item { Layout.fillWidth: true }
                        Tool {
                            text: page.t("待核对") + " (" + page.issues.length + ")"
                            enabled: page.issues.length > 0
                            onClicked: page.nextIssue()
                        }
                    }
                }
                ChorusPitchLane {
                    id: pitch
                    visible: page.currentLayer === 0
                    Layout.fillWidth: true; Layout.fillHeight: true
                    theme: page.theme; controller: page.controller; view: page.view
                    headerWidth: 58
                    showPlayhead: true
                    enableAudioTransport: true
                    transportKey: page.shortcut("chorus_play", ["Space"])[0]
                    externalSnap: page.snapDivision
                    transportEnabled: page.shortcutReady && activeFocus
                    undoKeys: page.shortcut("chorus_undo", ["Ctrl+Z"])
                    redoKeys: page.shortcut("chorus_redo", ["Ctrl+Y"])
                    findKeys: page.shortcut("chorus_find", ["Ctrl+F"])
                    deleteKeys: page.shortcut("chorus_delete", ["Del", "Backspace"])
                    undoEnabled: page.shortcutReady && activeFocus && page.view.undo
                    redoEnabled: page.shortcutReady && activeFocus && page.view.redo
                    deleteEnabled: page.shortcutReady && page.view.selectedNoteCount > 0
                    escapeEnabled: deleteEnabled
                    findEnabled: page.shortcutReady && visible
                    onUndoRequested: page.controller.undo()
                    onRedoRequested: page.controller.redo()
                    onDeleteRequested: page.controller.resetPitchNotes([], false)
                    onTransportRequested: page.controller.togglePlay()
                    onEscapeRequested: cancelPitchSelection()
                }
                ChorusPairLane {
                    visible: page.currentLayer === 1
                    Layout.fillWidth: true; Layout.fillHeight: true
                    theme: page.theme; controller: page.controller; view: page.view
                    headerWidth: 110
                    studioTool: page.timingTool
                    studioGrid: page.snapDivision
                }
                CoreTimelineCanvas {
                    id: dynamics
                    objectName: "chorusGainCanvas"
                    visible: page.currentLayer === 2
                    Layout.fillWidth: true; Layout.fillHeight: true
                    timelineTheme: page.theme
                    showPlayhead: true; enableAudioTransport: true
                    transportKey: page.shortcut("chorus_play", ["Space"])[0]
                    transportEnabled: page.shortcutReady && activeFocus
                    renderPianoGrid: false
                    timeInset: 58
                    timeStart: page.view.viewFirst; timeSpan: page.view.viewSpan
                    timeLimit: page.view.last; timeOrigin: page.view.first
                    snapDivision: page.snapDivision
                    bpm: page.studio.tempo
                    playheadTime: page.controller.position
                    onTimeViewportRequested: (start, span) => page.controller.viewport(start, span)
                    onTransportRequested: page.controller.togglePlay()
                    readonly property var take: page.view.take
                    readonly property var levels: take.id ? page.controller.peaks(take.id) : []
                    readonly property var gainRows: page.studio.gainRows
                    property var stroke: []
                    property real first: 0
                    property real last: 0

                    function levelAt(y) { return Math.max(-18, Math.min(18, (1 - y / height * 2) * 22)) }
                    function plotTime(x, mods) { return snapToGrid(timeAt(x), mods) }

                    Canvas {
                        id: gainGraph
                        anchors.fill: parent
                        onWidthChanged: requestPaint()
                        onHeightChanged: requestPaint()
                        onPaint: {
                            const ctx = getContext("2d")
                            ctx.clearRect(0, 0, width, height)
                            ctx.fillStyle = page.theme.bgBase; ctx.fillRect(0, 0, width, height)
                            dynamics.paintTimeGrid(ctx, dynamics.timeRulerHeight, height, 0)
                            const start = Math.max(dynamics.timeInset, dynamics.timePixel(page.view.rangeFirst))
                            const end = Math.min(width, dynamics.timePixel(page.view.rangeLast))
                            if (end > start) {
                                ctx.fillStyle = page.theme.accent; ctx.globalAlpha = .12
                                ctx.fillRect(start, dynamics.timeRulerHeight, end - start, height)
                            }
                            ctx.globalAlpha = .58
                            ctx.strokeStyle = page.theme.muted
                            ctx.beginPath()
                            const center = height * .53
                            for (let x = dynamics.timeInset; x < width; x += 2) {
                                const time = Wave.sourceTime(dynamics.take.timing || [], dynamics.timeAt(x))
                                const i = Math.floor((time - dynamics.take.offset) / (dynamics.take.duration || 1) * dynamics.levels.length)
                                const amplitude = i >= 0 && i < dynamics.levels.length ? Math.abs(dynamics.levels[i]) : .001
                                ctx.moveTo(x, center - amplitude * height * .32)
                                ctx.lineTo(x, center + amplitude * height * .32)
                            }
                            ctx.stroke()
                            ctx.globalAlpha = 1
                            const yFor = db => height * (.53 - db / 44)
                            for (const row of dynamics.gainRows) {
                                const points = row.points.length ? row.points : [[row.start,row.gain],[row.end,row.gain]]
                                dynamics.paintPitchCurve(ctx, points.length, i => Qt.point(dynamics.timePixel(points[i][0]),
                                    yFor(points[i][1])), page.theme.accent, 2, [])
                            }
                            dynamics.paintPitchCurve(ctx, dynamics.stroke.length, i => {
                                const point = dynamics.stroke[i]
                                return Qt.point(dynamics.timePixel(point.time), yFor(point.db))
                            }, dynamics.drawnCurveColor, 2, [])
                            ctx.fillStyle = page.theme.muted
                            ctx.font = "12px '" + page.theme.uiFont + "'"
                            ctx.fillText("+18 dB", 6, height * .13)
                            ctx.fillText("0 dB", 6, center)
                            ctx.fillText("-18 dB", 6, height * .93)
                        }
                    }
                    onLevelsChanged: gainGraph.requestPaint()
                    onGainRowsChanged: gainGraph.requestPaint()
                    onTimeStartChanged: gainGraph.requestPaint()
                    onTimeSpanChanged: gainGraph.requestPaint()
                    onStrokeChanged: gainGraph.requestPaint()
                    Connections {
                        target: page
                        function onViewChanged() { gainGraph.requestPaint() }
                    }
                    MouseArea {
                        anchors.fill: parent
                        anchors.leftMargin: dynamics.timeInset
                        anchors.topMargin: dynamics.timeRulerHeight
                        acceptedButtons: Qt.LeftButton | Qt.RightButton
                        enabled: page.view.take.role === "vocal" && !page.view.busy
                        function sample(x, y, mods) {
                            return {time: dynamics.plotTime(x + dynamics.timeInset, mods), db: dynamics.levelAt(y + dynamics.timeRulerHeight)}
                        }
                        onPressed: mouse => {
                            const p = sample(mouse.x, mouse.y, mouse.modifiers)
                            dynamics.first = p.time; dynamics.last = p.time
                            if (mouse.button === Qt.RightButton) {
                                gainEdit.open()
                                return
                            }
                            if (page.gainTool === 1) dynamics.stroke = [p]
                        }
                        onPositionChanged: mouse => {
                            if (!pressed || !(mouse.buttons & Qt.LeftButton)) return
                            const p = sample(mouse.x, mouse.y, mouse.modifiers)
                            dynamics.last = p.time
                            if (page.gainTool === 1) dynamics.stroke = dynamics.stroke.concat([p])
                        }
                        onReleased: mouse => {
                            if (mouse.button !== Qt.LeftButton) return
                            if (page.gainTool === 1) page.controller.drawGain(dynamics.stroke)
                            else if (Math.abs(dynamics.last - dynamics.first) > .025) {
                                page.controller.selectRange(Math.min(dynamics.first, dynamics.last), Math.max(dynamics.first, dynamics.last))
                                if (page.gainTool === 2) page.controller.clearStudioGain()
                                else gainEdit.open()
                            } else page.controller.seek(dynamics.first)
                            dynamics.stroke = []
                        }
                    }
                }
            }

            UiDivider { theme: page.theme; vertical: true; Layout.fillHeight: true }
            ColumnLayout {
                objectName: "chorusInspector"
                Layout.preferredWidth: page.width < 760 ? 220 : 276
                Layout.minimumWidth: Layout.preferredWidth; Layout.maximumWidth: Layout.preferredWidth
                Layout.fillHeight: true; spacing: 0
                ScrollView {
                    id: sidebar
                    Layout.fillWidth: true; Layout.fillHeight: true
                    contentWidth: availableWidth
                    clip: true
                    background: Rectangle { color: page.theme.bgSurface }
                    ColumnLayout {
                        width: sidebar.availableWidth
                        spacing: 5
                        Section {
                            title: [page.t("音高修正"), page.t("节奏对齐"), page.t("力度均衡")][page.currentLayer]
                            UiSegmentedControl {
                                theme: page.theme; Layout.fillWidth: true
                                labels: [page.t("本轨"), page.t("全组")]
                                currentIndex: page.inspectAll ? 1 : 0
                                onActivated: index => page.inspectAll = index === 1
                            }
                            Amount {
                                visible: page.currentLayer === 0
                                key: "pitch"; fieldLabel: page.t("修正力度")
                                from: 0; to: 100; stepSize: 1; resetValue: 88
                                valueText: Math.round(value) + "%"
                            }
                            Amount {
                                visible: page.currentLayer === 0
                                key: "smooth"; fieldLabel: page.t("过渡平滑")
                                from: 0; to: 100; stepSize: 1; resetValue: 50
                                valueText: Math.round(value) + "%"
                            }
                            Amount {
                                visible: page.currentLayer === 1
                                key: "timing"; fieldLabel: page.t("对齐紧度")
                                from: 0; to: 100; stepSize: 1; resetValue: 100
                                valueText: Math.round(value) + "%"
                            }
                            Amount {
                                visible: page.currentLayer === 2
                                key: "gainTarget"; fieldLabel: page.t("均衡目标")
                                from: -30; to: -12; stepSize: 1; resetValue: -18
                                valueText: Math.round(value) + " dB"
                            }
                            Amount {
                                visible: page.currentLayer === 2
                                key: "gainSmooth"; fieldLabel: page.t("平滑过渡")
                                from: 10; to: 120; stepSize: 1; resetValue: 45
                                valueText: Math.round(value) + " ms"
                            }
                            Action {
                                Layout.fillWidth: true
                                visible: page.currentLayer === 0
                                text: page.t("跟随参考人声的音高走向")
                                enabled: page.canProcess && page.view.take.role === "vocal"
                                    && page.view.rangeLast > page.view.rangeFirst
                                onClicked: page.controller.followReference("contour", page.studio.pitch)
                            }
                            Action {
                                Layout.fillWidth: true
                                visible: page.currentLayer < 2
                                text: page.t("还原选区")
                                enabled: page.canProcess && page.view.take.role === "vocal"
                                    && page.view.rangeLast > page.view.rangeFirst
                                onClicked: page.controller.clearSelectionEdits(page.layers[page.currentLayer])
                            }
                            Action {
                                Layout.fillWidth: true
                                visible: page.currentLayer === 2 && !!page.view.gain.ready
                                enabled: !page.view.busy
                                text: page.t("分析这句各字的音量")
                                onClicked: page.controller.analyzeGain()
                            }
                            Flow {
                                Layout.fillWidth: true
                                visible: page.currentLayer === 2 && !!(page.view.gain.rows || []).length
                                spacing: 4
                                Tool { text: page.t("听当前"); onClicked: page.controller.auditionGain("current") }
                                Tool { text: page.t("听建议"); onClicked: page.controller.auditionGain("suggested") }
                                Tool {
                                    text: page.t("停止试听"); visible: !!page.view.gain.audition
                                    onClicked: page.controller.stopGainAudition()
                                }
                            }
                            Action {
                                objectName: "chorusApplyLayer"
                                Layout.fillWidth: true
                                text: page.actions[page.currentLayer]
                                enabled: page.canProcess && (page.inspectAll || page.view.take.role === "vocal")
                                onClicked: page.controller.processStudio([page.layers[page.currentLayer]], page.inspectAll ? "all" : "track")
                            }
                        }
                        Section {
                            title: page.t("待核对清单") + " (" + page.issues.length + ")"
                            Small {
                                Layout.fillWidth: true
                                visible: !page.issues.length
                                text: page.t("这层暂时没有待核对的片段。")
                            }
                            Repeater {
                                model: page.issues
                                delegate: UiCard {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    implicitHeight: issueContent.implicitHeight + 14
                                    theme: page.theme; highlighted: modelData.id === page.view.issue
                                    ColumnLayout {
                                        id: issueContent
                                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                        anchors.margins: 7; spacing: 4
                                        Small {
                                            Layout.fillWidth: true
                                            text: page.clock(modelData.time) + " · " + page.t(
                                                modelData.kind === "timing" ? "拍点偏离" : modelData.category === "transpose"
                                                || modelData.category === "large_shift" ? "偏调明显" : "音准待核对")
                                        }
                                        Small { Layout.fillWidth: true; text: modelData.shortTrack }
                                        RowLayout {
                                            Layout.fillWidth: true
                                            Tool { text: page.t("定位"); onClicked: page.controller.focusStudioIssue(modelData.id) }
                                            Tool {
                                                text: page.t("修这句")
                                                enabled: modelData.canApply && !page.view.busy
                                                onClicked: page.controller.acceptIssueAt(modelData.id)
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        Small {
                            Layout.fillWidth: true; Layout.margins: 10
                            visible: !!page.view.notice
                            text: page.view.notice || ""
                            wrapMode: Text.Wrap; elide: Text.ElideNone
                        }
                        Action {
                            Layout.leftMargin: 10
                            visible: page.view.busy
                            text: page.t("取消处理")
                            onClicked: page.controller.cancel()
                        }
                        Action {
                            Layout.leftMargin: 10
                            visible: !!page.view.export
                            text: page.t("打开分轨目录")
                            leadingGlyph: "folder"
                            onClicked: page.controller.openExport()
                        }
                    }
                }
                UiDivider { theme: page.theme; Layout.fillWidth: true }
                Rectangle {
                    color: page.theme.bgSurface
                    Layout.fillWidth: true; Layout.preferredHeight: 32
                    RowLayout {
                        anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 4
                        Small { Layout.fillWidth: true; text: page.t("底层引擎") + " · Signalsmith 8 kHz" }
                        Tool {
                            text: page.t("去设置"); trailingGlyph: "external"
                            onClicked: page.controller.openHardwareSettings()
                        }
                    }
                }
            }
        }

        UiDivider { theme: page.theme; Layout.fillWidth: true }
        Rectangle {
            objectName: "chorusTransport"
            Layout.fillWidth: true; Layout.preferredHeight: 36
            color: page.theme.bgSurface
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 8
                spacing: 5
                Tool {
                    objectName: "chorusPlay"
                    leadingGlyph: page.view.playing ? "pause" : "play"
                    text: ""; enabled: page.ready
                    Accessible.name: page.view.playing ? page.t("暂停") : page.t("播放")
                    onClicked: page.controller.togglePlay()
                }
                Small {
                    font.family: page.theme.monoFont
                    text: page.clock(page.controller.position - page.view.first) + " / " + page.clock(page.view.last - page.view.first)
                }
                UiSlider {
                    id: seek
                    theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 45; compact: true
                    from: page.view.first; to: Math.max(from + .01, page.view.last)
                    enabled: page.ready
                    value: page.controller.position
                    Accessible.name: page.t("播放位置")
                    onMoved: if (!pressed) page.controller.seek(value)
                    onPressedChanged: if (!pressed) page.controller.seek(value)
                }
                Tool { text: page.t("循环 L"); selected: page.view.loop; enabled: page.ready; onClicked: page.controller.setLoop(!page.view.loop) }
                Tool { text: page.t("跟随 F"); selected: page.view.followPlayhead; enabled: page.ready; onClicked: page.controller.setFollowPlayhead(!page.view.followPlayhead) }
                Tool {
                    objectName: "chorusCompare"
                    text: page.t("A/B 对比原声")
                    selected: page.view.variant === "original"
                    enabled: page.ready
                    onClicked: page.controller.setVariant(selected ? "processed" : "original")
                }
                UiSlider {
                    theme: page.theme; compact: true; Layout.preferredWidth: 103
                    fieldLabel: page.t("音量")
                    from: 0; to: 100; resetValue: 85
                    value: page.studio.volume
                    onMoved: page.controller.setStudioAmount("volume", value)
                }
                Tool {
                    text: ""; leadingGlyph: "zoom_out"; enabled: page.ready
                    Accessible.name: page.t("缩小视野")
                    onClicked: page.controller.zoomViewportAt(1.35, page.controller.position)
                }
                Tool {
                    text: ""; leadingGlyph: "zoom_in"; enabled: page.ready
                    Accessible.name: page.t("放大视野")
                    onClicked: page.controller.zoomViewportAt(.74, page.controller.position)
                }
            }
        }
    }

    Popup {
        id: trackSettings
        parent: page; width: 264; padding: 10
        background: UiCard { theme: page.theme }
        contentItem: ColumnLayout {
            spacing: 7
            Small { text: page.t("轨道设置"); font.weight: Font.DemiBold }
            UiTextField {
                theme: page.theme; Layout.fillWidth: true
                placeholderText: page.t("轨道名称")
                text: page.editedTrack.name || ""
                onEditingFinished: if (page.settingsTrack && text !== page.editedTrack.name)
                    page.controller.trackName(page.settingsTrack, text)
            }
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("声部类型")
                model: [{label: page.t("主唱"), value: "lead"}, {label: page.t("和声"), value: "harmony"},
                        {label: page.t("伴奏"), value: "backing"}]
                currentIndex: page.editedTrack.role === "backing" ? 2 : page.editedTrack.lead ? 0 : 1
                onActivated: page.controller.setStudioPart(page.settingsTrack, currentValue)
            }
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("人声角色")
                model: [{label: page.t("待修人声"), value: "vocal"}, {label: page.t("时间参照"), value: "guide"},
                        {label: page.t("备选录音"), value: "take"}]
                currentIndex: indexOfValue(page.editedTrack.role || "")
                enabled: page.editedTrack.role !== "backing"
                onActivated: page.controller.trackRole(page.settingsTrack, currentValue)
            }
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("参考人声")
                model: [{label: page.t("使用默认参考"), value: ""}].concat(
                    page.controller.tracks.filter(row => row.id !== page.settingsTrack
                        && (row.role === "vocal" || row.role === "guide"))
                        .map(row => ({label: row.name, value: row.id})))
                enabled: page.editedTrack.role === "vocal"
                currentIndex: Math.max(0, indexOfValue(page.editedTrack.timeRef || ""))
                onActivated: page.controller.bindTime(page.settingsTrack, currentValue)
            }
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("绑定参考谱轨")
                model: page.scoreOptions()
                currentIndex: Math.max(0, indexOfValue(page.editedTrack.scoreLane || ""))
                enabled: !!page.view.score
                onActivated: page.controller.bindScore(page.settingsTrack, currentValue)
            }
            UiComboBox {
                theme: page.theme; Layout.fillWidth: true
                fieldLabel: page.t("八度偏移")
                model: [{label: "-12", value: -12}, {label: "0", value: 0}, {label: "+12", value: 12}]
                currentIndex: Math.max(0, indexOfValue(page.editedTrack.scoreOctave || 0))
                enabled: !!page.view.score
                onActivated: page.controller.setTrackScoreOctave(page.settingsTrack, currentValue)
            }
            Small {
                Layout.fillWidth: true
                visible: !!page.editedTrack.wetWarning
                wrapMode: Text.Wrap; elide: Text.ElideNone; color: page.theme.warning
                text: page.t("这条录音混响较重，建议换用干声。")
            }
            Action {
                Layout.alignment: Qt.AlignRight
                quiet: true; leadingGlyph: "trash"
                text: page.t("移除此轨")
                enabled: !page.view.busy
                onClicked: { page.controller.removeTrack(page.settingsTrack); trackSettings.close() }
            }
        }
    }
    UiDialog {
        id: exportOptions
        parent: Overlay.overlay; anchors.centerIn: parent
        theme: page.theme; modal: true
        title: page.t("导出修后分轨 WAV")
        standardButtons: Dialog.Ok | Dialog.Cancel
        contentItem: UiSegmentedControl {
            theme: page.theme
            labels: [page.t("本轨"), page.t("全部人声轨")]
            currentIndex: page.exportAll ? 1 : 0
            onActivated: index => page.exportAll = index === 1
        }
        onAccepted: exportFolder.open()
    }
    UiDialog {
        id: gainEdit
        parent: Overlay.overlay; anchors.centerIn: parent
        theme: page.theme; modal: true
        title: page.t("调整选区增益")
        standardButtons: Dialog.Ok | Dialog.Cancel
        contentItem: UiTextField {
            id: gainNumber
            theme: page.theme
            selectByMouse: true
            text: Number(page.view.gain || 0).toFixed(1)
            validator: DoubleValidator { bottom: -30; top: 18 }
            placeholderText: page.t("增益（dB）")
        }
        onAccepted: if (gainNumber.acceptableInput) page.controller.editSelection("gain", Number(gainNumber.text))
    }
    FileDialog {
        id: audioPicker
        title: page.t("导入录音")
        nameFilters: [page.t("音频文件") + " (*.wav *.flac *.aiff *.aif *.mp3 *.ogg)"]
        fileMode: FileDialog.OpenFiles
        onAccepted: page.controller.importAudio(page.importRole, selectedFiles)
    }
    FileDialog {
        id: scorePicker
        title: page.t("导入参考 MIDI / 歌姬工程")
        nameFilters: [page.t("参考谱") + " (*.mid *.midi *.svp *.ustx *.vpr *.vsqx *.acep)"]
        onAccepted: page.controller.importScore(selectedFile)
    }
    FileDialog {
        id: projectOpen
        title: page.t("打开修音工程")
        nameFilters: ["VWA (*.vwachorus)"]
        onAccepted: {
            if (page.controller.dirty) {
                replaceProject.file = selectedFile
                replaceProject.open()
            } else page.controller.openProject(selectedFile, false)
        }
    }
    UiDialog {
        id: replaceProject
        property url file
        parent: Overlay.overlay; anchors.centerIn: parent
        theme: page.theme; modal: true
        title: page.t("打开新的修音工程？")
        standardButtons: Dialog.Yes | Dialog.Cancel
        contentItem: Small { text: page.t("当前工程还有未保存的改动。") }
        onAccepted: page.controller.openProject(file, true)
    }
    FileDialog {
        id: projectSave
        fileMode: FileDialog.SaveFile
        title: page.t("保存修音工程")
        defaultSuffix: "vwachorus"
        nameFilters: ["VWA (*.vwachorus)"]
        onAccepted: page.controller.saveProject(selectedFile)
    }
    FolderDialog {
        id: exportFolder
        title: page.t("选择修后分轨的保存目录")
        onAccepted: page.controller.exportStudioStems(selectedFolder, page.exportAll)
    }
}
