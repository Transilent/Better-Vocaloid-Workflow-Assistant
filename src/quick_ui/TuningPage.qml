import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Rectangle {
    id: page
    objectName: "tuningPage"
    required property QtObject theme
    required property QtObject controller
    property QtObject keyboard: null
    function shortcut(action, fallback) { return keyboard ? keyboard.shortcutKeys[action] : fallback }
    readonly property QtObject studio: controller.studio
    readonly property var view: controller.view
    readonly property var tracks: controller.tracks
    readonly property var note: view.selectedNote || ({})
    readonly property bool hasProject: !!view.source
    readonly property bool marked: view.end > view.start
    readonly property var songFiles: {
        const files = []
        for (const group of studio.songs.files || [])
            for (const file of group.files || []) files.push(file)
        return files
    }
    readonly property var projectFiles: songFiles.filter(row => /\.(svp|ustx|vpr|vsqx|acep)$/i.test(row.name))
    readonly property var vocal: songFiles.find(row => /^(lead|vocals)\.(wav|flac|mp3)$/i.test(row.name))
    readonly property int tab: studio.tuningTab
    property bool tracksExpanded: true
    property real trackHeight: 106
    property int laneChannel: 0
    property string laneTool: "note"
    readonly property bool canDrawExpression: hasProject && ["svp", "ustx"].includes(String(view.format || "").toLowerCase())
    property bool searchOpen: false
    property var issues: []
    property bool referenceMode: view.expressionMode === "reference"
    color: theme.pageBackground ?? theme.bgBase
    clip: true
    Component.onCompleted: controller.activateStudio()

    function t(value) { return controller.text(value) }
    function fileName(path) { return String(path || "").replace(/\\/g, "/").split("/").pop() }
    function tool(mode) {
        laneTool = mode
        if (mode === "note") controller.setNoteTool(true)
        else if (laneChannel === 0) controller.setPitchTool(mode)
        roll.forceActiveFocus()
    }
    function search() {
        searchOpen = true
        lyricSearch.forceActiveFocus()
        lyricSearch.selectAll()
    }
    function closeSearch() {
        searchOpen = false
        roll.forceActiveFocus()
    }
    function focusNote(row) {
        if (!row || !row.id) return
        controller.selectMatch(row.trackId, row.id)
        roll.revealPitch(row.pitch, row.trackId, row.id)
    }
    function exportProject() {
        destination.nameFilters = [view.projectSuffix.toUpperCase() + " (*." + view.projectSuffix + ")"]
        destination.selectedFile = controller.suggestedProjectExport()
        destination.open()
    }

    component Button: UiButton { theme: page.theme; font.pixelSize: 13 }
    component Tool: Button { quiet: true; implicitHeight: 29; topPadding: 0; bottomPadding: 0 }
    component Caption: Label {
        color: page.theme.muted; font.pixelSize: 12
        elide: Text.ElideRight; textFormat: Text.PlainText
    }
    component Section: UiInspectorSection { theme: page.theme; Layout.fillWidth: true }
    component Field: UiTextField { theme: page.theme; Layout.fillWidth: true }

    Shortcut { sequences: page.shortcut("tuning_open", ["Ctrl+O"]); enabled: page.visible && page.tab === 0; onActivated: projectPicker.open() }
    Shortcut { sequences: page.shortcut("tuning_export", ["Ctrl+E"]); enabled: page.visible && page.tab === 0 && page.hasProject && !page.view.busy; onActivated: page.exportProject() }
    Shortcut { sequences: page.shortcut("tuning_lyrics", ["Ctrl+L"]); enabled: page.visible && page.tab === 0 && page.hasProject; onActivated: lyrics.open() }
    Shortcut { sequences: page.shortcut("tuning_find", ["Ctrl+F"]); enabled: page.visible && page.tab === 0 && page.hasProject; onActivated: page.search() }
    Shortcut { sequence: "Escape"; enabled: page.visible && page.tab === 0 && page.searchOpen; onActivated: page.closeSearch() }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 44
            color: page.theme.bgSurface
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 12; anchors.rightMargin: 12
                spacing: 8
                UiSegmentedControl {
                    objectName: "tuningTabs"
                    theme: page.theme
                    labels: [page.t("工程调音"), page.t("风格工坊")]
                    currentIndex: page.tab
                    onActivated: index => page.studio.setTuningTab(index)
                }
                Button {
                    objectName: "tuningOpenProject"
                    visible: page.tab === 0
                    Layout.preferredWidth: Math.min(implicitWidth, page.width > 840 ? 210 : 157)
                    leadingGlyph: "file"; trailingGlyph: page.hasProject ? "chevron_down" : ""
                    text: page.hasProject ? page.fileName(page.view.source) : page.t("打开歌姬工程…")
                    ToolTip.visible: hovered; ToolTip.text: page.view.source || text
                    onClicked: page.hasProject || page.projectFiles.length ? projects.open() : projectPicker.open()
                    UiMenu {
                        id: projects
                        theme: page.theme
                        y: parent.height + 4
                        Repeater {
                            model: page.projectFiles
                            delegate: MenuItem {
                                required property var modelData
                                text: modelData.name
                                onTriggered: page.controller.chooseProject(modelData.url)
                            }
                        }
                        MenuItem { text: page.t("打开本地工程文件…"); onTriggered: projectPicker.open() }
                    }
                }
                UiBadge {
                    theme: page.theme
                    visible: page.tab === 0 && page.hasProject && page.width > 870
                    text: page.view.trackReadOnlyReason ? page.t("部分只读") : (page.view.projectFormat || "").split(" · ")[0]
                }
                Button {
                    objectName: "tuningReference"
                    visible: page.tab === 0
                    Layout.preferredWidth: Math.min(implicitWidth, page.width > 840 ? 190 : 130)
                    leadingGlyph: page.controller.studioReference ? "music_note" : "plus"
                    text: page.controller.studioReference ? page.fileName(page.controller.studioReference) : page.t("参考原唱")
                    enabled: page.hasProject && !page.view.busy
                    onClicked: references.open()
                    UiMenu {
                        id: references
                        theme: page.theme; y: parent.height + 4
                        MenuItem { text: page.t("选择参考原唱…"); onTriggered: referencePicker.open() }
                        MenuItem {
                            text: page.t("使用准备好的主唱干声")
                            enabled: !!page.vocal
                            onTriggered: page.controller.setStudioReference(page.vocal.url)
                        }
                        MenuItem {
                            text: page.t("移除参考原唱")
                            enabled: !!page.controller.studioReference
                            onTriggered: page.controller.setStudioReference("")
                        }
                    }
                }
                Item { Layout.fillWidth: true }
                Button {
                    visible: page.tab === 0
                    enabled: page.hasProject && !page.view.busy
                    leadingGlyph: "external"
                    text: page.t("在外部打开")
                    onClicked: page.controller.openInEditor()
                }
                Button {
                    objectName: "tuningExport"
                    visible: page.tab === 0
                    enabled: page.hasProject && !page.view.busy
                    primary: true
                    text: page.t("导出歌姬工程")
                    onClicked: page.exportProject()
                }
                Button {
                    visible: page.tab === 1
                    enabled: !!workshopLoader.item
                    text: page.t("导入 .vwastyle")
                    leadingGlyph: "folder"
                    onClicked: workshopLoader.item.importStyle()
                }
                Button {
                    visible: page.tab === 1
                    enabled: !!workshopLoader.item
                    text: page.t("新建风格")
                    leadingGlyph: "plus"
                    onClicked: workshopLoader.item.newStyle()
                }
            }
            UiDivider { theme: page.theme; anchors.bottom: parent.bottom; anchors.left: parent.left; anchors.right: parent.right }
        }

        RowLayout {
            visible: page.tab === 0 && page.controller.externalChange
            Layout.fillWidth: true; Layout.margins: 8
            Caption { Layout.fillWidth: true; text: page.t("检测到外部软件已保存改动") }
            Button { text: page.t("刷新同步"); onClicked: page.controller.syncExternal() }
        }

        RowLayout {
            id: editing
            visible: page.tab === 0
            Layout.fillWidth: true; Layout.fillHeight: true; spacing: 0
            ColumnLayout {
                Layout.fillWidth: true; Layout.fillHeight: true; spacing: 0
                Rectangle {
                    id: trackArea
                    objectName: "tuningTrackArrangement"
                    Layout.fillWidth: true
                    Layout.preferredHeight: page.tracksExpanded && page.hasProject ? page.trackHeight : 32
                    color: page.theme.bgSurface
                    clip: true
                    RowLayout {
                        id: trackHeader
                        anchors.top: parent.top; anchors.left: parent.left; anchors.right: parent.right
                        anchors.leftMargin: 9; anchors.rightMargin: 5
                        height: 29
                        Caption {
                            text: page.t("演唱轨")
                            font.weight: Font.DemiBold
                        }
                        Flickable {
                            visible: !page.tracksExpanded
                            Layout.fillWidth: true; Layout.fillHeight: true
                            contentWidth: tags.implicitWidth
                            clip: true
                            Row {
                                id: tags
                                spacing: 4
                                Repeater {
                                    model: page.tracks
                                    delegate: Tool {
                                        required property var modelData
                                        selected: modelData.id === page.view.activeTrack
                                        text: modelData.name
                                        onClicked: page.controller.focusTrack(modelData.id)
                                    }
                                }
                            }
                        }
                        Item { Layout.fillWidth: true; visible: page.tracksExpanded }
                        Tool {
                            objectName: "toggleTuningTracks"
                            text: page.tracksExpanded ? page.t("折叠轨道") : page.t("展开轨道")
                            disclosure: page.tracksExpanded ? 1 : 0
                            enabled: page.hasProject
                            onClicked: page.tracksExpanded = !page.tracksExpanded
                        }
                    }
                    ListView {
                        anchors.top: trackHeader.bottom; anchors.left: parent.left
                        anchors.right: parent.right; anchors.bottom: resizeTracks.top
                        visible: page.tracksExpanded && page.hasProject
                        model: page.tracks
                        clip: true
                        ScrollBar.vertical: ScrollBar {}
                        delegate: RowLayout {
                            required property var modelData
                            required property int index
                            width: trackArea.width; height: 34; spacing: 3
                            UiCheckBox {
                                theme: page.theme
                                Layout.preferredWidth: 30
                                enabled: modelData.editable && !page.view.busy
                                checked: (page.view.selectedTracks || []).includes(modelData.id)
                                Accessible.name: page.t("参与调音") + " · " + modelData.name
                                onToggled: page.controller.toggleTrack(modelData.id)
                            }
                            Tool {
                                Layout.preferredWidth: 125
                                leftAligned: true
                                selected: modelData.id === page.view.activeTrack
                                text: modelData.name
                                onClicked: page.controller.focusTrack(modelData.id)
                            }
                            UiBadge { theme: page.theme; text: String(modelData.noteCount) }
                            UiIcon {
                                Layout.preferredWidth: 14; Layout.preferredHeight: 14
                                visible: !modelData.editable || !!modelData.reason
                                glyph: "lock"; tint: page.theme.muted
                            }
                            Canvas {
                                Layout.fillWidth: true; Layout.fillHeight: true
                                readonly property var points: page.controller.trackOverview[modelData.id] || []
                                readonly property color tone: index === 0 ? page.theme.accent : index === 1 ? page.theme.harmony : roll.trackColor(index)
                                onPointsChanged: requestPaint()
                                onToneChanged: requestPaint()
                                onWidthChanged: requestPaint()
                                onHeightChanged: requestPaint()
                                onPaint: {
                                    const ctx = getContext("2d")
                                    ctx.clearRect(0, 0, width, height)
                                    ctx.fillStyle = tone
                                    for (const point of points)
                                        ctx.fillRect(point[0] * width, 6 + (1 - point[2]) * (height - 15),
                                                     Math.max(2, point[1] * width), 3)
                                }
                                TapHandler { onTapped: page.controller.focusTrack(modelData.id) }
                            }
                        }
                    }
                    Rectangle {
                        id: resizeTracks
                        visible: page.tracksExpanded && page.hasProject
                        anchors.bottom: parent.bottom; width: parent.width; height: 5
                        color: page.theme.lineSubtle
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.SplitVCursor
                            property real startY
                            property real startHeight
                            onPressed: mouse => {
                                startY = mapToItem(page, mouse.x, mouse.y).y
                                startHeight = page.trackHeight
                            }
                            onPositionChanged: mouse => {
                                if (pressed) page.trackHeight = Math.max(63, Math.min(350,
                                    startHeight + mapToItem(page, mouse.x, mouse.y).y - startY))
                            }
                        }
                    }
                }

                Rectangle {
                    objectName: "tuningToolbar"
                    Layout.fillWidth: true; Layout.preferredHeight: 36
                    color: page.theme.bgSurface
                    RowLayout {
                        anchors.fill: parent; anchors.leftMargin: 5; anchors.rightMargin: 5; spacing: 1
                        Tool { text: page.t("指针") + " " + page.shortcut("tuning_select", ["V"])[0]; selected: page.view.noteTool; onClicked: page.tool("note") }
                        Tool { text: page.t("画笔") + " " + page.shortcut("tuning_draw", ["B"])[0]; selected: page.laneChannel ? page.laneTool === "draw" : page.view.pitchTool === "draw"; enabled: !page.view.busy && (page.laneChannel ? page.canDrawExpression : page.hasProject && !page.view.pitchEditReason); onClicked: page.tool("draw") }
                        Tool { text: page.t("橡皮") + " " + page.shortcut("tuning_erase", ["E"])[0]; selected: page.laneChannel ? page.laneTool === "erase" : page.view.pitchTool === "erase"; enabled: !page.view.busy && (page.laneChannel ? page.canDrawExpression : page.hasProject && !page.view.pitchEditReason); onClicked: page.tool("erase") }
                        UiDivider { theme: page.theme; vertical: true; Layout.preferredHeight: 18; Layout.leftMargin: 4; Layout.rightMargin: 4 }
                        Tool {
                            text: page.t("吸附"); trailingGlyph: "chevron_down"; selected: page.view.snapEnabled
                            enabled: page.hasProject
                            onClicked: grid.open()
                            UiMenu {
                                id: grid; theme: page.theme; y: parent.height + 4
                                Repeater {
                                    model: [4, 8, 16, 0]
                                    delegate: MenuItem {
                                        required property int modelData
                                        text: modelData ? "1/" + modelData : page.t("关闭吸附")
                                        checkable: true
                                        checked: modelData ? page.view.snapEnabled && page.view.beatDivision === modelData : !page.view.snapEnabled
                                        onTriggered: {
                                            page.controller.setSnapEnabled(modelData > 0)
                                            if (modelData) page.controller.setBeatDivision(modelData)
                                        }
                                    }
                                }
                            }
                        }
                        Tool {
                            objectName: "tuningParameterToggle"
                            text: page.t("参数轨"); selected: page.view.parameterOpen
                            enabled: page.hasProject
                            onClicked: page.controller.setParameterOpen(!page.view.parameterOpen)
                        }
                        Tool { text: page.t("贴词"); enabled: page.hasProject && !page.view.busy; onClicked: lyrics.open() }
                        Tool { leadingGlyph: "search"; text: ""; Accessible.name: page.t("搜词"); enabled: page.hasProject; onClicked: page.search() }
                        Item { Layout.fillWidth: true }
                        Tool {
                            text: page.t("检查")
                            onClicked: { page.issues = page.controller.editingIssues().rows || []; checks.open() }
                            Popup {
                                id: checks
                                padding: 10
                                background: UiCard { theme: page.theme }
                                width: 290
                                x: parent.width - width; y: parent.height + 4
                                contentItem: ColumnLayout {
                                    Caption {
                                        Layout.fillWidth: true
                                        text: !page.issues.length ? page.t("当前轨道没有发现问题。") : page.t("点击问题可定位到音符。")
                                    }
                                    ListView {
                                        Layout.fillWidth: true; Layout.preferredHeight: Math.min(230, contentHeight)
                                        model: page.issues; clip: true
                                        delegate: Tool {
                                            required property var modelData
                                            width: ListView.view.width; leftAligned: true
                                            text: (modelData.lyric || "") + " · " + modelData.reason
                                            onClicked: { page.focusNote(modelData); checks.close() }
                                        }
                                    }
                                }
                            }
                        }
                        UiBadge {
                            theme: page.theme
                            readonly property int count: page.controller.issueCount
                            visible: count > 0; text: String(count)
                        }
                    }
                }
                Item {
                    Layout.fillWidth: true; Layout.fillHeight: true
                    TuningTimeline {
                        id: roll
                        anchors.fill: parent
                        theme: page.theme
                        controller: page.controller
                        view: page.view
                        tracks: page.tracks
                        notes: page.controller.notes
                        regions: page.controller.regions.filter(row => row.enabled)
                        showPlayhead: false
                        enableAudioTransport: false
                        compact: width < 640
                        inspectionTime: parameters.visible && page.laneChannel === 0 ? parameters.inspectionTime : NaN
                    }
                    UiEmptyState {
                        anchors.centerIn: parent; width: Math.min(360, parent.width - 20)
                        visible: !page.hasProject
                        theme: page.theme
                        glyph: "nav_tuning"
                        title: page.t("打开歌姬工程")
                        detail: page.t("选择本地工程，或从当前歌曲挑一个工程继续编辑。")
                        actionText: ""
                    }
                    Rectangle {
                        visible: page.searchOpen
                        anchors.right: parent.right; anchors.top: parent.top
                        anchors.margins: 12
                        width: 265; height: 42; radius: 8; z: 10
                        color: page.theme.bgSurface
                        border.color: page.theme.line
                        RowLayout {
                            anchors.fill: parent; anchors.margins: 4
                            Field {
                                id: lyricSearch
                                objectName: "tuningLyricSearch"
                                leadingGlyph: "search"
                                placeholderText: page.t("输入歌词，回车查找下一处")
                                text: page.view.query || ""
                                onTextEdited: page.controller.setQuery(text)
                                onAccepted: page.controller.stepLyricMatch(1)
                                Keys.onEscapePressed: event => { page.closeSearch(); event.accepted = true }
                            }
                            Tool { text: ""; leadingGlyph: "close"; Accessible.name: page.t("关闭搜词"); onClicked: page.closeSearch() }
                        }
                    }
                }
                ColumnLayout {
                    visible: page.view.parameterOpen && page.hasProject
                    Layout.fillWidth: true; spacing: 0
                    UiSegmentedControl {
                        theme: page.theme; Layout.leftMargin: 8; Layout.topMargin: 3
                        labels: [page.t("音高"), page.t("力度"), page.t("张力"), page.t("气声")]
                        currentIndex: page.laneChannel
                        onActivated: index => page.laneChannel = index
                    }
                    TuningParameterLane {
                        id: parameters
                        visible: page.laneChannel === 0
                        Layout.fillWidth: true
                        theme: page.theme; controller: page.controller; roll: roll; view: page.view
                        studioMode: true
                    }
                    Canvas {
                        id: expressionLane
                        objectName: "tuningExpressionLane"
                        visible: page.laneChannel !== 0
                        Layout.fillWidth: true; Layout.preferredHeight: 106
                        readonly property string channel: ["", "loudness", "tension", "breathiness"][page.laneChannel]
                        readonly property var curves: page.controller.studioExpression[channel] || []
                        property var samples: []
                        function capture(x, y) {
                            const at = roll.timeForPlotX(x)
                            const value = Math.max(-1, Math.min(1, (.5 - y / height) / .42))
                            if (samples.length >= 510)
                                samples = samples.filter((point, index) => index % 2 === 0)
                            samples = samples.concat([[at, value]])
                            requestPaint()
                        }
                        MouseArea {
                            x: roll.plotLeft; width: roll.plotWidth; height: parent.height
                            enabled: page.canDrawExpression && !page.view.busy
                                     && ["draw", "erase"].includes(page.laneTool)
                            cursorShape: Qt.CrossCursor
                            onPressed: mouse => { expressionLane.samples = []; expressionLane.capture(mouse.x, mouse.y) }
                            onPositionChanged: mouse => {
                                if (pressed) expressionLane.capture(mouse.x, mouse.y)
                            }
                            onReleased: mouse => {
                                expressionLane.capture(mouse.x, mouse.y)
                                page.controller.paintExpression(expressionLane.channel, page.laneTool, expressionLane.samples)
                                expressionLane.samples = []
                                expressionLane.requestPaint()
                            }
                            onCanceled: { expressionLane.samples = []; expressionLane.requestPaint() }
                        }
                        readonly property real viewportStart: roll.visibleStart
                        readonly property real viewportSpan: roll.visibleSpan
                        onCurvesChanged: requestPaint()
                        onViewportStartChanged: requestPaint()
                        onViewportSpanChanged: requestPaint()
                        onWidthChanged: requestPaint()
                        onVisibleChanged: requestPaint()
                        onPaint: {
                            const ctx = getContext("2d")
                            ctx.clearRect(0, 0, width, height)
                            ctx.fillStyle = page.theme.bgSurface
                            ctx.fillRect(0, 0, width, height)
                            ctx.strokeStyle = page.theme.line
                            ctx.beginPath(); ctx.moveTo(roll.plotLeft, height / 2); ctx.lineTo(width, height / 2); ctx.stroke()
                            ctx.save()
                            ctx.beginPath(); ctx.rect(roll.plotLeft, 0, roll.plotWidth, height); ctx.clip()
                            for (const curve of curves)
                                roll.paintPitchCurve(ctx, curve.length, i => Qt.point(roll.xForTime(curve[i][0]),
                                    height * (.5 - .42 * curve[i][1])), page.theme.accent, 1.7, [])
                            if (samples.length && page.laneTool === "draw")
                                roll.paintPitchCurve(ctx, samples.length, i => Qt.point(roll.xForTime(samples[i][0]),
                                    height * (.5 - .42 * samples[i][1])), page.theme.manualCurve || page.theme.accent, 2, [])
                            ctx.restore()
                        }
                    }
                }
            }
            UiDivider { theme: page.theme; vertical: true; Layout.fillHeight: true }
            ScrollView {
                id: inspector
                objectName: "tuningInspectorPanel"
                Layout.preferredWidth: page.width < 740 ? 220 : 276
                Layout.minimumWidth: Layout.preferredWidth; Layout.maximumWidth: Layout.preferredWidth
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                background: Rectangle { color: page.theme.bgSurface }
                ColumnLayout {
                    width: inspector.availableWidth
                    spacing: 4
                    Section {
                        objectName: "tuningNoteInspector"
                        visible: !!page.note.id
                        title: page.t("音符属性")
                        Button {
                            Layout.fillWidth: true
                            quiet: true; leadingGlyph: "arrow_left"
                            text: page.t("返回整体调音")
                            onClicked: roll.clearSelection()
                        }
                        Caption {
                            Layout.fillWidth: true
                            text: page.t("音高") + " " + page.note.pitch + " · " + Number(page.note.start).toFixed(2) + "–" + Number(page.note.end).toFixed(2) + " s"
                        }
                        Field {
                            objectName: "tuningInspectorLyric"
                            enabled: !page.view.busy && !page.note.lyricReason
                            placeholderText: page.t("歌词")
                            text: page.note.lyric || ""
                            onEditingFinished: if (text !== page.note.lyric) page.controller.editNoteLyric(page.note.id, text)
                        }
                        Field {
                            objectName: "tuningInspectorPronunciation"
                            visible: !!page.note.pronunciationEditable
                            enabled: !page.view.busy
                            placeholderText: page.t("发音（留空使用默认发音）")
                            text: page.note.pronunciation || ""
                            onEditingFinished: {
                                if (text !== page.note.pronunciation)
                                    page.controller.editNotePronunciation(page.note.id, text)
                            }
                        }
                        Caption {
                            Layout.fillWidth: true; visible: !page.note.pronunciationEditable
                            text: page.t("发音只读") + (page.note.pronunciation ? " · " + page.note.pronunciation : "")
                        }
                        Repeater {
                            model: page.note.details || []
                            delegate: UiSlider {
                                required property var modelData
                                Layout.fillWidth: true
                                theme: page.theme; compact: true
                                fieldLabel: page.t(modelData.label)
                                from: modelData.minimum; to: modelData.maximum
                                value: modelData.value; resetValue: modelData.value
                                stepSize: modelData.decimals ? .1 : 1
                                valueText: value.toFixed(modelData.decimals) + modelData.unit
                                onMoved: page.controller.editNoteDetail(page.note.id, modelData.key, value)
                            }
                        }
                        Button {
                            Layout.fillWidth: true
                            enabled: !page.view.busy && !page.note.drawReason && Number(page.view.pitchStrokeCount) > 0
                            text: page.t("恢复此音符原始曲线")
                            onClicked: page.controller.restoreNoteCurve(page.note.id)
                        }
                    }
                    Section {
                        visible: !page.note.id
                        title: page.t("应用调音")
                        UiSegmentedControl {
                            theme: page.theme; Layout.fillWidth: true
                            enabled: page.hasProject && !page.view.busy
                            labels: [page.t("参考模仿"), page.t("唱腔风格")]
                            currentIndex: page.referenceMode ? 0 : 1
                            onActivated: index => page.controller.setStudioMode(index === 0)
                        }
                        Button {
                            visible: page.referenceMode && !page.controller.studioReference
                            Layout.fillWidth: true
                            text: page.t("点此载入参考原唱")
                            onClicked: referencePicker.open()
                        }
                        UiComboBox {
                            theme: page.theme; Layout.fillWidth: true
                            visible: !page.referenceMode
                            enabled: page.hasProject && !page.view.busy
                            textRole: "label"; valueRole: "id"
                            model: page.controller.styles.concat(page.controller.studioStyles)
                            currentIndex: Math.max(0, model.findIndex(row => row.id === page.controller.studioStyle))
                            onActivated: page.controller.applyStudioStyle(currentValue)
                        }
                        Button {
                            visible: !page.referenceMode
                            Layout.fillWidth: true
                            quiet: true; trailingGlyph: "arrow_right"
                            text: page.t("去风格工坊微调")
                            onClicked: page.studio.setTuningTab(1)
                        }
                        Repeater {
                            model: [{key:"strength", label:"总体强度", reset:.6}, {key:"loudness", label:"动态力度", reset:.6},
                                    {key:"tension", label:"张力", reset:1}, {key:"breathiness", label:"气声", reset:1}]
                            delegate: UiSlider {
                                required property var modelData
                                Layout.fillWidth: true
                                theme: page.theme
                                enabled: page.hasProject && !page.view.busy
                                fieldLabel: page.t(modelData.label)
                                from: 0; to: 1; stepSize: .01; resetValue: modelData.reset
                                value: page.controller.studioAmounts[modelData.key]
                                valueText: Math.round(value * 100) + "%"
                                onMoved: page.controller.setStudioAmount(modelData.key, value)
                            }
                        }
                    }
                    Section {
                        visible: !page.note.id && page.hasProject
                        title: page.t("局部片段") + " (" + page.controller.regions.length + ")"
                        expanded: false
                        Button {
                            Layout.fillWidth: true; enabled: page.marked && !page.view.busy
                            leadingGlyph: "plus"; quiet: true
                            text: page.t("把当前选区设为局部片段")
                            onClicked: page.controller.addRegion()
                        }
                        Repeater {
                            model: page.controller.regions
                            delegate: RowLayout {
                                required property var modelData
                                Layout.fillWidth: true
                                UiCheckBox {
                                    theme: page.theme; checked: modelData.enabled
                                    Accessible.name: page.t("启用片段")
                                    onToggled: page.controller.enableRegion(modelData.id, checked)
                                }
                                Tool { Layout.fillWidth: true; text: Number(modelData.start).toFixed(1) + " s · " + modelData.trackName; onClicked: page.controller.editRegion(modelData.id) }
                                Tool { leadingGlyph: "close"; text: ""; Accessible.name: page.t("移除片段"); onClicked: page.controller.removeRegion(modelData.id) }
                            }
                        }
                    }
                    Button {
                        visible: !page.note.id
                        Layout.fillWidth: true; Layout.margins: 10
                        enabled: page.hasProject && page.controller.notes.length > 0 && !page.view.busy
                        trailingGlyph: "arrow_right"
                        text: page.t("提取为新风格")
                        onClicked: page.openExtractedStyle()
                    }
                    Caption {
                        Layout.fillWidth: true; Layout.leftMargin: 10; Layout.rightMargin: 10
                        visible: !!page.controller.studioNotice
                        text: page.controller.studioNotice
                        elide: Text.ElideNone; wrapMode: Text.Wrap
                    }
                }
            }
        }
        Loader {
            id: workshopLoader
            Layout.fillWidth: true; Layout.fillHeight: true
            visible: page.tab === 1
            active: page.tab === 1
            sourceComponent: StyleWorkshop { theme: page.theme; controller: page.controller.styleBoard }
        }
    }

    function openExtractedStyle() {
        studio.setTuningTab(1)
        controller.styleBoard.addBoardSelection()
    }
    Shortcut { sequences: page.shortcut("tuning_select", ["V", "1"]); enabled: roll.activeFocus; onActivated: page.tool("note") }
    Shortcut { sequences: page.shortcut("tuning_draw", ["B", "2"]); enabled: roll.activeFocus; onActivated: page.tool("draw") }
    Shortcut { sequences: page.shortcut("tuning_erase", ["E", "3"]); enabled: roll.activeFocus; onActivated: page.tool("erase") }
    Shortcut { sequences: page.shortcut("tuning_undo", ["Ctrl+Z"]); enabled: roll.activeFocus && page.view.canUndoRegions; onActivated: page.controller.undoRegions() }
    Shortcut { sequences: page.shortcut("tuning_redo", ["Ctrl+Y", "Ctrl+Shift+Z"]); enabled: roll.activeFocus && page.view.canRedoRegions; onActivated: page.controller.redoRegions() }
    Shortcut { sequences: page.shortcut("tuning_delete", ["Delete"]); enabled: roll.activeFocus && !!page.view.selectedRegion; onActivated: page.controller.removeSelectedRegion() }
    Shortcut { sequences: page.shortcut("tuning_parameters", ["P"]); enabled: roll.activeFocus; onActivated: page.controller.setParameterOpen(!page.view.parameterOpen) }
    FileDialog {
        id: projectPicker
        title: page.t("打开歌姬工程")
        nameFilters: [page.t("歌姬工程") + " (*.svp *.ustx *.vpr *.vsqx *.acep)"]
        onAccepted: page.controller.chooseProject(selectedFile)
    }
    FileDialog {
        id: referencePicker
        title: page.t("选择参考原唱")
        nameFilters: [page.t("音频") + " (*.wav *.mp3 *.flac)"]
        onAccepted: page.controller.setStudioReference(selectedFile)
    }
    FileDialog {
        id: destination
        fileMode: FileDialog.SaveFile
        title: page.t("导出歌姬工程")
        onAccepted: page.controller.exportStudioProject(selectedFile)
    }
    TuningLyricBatchDialog {
        id: lyrics
        theme: page.theme; controller: page.controller
        sourceKey: page.view.sha256 || ""
        onNoteRequested: row => page.focusNote(row)
    }
}
