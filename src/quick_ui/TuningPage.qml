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
    function shortcut(action, fallback) { return keyboard?.shortcutKeys[action] || fallback }
    readonly property QtObject studio: controller.studio
    readonly property var view: controller.view
    readonly property var tracks: controller.tracks
    readonly property var editStatus: controller.editStatus
    readonly property var selection: controller.selection
    property var inspectorSelection: ({note: ({}), region: ({}), brush: ({})})
    readonly property var note: inspectorSelection.note
    readonly property var regionInfo: inspectorSelection.region
    onSelectionChanged: Qt.callLater(updateInspectorSelection)
    function updateInspectorSelection() { inspectorSelection = controller.inspectorSelection() }
    readonly property bool hasProject: !!view.source
    readonly property bool marked: selection.end > selection.start
    readonly property var songFiles: {
        const files = []
        for (const group of studio.songs.files || [])
            for (const file of group.files || []) files.push(file)
        return files
    }
    readonly property var projectFiles: songFiles.filter(row => /\.(svp|ustx|vpr|vprx|vsqx|acep|ufdata)$/i.test(row.name))
    readonly property var vocal: songFiles.find(row => /^(lead|vocals)\.(wav|flac|mp3)$/i.test(row.name))
    readonly property int tab: studio.tuningTab
    property bool tracksExpanded: true
    property real trackHeight: 106
    property int laneChannel: 0
    property string laneTool: "note"
    readonly property bool canDrawExpression: hasProject && ["svp", "ustx"].includes(String(view.format || "").toLowerCase())
    property bool searchOpen: false
    property var issues: []
    property bool issuesTruncated: false
    readonly property var draftReview: editStatus.draftReview || ({})
    function showDraftReview() {
        if (visible && tab === 0 && draftReview.notes !== undefined && !draftDialog.opened)
            draftDialog.open()
    }
    onDraftReviewChanged: Qt.callLater(showDraftReview)
    onVisibleChanged: { if (!visible && lyrics) lyrics.close(); Qt.callLater(showDraftReview) }
    onTabChanged: { if (tab !== 0 && lyrics) lyrics.close(); Qt.callLater(showDraftReview) }
    readonly property string studioModeKey: controller.studioModeKey || "preserve"
    property bool referenceMode: studioModeKey === "reference"
    readonly property string referenceReason: controller.studioReferenceReason
    readonly property bool preserveMode: studioModeKey === "preserve"
    readonly property bool styleMode: studioModeKey === "style"
    readonly property var styleChoices: controller.styles.concat(controller.studioStyles)
    readonly property var brush: regionInfo.id ? inspectorSelection.brush : view.styleBrush
    readonly property bool hasBrush: controller.studioStyle !== "none" || (brush.technique || "none") !== "none"
    readonly property var styleTargets: (view.selectedTracks || []).length ? view.selectedTracks : [view.activeTrack]
    readonly property bool hasTargetRegions: controller.regions.some(row => styleTargets.includes(row.trackId))
    readonly property int selectedTrackCount: (view.selectedTracks || []).length
    color: theme.pageBackground ?? theme.bgBase
    clip: true
    Component.onCompleted: {
        controller.activateStudio()
        updateInspectorSelection()
    }

    function t(value) { return controller.text(value) }
    function withKey(label, action, fallback) {
        const keys = shortcut(action, fallback)
        return keys.length ? t(label) + " (" + keys.join(" / ") + ")" : t(label)
    }
    function zoom(factor) {
        roll.zoomAt(factor, roll.visibleStart + roll.visibleSpan / 2)
    }
    function showIssues() {
        const result = controller.editingIssues()
        issues = result.rows || []
        issuesTruncated = !!result.truncated
        checks.open()
    }
    function fileName(path) { return String(path || "").replace(/\\/g, "/").split("/").pop() }
    function tool(mode) {
        laneTool = mode
        if (mode === "note") controller.setNoteTool(true)
        else if (mode === "style") controller.setPitchTool("style")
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

    component Button: UiButton { theme: page.theme; font.pixelSize: 13; explainTruncation: true }
    component Tool: Button { quiet: true; implicitHeight: 29; topPadding: 0; bottomPadding: 0 }
    component Caption: Label {
        color: page.theme.muted; font.pixelSize: 12
        elide: Text.ElideRight; textFormat: Text.PlainText
    }
    component Section: UiInspectorSection { theme: page.theme; Layout.fillWidth: true }
    component Field: UiTextField { theme: page.theme; Layout.fillWidth: true }
    component TechniqueChoice: UiComboBox {
        property string regionId: ""
        theme: page.theme
        Layout.fillWidth: true
        enabled: page.hasProject && !page.view.busy
        fieldLabel: page.t("唱腔")
        textRole: "label"; valueRole: "id"
        model: page.controller.techniques
        currentIndex: model.findIndex(row => row.id === (page.brush.technique || "none"))
        onActivated: index => page.controller.setBrushValue(regionId, "technique", valueAt(index))
    }
    component TechniqueDetails: ColumnLayout {
        id: fields
        property bool regionEditor: false
        property string regionId: ""
        Layout.fillWidth: true
        spacing: 0
        visible: (page.brush.technique || "none") !== "none"
        UiSlider {
            objectName: fields.regionEditor ? "tuningRegionTechniqueStrength" : "tuningTechniqueStrength"
            Layout.fillWidth: true
            theme: page.theme; compact: true
            enabled: !page.view.busy
            fieldLabel: page.t("唱腔强度")
            from: 0; to: 1; stepSize: .01; resetValue: .6
            value: page.brush.technique_strength ?? .6
            valueText: Math.round(value * 100) + "%"
            onMoved: page.controller.setBrushValue(fields.regionId, "technique_strength", value)
        }
        UiCheckBox {
            objectName: fields.regionEditor ? "tuningRegionTechniquePitch" : "tuningTechniquePitch"
            theme: page.theme
            enabled: !page.view.busy
            text: page.t("唱腔音高")
            checked: !!page.brush.technique_pitch
            onToggled: page.controller.setBrushValue(fields.regionId, "technique_pitch", checked)
        }
    }

    Shortcut { sequences: page.shortcut("tuning_open", ["Ctrl+O"]); enabled: page.visible && page.tab === 0; onActivated: projectPicker.open() }
    Shortcut { sequences: page.shortcut("tuning_export", ["Ctrl+E"]); enabled: page.visible && page.tab === 0 && page.hasProject && !page.view.busy; onActivated: page.exportProject() }
    Shortcut { sequences: page.shortcut("tuning_lyrics", ["Ctrl+L"]); enabled: page.visible && page.tab === 0 && page.hasProject; onActivated: lyrics.open() }
    Shortcut { sequences: page.shortcut("tuning_find", ["Ctrl+F"]); enabled: page.visible && page.tab === 0 && page.hasProject; onActivated: page.search() }
    Shortcut { sequence: "Escape"; enabled: page.visible && page.tab === 0 && page.searchOpen && !lyrics.opened; onActivated: page.closeSearch() }
    Shortcut { sequence: "Escape"; enabled: page.visible && page.tab === 0 && lyrics.opened; onActivated: lyrics.close() }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 46
            color: page.theme.glassChrome
            Rectangle {
                visible: page.theme.glassEnabled
                anchors.fill: parent
                gradient: Gradient {
                    GradientStop { position: 0.0; color: page.theme.glassSheenTop }
                    GradientStop { position: 1.0; color: "transparent" }
                }
            }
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
                    objectName: "tuningPreparedStyle"
                    visible: page.tab === 0 && page.controller.preparedStyleProfile.available === true
                    enabled: !page.view.busy
                    Layout.preferredWidth: Math.min(implicitWidth, 155)
                    text: page.t("收藏原唱风格…")
                    onClicked: preparedStyleDialog.showProfile(page.controller.preparedStyleProfile)
                }
                Button {
                    objectName: "tuningOpenProject"
                    visible: page.tab === 0
                    Layout.preferredWidth: Math.min(implicitWidth, page.width > 840 ? 210 : 157)
                    leadingGlyph: "file"; trailingGlyph: page.hasProject ? "chevron_down" : ""
                    text: page.hasProject ? page.fileName(page.view.source) : page.t("打开虚拟歌手工程…")
                    helpText: page.view.source || page.withKey("打开虚拟歌手工程", "tuning_open", ["Ctrl+O"])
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
                    helpText: page.referenceReason || page.controller.studioReference || page.t("指定参考原唱，可分析唱腔并用在选区。")
                    leadingGlyph: page.controller.studioReference ? "music_note" : "plus"
                    text: page.controller.studioReference ? page.fileName(page.controller.studioReference) : page.t("参考原唱")
                    enabled: page.hasProject && !page.view.busy && (!page.referenceReason || !!page.controller.studioReference)
                    onClicked: references.open()
                    UiMenu {
                        id: references
                        theme: page.theme; y: parent.height + 4
                        MenuItem {
                            text: page.t("选择参考原唱…")
                            enabled: !page.referenceReason
                            onTriggered: referencePicker.open()
                        }
                        MenuItem {
                            text: page.t("使用准备好的主唱干声")
                            enabled: !!page.vocal && !page.referenceReason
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
                Tool {
                    objectName: "tuningAutoSaveStatus"
                    visible: page.tab === 0 && page.hasProject
                    enabled: !!page.view.canSaveDraftRevision
                    leadingGlyph: "save"
                    text: page.editStatus.draftDirty
                        ? page.t("未保存草稿")
                        : (page.editStatus.draftSavedAt
                            ? page.t("已自动保存 · {0}").replace("{0}", page.editStatus.draftSavedAt)
                            : page.t("自动保存已开启"))
                    helpText: page.t("编辑会自动防抖保存草稿；点击可立即保存当前进度。")
                    onClicked: page.controller.saveDraftRevision()
                }
                Tool {
                    visible: page.tab === 0
                    enabled: page.hasProject && !page.view.busy
                    glyph: "external"
                    text: page.t("在外部打开")
                    helpText: page.t("在外部打开")
                    onClicked: page.controller.openInEditor()
                }
                Tool {
                    objectName: "tuningOpenExportFolder"
                    visible: page.tab === 0 && !!page.controller.lastExportPath
                    glyph: "folder"
                    text: page.t("打开导出目录")
                    onClicked: page.controller.openLastExportFolder()
                }
                Button {
                    objectName: "tuningExport"
                    visible: page.tab === 0
                    enabled: page.hasProject && !page.view.busy
                    primary: true; leadingGlyph: "export_file"
                    text: page.t("导出虚拟歌手工程")
                    helpText: page.withKey("导出虚拟歌手工程", "tuning_export", ["Ctrl+E"])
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
        Rectangle {
            objectName: "tuningDraftConflictBanner"
            visible: page.tab === 0 && !!page.view.draftConflict
            Layout.fillWidth: true
            Layout.preferredHeight: visible ? conflictRow.implicitHeight + 14 : 0
            color: page.theme.bgRaised
            RowLayout {
                id: conflictRow
                anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12; spacing: 8
                UiStatusDot { theme: page.theme; state: "warning" }
                Caption {
                    Layout.fillWidth: true; color: page.theme.text; wrapMode: Text.Wrap
                    text: page.t("草稿与磁盘版本发生冲突：") + String(page.view.draftConflict || "")
                }
                Button {
                    text: page.t("载入磁盘最新草稿")
                    enabled: !!page.view.canReloadDraft
                    onClicked: page.controller.reloadLatestDraft()
                }
                Button {
                    primary: true
                    text: page.t("覆盖保存当前编辑")
                    enabled: !!page.view.canSaveDraftRevision
                    onClicked: page.controller.saveDraftRevision()
                }
            }
            UiDivider { theme: page.theme; anchors.bottom: parent.bottom; anchors.left: parent.left; anchors.right: parent.right }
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
                    color: page.theme.glassChrome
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
                        objectName: "tuningTrackSplitter"
                        visible: page.hasProject
                        anchors.bottom: parent.bottom; width: parent.width; height: 5
                        color: page.theme.lineSubtle
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.SplitVCursor
                            hoverEnabled: true
                            ToolTip.visible: containsMouse
                            ToolTip.delay: 500
                            ToolTip.text: page.t("拖动调整轨道区高度，双击折叠或展开。")
                            onDoubleClicked: page.tracksExpanded = !page.tracksExpanded
                            property real startY
                            property real startHeight
                            onPressed: mouse => {
                                startY = mapToItem(page, mouse.x, mouse.y).y
                                startHeight = page.trackHeight
                            }
                            onPositionChanged: mouse => {
                                if (pressed && page.tracksExpanded) page.trackHeight = Math.max(63, Math.min(350,
                                    startHeight + mapToItem(page, mouse.x, mouse.y).y - startY))
                            }
                        }
                    }
                }

                Rectangle {
                    objectName: "tuningToolbar"
                    Layout.fillWidth: true; Layout.preferredHeight: 38
                    color: page.theme.glassChrome
                    RowLayout {
                        anchors.fill: parent; anchors.leftMargin: 6; anchors.rightMargin: 6; spacing: 2
                        Tool {
                            glyph: "undo"; text: page.t("撤销")
                            helpText: page.withKey("撤销", "tuning_undo", ["Ctrl+Z"])
                            enabled: !!page.editStatus.canUndoRegions && !page.view.busy
                            onClicked: page.controller.undoRegions()
                        }
                        Tool {
                            glyph: "redo"; text: page.t("重做")
                            helpText: page.withKey("重做", "tuning_redo", ["Ctrl+Y", "Ctrl+Shift+Z"])
                            enabled: !!page.editStatus.canRedoRegions && !page.view.busy
                            onClicked: page.controller.redoRegions()
                        }
                        Tool { glyph: "zoom_out"; text: page.t("缩小视野"); enabled: page.hasProject; onClicked: page.zoom(1.25) }
                        Tool { glyph: "zoom_in"; text: page.t("放大视野"); enabled: page.hasProject; onClicked: page.zoom(.8) }
                        Tool {
                            glyph: "expand"; text: page.t("适配全曲"); enabled: page.hasProject
                            onClicked: page.controller.setViewport(roll.origin, roll.fullSpan)
                        }
                        Tool { objectName: "tuningNoteTool"; text: page.t("指针"); helpText: page.withKey("指针（点选/拖拽音符与改词）", "tuning_select", ["V"]); selected: page.view.noteTool; enabled: page.hasProject && !page.view.busy; onClicked: page.tool("note") }
                        Tool { objectName: "tuningStyleTool"; leadingGlyph: "sparkles"; text: page.t("框选风格"); helpText: page.t("在钢琴卷帘拖动时间段应用唱腔风格，同轨重叠自动按新风格覆盖。"); selected: !!page.view.styleTool && !page.view.noteTool && !page.view.pitchTool; enabled: page.hasProject && !page.view.busy; onClicked: page.tool("style") }
                        Tool { objectName: "tuningDrawTool"; glyph: "edit"; text: page.t("画笔"); helpText: page.withKey("画笔", "tuning_draw", ["B"]); selected: page.laneChannel ? page.laneTool === "draw" : page.view.pitchTool === "draw"; enabled: !page.view.busy && (page.laneChannel ? page.canDrawExpression : page.hasProject && !page.view.pitchEditReason); onClicked: page.tool("draw") }
                        Tool { objectName: "tuningEraseTool"; glyph: "eraser"; text: page.t("橡皮"); helpText: page.withKey("橡皮", "tuning_erase", ["E"]); selected: page.laneChannel ? page.laneTool === "erase" : page.view.pitchTool === "erase"; enabled: !page.view.busy && (page.laneChannel ? page.canDrawExpression : page.hasProject && !page.view.pitchEditReason); onClicked: page.tool("erase") }
                        Tool {
                            objectName: "tuningAutoApplyToggle"
                            visible: page.hasProject
                            text: page.t("拖选即应用")
                            helpText: page.t("开启后，在「框选风格」模式下拖出时间区间会立即生成局部风格片段并自动覆盖重叠部分。")
                            selected: !!page.view.autoApplySelection
                            enabled: !page.view.busy
                            onClicked: page.controller.setAutoApplySelection(!page.view.autoApplySelection)
                        }
                        Tool {
                            objectName: "tuningTrackModeToggle"
                            visible: page.hasProject && page.tracks.length > 1
                            leadingGlyph: "layers"
                            text: page.view.mode === "multi" ? page.t("多轨泳道") : page.t("单轨编辑")
                            helpText: page.t("切换单轨编辑（可改谱和手绘）与多轨泳道（批量框选风格）。")
                            selected: page.view.mode === "multi"
                            enabled: !page.view.busy
                            onClicked: page.controller.setMode(page.view.mode === "multi" ? "single" : "multi")
                        }
                        UiDivider { theme: page.theme; vertical: true; Layout.preferredHeight: 18; Layout.leftMargin: 4; Layout.rightMargin: 4 }
                        Tool {
                            leadingGlyph: "target"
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
                            leadingGlyph: "pitch_curve"
                            text: page.t("参数轨"); helpText: page.withKey("显示或隐藏参数轨", "tuning_parameters", ["P"]); selected: page.view.parameterOpen
                            enabled: page.hasProject
                            onClicked: page.controller.setParameterOpen(!page.view.parameterOpen)
                        }
                        Tool {
                            objectName: "tuningLyricPanelOpen"
                            leadingGlyph: "lyrics"
                            text: page.t("填词"); enabled: page.hasProject && !page.view.busy
                            helpText: page.withKey("填词", "tuning_lyrics", ["Ctrl+L"])
                            onClicked: lyrics.open()
                        }
                        Tool {
                            glyph: "search"; text: page.t("搜词"); enabled: page.hasProject
                            helpText: page.withKey("搜词", "tuning_find", ["Ctrl+F"])
                            onClicked: page.search()
                        }
                        Item { Layout.fillWidth: true }
                        Tool {
                            objectName: "tuningCheckIssues"
                            leadingGlyph: "issues"
                            text: page.t("检查")
                            helpText: page.t("查看音符与编辑问题，点击即可定位。")
                            enabled: page.hasProject && !page.view.busy
                            onClicked: page.showIssues()
                        }
                        UiBadge {
                            theme: page.theme
                            readonly property int count: page.controller.issueCount
                            visible: count > 0; text: String(count)
                        }
                    }
                }
                UiDivider { theme: page.theme; Layout.fillWidth: true }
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
                    UiCard {
                        anchors.centerIn: parent; width: Math.min(460, parent.width - 32)
                        height: tuningEmpty.implicitHeight + 48; visible: !page.hasProject
                        theme: page.theme; highlighted: projectDrop.containsDrag
                        UiEmptyState {
                            id: tuningEmpty; anchors.centerIn: parent; width: parent.width - 40
                            theme: page.theme; glyph: "nav_tuning"; title: page.t("打开虚拟歌手工程")
                            detail: projectDrop.containsDrag ? page.t("松开即可打开虚拟歌手工程。")
                                : page.t("拖入本地工程，或从当前歌曲挑一个工程继续编辑。")
                            actionText: page.t("选择工程文件…"); onTriggered: projectPicker.open()
                        }
                    }
                    DropArea {
                        id: projectDrop
                        objectName: "tuningProjectDrop"
                        anchors.fill: parent
                        enabled: !page.hasProject && !page.view.busy
                        onEntered: drag => drag.accepted = drag.hasUrls && page.controller.canDropProject(drag.urls)
                        onDropped: drop => {
                            if (drop.hasUrls && page.controller.canDropProject(drop.urls)) {
                                drop.acceptProposedAction()
                                page.controller.chooseProject(drop.urls[0])
                            }
                        }
                    }
                    Rectangle {
                        visible: page.searchOpen
                        anchors.right: parent.right; anchors.top: parent.top
                        anchors.margins: 12
                        width: 272; height: 42; radius: page.theme.radiusLg; z: 10
                        color: page.theme.glassEnabled ? page.theme.glassElevated : page.theme.bgSurface
                        border.color: page.theme.glassBorder
                        Rectangle {
                            visible: page.theme.glassEnabled
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                            height: 1; color: page.theme.glassSpecular
                        }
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
                            Tool { text: page.t("关闭搜词"); glyph: "close"; onClicked: page.closeSearch() }
                        }
                    }
                }
                TimelineViewportStrip {
                    objectName: "tuningViewportStrip"
                    Layout.fillWidth: true
                    visible: page.hasProject
                    theme: page.theme
                    leadingInset: roll.plotLeft
                    trailingInset: roll.width - roll.plotRight
                    timelineStart: roll.origin
                    timelineDuration: page.hasProject ? roll.fullSpan : 0
                    viewportStart: roll.visibleStart
                    viewportSpan: roll.visibleSpan
                    onViewportRequested: (start, span) => page.controller.setViewport(start, span)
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
                    Caption {
                        objectName: "tuningPitchLayers"
                        Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8
                        visible: page.laneChannel === 0
                        text: page.t("音高从原曲线起算，片段覆盖全曲风格，手绘优先。"); wrapMode: Text.Wrap
                    }
                    Canvas {
                        id: expressionLane
                        objectName: "tuningExpressionLane"
                        visible: page.laneChannel !== 0
                        Layout.fillWidth: true; Layout.preferredHeight: 106
                        readonly property string channel: ["", "loudness", "tension", "breathiness"][page.laneChannel]
                        readonly property var curves: visible ? page.controller.studioExpression[channel] || [] : []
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
                        onViewportStartChanged: if (visible) requestPaint()
                        onViewportSpanChanged: if (visible) requestPaint()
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
            TuningLyricBatchDialog {
                id: lyrics
                theme: page.theme; controller: page.controller
                sourceKey: page.view.sha256 || ""
                Layout.preferredWidth: Math.max(260, Math.min(385 * page.theme.scale, page.width * 0.42))
                Layout.minimumWidth: Layout.preferredWidth
                Layout.maximumWidth: Layout.preferredWidth
                Layout.fillHeight: true
                onNoteRequested: row => roll.locateNote(row, true)
            }
            ScrollView {
                id: inspector
                visible: !lyrics.opened
                objectName: "tuningInspectorPanel"
                Layout.preferredWidth: page.width < 740 ? 220 : 304
                Layout.minimumWidth: Layout.preferredWidth; Layout.maximumWidth: Layout.preferredWidth
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                background: Rectangle { color: page.theme.glassChrome }
                ColumnLayout {
                    width: inspector.availableWidth
                    spacing: 4
                    Section {
                        objectName: "tuningNoteInspector"
                        visible: !!page.note.id
                        title: page.t("音符属性")
                        Button {
                            objectName: "tuningNoteBackToStyle"
                            Layout.fillWidth: true
                            quiet: true; leadingGlyph: "arrow_left"
                            text: page.t("返回整体调音")
                            onClicked: roll.clearSelection(true)
                        }
                        Caption {
                            Layout.fillWidth: true
                            font.features: ({"tnum": 1})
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
                            model: (page.note.details || []).length
                            delegate: UiSlider {
                                required property int index
                                readonly property var entry: (page.note.details || [])[index] || ({})
                                Layout.fillWidth: true
                                theme: page.theme; compact: true
                                fieldLabel: page.t(entry.label || "")
                                from: entry.minimum ?? 0; to: entry.maximum ?? 1
                                value: entry.value ?? 0
                                resetValue: entry.default !== undefined ? entry.default : (entry.value ?? 0)
                                stepSize: entry.decimals ? .1 : 1
                                valueText: value.toFixed(entry.decimals || 0) + (entry.unit || "")
                                onMoved: if (entry.key) page.controller.editNoteDetail(page.note.id, entry.key, value)
                            }
                        }
                        Button {
                            Layout.fillWidth: true
                            leadingGlyph: "refresh"
                            enabled: !page.view.busy && !page.note.drawReason && Number(page.editStatus.pitchStrokeCount) > 0
                            text: page.t("恢复此音符原始曲线")
                            onClicked: page.controller.restoreNoteCurve(page.note.id)
                        }
                    }
                    Section {
                        objectName: "tuningRegionInspector"
                        visible: !page.note.id && !!page.regionInfo.id
                        title: page.t("选中局部片段")
                        Button {
                            Layout.fillWidth: true
                            quiet: true; leadingGlyph: "arrow_left"
                            text: page.t("返回整体调音")
                            onClicked: roll.clearSelection(true)
                        }
                        Caption {
                            Layout.fillWidth: true
                            font.features: ({"tnum": 1})
                            text: String(page.regionInfo.trackName || "") + " · "
                                + Number(page.regionInfo.start || 0).toFixed(2) + "–"
                                + Number(page.regionInfo.end || 0).toFixed(2) + " s"
                        }
                        Caption { text: page.t("风格") }
                        UiComboBox {
                            objectName: "tuningRegionStyleCombo"
                            theme: page.theme; Layout.fillWidth: true
                            enabled: !page.view.busy
                            fieldLabel: page.t("风格")
                            textRole: "label"; valueRole: "id"; model: page.styleChoices
                            currentIndex: model.findIndex(row => row.id === (page.regionInfo.styleId || "none"))
                            displayText: currentText || page.regionInfo.label || ""
                            onActivated: index => page.controller.applyStyleToRegion(page.regionInfo.id, valueAt(index))
                        }
                        Caption { text: page.t("唱腔") }
                        TechniqueChoice { objectName: "tuningRegionTechniqueCombo"; regionId: page.regionInfo.id || "" }
                        TechniqueDetails { regionEditor: true; regionId: page.regionInfo.id || "" }
                        UiSlider {
                            objectName: "tuningRegionStrengthSlider"
                            Layout.fillWidth: true
                            theme: page.theme
                            enabled: !page.view.busy
                            visible: page.regionInfo.styleId !== "none"
                            fieldLabel: page.t("风格强度")
                            from: 0; to: 1; stepSize: .01; resetValue: .6
                            value: typeof page.regionInfo.strength === "number" ? page.regionInfo.strength : .6
                            valueText: Math.round(value * 100) + "%"
                            onMoved: page.controller.setBrushValue(page.regionInfo.id, "strength", value)
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 6
                            Button {
                                Layout.fillWidth: true
                                leadingGlyph: "sparkles"
                                enabled: !page.view.busy
                                text: page.t("套用当前笔刷")
                                helpText: page.t("用右侧整体设置的唱腔风格和强度覆写该片段。")
                                onClicked: page.controller.updateRegion(page.regionInfo.id)
                            }
                            Tool {
                                glyph: "trash"
                                enabled: !page.view.busy
                                text: page.t("删除片段")
                                onClicked: page.controller.removeSelectedRegion()
                            }
                        }
                    }
                    Section {
                        visible: !page.note.id && !page.regionInfo.id
                        title: page.t("自动调音")
                        UiSegmentedControl {
                            objectName: "tuningStudioModeSegment"
                            theme: page.theme; Layout.fillWidth: true
                            enabled: page.hasProject && !page.view.busy
                            labels: [page.t("关闭"), page.t("风格与唱腔"), page.t("参考模仿")]
                            currentIndex: page.preserveMode ? 0 : (page.styleMode ? 1 : 2)
                            onActivated: index => page.controller.setStudioModeKey(["preserve", "style", "reference"][index])
                        }
                        Caption {
                            objectName: "tuningReferenceUnavailable"
                            visible: page.hasProject && !!page.referenceReason
                            Layout.fillWidth: true
                            wrapMode: Text.Wrap
                            text: page.referenceReason
                        }
                        Caption {
                            visible: page.referenceMode && !page.referenceReason
                            Layout.fillWidth: true
                            wrapMode: Text.Wrap
                            text: page.t("参考模仿叠加在最新音符上，模仿后仍可直接改谱或手绘微调。")
                        }
                        Button {
                            visible: page.referenceMode && !page.referenceReason && !page.controller.studioReference
                            Layout.fillWidth: true
                            leadingGlyph: "folder"
                            text: page.t("点此载入参考原唱")
                            onClicked: referencePicker.open()
                        }
                        Caption { visible: !page.referenceMode; text: page.t("风格") }
                        UiComboBox {
                            objectName: "tuningStyleCombo"
                            theme: page.theme; Layout.fillWidth: true
                            visible: !page.referenceMode
                            enabled: page.hasProject && !page.view.busy
                            fieldLabel: page.t("风格")
                            textRole: "label"; valueRole: "id"; model: page.styleChoices
                            currentIndex: model.findIndex(row => row.id === page.controller.studioStyle)
                            displayText: currentText || page.brush.recipeName || page.t(page.controller.studioStyle)
                            onActivated: index => page.controller.applyStudioStyle(valueAt(index))
                        }
                        Caption { visible: !page.referenceMode; text: page.t("唱腔") }
                        TechniqueChoice { objectName: "tuningTechniqueCombo"; visible: !page.referenceMode }
                        Caption {
                            objectName: "tuningStyleScope"
                            Layout.fillWidth: true; wrapMode: Text.Wrap
                            visible: page.hasProject && !page.referenceMode
                            text: page.t("全曲 · {0} 条演唱轨").replace("{0}", page.styleTargets.filter(Boolean).length)
                                + (page.marked ? "\n" + page.t("选区 · {0} 条演唱轨 · {1}–{2} s")
                                    .replace("{0}", page.selectedTrackCount)
                                    .replace("{1}", page.selection.start.toFixed(2)).replace("{2}", page.selection.end.toFixed(2)) : "")
                        }
                        RowLayout {
                            visible: !page.referenceMode
                            Layout.fillWidth: true; spacing: 6
                            Button {
                                objectName: "tuningApplyStyleSong"
                                Layout.fillWidth: true
                                primary: true
                                leadingGlyph: page.hasBrush ? "sparkles" : "eraser"
                                enabled: page.hasProject && !page.view.busy && (page.hasBrush || page.hasTargetRegions)
                                text: page.hasBrush ? page.t("应用到全曲") : page.t("清除所选轨风格")
                                helpText: page.hasBrush
                                    ? page.t("替换所选演唱轨的全曲风格和唱腔，包括已有片段。可以撤销。")
                                    : page.t("移除所选演唱轨的风格片段。可以撤销。")
                                onClicked: page.controller.applyStyleToSong()
                            }
                            Button {
                                objectName: "tuningApplyStyleSelection"
                                Layout.fillWidth: true
                                enabled: page.hasProject && page.hasBrush && page.marked && page.selectedTrackCount > 0 && !page.view.busy
                                text: page.t("应用到选区")
                                helpText: page.t("只对当前选中时间段生成片段，同轨重叠自动覆盖。")
                                onClicked: page.controller.addRegion()
                            }
                        }
                        TechniqueDetails { visible: !page.referenceMode && (page.brush.technique || "none") !== "none" }
                        Caption {
                            visible: !page.referenceMode && page.hasTargetRegions
                            Layout.fillWidth: true; wrapMode: Text.Wrap
                            text: page.t("已有片段按时间轴设置。点击片段可单独调整。")
                        }
                        Caption {
                            visible: page.styleMode
                            Layout.fillWidth: true; wrapMode: Text.Wrap
                            text: page.t("提示：切到工具栏「框选风格」在卷帘拖选区间，即可分段套用风格并自动覆盖重叠片段。")
                        }
                        Button {
                            visible: page.styleMode
                            Layout.fillWidth: true
                            quiet: true; trailingGlyph: "arrow_right"
                            text: page.t("去风格工坊微调")
                            onClicked: page.studio.setTuningTab(1)
                        }
                        Repeater {
                            model: [{key:"strength", label:"风格强度", reset:.6}, {key:"loudness", label:"动态力度", reset:.6},
                                    {key:"tension", label:"张力", reset:1}, {key:"breathiness", label:"气声", reset:1}]
                            delegate: UiSlider {
                                required property var modelData
                                readonly property string referenceChannel: modelData.key === "loudness" ? "dynamics" : modelData.key
                                readonly property bool supported: page.referenceMode
                                    ? page.controller.studioReferenceControls.includes(referenceChannel)
                                    : (modelData.key === "tension" ? !!page.view.supportsTension
                                        : (modelData.key === "breathiness" ? !!page.view.supportsBreathiness : true))
                                visible: !page.preserveMode && (modelData.key !== "strength" || (!page.referenceMode && page.controller.studioStyle !== "none"))
                                Layout.fillWidth: true
                                theme: page.theme
                                enabled: page.hasProject && !page.view.busy && supported
                                fieldLabel: page.t(modelData.label)
                                from: 0; to: 1; stepSize: .01; resetValue: modelData.reset
                                value: page.controller.studioAmounts[modelData.key]
                                valueText: supported ? (Math.round(value * 100) + "%") : page.t("格式不支持")
                                onMoved: page.controller.setStudioAmount(modelData.key, value)
                            }
                        }
                        Caption {
                            visible: page.styleMode && page.hasProject && (!page.view.supportsTension || !page.view.supportsBreathiness)
                            Layout.fillWidth: true; wrapMode: Text.Wrap
                            text: page.t("当前工程格式仅支持音高与力度参数，张力/气声已自动停用。")
                        }
                    }
                    Section {
                        visible: !page.note.id && page.hasProject
                        title: page.t("局部片段") + " (" + page.controller.regions.length + ")"
                        expanded: page.controller.regions.length > 0
                        RowLayout {
                            Layout.fillWidth: true; spacing: 6
                            Button {
                                Layout.fillWidth: true; enabled: page.marked && !page.view.busy
                                leadingGlyph: "plus"; quiet: true
                                text: page.t("当前选区设为片段")
                                onClicked: page.controller.addRegion()
                            }
                            Tool {
                                visible: page.controller.regions.length > 0
                                glyph: "trash"; enabled: !page.view.busy
                                text: page.t("清空")
                                onClicked: page.controller.clearRegions()
                            }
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
                                Tool {
                                    Layout.fillWidth: true
                                    leftAligned: true
                                    selected: modelData.id === page.selection.regionId
                                    text: Number(modelData.start).toFixed(1) + "–" + Number(modelData.end).toFixed(1) + "s · "
                                        + (modelData.label || "") + " · " + modelData.trackName
                                    onClicked: page.controller.editRegion(modelData.id)
                                }
                                Tool { glyph: "close"; text: page.t("移除片段"); onClicked: page.controller.removeRegion(modelData.id) }
                            }
                        }
                    }
                    Button {
                        visible: !page.note.id
                        Layout.fillWidth: true; Layout.margins: 10
                        enabled: page.hasProject && page.controller.notes.length > 0 && !page.view.busy
                        leadingGlyph: "nav_workshop"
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
    PreparedStyleDialog { id: preparedStyleDialog; theme: page.theme; actions: page.studio }

    UiDialog {
        id: checks
        objectName: "tuningIssuesDialog"
        theme: page.theme
        title: page.t("检查音符与编辑问题")
        width: Math.min(560, page.width - 32)
        footer: Item {
            implicitHeight: 50
            Button {
                anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                anchors.rightMargin: 12
                text: page.t("关闭")
                onClicked: checks.close()
            }
        }
        contentItem: ColumnLayout {
            spacing: 7
            Caption {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                text: !page.issues.length ? page.t("当前轨道没有发现问题。") : page.t("点击一项可定位到对应音符。")
            }
            ListView {
                objectName: "tuningIssuesList"
                visible: page.issues.length > 0
                Layout.fillWidth: true; Layout.preferredHeight: Math.min(350, contentHeight)
                model: page.issues; clip: true
                delegate: Tool {
                    required property var modelData
                    objectName: "tuningIssueRow"
                    width: ListView.view.width; leftAligned: true
                    text: [(modelData.lyric || page.t("无歌词音符")), modelData.reason].filter(Boolean).join(" · ")
                    onClicked: { page.focusNote(modelData); checks.close() }
                }
                ScrollBar.vertical: ScrollBar {}
            }
            Caption {
                visible: page.issuesTruncated
                Layout.fillWidth: true; wrapMode: Text.Wrap
                text: page.t("还有更多问题。处理当前清单后可重新检查。")
            }
        }
    }
    UiDialog {
        id: draftDialog
        objectName: "tuningDraftReviewDialog"
        theme: page.theme
        width: Math.min(500, page.width - 32)
        title: page.t("核对上次自动保存")
        closePolicy: Popup.NoAutoClose
        contentItem: ColumnLayout {
            spacing: 10
            Caption {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                text: page.t("上次编辑时程序意外退出。你可以继续自动保存的编辑，或先查看原工程。")
            }
            Caption {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                text: page.t("音符改动 {0} 项 · 曲线 {1} 段 · 唱段 {2} 处")
                    .replace("{0}", page.draftReview.notes || 0).replace("{1}", page.draftReview.curves || 0)
                    .replace("{2}", page.draftReview.phrases || 0)
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                Button {
                    objectName: "tuningReviewOriginal"
                    text: page.t("查看原工程")
                    onClicked: { draftDialog.close(); page.controller.resolveDraftRecovery(false) }
                }
                Button {
                    objectName: "tuningRestoreDraft"
                    text: page.t("继续上次编辑"); primary: true
                    onClicked: { draftDialog.close(); page.controller.resolveDraftRecovery(true) }
                }
            }
        }
    }

    readonly property bool textFocus: !!(Window.activeFocusItem && (Window.activeFocusItem instanceof TextInput || Window.activeFocusItem instanceof TextEdit))
    Shortcut { sequences: page.shortcut("tuning_select", ["V", "1"]); enabled: roll.activeFocus; onActivated: page.tool("note") }
    Shortcut { sequences: page.shortcut("tuning_draw", ["B", "2"]); enabled: roll.activeFocus; onActivated: page.tool("draw") }
    Shortcut { sequences: page.shortcut("tuning_erase", ["E", "3"]); enabled: roll.activeFocus; onActivated: page.tool("erase") }
    Shortcut { sequences: page.shortcut("tuning_undo", ["Ctrl+Z"]); enabled: page.visible && !page.textFocus && page.editStatus.canUndoRegions; onActivated: page.controller.undoRegions() }
    Shortcut { sequences: page.shortcut("tuning_redo", ["Ctrl+Y", "Ctrl+Shift+Z"]); enabled: page.visible && !page.textFocus && page.editStatus.canRedoRegions; onActivated: page.controller.redoRegions() }
    Shortcut { sequences: page.shortcut("tuning_delete", ["Delete"]); enabled: roll.activeFocus && !!page.selection.regionId; onActivated: page.controller.removeSelectedRegion() }
    Shortcut { sequences: page.shortcut("tuning_parameters", ["P"]); enabled: roll.activeFocus; onActivated: page.controller.setParameterOpen(!page.view.parameterOpen) }
    FileDialog {
        id: projectPicker
        objectName: "tuningProjectDialog"
        title: page.t("打开虚拟歌手工程")
        nameFilters: [page.t("虚拟歌手工程") + " (*.svp *.ustx *.vpr *.vprx *.vsqx *.acep *.ufdata)"]
        onAccepted: { const f = selectedFile; Qt.callLater(() => page.controller.chooseProject(f)) }
    }
    FileDialog {
        id: referencePicker
        title: page.t("选择参考原唱")
        nameFilters: [page.t("音频") + " (*.wav *.mp3 *.flac)"]
        onAccepted: { const f = selectedFile; Qt.callLater(() => page.controller.setStudioReference(f)) }
    }
    FileDialog {
        id: destination
        objectName: "tuningProjectExportDialog"
        fileMode: FileDialog.SaveFile
        title: page.t("导出虚拟歌手工程")
        onAccepted: { const f = selectedFile; Qt.callLater(() => page.controller.exportStudioProject(f)) }
    }
}
