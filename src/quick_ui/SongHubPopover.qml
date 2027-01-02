import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import VwaTheme
import "core"

// Dual-tab Liquid Glass Song Hub anchored to the top-left song card:
//   Tab 0: Switch / create / search songs
//   Tab 1: Current song artifacts grouped by stage (drag-out, context actions, link external files)
// Replaces the legacy push-layout global right ArtifactDrawer with zero canvas squeeze.
Popup {
    id: popup
    objectName: "shellSongPopover"
    property QtObject theme: VwaTheme
    required property var shell
    required property QtObject controller
    property real stageLeft: 0
    property real stageTop: 44
    property Item anchorItem: null
    property Item backdropSource: VwaTheme.backdropSource

    readonly property QtObject song: controller.songs
    property int currentTab: 0
    property string focusedStage: ""
    property var fileMenuRow: ({})
    property double _closedAtMs: 0

    signal closeOtherOverlays()

    parent: Overlay.overlay
    width: Math.min(404, Math.max(336, (parent ? parent.width : shell.width) - 24))
    padding: 12
    focus: true
    modal: false
    dim: false
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    readonly property var stageOperations: shell.pipeline.map(step => ({
        stage: step.stage,
        route: step.route,
        title: step.label,
        operation: shell.operationFor(step.stage)
    }))

    function openTab(tabIndex, stageKey) {
        const nextTab = tabIndex === 1 ? 1 : 0
        focusedStage = stageKey || ""
        currentTab = nextTab
        if (visible) {
            if (nextTab === 1) {
                song.refreshFiles()
                Qt.callLater(goToFocus)
            } else {
                song.refreshRecent()
                songSearch.forceActiveFocus()
            }
            reposition()
            return
        }
        open()
    }

    function goToFocus() {
        if (!focusedStage || !fileGroups)
            return
        for (let i = 0; i < fileGroups.count; ++i) {
            const grp = fileGroups.itemAt(i)
            if (grp && grp.modelData.stage === focusedStage) {
                filesScroll.contentY = Math.max(0, Math.min(grp.y - 4,
                    Math.max(0, filesScroll.contentHeight - filesScroll.height)))
                return
            }
        }
    }

    onStageLeftChanged: if (visible) Qt.callLater(reposition)
    onStageTopChanged: if (visible) Qt.callLater(reposition)
    function reposition() {
        const host = Overlay.overlay || shell.contentItem
        if (!host) return
        const anchor = anchorItem
        const pt = anchor ? anchor.mapToItem(host, anchor.width + 8, 0) : Qt.point(76, 54)
        const maxX = Math.max(8, host.width - width - 8)
        const estH = Math.max(implicitHeight, 240)
        const maxY = Math.max(8, host.height - Math.min(estH, host.height - 16) - 8)
        x = Math.max(stageLeft + 8, Math.min(Math.round(pt.x), maxX))
        y = Math.max(stageTop + 8, Math.min(Math.round(pt.y), maxY))
    }

    enter: Transition {
        enabled: !popup.theme.reduceMotion
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 110; easing.type: Easing.OutCubic }
        NumberAnimation { property: "scale"; from: 0.97; to: 1.0; duration: 110; easing.type: Easing.OutCubic }
    }

    background: UiGlassSurface {
        theme: popup.theme
        elevated: true
        highlighted: true
        radius: VwaTheme.radiusLg
        blurSource: popup.visible ? popup.backdropSource : null
        blurOffsetX: popup.x
        blurOffsetY: popup.y
        blurLive: popup.opened
    }

    onVisibleChanged: {
        if (visible) VwaTheme.registerOverlay(popup)
        else VwaTheme.unregisterOverlay(popup)
    }
    Component.onDestruction: VwaTheme.unregisterOverlay(popup)

    onAboutToShow: {
        closeOtherOverlays()
        song.refreshRecent()
        song.refreshFiles()
        reposition()
    }
    onOpened: {
        reposition()
        if (currentTab === 0)
            songSearch.forceActiveFocus()
        else {
            modeSwitch.forceActiveFocus()
            Qt.callLater(goToFocus)
        }
    }
    onClosed: {
        _closedAtMs = Date.now()
        songSearch.clear()
        focusedStage = ""
    }
    onCurrentTabChanged: {
        if (visible) {
            if (currentTab === 1) {
                if (songSearch.activeFocus) modeSwitch.forceActiveFocus()
                song.refreshFiles()
                Qt.callLater(goToFocus)
            } else {
                song.refreshRecent()
                Qt.callLater(() => songSearch.forceActiveFocus())
            }
            Qt.callLater(reposition)
        }
    }

    onImplicitHeightChanged: if (visible) Qt.callLater(reposition)
    Connections {
        target: popup.shell
        function onWidthChanged() { if (popup.visible) popup.reposition() }
        function onHeightChanged() { if (popup.visible) popup.reposition() }
        function onCompactChanged() { if (popup.visible) Qt.callLater(popup.reposition) }
    }
    Connections {
        target: popup.song
        function onChanged() {
            if (popup.visible && popup.currentTab === 1) {
                if (popup.focusedStage) Qt.callLater(popup.goToFocus)
                Qt.callLater(popup.reposition)
            }
        }
    }

    contentItem: ColumnLayout {
        spacing: 8

        // Top Liquid Glass segmented mode toggle: Switch Song | Song Files (N)
        UiSegmentedControl {
            id: modeSwitch
            objectName: "songHubModeSwitch"
            Layout.fillWidth: true
            theme: popup.theme
            labels: [
                popup.shell.t("切换歌曲"),
                popup.song.fileCount > 0
                    ? popup.shell.t("本曲文件") + " (" + popup.song.fileCount + ")"
                    : popup.shell.t("本曲文件")
            ]
            currentIndex: popup.currentTab
            onActivated: idx => { popup.currentTab = idx }
        }

        // --- Tab 0: Song Switcher ---
        ColumnLayout {
            id: songsTab
            objectName: "songHubSongsTab"
            visible: popup.currentTab === 0
            Layout.fillWidth: true
            spacing: 6

            UiTextField {
                id: songSearch
                objectName: "shellSongSearch"
                enabled: popup.currentTab === 0
                theme: popup.theme
                leadingGlyph: "search"
                Layout.fillWidth: true
                Layout.preferredHeight: 34
                font.pixelSize: popup.theme.fontBody
                placeholderText: popup.shell.t("搜最近歌曲…")
            }

            ScrollView {
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(276, songRecentCol.implicitHeight)
                clip: true
                contentWidth: availableWidth
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ColumnLayout {
                    id: songRecentCol
                    width: parent.width
                    spacing: 2
                    Repeater {
                        model: popup.song.recent.filter(item =>
                            item.title.toLocaleLowerCase().includes(songSearch.text.trim().toLocaleLowerCase()))
                        delegate: Item {
                            id: songRowWrap
                            required property var modelData
                            Layout.fillWidth: true
                            implicitHeight: 36
                            HoverHandler { id: songRowHover }
                            UiButton {
                                onGlass: true
                                anchors.fill: parent
                                theme: popup.theme
                                leftAligned: true
                                quiet: true
                                selected: songRowWrap.modelData.id === popup.song.current.id
                                text: songRowWrap.modelData.title
                                explainTruncation: true
                                rightPadding: songRowHover.hovered ? 86 : 62
                                onClicked: {
                                    if (popup.song.switchSong(songRowWrap.modelData.id))
                                        popup.close()
                                }
                            }
                            Row {
                                anchors.right: songFolderBtn.visible ? songFolderBtn.left : parent.right
                                anchors.rightMargin: songFolderBtn.visible ? 4 : 10
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 4
                                Repeater {
                                    model: songRowWrap.modelData.stages || []
                                    delegate: Rectangle {
                                        required property string modelData
                                        width: 6; height: 6; radius: width / 2
                                        color: modelData === "ready" ? popup.theme.success
                                            : modelData === "error" ? popup.theme.error
                                            : "transparent"
                                        border.width: modelData === "idle" ? 1 : 0
                                        border.color: popup.theme.muted
                                        opacity: modelData === "idle" ? 0.45 : 0.92
                                    }
                                }
                            }
                            UiButton {
                                onGlass: true
                                id: songFolderBtn
                                visible: songRowHover.hovered
                                anchors.right: parent.right
                                anchors.rightMargin: 4
                                anchors.verticalCenter: parent.verticalCenter
                                theme: popup.theme
                                quiet: true
                                glyph: "folder"
                                padding: 0
                                implicitWidth: 26; implicitHeight: 26
                                text: popup.shell.t("打开歌曲目录")
                                onClicked: popup.song.openSongFolder(songRowWrap.modelData.id)
                            }
                        }
                    }
                    UiText {
                        visible: popup.song.recent.length === 0
                        Layout.fillWidth: true
                        Layout.margins: 8
                        tone: "muted"
                        font.pixelSize: 12
                        text: popup.shell.t("暂无最近歌曲，可在准备页新建。")
                        wrapMode: Text.Wrap
                    }
                }
            }

            UiDivider { theme: popup.theme; Layout.fillWidth: true }
            UiButton {
                onGlass: true
                theme: popup.theme
                leftAligned: true
                quiet: true
                Layout.fillWidth: true
                leadingGlyph: "plus"
                text: popup.shell.t("新建歌曲（去准备）")
                onClicked: if (popup.song.newSong()) popup.shell.go("processing")
            }
            UiButton {
                onGlass: true
                theme: popup.theme
                leftAligned: true
                quiet: true
                Layout.fillWidth: true
                leadingGlyph: "arrow_right"
                text: popup.shell.t("查看全部历史工程")
                onClicked: popup.shell.go("results")
            }
        }

        // --- Tab 1: Current Song Files (replaces legacy right ArtifactDrawer) ---
        ColumnLayout {
            id: filesTab
            objectName: "songHubFilesTab"
            visible: popup.currentTab === 1
            Layout.fillWidth: true
            spacing: 8

            Flickable {
                id: filesScroll
                objectName: "songHubFilesScroll"
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(
                    Math.max(180, (popup.parent ? popup.parent.height : popup.shell.height) - 210),
                    Math.max(140, filesListing.implicitHeight)
                )
                clip: true
                contentWidth: width
                contentHeight: filesListing.implicitHeight
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: UiScrollBar { theme: popup.theme; policy: ScrollBar.AsNeeded }

                ColumnLayout {
                    id: filesListing
                    width: filesScroll.width
                    spacing: 8

                    UiEmptyState {
                        Layout.fillWidth: true
                        Layout.topMargin: 16
                        Layout.bottomMargin: 16
                        theme: popup.theme
                        glyph: "music_note"
                        visible: !popup.song.current.id && !popup.focusedStage
                        title: popup.shell.t("先选择一首歌")
                        detail: popup.shell.t("每一步产出的文件会集中显示在这里。")
                    }

                    Repeater {
                        id: fileGroups
                        model: popup.song.files.length ? popup.song.files : popup.stageOperations
                        onItemAdded: if (popup.focusedStage) Qt.callLater(popup.goToFocus)
                        delegate: ColumnLayout {
                            id: group
                            required property var modelData
                            objectName: "artifacts_" + modelData.stage
                            readonly property bool highlighted: modelData.stage === popup.focusedStage
                            readonly property var step: popup.stageOperations.find(s => s.stage === modelData.stage) || ({})
                            readonly property var task: step.operation || ({})
                            readonly property var files: modelData.files || []
                            visible: !!popup.song.current.id || highlighted || !!task.id
                            Layout.fillWidth: true
                            spacing: 3

                            UiSurface {
                                Layout.fillWidth: true
                                implicitHeight: 32
                                theme: popup.theme
                                tier: group.highlighted ? "elevated" : "recessed"
                                radius: popup.theme.radiusMd
                                tintColor: group.highlighted ? popup.theme.selected : "transparent"
                                showShadow: false
                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: 9
                                    anchors.rightMargin: 4
                                    spacing: 5
                                    UiText {
                                        Layout.fillWidth: true
                                        theme: popup.theme
                                        role: "section"
                                        tone: group.highlighted ? "accent" : "primary"
                                        text: group.modelData.title
                                        elide: Text.ElideRight
                                    }
                                    UiBadge {
                                        theme: popup.theme
                                        visible: group.files.length > 0
                                        text: String(group.files.length)
                                    }
                                    UiButton {
                                        onGlass: true
                                        theme: popup.theme
                                        quiet: true
                                        visible: !!group.step.route
                                        padding: 4
                                        implicitHeight: 26
                                        trailingGlyph: "arrow_right"
                                        text: popup.shell.t("前往")
                                        onClicked: {
                                            popup.close()
                                            popup.shell.go(group.step.route)
                                        }
                                    }
                                }
                            }

                            UiGroupedSection {
                                theme: popup.theme
                                Layout.fillWidth: true
                                visible: !!group.task.id
                                UiSettingRow {
                                    Layout.fillWidth: true
                                    theme: popup.theme
                                    title: group.task.label || ""
                                    detail: group.task.remaining || group.task.timing || ""
                                    action: UiButton {
                                        theme: popup.theme
                                        implicitWidth: 56
                                        quiet: true
                                        visible: !!group.task.canCancel
                                        enabled: !group.task.cancelling
                                        text: popup.shell.t("取消")
                                        onClicked: popup.controller.cancelActiveOperation(group.task.id)
                                    }
                                }
                                UiProgressBar {
                                    Layout.fillWidth: true
                                    Layout.leftMargin: 12
                                    Layout.rightMargin: 12
                                    Layout.bottomMargin: 5
                                    theme: popup.theme
                                    value: group.task.fraction || 0
                                    indeterminate: !group.task.total
                                }
                            }

                            UiText {
                                visible: group.files.length === 0 && !group.task.id && group.highlighted
                                Layout.fillWidth: true
                                Layout.leftMargin: 9
                                Layout.topMargin: 2
                                Layout.bottomMargin: 2
                                theme: popup.theme
                                tone: "muted"
                                font.pixelSize: popup.theme.fontSm
                                text: popup.shell.t("这个阶段还没有文件")
                            }

                            Repeater {
                                model: group.files
                                delegate: UiFileRow {
                                    required property var modelData
                                    theme: popup.theme
                                    Layout.fillWidth: true
                                    fileIcon: modelData.glyph || "file"
                                    text: modelData.name
                                    sizeText: modelData.sizeText || ""
                                    url: modelData.url
                                    onRevealRequested: popup.song.fileAction("reveal", modelData.path)
                                    onOpenRequested: popup.song.fileAction("open", modelData.path)
                                    onContextRequested: {
                                        popup.fileMenuRow = modelData
                                        fileMenu.popup()
                                    }
                                }
                            }
                        }
                    }
                }
            }

            UiDivider { theme: popup.theme; Layout.fillWidth: true }

            RowLayout {
                Layout.fillWidth: true
                spacing: 6
                UiButton {
                    onGlass: true
                    objectName: "songHubLinkFilesButton"
                    Layout.fillWidth: true
                    theme: popup.theme
                    leftAligned: true
                    leadingGlyph: "link"
                    enabled: !!popup.song.current.id
                    text: popup.shell.t("关联外部文件…")
                    onClicked: attachDialog.open()
                }
                UiButton {
                    onGlass: true
                    objectName: "songHubOpenFolderButton"
                    theme: popup.theme
                    quiet: true
                    leadingGlyph: "folder"
                    enabled: !!popup.song.current.id
                    text: popup.shell.t("打开目录")
                    onClicked: popup.song.openSongFolder("")
                }
            }
        }
    }

    UiMenu {
        id: fileMenu
        theme: popup.theme
        Repeater {
            model: popup.fileMenuRow.actions || []
            delegate: UiMenuItem {
                required property var modelData
                text: modelData.label || ""
                onTriggered: {
                    popup.close()
                    popup.song.sendFileTo(modelData.id, popup.fileMenuRow.path)
                }
            }
        }
        UiMenuSeparator {
            visible: (popup.fileMenuRow.actions || []).length > 0
            height: visible ? implicitHeight : 0
        }
        UiMenuItem {
            text: popup.shell.t("在资源管理器定位")
            onTriggered: popup.song.fileAction("reveal", popup.fileMenuRow.path)
        }
        UiMenuItem {
            text: popup.shell.t("用外部程序打开")
            onTriggered: popup.song.fileAction("open", popup.fileMenuRow.path)
        }
        UiMenuItem {
            text: popup.shell.t("复制文件路径")
            onTriggered: popup.song.fileAction("copy", popup.fileMenuRow.path)
        }
        UiMenuItem {
            text: popup.shell.t("移除关联（不删原文件）")
            visible: !!popup.fileMenuRow.removable
            enabled: visible
            height: visible ? implicitHeight : 0
            onTriggered: popup.song.unlinkFile(popup.fileMenuRow.path)
        }
    }

    VwaFileDialog {
        id: attachDialog
        title: popup.shell.t("关联外部文件")
        fileMode: FileDialog.OpenFiles
        onChosenFiles: files => popup.song.linkFiles(files)
    }
}
