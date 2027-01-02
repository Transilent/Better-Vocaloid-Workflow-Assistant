import QtQuick
import VwaTheme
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
    property int workspaceTab: 0
    property bool detailsOpen: false
    onDetailsOpenChanged: if (!reviewOpen) inspectorOpen = detailsOpen
    readonly property QtObject directory: controller.phrases
    readonly property var phraseRows: directory.rows
    readonly property var currentPhrase: phraseRows[directory.activeIndex] || null
    readonly property var suggestions: currentPhrase?.issues || []
    property int auditionMode: directory.hasReferenceAudio ? 1 : 2
    property bool auditionLoop: false
    readonly property real playhead: controller.referencePlaying ? controller.referencePlayhead : roll.editCursor
    Connections {
        target: page.directory
        function onChanged() {
            if (!page.directory.hasReferenceAudio && page.auditionMode !== 2)
                page.auditionMode = 2
            else if (page.directory.hasReferenceAudio && page.auditionMode === 2)
                page.auditionMode = 1
        }
    }
    readonly property Item roll: (page.timeline as Item) || emptyRoll
    readonly property alias arrangement: arrangementLoader.item
    readonly property bool distilling: !!arrangement && arrangement.distillOpen
    Item {
        id: emptyRoll
        readonly property var selectedNotes: []
        readonly property bool scoreEditable: false
        readonly property real editCursor: 0
        readonly property real plotLeft: 0
        readonly property real origin: 0
        readonly property real visibleStart: 0
        readonly property real visibleSpan: 1
        readonly property real selectionEnd: 0
        readonly property real selectionStart: 0
    }
    onWorkspaceTabChanged: {
        controller.stopReviewAudio()
        if (workspaceTab) {
            arrangementLoader.active = true
            controller.setReviewPanelOpen(false)
            quantizeOpen = false
            lyrics.close()
        }
    }
    Connections {
        target: page.directory
        function onFramed(low, high) { if (page.timeline) Qt.callLater(roll.framePitch, low, high) }
        function onDistillRequested() { page.openLibrary() }
    }
    property int laneChannel: 0
    property bool searchOpen: false
    property bool quantizeOpen: false
    readonly property bool reviewOpen: controller.reviewPanelOpen
    readonly property var reviewProgress: controller.reviewProgress
    readonly property var reviewItems: controller.reviewItems
    property var protectionIssues: ({rows: [], truncated: false})
    readonly property var draftReview: editStatus.draftReview || ({})
    function showDraftReview() {
        if (visible && workspaceTab === 0 && draftReview.notes !== undefined && !draftDialog.visible)
            draftDialog.open()
    }
    onDraftReviewChanged: Qt.callLater(showDraftReview)
    onVisibleChanged: {
        if (!visible) {
            if (lyrics) lyrics.close()
            quantizeOpen = false
            if (draftDialog && draftDialog.visible) draftDialog.close()
            if (controller) controller.stopReviewAudio()
        }
        Qt.callLater(showDraftReview)
    }
    function openLibrary() {
        if (controller.styleBoard) controller.styleBoard.refreshBoardLibrary()
        workspaceTab = 1
        arrangementLoader.active = true
        if (arrangementLoader.item) arrangementLoader.item.distillOpen = true
        else arrangementLoader.pendingLibrary = true
    }
    Connections {
        target: page.studio
        function onTuningTabChanged() {
            if (page.studio.tuningTab) page.openLibrary()
            else if (page.distilling) {
                arrangement.distillOpen = false
                page.workspaceTab = 0
            }
        }
    }
    onReviewOpenChanged: {
        if (reviewOpen) {
            if (lyrics) lyrics.close()
            protectionIssues = controller.editingIssues()
            inspectorOpen = true
        } else if (inspectorPane) {
            inspectorPane.resetReview()
            inspectorOpen = detailsOpen
        }
    }
    function toggleReview() {
        if (reviewOpen && !inspectorOpen) inspectorOpen = true
        else controller.toggleReviewPanel()
    }
    function toggleDetails() {
        detailsOpen = !detailsOpen || !inspectorOpen || reviewOpen
        if (detailsOpen) {
            inspectorOpen = true
            lyrics.close()
            controller.setReviewPanelOpen(false)
        }
    }
    Connections {
        target: page.controller
        function onEditingIssuesChanged() {
            if (page.reviewOpen) page.protectionIssues = page.controller.editingIssues()
        }
        function onReviewFocusChanged() {
            if (!page.reviewOpen) return
            page.inspectorOpen = true
            inspectorPane.focusReview(page.controller.reviewActiveId)
        }
        function onAcepRedirectRequested(targetPath, fileName) {
            acepRedirectDialog.targetPath = targetPath
            acepRedirectDialog.fileName = fileName
            acepRedirectDialog.open()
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
        if (studio.tuningTab) openLibrary()
        updateInspectorSelection()
        Qt.callLater(directory.frame)
    }

    function t(value) { return controller.text(value) }
    function withKey(label, action, fallback) {
        const keys = shortcut(action, fallback)
        return keys.length ? t(label) + " (" + keys.join(" / ") + ")" : t(label)
    }
    function fileName(path) { return String(path || "").replace(/\\/g, "/").split("/").pop() }
    function search() {
        workspaceTab = 0
        quantizeOpen = false
        searchOpen = true
        editor.searchField.forceActiveFocus()
        editor.searchField.selectAll()
    }
    function closeSearch() {
        searchOpen = false
        roll.forceActiveFocus()
    }
    function openQuantize() {
        workspaceTab = 0
        searchOpen = false
        quantizeOpen = true
    }
    function closeQuantize() {
        quantizeOpen = false
        roll.forceActiveFocus()
    }
    function focusNote(row) {
        if (!row || !row.id) return
        controller.selectMatch(row.trackId, row.id)
        roll.revealPitch(row.pitch, row.trackId, row.id)
    }
    function exportProject() {
        destination.nameFilters = [view.projectSuffix.toUpperCase() + " (*." + view.projectSuffix + ")"]
        destination.currentFolder = controller.suggestedProjectExportFolder()
        destination.selectedFile = controller.suggestedProjectExport()
        destination.open()
    }
    readonly property alias deleteAction: deleteAction
    readonly property alias lyrics: lyrics
    readonly property alias mergeAction: mergeAction
    readonly property alias playAction: playAction
    readonly property alias preparedStyleDialogLoader: preparedStyleDialogLoader
    readonly property alias projectPicker: projectPicker
    readonly property alias redoAction: redoAction
    readonly property alias referencePicker: referencePicker
    readonly property alias splitAction: splitAction
    readonly property alias undoAction: undoAction
    property alias inspectorOpen: daw.inspectorOpen
    readonly property alias timeline: editor.timeline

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
        onTriggered: {
            if (page.currentPhrase)
                page.controller.auditionPhrase(["vocal", "both", "piano"][page.auditionMode], editor.auditionBalance, page.auditionLoop)
            else page.controller.toggleReferenceTransport(-1)
        }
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
            page.controller.splitNoteAt(context ? roll.contextNote.id : roll.selectedNotes[0], context ? roll.contextTime : page.playhead)
        }
    }
    Controls.Action {
        id: mergeAction
        text: page.t("合并")
        enabled: roll.scoreEditable && roll.selectedNotes.length >= 1 && !page.view.busy
        onTriggered: page.directory.action("merge")
    }

    Shortcut { sequences: page.shortcut("tuning_open", ["Ctrl+O"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible; onActivated: projectPicker.open() }
    Shortcut { sequences: page.shortcut("tuning_save", ["Ctrl+S"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.hasProject && !page.view.busy; onActivated: page.controller.saveStudioProjectInPlace() }
    Shortcut { sequences: page.shortcut("tuning_export", ["Ctrl+E"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.hasProject && !page.view.busy; onActivated: page.exportProject() }
    Shortcut { sequences: page.shortcut("tuning_lyrics", ["Ctrl+L"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.hasProject; onActivated: { page.workspaceTab = 0; page.controller.setReviewPanelOpen(false); lyrics.open() } }
    Shortcut { sequences: page.shortcut("tuning_find", ["Ctrl+F"]); enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.hasProject; onActivated: page.search() }
    Shortcut { sequence: "Escape"; enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.searchOpen && !lyrics.opened; onActivated: page.closeSearch() }
    Shortcut { sequence: "Escape"; enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.quantizeOpen && !page.searchOpen && !lyrics.opened; onActivated: page.closeQuantize() }
    Shortcut { sequence: "Escape"; enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && lyrics.opened; onActivated: lyrics.close() }

    DawWorkspaceScaffold {
        id: daw
        readonly property Item host: page
        theme: page.theme
        anchors.fill: parent
        toolbarContent: TuningToolbar { page: daw.host }
        bannerContent: [
            RowLayout {
                visible: page.controller.externalChange
                Layout.fillWidth: true; Layout.margins: 8
                DawControls.Small { Layout.fillWidth: true; text: page.t("检测到外部软件已保存改动") }
                DawControls.Button { text: page.t("刷新同步"); onClicked: page.controller.syncExternal() }
            },
            Rectangle {
                objectName: "tuningDraftConflictBanner"
                visible: !!page.view.draftConflict
                Layout.fillWidth: true
                Layout.preferredHeight: visible ? conflictRow.implicitHeight + 14 : 0
                color: page.theme.bgRaised
                RowLayout {
                    id: conflictRow
                    anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12; spacing: 8
                    UiStatusDot { theme: page.theme; state: "warning" }
                    DawControls.Small {
                        Layout.fillWidth: true; color: page.theme.text; wrapMode: Text.Wrap
                        text: page.t("草稿与磁盘版本发生冲突：") + String(page.view.draftConflict || "")
                    }
                    DawControls.Button {
                        text: page.t("载入磁盘最新草稿")
                        enabled: !!page.view.canReloadDraft
                        onClicked: page.controller.reloadLatestDraft()
                    }
                    DawControls.Button {
                        primary: true
                        text: page.t("覆盖保存当前编辑")
                        enabled: !!page.view.canSaveDraftRevision
                        onClicked: page.controller.saveDraftRevision()
                    }
                }
                UiDivider { theme: page.theme; anchors.bottom: parent.bottom; anchors.left: parent.left; anchors.right: parent.right }
            }
        ]
        railVisible: page.hasProject
        railWidth: lyrics.opened ? Math.max(210, Math.min(272, page.width * 0.21))
                                 : Math.max(230, Math.min(320, page.width * 0.25))
        leftRailContent: Loader {
            active: page.hasProject
            sourceComponent: TuningPhraseDirectory {
                theme: page.theme; controller: page.controller; rows: page.phraseRows
                cursor: page.playhead
                workspaceTab: page.workspaceTab
                onEditLyrics: {
                    page.workspaceTab = 0
                    page.controller.setReviewPanelOpen(false)
                    lyrics.open()
                }
            }
        }
        canvasContent: RowLayout {
            spacing: 0
            Loader {
                id: arrangementLoader
                property bool pendingLibrary: false
                onLoaded: {
                    if (pendingLibrary) item.distillOpen = true
                    pendingLibrary = false
                }
                Layout.fillWidth: true; Layout.fillHeight: true
                visible: page.workspaceTab !== 0 && (page.hasProject || page.distilling)
                active: false
                Component.onCompleted: setSource(Qt.resolvedUrl("TuningArrangement.qml"), {
                    renderDiffMode: Qt.binding(() => page.workspaceTab === 2),
                    controller: page.controller, theme: page.theme,
                    rows: Qt.binding(() => page.phraseRows),
                    roll: Qt.binding(() => page.timeline),
                    view: Qt.binding(() => page.view),
                    pageActive: Qt.binding(() => page.pageActive)
                })
                Connections {
                    target: arrangementLoader.item
                    function onDistillOpenChanged() {
                        if (!arrangementLoader.item.distillOpen) {
                            if (page.studio.tuningTab) page.studio.setTuningTab(0)
                            if (!page.hasProject) page.workspaceTab = 0
                        }
                    }
                    function onReferenceRequested() { referencePicker.open() }
                    function onAuditionRequested() { playAction.trigger() }
                    function onRenderDiffCloseRequested() { page.workspaceTab = 1 }
                }
            }
            TuningCanvas {
                id: editor
                page: daw.host
            }
        }
        inspectorVisible: lyrics.opened || page.reviewOpen || (page.hasProject && !page.workspaceTab)
        inspectorCollapsible: !lyrics.opened
        inspectorOpen: false
        onInspectorOpenChanged: if (inspectorOpen && !page.reviewOpen) page.detailsOpen = true
        inspectorWidth: lyrics.opened ? Math.max(260, Math.min(344 * page.theme.scale, page.width * 0.36))
                        : page.width < 740 ? (page.reviewOpen ? 240 : 220) : page.width < 1050 ? 304 : 328
        rightInspectorContent: Item {
            TuningInspectorPane {
                id: inspectorPane
                anchors.fill: parent
                page: daw.host
            }
            Loader {
                anchors.fill: parent
                id: lyrics
                active: false
                readonly property bool opened: !!item && item.opened
                visible: opened
                function open() { if (item) item.open(); else active = true }
                onLoaded: item.open()
                function close() { if (item) item.close() }
                sourceComponent: TuningLyricBatchDialog {
                    theme: page.theme; controller: page.controller
                    sourceKey: page.view.sha256 || ""
                    onNoteRequested: row => roll.locateNote(row, true)
                }
            }
        }
        footerContent: DawControls.Small {
            Layout.fillWidth: true; Layout.leftMargin: 10; Layout.bottomMargin: 3
            text: (page.view.state === "failed" || page.view.busy ? page.view.message : page.controller.studioNotice) || ""
            visible: text.length > 0
            wrapMode: Text.Wrap
        }
    }

    Loader {
        id: preparedStyleDialogLoader
        active: false
        function ensure() { active = true; return item }
        Component.onCompleted: setSource(Qt.resolvedUrl("PreparedStyleDialog.qml"), {theme: page.theme, actions: page.studio})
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
            DawControls.Small {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                text: page.t("上次编辑时程序意外退出。你可以继续自动保存的编辑，或先查看原工程。")
            }
            DawControls.Small {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                text: page.t("音符改动 {0} 项 · 曲线 {1} 段 · 唱段 {2} 处")
                    .replace("{0}", page.draftReview.notes || 0).replace("{1}", page.draftReview.curves || 0)
                    .replace("{2}", page.draftReview.phrases || 0)
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                DawControls.Button {
                    objectName: "tuningReviewOriginal"
                    text: page.t("查看原工程")
                    onClicked: { draftDialog.close(); page.controller.resolveDraftRecovery(false) }
                }
                DawControls.Button {
                    objectName: "tuningRestoreDraft"
                    text: page.t("继续上次编辑"); primary: true
                    onClicked: { draftDialog.close(); page.controller.resolveDraftRecovery(true) }
                }
            }
        }
    }

    readonly property bool textFocus: !!(Window.activeFocusItem && (Window.activeFocusItem instanceof TextInput || Window.activeFocusItem instanceof TextEdit))
    readonly property bool shortcutReady: page.visible && !page.textFocus
        && !VwaTheme.hasActiveOverlay && !lyrics.opened && !draftDialog.opened && !acepRedirectDialog.opened && !(keyboard && keyboard.shortcutRecording)
    Shortcut { sequence: "A"; enabled: !VwaTheme.hasActiveModal && page.shortcutReady && !page.workspaceTab && roll.selectedNotes.length > 0; onActivated: directory.action("snap") }
    Shortcut { sequence: "Q"; enabled: !VwaTheme.hasActiveModal && page.shortcutReady && !page.workspaceTab && roll.scoreEditable && !page.view.busy; onActivated: page.quantizeOpen ? page.closeQuantize() : page.openQuantize() }
    Shortcut { sequences: page.shortcut("tuning_undo", ["Ctrl+Z"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && undoAction.enabled; onActivated: undoAction.trigger() }
    Shortcut { sequences: page.shortcut("tuning_redo", ["Ctrl+Y", "Ctrl+Shift+Z"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && redoAction.enabled; onActivated: redoAction.trigger() }
    Shortcut { sequence: "Alt+Down"; enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.reviewOpen; onActivated: page.controller.stepReviewItem(1) }
    Shortcut { sequence: "Alt+Up"; enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && page.visible && page.reviewOpen; onActivated: page.controller.stepReviewItem(-1) }
    Shortcut {
        sequences: page.shortcut("tuning_delete", ["Delete", "Backspace"])
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && deleteAction.enabled
        onActivated: deleteAction.trigger()
    }
    Shortcut {
        sequence: "Ctrl+A"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.hasProject
        onActivated: page.controller.selectAllNotes()
    }
    Shortcut {
        sequence: "Ctrl+C"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && !page.workspaceTab && roll.scoreEditable && !page.view.busy && roll.selectedNotes.length > 0
        onActivated: page.controller.copyNotesAsCommonNote()
    }
    Shortcut {
        sequence: "Ctrl+V"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && !page.workspaceTab && roll.scoreEditable && !page.view.busy
        onActivated: page.playhead >= 0 ? page.controller.pasteNotesFromCommonNoteAt(page.playhead) : page.controller.pasteNotesFromCommonNote()
    }
    Shortcut {
        sequence: "Ctrl+D"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && !page.workspaceTab && roll.scoreEditable && !page.view.busy && roll.selectedNotes.length > 0
        onActivated: page.controller.duplicateSelectedNotes()
    }
    Shortcut {
        sequence: "Ctrl+0"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.hasProject
        onActivated: page.controller.setViewport(roll.origin, roll.fullSpan)
    }
    Shortcut {
        sequence: "S"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && splitAction.enabled && roll.selectedNotes.length === 1
        onActivated: splitAction.trigger()
    }
    Shortcut {
        sequence: "M"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && mergeAction.enabled
        onActivated: mergeAction.trigger()
    }
    Shortcut {
        sequence: "Space"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && playAction.enabled
        onActivated: playAction.trigger()
    }
    Shortcut {
        sequence: "Escape"
        enabled: !VwaTheme.hasActiveModal && page.shortcutReady && !page.searchOpen && (roll.selectedNotes.length > 0 || !!page.selection.regionId || roll.selectionEnd > roll.selectionStart)
        onActivated: roll.clearSelection()
    }
    Shortcut { sequences: page.shortcut("tuning_parameters", ["P"]); enabled: !VwaTheme.hasActiveModal && page.shortcutReady && page.hasProject; onActivated: page.controller.setParameterOpen(!page.view.parameterOpen) }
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
    UiDialog {
        id: acepRedirectDialog
        objectName: "tuningAcepRedirectDialog"
        property string targetPath: ""
        property string fileName: ""
        theme: page.theme
        width: Math.min(500, page.width - 32)
        title: page.t("ACEP 需保存在原工程目录")
        contentItem: ColumnLayout {
            spacing: 10
            DawControls.Small {
                Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                color: page.theme.text
                text: page.t("ACEP 工程依赖原目录的 Samples 与音频引用，不能直接保存到其他文件夹。")
            }
            DawControls.Small {
                Layout.fillWidth: true; wrapMode: Text.WrapAnywhere; elide: Text.ElideNone
                text: acepRedirectDialog.targetPath
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                DawControls.Button {
                    text: page.t("取消")
                    onClicked: acepRedirectDialog.close()
                }
                DawControls.Button {
                    objectName: "tuningAcepRedirectConfirm"
                    primary: true
                    enabled: !page.view.busy
                    text: page.t("一键改存到原工程目录")
                    onClicked: {
                        const target = acepRedirectDialog.targetPath
                        acepRedirectDialog.close()
                        if (target) page.controller.exportStudioProjectPath(target)
                    }
                }
            }
        }
    }
    VwaFileDialog {
        id: destination
        objectName: "tuningProjectExportDialog"
        fileMode: FileDialog.SaveFile
        title: page.t("导出虚拟歌手工程")
        onChosen: f => page.controller.exportStudioProject(f)
    }
}
