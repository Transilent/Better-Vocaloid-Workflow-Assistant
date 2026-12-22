import QtQuick
import QtQuick.Controls
import QtQuick.Controls as Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import Vwa.Tuning 1.0
import "core"

Rectangle {
    id: page
    objectName: "tuningPage"
    required property QtObject theme
    required property QtObject controller
    property QtObject keyboard: null
    property bool pageActive: true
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
    readonly property string projectFormat: String(view.format || "").toLowerCase()
    readonly property bool canDrawExpression: {
        if (!hasProject) return false
        if (["svp", "ustx"].includes(projectFormat)) return true
        if (["vpr", "vprx"].includes(projectFormat))
            return laneChannel === 1 || laneChannel === 3
        return false
    }
    property bool searchOpen: false
    readonly property bool reviewOpen: controller.reviewPanelOpen
    readonly property var reviewProgress: controller.reviewProgress
    readonly property var reviewItems: controller.reviewItems
    property var protectionIssues: ({rows: [], truncated: false})
    readonly property var draftReview: editStatus.draftReview || ({})
    function showDraftReview() {
        if (visible && tab === 0 && draftReview.notes !== undefined && !draftDialog.visible)
            draftDialog.open()
    }
    onDraftReviewChanged: Qt.callLater(showDraftReview)
    onVisibleChanged: {
        if (!visible) {
            if (lyrics) lyrics.close()
            if (draftDialog && draftDialog.visible) draftDialog.close()
            if (controller) controller.stopReviewAudio()
        }
        Qt.callLater(showDraftReview)
    }
    onTabChanged: {
        if (tab !== 0) {
            if (lyrics) lyrics.close()
            if (draftDialog && draftDialog.visible) draftDialog.close()
            if (controller) controller.stopReviewAudio()
        }
        Qt.callLater(showDraftReview)
    }
    onReviewOpenChanged: {
        if (reviewOpen) {
            if (lyrics) lyrics.close()
            protectionIssues = controller.editingIssues()
        } else if (secondaryReview) {
            secondaryReview.expanded = false
        }
    }
    Connections {
        target: page.controller
        function onEditingIssuesChanged() {
            if (page.reviewOpen) page.protectionIssues = page.controller.editingIssues()
        }
        function onReviewFocusChanged() {
            if (!page.reviewOpen) return
            const active = page.controller.reviewActiveId
            if (secondaryItems.model.some(row => row.id === active)) secondaryReview.expanded = true
            Qt.callLater(page.scrollReviewCard)
        }
    }
    readonly property bool referencePanel: controller.studioPanelMode === "reference"
    readonly property bool referenceActive: controller.studioModeKey === "reference"
    readonly property bool hasReference: !!controller.studioReference
    readonly property string referenceReason: controller.studioReferenceReason
    readonly property var referenceControls: controller.studioReferenceControls
    readonly property var referenceDefaults: controller.studioReferenceDefaults
    readonly property var studioAmounts: controller.studioAmounts
    readonly property var preparedStyle: controller.preparedStyleProfile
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
    component ReviewCard: UiCard {
        id: reviewCard
        required property var modelData
        readonly property string reviewId: modelData.id
        readonly property bool auditioning: page.controller.reviewAudioPlayingId === reviewId
        objectName: "tuningReviewCard"
        theme: page.theme; Layout.fillWidth: true
        implicitHeight: cardContent.implicitHeight + 16
        highlighted: page.controller.reviewActiveId === reviewId
        ColumnLayout {
            id: cardContent
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            anchors.margins: 8; spacing: 4
            Flow {
                Layout.fillWidth: true; spacing: 5
                UiBadge { theme: page.theme; text: reviewCard.modelData.timeText }
                UiBadge { theme: page.theme; text: reviewCard.modelData.trackName }
                UiBadge { theme: page.theme; text: reviewCard.modelData.label }
            }
            Caption {
                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                text: [reviewCard.modelData.reason, ...reviewCard.modelData.tags].filter(Boolean).join(" · ")
            }
            Flow {
                Layout.fillWidth: true; spacing: 3
                Tool {
                    text: page.t("定位"); enabled: reviewCard.modelData.canLocate && !page.view.busy
                    onClicked: page.controller.focusReviewItem(reviewCard.reviewId)
                }
                Tool {
                    objectName: "tuningReviewAudio"
                    text: page.t(reviewCard.auditioning ? "停止" : "试听原唱")
                    enabled: page.controller.reviewAudioMode === "mix" ? page.controller.reviewMixAvailable : reviewCard.modelData.hasDry
                    onClicked: page.controller.toggleReviewAudio(reviewCard.reviewId)
                }
                Tool {
                    objectName: "tuningReviewFix"
                    visible: reviewCard.modelData.canFix; enabled: !page.view.busy
                    quiet: false; primary: true; text: reviewCard.modelData.fixLabel || page.t("一键修正")
                    onClicked: page.controller.applyReviewFix(reviewCard.reviewId)
                }
                Tool {
                    text: page.t("忽略"); enabled: !page.view.busy
                    onClicked: page.controller.dismissReviewItem(reviewCard.reviewId)
                }
            }
            RowLayout {
                visible: reviewCard.modelData.editLyric
                Layout.fillWidth: true
                Field {
                    id: reviewLyric
                    objectName: "tuningReviewLyric"
                    text: reviewCard.modelData.lyric
                    placeholderText: page.t("修改歌词"); Accessible.name: placeholderText
                    enabled: !page.view.busy
                    onAccepted: page.controller.applyReviewLyric(reviewCard.reviewId, text)
                }
                Tool {
                    text: page.t("保存歌词"); enabled: reviewLyric.enabled
                    onClicked: page.controller.applyReviewLyric(reviewCard.reviewId, reviewLyric.text)
                }
            }
        }
    }

    function scrollReviewCard() {
        if (!reviewOpen || !controller) return
        const active = controller.reviewActiveId
        const primaryIndex = primaryItems.model.findIndex(row => row.id === active)
        const secondaryIndex = secondaryItems.model.findIndex(row => row.id === active)
        const card = primaryIndex >= 0 ? primaryItems.itemAt(primaryIndex)
            : secondaryIndex >= 0 ? secondaryItems.itemAt(secondaryIndex) : null
        if (!card || !card.visible) return
        const top = card.mapToItem(reviewList, 0, 0).y
        if (top < reviewFlick.contentY || top + card.height > reviewFlick.contentY + reviewFlick.height)
            reviewFlick.contentY = Math.max(0, Math.min(top, reviewFlick.contentHeight - reviewFlick.height))
    }
    component StudioAmount: UiSlider {
        required property string channel
        property bool supported: true
        Layout.fillWidth: true
        theme: page.theme; compact: true
        from: 0; to: 1; stepSize: .01
        resetValue: channel === "strength" ? .6 : page.referenceDefaults[channel]
        value: page.studioAmounts[channel]
        valueText: supported || !page.hasProject ? Math.round(value * 100) + "%" : page.t("当前格式不支持")
    }
    component TechniqueChoice: UiComboBox {
        property string regionId: ""
        theme: page.theme
        Layout.fillWidth: true
        enabled: page.hasProject && !page.view.busy
        fieldLabel: page.t("唱腔")
        textRole: "label"; valueRole: "id"
        model: page.controller.techniques
        currentIndex: model.findIndex(row => row.id === (page.brush.technique || "none"))
        onActivated: index => {
            if (!regionId) page.controller.clearStudioReferenceEffect()
            page.controller.setBrushValue(regionId, "technique", valueAt(index))
        }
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

    // Shortcut owns every user binding; Actions share command state and dispatch.
    Controls.Action {
        id: undoAction
        text: page.t("撤销")
        enabled: !!page.editStatus.canUndoRegions && !page.view.busy
        onTriggered: page.controller.undoRegions()
    }
    Controls.Action {
        id: redoAction
        text: page.t("重做")
        enabled: !!page.editStatus.canRedoRegions && !page.view.busy
        onTriggered: page.controller.redoRegions()
    }
    Controls.Action {
        id: playAction
        text: page.controller.referencePlaying ? page.t("停止试听") : page.t("试听参考")
        enabled: page.hasProject && !page.view.busy
        onTriggered: page.controller.toggleReferenceTransport(-1)
    }
    Controls.Action {
        id: deleteAction
        text: roll.selectedNotes.length > 1 ? page.t("删除所选音符 (Del)") : page.t("删除音符 (Del)")
        enabled: !page.view.busy && ((roll.scoreEditable && roll.selectedNotes.length > 0) || !!page.selection.regionId)
        onTriggered: {
            if (roll.selectedNotes.length > 0) page.controller.deleteSelectedNotes()
            else if (page.selection.regionId) page.controller.removeSelectedRegion()
        }
    }
    Controls.Action {
        id: splitAction
        text: page.t("拆分")
        enabled: roll.scoreEditable && roll.selectedNotes.length > 0 && !page.view.busy
        onTriggered: source => {
            const context = source && source.objectName === "tuningContextSplit"
            page.controller.splitNoteAt(context ? roll.contextNote.id : roll.selectedNotes[0], context ? roll.contextTime : -1)
        }
    }
    Controls.Action {
        id: mergeAction
        text: page.t("合并")
        enabled: roll.scoreEditable && roll.selectedNotes.length >= 2 && !page.view.busy
        onTriggered: page.controller.mergeSelectedNotes()
    }

    Shortcut { sequences: page.shortcut("tuning_open", ["Ctrl+O"]); enabled: page.visible && page.tab === 0; onActivated: projectPicker.open() }
    Shortcut { sequences: page.shortcut("tuning_export", ["Ctrl+E"]); enabled: page.visible && page.tab === 0 && page.hasProject && !page.view.busy; onActivated: page.exportProject() }
    Shortcut { sequences: page.shortcut("tuning_lyrics", ["Ctrl+L"]); enabled: page.visible && page.tab === 0 && page.hasProject; onActivated: { page.controller.setReviewPanelOpen(false); lyrics.open() } }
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
                            delegate: UiMenuItem {
                                required property var modelData
                                text: modelData.name
                                onTriggered: page.controller.chooseProject(modelData.url)
                            }
                        }
                        UiMenuItem { text: page.t("打开本地工程文件…"); onTriggered: projectPicker.open() }
                    }
                }
                UiBadge {
                    theme: page.theme
                    visible: page.tab === 0 && page.hasProject && page.width > 870
                    text: page.view.trackReadOnlyReason ? page.t("部分只读") : (page.view.projectFormat || "").split(" · ")[0]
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
                    helpText: page.t("修改会自动保存草稿；点击可立即手动保存。")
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
                    visible: page.tab === 0 && !page.reviewOpen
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
                        ScrollBar.vertical: UiScrollBar { theme: page.theme }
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
                    id: tuningToolbar
                    objectName: "tuningToolbar"
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.max(38, toolbarRow.implicitHeight + 8)
                    color: page.theme.glassChrome
                    RowLayout {
                        id: toolbarRow
                        anchors.left: parent.left; anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.leftMargin: 6; anchors.rightMargin: 6; spacing: 4
                        Flow {
                            Layout.fillWidth: true; spacing: 2
                            Tool {
                                leftPadding: 6; rightPadding: 6
                                glyph: "undo"; action: undoAction
                                helpText: page.withKey("撤销", "tuning_undo", ["Ctrl+Z"])
                            }
                            Tool {
                                leftPadding: 6; rightPadding: 6
                                glyph: "redo"; action: redoAction
                                helpText: page.withKey("重做", "tuning_redo", ["Ctrl+Y", "Ctrl+Shift+Z"])
                            }
                            Tool {
                                glyph: "copy"
                                helpText: page.t("复制为 commonnote")
                                Accessible.name: helpText
                                enabled: page.hasProject
                                onClicked: page.controller.copyNotesAsCommonNote()
                            }
                            Tool {
                                glyph: "clipboard"
                                helpText: page.t("粘贴 commonnote") + " · " + page.t("追加到当前轨道末尾")
                                Accessible.name: helpText
                                enabled: page.hasProject
                                onClicked: page.controller.pasteNotesFromCommonNote()
                            }
                            Tool {
                                objectName: "tuningReferenceTransportButton"
                                visible: page.hasProject && page.controller.referenceTransportAvailable
                                leftPadding: 6; rightPadding: 6
                                glyph: page.controller.referencePlaying ? "pause" : "play"
                                action: playAction
                                helpText: page.t("播放或停止参考干声 / 原曲 (Space)")
                                selected: page.controller.referencePlaying
                            }
                            Tool { leftPadding: 6; rightPadding: 6; glyph: "zoom_out"; text: page.t("缩小视野"); enabled: page.hasProject; onClicked: page.zoom(1.25) }
                            Tool { leftPadding: 6; rightPadding: 6; glyph: "zoom_in"; text: page.t("放大视野"); enabled: page.hasProject; onClicked: page.zoom(.8) }
                            Tool {
                                leftPadding: 6; rightPadding: 6
                                glyph: "expand"; text: page.t("适配全曲"); enabled: page.hasProject
                                helpText: page.t("适配全曲视野 (Ctrl+0)")
                                onClicked: page.controller.setViewport(roll.origin, roll.fullSpan)
                            }
                            Tool { leftPadding: 7; rightPadding: 7; objectName: "tuningNoteTool"; text: page.t("指针"); helpText: page.withKey("指针（点选/拖拽音符与改词）", "tuning_select", ["V"]); selected: page.view.noteTool; enabled: page.hasProject && !page.view.busy; onClicked: page.tool("note") }
                            Tool { leftPadding: 7; rightPadding: 7; objectName: "tuningStyleTool"; leadingGlyph: "sparkles"; text: page.t("框选风格"); helpText: page.t("在钢琴卷帘拖动时间段应用唱腔风格，同轨重叠自动按新风格覆盖。"); selected: !!page.view.styleTool && !page.view.noteTool && !page.view.pitchTool; enabled: page.hasProject && !page.view.busy; onClicked: page.tool("style") }
                            Tool { leftPadding: 6; rightPadding: 6; objectName: "tuningDrawTool"; glyph: "edit"; text: page.t("画笔"); helpText: page.withKey("画笔", "tuning_draw", ["B"]); selected: page.laneChannel ? page.laneTool === "draw" : page.view.pitchTool === "draw"; enabled: !page.view.busy && (page.laneChannel ? page.canDrawExpression : page.hasProject && !page.view.pitchEditReason); onClicked: page.tool("draw") }
                            Tool { leftPadding: 6; rightPadding: 6; objectName: "tuningEraseTool"; glyph: "eraser"; text: page.t("橡皮"); helpText: page.withKey("橡皮", "tuning_erase", ["E"]); selected: page.laneChannel ? page.laneTool === "erase" : page.view.pitchTool === "erase"; enabled: !page.view.busy && (page.laneChannel ? page.canDrawExpression : page.hasProject && !page.view.pitchEditReason); onClicked: page.tool("erase") }
                            Tool {
                                leftPadding: 7; rightPadding: 7
                                objectName: "tuningAutoApplyToggle"
                                visible: page.hasProject
                                text: page.t("拖选即应用")
                                helpText: page.t("开启后，在「框选风格」模式下拖出时间区间会立即生成局部风格片段并自动覆盖重叠部分。")
                                selected: !!page.view.autoApplySelection
                                enabled: !page.view.busy
                                onClicked: page.controller.setAutoApplySelection(!page.view.autoApplySelection)
                            }
                            Tool {
                                leftPadding: 7; rightPadding: 7
                                objectName: "tuningTrackModeToggle"
                                visible: page.hasProject && page.tracks.length > 1
                                leadingGlyph: "layers"
                                text: page.view.mode === "multi" ? page.t("多轨泳道") : page.t("单轨编辑")
                                helpText: page.t("切换单轨编辑（可改谱和手绘）与多轨泳道（批量框选风格）。")
                                selected: page.view.mode === "multi"
                                enabled: !page.view.busy
                                onClicked: page.controller.setMode(page.view.mode === "multi" ? "single" : "multi")
                            }
                            Tool {
                                leftPadding: 7; rightPadding: 7
                                leadingGlyph: "target"
                                text: page.t("吸附"); trailingGlyph: "chevron_down"; selected: page.view.snapEnabled
                                enabled: page.hasProject
                                onClicked: grid.open()
                                UiMenu {
                                    id: grid; theme: page.theme; y: parent.height + 4
                                    Repeater {
                                        model: [4, 8, 16, 0]
                                        delegate: UiMenuItem {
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
                                leftPadding: 7; rightPadding: 7
                                objectName: "tuningParameterToggle"
                                leadingGlyph: "pitch_curve"
                                text: page.t("参数轨"); helpText: page.withKey("显示或隐藏参数轨", "tuning_parameters", ["P"]); selected: page.view.parameterOpen
                                enabled: page.hasProject
                                onClicked: page.controller.setParameterOpen(!page.view.parameterOpen)
                            }
                            Tool {
                                leftPadding: 7; rightPadding: 7
                                objectName: "tuningLyricPanelOpen"
                                leadingGlyph: "lyrics"
                                text: page.t("填词"); enabled: page.hasProject && !page.view.busy
                                helpText: page.withKey("填词", "tuning_lyrics", ["Ctrl+L"])
                                onClicked: { page.controller.setReviewPanelOpen(false); lyrics.open() }
                            }
                            Tool {
                                leftPadding: 6; rightPadding: 6
                                glyph: "search"; text: page.t("搜词"); enabled: page.hasProject
                                helpText: page.withKey("搜词", "tuning_find", ["Ctrl+F"])
                                onClicked: page.search()
                            }
                        }
                        Tool {
                            objectName: "tuningCheckIssues"
                            Layout.alignment: Qt.AlignTop | Qt.AlignRight
                            leftPadding: 9; rightPadding: 9
                            leadingGlyph: "issues"
                            warning: page.hasProject && page.controller.issueCount > 0
                            quiet: !(page.hasProject && page.controller.issueCount > 0)
                            text: page.controller.issueCount > 0
                                ? page.t("检查（{0}）").replace("{0}", page.controller.issueCount) : page.t("检查")
                            helpText: page.t("查看音符与编辑问题，点击即可定位。")
                            selected: page.reviewOpen
                            enabled: page.hasProject && !page.view.busy
                            onClicked: page.controller.toggleReviewPanel()
                        }
                    }
                }
                UiDivider { theme: page.theme; Layout.fillWidth: true }
                Item {
                    Layout.fillWidth: true; Layout.fillHeight: true
                    TuningTimeline {
                        pageActive: page.pageActive
                        id: roll
                        editActions: ({split: splitAction, merge: mergeAction, deleteNotes: deleteAction})
                        anchors.fill: parent
                        theme: page.theme
                        controller: page.controller
                        view: page.view
                        tracks: page.tracks
                        notes: [] // The Python timeline projects directly from ProjectNotes.
                        regions: page.controller.regions.filter(row => row.enabled)
                        reviewMarkers: page.controller.reviewMarkers
                        reviewActiveId: page.controller.reviewActiveId
                        reviewTimelineEnd: page.controller.reviewTimelineEnd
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
                                : page.t("拖入 SVP / USTX / VPR / VSQX 工程继续调教。如果要修真人录音 WAV，请前往左侧「真人人声修音」。")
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
                    Rectangle {
                        id: expressionLane
                        objectName: "tuningExpressionLane"
                        visible: page.laneChannel !== 0
                        Layout.fillWidth: true; Layout.preferredHeight: 106
                        color: page.theme.bgSurface
                        clip: true
                        readonly property string channel: ["", "loudness", "tension", "breathiness"][page.laneChannel]
                        property var samples: []
                        function capture(x, y) {
                            const at = roll.timeForPlotX(x)
                            const value = Math.max(-1, Math.min(1, (.5 - y / height) / .42))
                            if (samples.length >= 510)
                                samples = samples.filter((point, index) => index % 2 === 0)
                            samples = samples.concat([[at, value]])
                        }
                        TuningCurvePaintItem {
                            objectName: "tuningExpressionGpuCurve"
                            anchors.fill: parent
                            visible: expressionLane.visible && page.pageActive
                            curveSource: page.controller
                            curveChannel: "expr_" + expressionLane.channel
                            curveRevision: page.controller.gpuCurveRevision
                            layerStyle: ({
                                scale: page.theme.scale || 1,
                                lineColor: String(page.theme.line),
                                accentColor: String(page.theme.accent)
                            })
                            projection: [roll.visibleStart, roll.visibleSpan, roll.plotLeft, roll.plotWidth,
                                height * 0.5, -height * 0.42]
                        }
                        TuningCurvePaintItem {
                            objectName: "tuningExpressionLiveStroke"
                            anchors.fill: parent
                            visible: expressionLane.visible && expressionLane.samples.length > 1 && page.laneTool !== "erase"
                            projection: [roll.visibleStart, roll.visibleSpan, roll.plotLeft, roll.plotWidth,
                                height * 0.5, -height * 0.42]
                            layers: visible ? [{
                                rows: [{ points: expressionLane.samples }],
                                color: String(page.theme.manualCurve || page.theme.accent),
                                width: 2.0 * (page.theme.scale || 1)
                            }] : []
                        }
                        MouseArea {
                            x: roll.plotLeft; width: roll.plotWidth; height: parent.height
                            hoverEnabled: true
                            acceptedButtons: Qt.LeftButton
                            cursorShape: page.canDrawExpression && !page.view.busy ? Qt.CrossCursor : Qt.ForbiddenCursor
                            ToolTip.visible: containsMouse && !pressed && !page.canDrawExpression && page.hasProject
                            ToolTip.delay: 400
                            ToolTip.text: page.t("这种工程格式的参数曲线只能查看。")
                            onPressed: mouse => {
                                if (!page.canDrawExpression || page.view.busy) return
                                expressionLane.samples = []
                                expressionLane.capture(mouse.x, mouse.y)
                            }
                            onPositionChanged: mouse => {
                                if (pressed && page.canDrawExpression && !page.view.busy)
                                    expressionLane.capture(mouse.x, mouse.y)
                            }
                            onReleased: mouse => {
                                if (!page.canDrawExpression || page.view.busy || !expressionLane.samples.length) {
                                    expressionLane.samples = []
                                    return
                                }
                                expressionLane.capture(mouse.x, mouse.y)
                                const activeTool = page.laneTool === "erase" ? "erase" : "draw"
                                page.controller.paintExpression(expressionLane.channel, activeTool, expressionLane.samples)
                                expressionLane.samples = []
                            }
                            onCanceled: { expressionLane.samples = [] }
                            onWheel: wheel => wheel.accepted = pressed || roll.viewportWheel(wheel, wheel.x)
                        }
                        WheelHandler {
                            enabled: false
                        }
                        Rectangle {
                            visible: page.controller.referencePlaying && isFinite(page.controller.referencePlayhead)
                                && x >= roll.plotLeft && x <= roll.plotRight
                            x: isFinite(page.controller.referencePlayhead) ? Math.round(roll.xForTime(page.controller.referencePlayhead)) : 0
                            width: 1
                            height: parent.height
                            color: page.theme.accent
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
                visible: !lyrics.opened && !page.reviewOpen
                objectName: "tuningInspectorPanel"
                Layout.preferredWidth: page.width < 740 ? 220 : page.width < 1050 ? 304 : 328
                Layout.minimumWidth: Layout.preferredWidth; Layout.maximumWidth: Layout.preferredWidth
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                background: Rectangle { color: page.theme.glassChrome }
                ColumnLayout {
                    width: inspector.availableWidth
                    spacing: 4
                    NegotiationReceiptCard {
                        id: receiptCard
                        Layout.fillWidth: true
                        theme: page.theme
                        receipt: page.view.negotiationReceipt || ({})
                        function reveal() {
                            if (!page.controller.takeNegotiationRequest()) return
                            lyrics.close()
                            expanded = true
                            inspector.contentItem.contentY = 0
                        }
                        Component.onCompleted: reveal()
                        Connections {
                            target: page.controller
                            function onShowNegotiation() { receiptCard.reveal() }
                        }
                    }
                    Section {
                        id: multiNoteSection
                        objectName: "tuningMultiNoteInspector"
                        readonly property var summary: roll.selectedNotes.length > 1 ? page.controller.selectedNoteSummary() : ({count: 0})
                        visible: roll.selectedNotes.length > 1
                        title: page.t("已选 {0} 个音符").replace("{0}", roll.selectedNotes.length)
                        Button {
                            Layout.fillWidth: true
                            quiet: true; leadingGlyph: "arrow_left"
                            text: page.t("返回整体调音")
                            onClicked: roll.clearSelection(true)
                        }
                        Caption {
                            Layout.fillWidth: true
                            font.features: ({"tnum": 1})
                            visible: Number(multiNoteSection.summary.count || 0) > 0
                            text: {
                                const s = multiNoteSection.summary
                                if (!s || !s.count) return ""
                                const lo = roll.pitchName(Number(s.minPitch || 60))
                                const hi = roll.pitchName(Number(s.maxPitch || 60))
                                return page.t("音域") + " " + (lo === hi ? lo : lo + "–" + hi)
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 4
                            Repeater {
                                model: [
                                    {step: -12, label: "-8度"}, {step: -1, label: "-1"},
                                    {step: 1, label: "+1"}, {step: 12, label: "+8度"}
                                ]
                                delegate: Tool {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    enabled: !page.view.busy && roll.scoreEditable
                                    text: page.t(modelData.label)
                                    onClicked: page.controller.transposeSelectedNotes(modelData.step)
                                }
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 4
                            Button {
                                objectName: "tuningMergeSelectedNotes"
                                Layout.fillWidth: true
                                quiet: true
                                action: mergeAction
                                helpText: page.t("合并同片段内连续选中的相邻音符 (M)")
                            }
                            Tool {
                                glyph: "refresh"
                                enabled: !page.view.busy && !!multiNoteSection.summary.hasCurve
                                text: page.t("恢复所选音符原始曲线")
                                onClicked: page.controller.restoreSelectedNotesCurve()
                            }
                            Tool {
                                objectName: "tuningDeleteSelectedNotes"
                                glyph: "trash"
                                action: deleteAction
                            }
                        }
                    }
                    Section {
                        objectName: "tuningNoteInspector"
                        visible: !!page.note.id && roll.selectedNotes.length <= 1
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
                            text: roll.pitchName(Number(page.note.pitch || 60)) + " (" + page.note.pitch + ") · "
                                + Number(page.note.start).toFixed(2) + "–" + Number(page.note.end).toFixed(2) + " s"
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
                        Button {
                            visible: !!page.view.sharedConflict
                            text: page.t("独立此音符组后重试")
                            onClicked: page.controller.detachSharedGroup(page.note.id)
                        }
                        Repeater {
                            model: [["core", page.t("音符属性")], ["vibrato", page.t("颤音")],
                                    ["transition", page.t("音符过渡")], ["expression", page.t("表现力")]]
                            delegate: ColumnLayout {
                                id: sectionFields
                                required property var modelData
                                Layout.fillWidth: true
                                Tool {
                                    id: expandFields
                                    checkable: true
                                    text: (checked ? "▾ " : "▸ ") + sectionFields.modelData[1]
                                }
                                Repeater {
                                    model: expandFields.checked ? (page.inspectorSelection.fields || [])
                                        .filter(f => f.group === sectionFields.modelData[0]) : []
                                    delegate: ColumnLayout {
                                        required property var modelData
                                        Layout.fillWidth: true
                                        RowLayout {
                                            Caption { Layout.fillWidth: true; text: modelData.label }
                                            UiBadge {
                                                theme: page.theme
                                                text: modelData.status === "direct" ? page.t("直接支持")
                                                    : modelData.status === "approximated" ? page.t("近似映射")
                                                    : page.t("当前格式不支持")
                                            }
                                        }
                                        Field {
                                            readonly property string original: modelData.value == null ? ""
                                                : modelData.kind === "phones" ? JSON.stringify(modelData.value) : String(modelData.value)
                                            visible: modelData.status !== "unsupported"
                                            enabled: !page.view.busy
                                            text: original
                                            placeholderText: modelData.key === "lyric_kind" ? "- / + / br" : modelData.label
                                            onEditingFinished: {
                                                if (text !== original && !page.controller.editNoteField(page.note.id, modelData.key, text))
                                                    text = original
                                            }
                                        }
                                    }
                                }
                            }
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
                        RowLayout {
                            Layout.fillWidth: true; spacing: 4
                            Button {
                                Layout.fillWidth: true
                                leadingGlyph: "refresh"
                                enabled: !page.view.busy && !page.note.drawReason && Number(page.editStatus.pitchStrokeCount) > 0
                                text: page.t("恢复曲线")
                                helpText: page.t("恢复此音符原始音高曲线")
                                onClicked: page.controller.restoreNoteCurve(page.note.id)
                            }
                            Tool {
                                objectName: "tuningSplitSingleNote"
                                action: splitAction
                                helpText: page.t("从中点拆分此音符 (S)")
                            }
                            Tool {
                                objectName: "tuningDeleteSingleNote"
                                glyph: "trash"
                                action: deleteAction
                            }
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
                    ColumnLayout {
                        visible: !page.note.id && !page.regionInfo.id
                        Layout.fillWidth: true; Layout.margins: 10
                        spacing: 10
                        UiSegmentedControl {
                            objectName: "tuningStudioModeSegment"
                            theme: page.theme; Layout.fillWidth: true
                            enabled: !page.view.busy
                            labels: [page.t("照原唱模仿"), page.t("套用风格")]
                            currentIndex: page.referencePanel ? 0 : 1
                            onActivated: index => page.controller.setStudioPanelMode(index === 0 ? "reference" : "style")
                        }
                        UiCard {
                            objectName: "tuningReferenceCard"
                            visible: page.referencePanel
                            theme: page.theme; Layout.fillWidth: true
                            implicitHeight: referenceBody.implicitHeight + 20
                            border.color: referenceDrop.containsDrag ? page.theme.accent : page.theme.glassBorderSubtle
                            ColumnLayout {
                                id: referenceBody
                                anchors.fill: parent; anchors.margins: 10
                                spacing: 6
                                RowLayout {
                                    Layout.fillWidth: true
                                    UiIcon {
                                        glyph: "music_note"; tint: page.theme.accent
                                        Layout.preferredWidth: 16; Layout.preferredHeight: 16
                                    }
                                    Caption {
                                        Layout.fillWidth: true
                                        color: page.theme.text; font.weight: Font.DemiBold
                                        text: page.t("参考原唱干声")
                                    }
                                }
                                Caption {
                                    objectName: "tuningReferenceFilename"
                                    visible: page.hasReference
                                    Layout.fillWidth: true
                                    color: page.theme.text; font.pixelSize: 14
                                    text: page.fileName(page.controller.studioReference)
                                }
                                Caption {
                                    objectName: "tuningReferenceSource"
                                    Layout.fillWidth: true
                                    wrapMode: Text.Wrap; elide: Text.ElideNone
                                    text: page.hasReference
                                        ? (page.controller.studioReferenceFromPreparation ? page.t("来自准备任务") : page.t("本地载入"))
                                        : page.t("将原唱干声拖到这里（WAV、MP3 或 FLAC）。")
                                }
                                RowLayout {
                                    visible: page.hasReference
                                    Layout.fillWidth: true
                                    Button {
                                        objectName: "tuningReplaceReference"
                                        Layout.fillWidth: true
                                        quiet: true
                                        enabled: !page.view.busy && !page.referenceReason
                                        text: page.t("更换")
                                        onClicked: referencePicker.open()
                                    }
                                    Button {
                                        objectName: "tuningClearReference"
                                        Layout.fillWidth: true
                                        quiet: true
                                        enabled: !page.view.busy
                                        text: page.t("移除")
                                        onClicked: page.controller.setStudioReference("")
                                    }
                                }
                                Button {
                                    objectName: "tuningChooseReference"
                                    visible: !page.hasReference
                                    Layout.fillWidth: true
                                    primary: true; leadingGlyph: "folder"
                                    enabled: page.hasProject && !page.view.busy && !page.referenceReason
                                    text: page.t("选择原唱干声…")
                                    onClicked: referencePicker.open()
                                }
                                Button {
                                    objectName: "tuningUsePreparedVocal"
                                    visible: !page.hasReference && (page.controller.studioHasPreparedLead || !!page.vocal)
                                    Layout.fillWidth: true
                                    quiet: true
                                    enabled: page.hasProject && !page.view.busy && !page.referenceReason
                                    text: page.t("使用本曲主唱干声")
                                    onClicked: {
                                        if (page.controller.studioHasPreparedLead)
                                            page.controller.useStudioPreparedLead()
                                        else if (page.vocal)
                                            page.controller.setStudioReference(page.vocal.url)
                                    }
                                }
                            }
                            DropArea {
                                id: referenceDrop
                                objectName: "tuningReferenceDrop"
                                anchors.fill: parent
                                enabled: page.hasProject && !page.view.busy && !page.referenceReason
                                onEntered: drag => drag.accepted = drag.hasUrls && page.controller.canDropStudioReference(drag.urls)
                                onDropped: drop => {
                                    if (drop.hasUrls && page.controller.canDropStudioReference(drop.urls)) {
                                        const file = drop.urls[0]
                                        drop.acceptProposedAction()
                                        Qt.callLater(() => page.controller.setStudioReference(file))
                                    }
                                }
                            }
                        }
                        Button {
                            objectName: "tuningPreparedStyle"
                            visible: page.referencePanel && (page.preparedStyle.available === true || (page.hasProject && page.hasReference))
                            Layout.fillWidth: true
                            quiet: true; leadingGlyph: "sparkles"
                            enabled: !page.view.busy && !page.studio.preparedStyleAction.busy
                            text: page.t("把这首原唱收藏为风格…")
                            onClicked: {
                                if (page.preparedStyle.available)
                                    preparedStyleDialog.showProfile(page.preparedStyle)
                                else if (page.controller.styleBoard.addStudioReference())
                                    page.studio.setTuningTab(1)
                            }
                        }
                        Caption {
                            objectName: "tuningReferenceUnavailable"
                            visible: page.referencePanel && page.hasProject && !!page.referenceReason
                            Layout.fillWidth: true
                            wrapMode: Text.Wrap; elide: Text.ElideNone
                            text: page.t("当前格式不支持参考模仿") + " · " + page.referenceReason
                        }
                        ColumnLayout {
                            visible: page.referencePanel && page.hasProject && !page.referenceReason
                            Layout.fillWidth: true; spacing: 5
                            Caption {
                                objectName: "tuningReferenceStatus"
                                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                color: page.hasReference ? page.theme.accent : page.theme.muted
                                text: page.referenceActive && page.hasReference ? page.t("正在使用参考模仿")
                                    : page.hasReference
                                        ? (page.controller.studioPreparedReferenceRetained
                                            ? page.t("已载入原唱干声 · 拖动下方滑块将重新生成模仿曲线（保留手绘）")
                                            : page.t("已载入干声，可启用模仿或直接调整滑块。"))
                                        : page.t("选择原唱干声后可调整以下模仿强度。")
                            }
                            Button {
                                objectName: "tuningToggleReferenceEffect"
                                visible: page.hasReference
                                Layout.fillWidth: true
                                enabled: !page.view.busy
                                quiet: page.referenceActive
                                text: page.referenceActive ? page.t("清除参考效果") : page.t("启用参考模仿")
                                onClicked: {
                                    if (page.referenceActive)
                                        page.controller.clearStudioReferenceEffect()
                                    else
                                        page.controller.setStudioModeKey("reference")
                                }
                            }
                            Repeater {
                                model: [{key:"loudness", label:"响度/力度"}, {key:"tension", label:"张力"},
                                        {key:"breathiness", label:"气声"}, {key:"voicing", label:"实声比例"}]
                                delegate: StudioAmount {
                                    required property var modelData
                                    objectName: "tuningReferenceAmount_" + channel
                                    channel: modelData.key
                                    fieldLabel: page.t(modelData.label)
                                    supported: page.referenceControls.includes(channel === "loudness" ? "dynamics" : channel)
                                    enabled: page.hasReference && !page.view.busy && supported
                                    onMoved: page.controller.setStudioReferenceAmount(channel, value)
                                }
                            }
                            Button {
                                objectName: "tuningResetReferenceAmounts"
                                quiet: true; leadingGlyph: "refresh"
                                enabled: page.hasReference && !page.view.busy
                                text: page.t("恢复默认强度")
                                onClicked: page.controller.resetStudioReferenceAmounts()
                            }
                            UiInspectorSection {
                                objectName: "tuningReferenceDetails"
                                Layout.fillWidth: true
                                theme: page.theme
                                title: page.t("进阶细节（实验）")
                                expanded: false
                                visible: page.controller.studioReferenceDetails.length > 0
                                Repeater {
                                    model: [
                                        {key: "stabilize_pitch_intonation", name: "tuningStabilizePitch",
                                            label: page.t("修正原唱微跑调（保留滑音颤音）")},
                                        {key: "reference_phoneme_timing", name: "tuningPhonemeTiming",
                                            label: page.t("模仿原唱咬字快慢")},
                                        {key: "reference_mouth_opening", name: "tuningMouthOpening",
                                            label: page.t("模仿原唱开口度（SV2）")},
                                        {key: "reference_auto_breath", name: "tuningAutoBreath",
                                            label: page.t("自动插入句间换气（br）")},
                                        {key: "reference_falsetto", name: "tuningFalsetto",
                                            label: page.t("模仿原唱真假声（ACEP）")}
                                    ]
                                    delegate: UiCheckBox {
                                        required property var modelData
                                        readonly property bool intonation: modelData.key === "stabilize_pitch_intonation"
                                        objectName: modelData.name
                                        Layout.fillWidth: true
                                        theme: page.theme
                                        visible: page.controller.studioReferenceDetails.includes(modelData.key)
                                        enabled: page.hasReference && !page.view.busy
                                            && (!intonation || page.controller.studioCanRebuildReferencePitch)
                                        text: modelData.label
                                        checked: page.view[modelData.key] ?? intonation
                                        onToggled: page.controller.setStudioReferenceDetail(modelData.key, checked)
                                    }
                                }
                            }
                        }
                        ColumnLayout {
                            visible: !page.referencePanel
                            Layout.fillWidth: true; spacing: 6
                            Caption { color: page.theme.text; text: page.t("唱腔风格") }
                            UiComboBox {
                                objectName: "tuningStyleCombo"
                                theme: page.theme; Layout.fillWidth: true
                                enabled: page.hasProject && !page.view.busy
                                fieldLabel: page.t("唱腔风格")
                                textRole: "label"; valueRole: "id"; model: page.styleChoices
                                currentIndex: model.findIndex(row => row.id === page.controller.studioStyle)
                                displayText: currentText || page.brush.recipeName || page.t(page.controller.studioStyle)
                                onActivated: index => page.controller.applyStudioStyle(valueAt(index))
                            }
                            Caption { color: page.theme.text; text: page.t("叠加特色唱腔（可选）") }
                            TechniqueChoice {
                                objectName: "tuningTechniqueCombo"
                                fieldLabel: page.t("叠加特色唱腔（可选）")
                            }
                            Caption {
                                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                text: page.t("可叠加在上方风格之上，用于戏腔或转音点缀。")
                            }
                            TechniqueDetails {}
                            Caption {
                                objectName: "tuningStyleScope"
                                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                visible: page.hasProject
                                text: page.t("全曲 · {0} 条演唱轨").replace("{0}", page.styleTargets.filter(Boolean).length)
                                    + (page.marked ? "\n" + page.t("选区 · {0} 条演唱轨 · {1}–{2} s")
                                        .replace("{0}", page.selectedTrackCount)
                                        .replace("{1}", page.selection.start.toFixed(2)).replace("{2}", page.selection.end.toFixed(2)) : "")
                            }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 6
                                Button {
                                    objectName: "tuningApplyStyleSong"
                                    Layout.fillWidth: true
                                    primary: true
                                    enabled: page.hasProject && !page.view.busy && (page.hasBrush || page.hasTargetRegions)
                                    text: page.hasBrush ? page.t("套用到全曲") : page.t("清除所选轨风格")
                                    helpText: page.hasBrush
                                        ? page.t("替换所选演唱轨的全曲风格和唱腔，包括已有片段。可以撤销。")
                                        : page.t("移除所选演唱轨的风格片段。可以撤销。")
                                    onClicked: {
                                        page.controller.clearStudioReferenceEffect()
                                        page.controller.applyStyleToSong()
                                    }
                                }
                                Button {
                                    objectName: "tuningApplyStyleSelection"
                                    Layout.fillWidth: true
                                    enabled: page.hasProject && page.hasBrush && page.marked && page.selectedTrackCount > 0 && !page.view.busy
                                    text: page.t("套用到选区")
                                    helpText: page.t("只对当前选中时间段生成片段，同轨重叠自动覆盖。")
                                    onClicked: {
                                        page.controller.clearStudioReferenceEffect()
                                        page.controller.addRegion()
                                    }
                                }
                            }
                            Caption {
                                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                                text: page.t("用「框选风格」在钢琴卷帘拖出选区。")
                            }
                            Repeater {
                                model: [{key:"strength", label:"风格强度"}, {key:"loudness", label:"动态力度"},
                                        {key:"tension", label:"张力"}, {key:"breathiness", label:"气声"}]
                                delegate: StudioAmount {
                                    required property var modelData
                                    objectName: "tuningStyleAmount_" + channel
                                    channel: modelData.key
                                    fieldLabel: page.t(modelData.label)
                                    supported: channel === "tension" ? !!page.view.supportsTension
                                        : channel === "breathiness" ? !!page.view.supportsBreathiness : true
                                    enabled: page.hasProject && !page.view.busy && supported
                                        && (channel !== "strength" || page.controller.studioStyle !== "none")
                                    onMoved: {
                                        page.controller.clearStudioReferenceEffect()
                                        page.controller.setStudioAmount(channel, value)
                                    }
                                }
                            }
                        }
                    }
                    Section {
                        visible: !page.note.id && !page.regionInfo.id && !page.referencePanel && page.hasProject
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
                        objectName: "tuningOpenStyleWorkshop"
                        visible: !page.note.id && !page.regionInfo.id && !page.referencePanel
                        Layout.fillWidth: true; Layout.margins: 10
                        quiet: true; leadingGlyph: "nav_workshop"; trailingGlyph: "arrow_right"
                        text: page.t("去风格工坊制作 / 管理风格")
                        onClicked: page.studio.setTuningTab(1)
                    }
                    Caption {
                        Layout.fillWidth: true; Layout.leftMargin: 10; Layout.rightMargin: 10
                        visible: !!page.controller.studioNotice
                        text: page.controller.studioNotice
                        elide: Text.ElideNone; wrapMode: Text.Wrap
                    }
                }
            }
            Rectangle {
                objectName: "tuningReviewPanel"
                visible: page.reviewOpen && !lyrics.opened
                Layout.preferredWidth: page.width < 740 ? 240 : page.width < 1050 ? 304 : 328
                Layout.minimumWidth: Layout.preferredWidth; Layout.maximumWidth: Layout.preferredWidth
                Layout.fillHeight: true
                color: page.theme.glassChrome
                ColumnLayout {
                    anchors.fill: parent; spacing: 6
                    RowLayout {
                        Layout.fillWidth: true; Layout.margins: 8
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 2
                            Label {
                                text: page.t("待核对清单"); color: page.theme.text
                                font.weight: Font.DemiBold
                            }
                            Caption {
                                text: page.t("已处理 {0} / {1}").replace("{0}", page.reviewProgress.resolved)
                                    .replace("{1}", page.reviewProgress.total)
                            }
                        }
                        Tool { text: page.t("返回调音"); onClicked: page.controller.setReviewPanelOpen(false) }
                    }
                    Flow {
                        Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8; spacing: 3
                        Repeater {
                            model: [
                                {key: "all", label: page.t("全部")}, {key: "pitch", label: page.t("音高")},
                                {key: "split_ghost", label: page.t("碎音与切分")},
                                {key: "lyric_gap", label: page.t("漏音与词")}
                            ]
                            delegate: Tool {
                                required property var modelData
                                selected: page.controller.reviewCategoryFilter === modelData.key
                                text: modelData.label
                                onClicked: page.controller.setReviewCategoryFilter(modelData.key)
                            }
                        }
                    }
                    Flow {
                        Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8; spacing: 3
                        visible: page.controller.reviewMixAvailable || page.reviewProgress.autoGhostCount > 0
                        Tool {
                            visible: page.controller.reviewMixAvailable
                            text: page.t("干声"); selected: page.controller.reviewAudioMode === "dry"
                            onClicked: page.controller.setReviewAudioMode("dry")
                        }
                        Tool {
                            visible: page.controller.reviewMixAvailable
                            text: page.t("原曲"); selected: page.controller.reviewAudioMode === "mix"
                            onClicked: page.controller.setReviewAudioMode("mix")
                        }
                        Tool {
                            visible: page.reviewProgress.autoGhostCount > 0; enabled: !page.view.busy
                            text: page.t("清理误识别碎音（{0}）").replace("{0}", page.reviewProgress.autoGhostCount)
                            onClicked: page.controller.cleanAllHighConfidenceGhosts()
                        }
                    }
                    Caption {
                        Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8
                        visible: !!page.controller.reviewNotice
                        text: page.controller.reviewNotice; wrapMode: Text.Wrap; elide: Text.ElideNone
                    }
                    UiDivider { theme: page.theme; Layout.fillWidth: true }
                    ScrollView {
                        Layout.fillWidth: true; Layout.fillHeight: true
                        clip: true; contentWidth: availableWidth
                        Flickable {
                            id: reviewFlick
                            contentWidth: width; contentHeight: reviewList.implicitHeight + 12
                            boundsBehavior: Flickable.StopAtBounds
                            ColumnLayout {
                                id: reviewList
                                x: 8; y: 4; width: Math.max(0, reviewFlick.width - 20); spacing: 6
                                Caption {
                                    Layout.fillWidth: true
                                    visible: !page.reviewItems.length
                                    text: page.t("当前筛选下没有待核对的音符。")
                                    wrapMode: Text.Wrap; elide: Text.ElideNone
                                }
                                Caption {
                                    Layout.fillWidth: true
                                    visible: primaryItems.model.length === 0 && secondaryItems.model.length > 0
                                    text: page.t("高优先项已全部处理，以下为次要提示。")
                                    wrapMode: Text.Wrap; elide: Text.ElideNone
                                }
                                Repeater {
                                    id: primaryItems
                                    model: page.reviewOpen ? page.reviewItems.filter(row => row.tier === "high") : []
                                    delegate: ReviewCard {}
                                }
                                Section {
                                    id: secondaryReview
                                    objectName: "tuningSecondaryReview"
                                    visible: secondaryItems.model.length > 0
                                    title: page.t("次要提示（{0}）").replace("{0}", secondaryItems.model.length)
                                    expanded: (primaryItems.model.length === 0 && secondaryItems.model.length > 0)
                                        || secondaryItems.model.some(row => row.id === page.controller.reviewActiveId)
                                    Repeater {
                                        id: secondaryItems
                                        model: page.reviewOpen ? page.reviewItems.filter(row => row.tier === "secondary") : []
                                        delegate: ReviewCard {}
                                    }
                                }
                                Section {
                                    objectName: "tuningIssuesList"
                                    visible: page.protectionIssues.rows.length > 0
                                    title: page.t("编辑保护")
                                    Repeater {
                                        model: page.protectionIssues.rows
                                        delegate: Tool {
                                            required property var modelData
                                            objectName: "tuningIssueRow"
                                            Layout.fillWidth: true; leftAligned: true
                                            text: [(modelData.lyric || page.t("无歌词音符")), modelData.reason].join(" · ")
                                            onClicked: page.focusNote(modelData)
                                        }
                                    }
                                    Caption {
                                        Layout.fillWidth: true; wrapMode: Text.Wrap
                                        visible: page.protectionIssues.truncated
                                        text: page.t("还有更多问题。处理当前清单后可重新检查。")
                                    }
                                }
                                Caption {
                                    Layout.fillWidth: true; wrapMode: Text.Wrap
                                    visible: !!page.reviewProgress.truncated
                                    text: page.t("准备报告仅保留了优先级最高的核对项。")
                                }
                            }
                        }
                    }
                    UiDivider { theme: page.theme; Layout.fillWidth: true }
                    Caption {
                        Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8
                        wrapMode: Text.Wrap
                        text: page.t("待核对项为可选提示，无需全部处理即可直接导出。")
                    }
                    Button {
                        objectName: "tuningReviewExport"
                        Layout.fillWidth: true; Layout.leftMargin: 8; Layout.rightMargin: 8; Layout.bottomMargin: 8
                        enabled: page.hasProject && !page.view.busy
                        primary: true; leadingGlyph: "export_file"
                        text: page.t("导出虚拟歌手工程")
                        onClicked: page.exportProject()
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

    PreparedStyleDialog { id: preparedStyleDialog; theme: page.theme; actions: page.studio }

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
    readonly property bool shortcutReady: page.visible && page.tab === 0 && !page.textFocus
        && !lyrics.opened && !draftDialog.opened && !(keyboard && keyboard.shortcutRecording)
    Shortcut { sequences: page.shortcut("tuning_select", ["V", "1"]); enabled: page.shortcutReady && page.hasProject; onActivated: page.tool("note") }
    Shortcut { sequences: page.shortcut("tuning_draw", ["B", "2"]); enabled: page.shortcutReady && page.hasProject; onActivated: page.tool("draw") }
    Shortcut { sequences: page.shortcut("tuning_erase", ["E", "3"]); enabled: page.shortcutReady && page.hasProject; onActivated: page.tool("erase") }
    Shortcut { sequences: page.shortcut("tuning_undo", ["Ctrl+Z"]); enabled: page.shortcutReady && undoAction.enabled; onActivated: undoAction.trigger() }
    Shortcut { sequences: page.shortcut("tuning_redo", ["Ctrl+Y", "Ctrl+Shift+Z"]); enabled: page.shortcutReady && redoAction.enabled; onActivated: redoAction.trigger() }
    Shortcut { sequence: "Alt+Down"; enabled: page.visible && page.tab === 0 && page.reviewOpen; onActivated: page.controller.stepReviewItem(1) }
    Shortcut { sequence: "Alt+Up"; enabled: page.visible && page.tab === 0 && page.reviewOpen; onActivated: page.controller.stepReviewItem(-1) }
    Shortcut {
        sequences: page.shortcut("tuning_delete", ["Delete", "Backspace"])
        enabled: page.shortcutReady && deleteAction.enabled
        onActivated: deleteAction.trigger()
    }
    Shortcut {
        sequence: "Ctrl+A"
        enabled: page.shortcutReady && page.hasProject
        onActivated: page.controller.selectAllNotes()
    }
    Shortcut {
        sequence: "Ctrl+0"
        enabled: page.shortcutReady && page.hasProject
        onActivated: page.controller.setViewport(roll.origin, roll.fullSpan)
    }
    Shortcut {
        sequence: "S"
        enabled: page.shortcutReady && splitAction.enabled && roll.selectedNotes.length === 1
        onActivated: splitAction.trigger()
    }
    Shortcut {
        sequence: "M"
        enabled: page.shortcutReady && mergeAction.enabled
        onActivated: mergeAction.trigger()
    }
    Shortcut {
        sequence: "Space"
        enabled: page.shortcutReady && playAction.enabled
        onActivated: playAction.trigger()
    }
    Shortcut {
        sequence: "Escape"
        enabled: page.shortcutReady && !page.searchOpen && (roll.selectedNotes.length > 0 || !!page.selection.regionId || roll.selectionEnd > roll.selectionStart)
        onActivated: roll.clearSelection()
    }
    Shortcut { sequences: page.shortcut("tuning_parameters", ["P"]); enabled: page.shortcutReady && page.hasProject; onActivated: page.controller.setParameterOpen(!page.view.parameterOpen) }
    VwaFileDialog {
        id: projectPicker
        objectName: "tuningProjectDialog"
        title: page.t("打开虚拟歌手工程")
        nameFilters: [page.t("虚拟歌手工程") + " (*.svp *.ustx *.vpr *.vprx *.vsqx *.acep *.ufdata)"]
        onChosen: f => page.controller.chooseProject(f)
    }
    VwaFileDialog {
        id: referencePicker
        title: page.t("选择参考原唱")
        nameFilters: [page.t("音频") + " (*.wav *.mp3 *.flac)"]
        onChosen: f => page.controller.setStudioReference(f)
    }
    VwaFileDialog {
        id: destination
        objectName: "tuningProjectExportDialog"
        fileMode: FileDialog.SaveFile
        title: page.t("导出虚拟歌手工程")
        onChosen: f => page.controller.exportStudioProject(f)
    }
}
