import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import VwaTheme
import "core"

// Enhanced Liquid Glass Stage Quick Peek Popover anchored under pipeline nodes.
// Displays ALL files in the stage inside a scrollable list with full drag-out
// (UiFileRow) and context actions — replacing the legacy "open in right drawer" jump.
Popup {
    id: popup
    objectName: "shellStagePeekPopover"
    property QtObject theme: VwaTheme
    required property var shell
    required property QtObject controller
    property Item backdropSource: VwaTheme.backdropSource

    property string stageKey: ""
    property string stageRoute: ""
    property string stageTitle: ""
    property real stageLeft: 0
    property real stageTop: 44
    property Item anchorItem: null
    property var fileMenuRow: ({})
    property double _closedAtMs: 0
    property string _closedStage: ""

    signal closeOtherOverlays()
    signal openAllFilesRequested(string stageKey)

    readonly property var stageGroup: controller.songs.files.find(row => row.stage === stageKey) || ({files: []})
    readonly property var stageFiles: stageGroup.files || []
    readonly property var stageTask: stageKey ? shell.operationFor(stageKey) : ({})

    parent: Overlay.overlay
    width: Math.min(376, Math.max(280, (parent ? parent.width : shell.width) - 16))
    padding: 12
    focus: true
    modal: false
    dim: false
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    function openFor(step, anchor) {
        if (visible && stageKey === step.stage) {
            close()
            return
        }
        if (!visible && _closedStage === step.stage && Date.now() - _closedAtMs <= 140)
            return
        closeOtherOverlays()
        stageKey = step.stage
        stageRoute = step.route
        stageTitle = step.label
        anchorItem = anchor
        controller.songs.refreshFiles()
        reposition()
        open()
    }

    onStageLeftChanged: if (visible) Qt.callLater(reposition)
    onStageTopChanged: if (visible) Qt.callLater(reposition)
    function reposition() {
        const host = Overlay.overlay || shell.contentItem
        if (!host || !anchorItem) return
        const pt = anchorItem.mapToItem(host, 0, anchorItem.height + 10)
        const maxX = Math.max(8, host.width - width - 8)
        const estH = Math.max(implicitHeight, 140)
        const maxY = Math.max(48, host.height - Math.min(estH, host.height - 56) - 8)
        x = Math.max(stageLeft + 8, Math.min(Math.round(pt.x), maxX))
        y = Math.max(stageTop + 8, Math.min(Math.round(pt.y), maxY))
    }

    onVisibleChanged: {
        if (visible) VwaTheme.registerOverlay(popup)
        else VwaTheme.unregisterOverlay(popup)
    }
    Component.onDestruction: VwaTheme.unregisterOverlay(popup)

    onClosed: {
        _closedAtMs = Date.now()
        _closedStage = stageKey
    }
    onImplicitHeightChanged: if (visible) Qt.callLater(reposition)
    Connections {
        target: popup.shell
        function onWidthChanged() { if (popup.visible) Qt.callLater(popup.reposition) }
        function onHeightChanged() { if (popup.visible) Qt.callLater(popup.reposition) }
        function onCompactChanged() { if (popup.visible) Qt.callLater(popup.reposition) }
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

    contentItem: ColumnLayout {
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            UiText {
                theme: popup.theme
                role: "title"
                text: popup.stageTitle
            }
            UiBadge {
                theme: popup.theme
                visible: popup.stageFiles.length > 0
                text: String(popup.stageFiles.length)
            }
            Item { Layout.fillWidth: true }
            UiButton {
                onGlass: true
                objectName: "stagePeekGoWorkspace"
                theme: popup.theme
                primary: true
                implicitHeight: 28
                leftPadding: 10; rightPadding: 10; topPadding: 0; bottomPadding: 0
                font.pixelSize: 12
                text: popup.shell.t("进入工作区")
                onClicked: {
                    const r = popup.stageRoute
                    if (r) popup.shell.go(r)
                    else popup.close()
                }
            }
        }

        UiDivider { theme: popup.theme; Layout.fillWidth: true }

        UiText {
            visible: !!popup.stageTask.id
            Layout.fillWidth: true
            theme: popup.theme
            tone: "accent"
            font.pixelSize: 12
            text: [popup.stageTask.label, popup.stageTask.remaining || popup.stageTask.timing].filter(Boolean).join(" · ")
            elide: Text.ElideRight
        }

        Flickable {
            id: peekScroll
            objectName: "stagePeekFilesScroll"
            visible: popup.stageFiles.length > 0
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(
                Math.max(120, (popup.parent ? popup.parent.height : popup.shell.height) - 210),
                Math.min(280, peekFilesCol.implicitHeight)
            )
            clip: true
            contentWidth: width
            contentHeight: peekFilesCol.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: UiScrollBar { theme: popup.theme; policy: ScrollBar.AsNeeded }

            ColumnLayout {
                id: peekFilesCol
                width: peekScroll.width
                spacing: 3
                Repeater {
                    model: popup.stageFiles
                    delegate: UiFileRow {
                        required property var modelData
                        theme: popup.theme
                        Layout.fillWidth: true
                        fileIcon: modelData.glyph || "file"
                        text: modelData.name || ""
                        sizeText: modelData.sizeText || ""
                        url: modelData.url || ""
                        onRevealRequested: popup.controller.songs.fileAction("reveal", modelData.path)
                        onOpenRequested: popup.controller.songs.fileAction("open", modelData.path)
                        onContextRequested: {
                            popup.fileMenuRow = modelData
                            peekFileMenu.popup()
                        }
                    }
                }
            }
        }

        UiText {
            visible: popup.stageFiles.length === 0 && !popup.stageTask.id
            Layout.fillWidth: true
            Layout.margins: 6
            theme: popup.theme
            tone: "muted"
            font.pixelSize: 12
            text: popup.shell.t("暂无此阶段文件，可进入工作区开始创作。")
            wrapMode: Text.Wrap
        }

        UiDivider { theme: popup.theme; Layout.fillWidth: true }

        RowLayout {
            Layout.fillWidth: true
            spacing: 6
            UiButton {
                onGlass: true
                objectName: "stagePeekLinkFiles"
                theme: popup.theme
                leftAligned: true
                quiet: true
                Layout.fillWidth: true
                implicitHeight: 30
                leadingGlyph: "link"
                enabled: !!popup.controller.songs.current.id
                text: popup.shell.t("关联外部文件…")
                onClicked: peekAttachDialog.open()
            }
            UiButton {
                onGlass: true
                objectName: "stagePeekAllFiles"
                theme: popup.theme
                quiet: true
                implicitHeight: 30
                leadingGlyph: "folder"
                text: popup.shell.t("本曲文件")
                onClicked: {
                    const key = popup.stageKey
                    popup.close()
                    popup.openAllFilesRequested(key)
                }
            }
        }
    }

    UiMenu {
        id: peekFileMenu
        theme: popup.theme
        Repeater {
            model: popup.fileMenuRow.actions || []
            delegate: UiMenuItem {
                required property var modelData
                text: modelData.label || ""
                onTriggered: {
                    popup.close()
                    popup.controller.songs.sendFileTo(modelData.id, popup.fileMenuRow.path)
                }
            }
        }
        UiMenuSeparator {
            visible: (popup.fileMenuRow.actions || []).length > 0
            height: visible ? implicitHeight : 0
        }
        UiMenuItem {
            text: popup.shell.t("在资源管理器定位")
            onTriggered: popup.controller.songs.fileAction("reveal", popup.fileMenuRow.path)
        }
        UiMenuItem {
            text: popup.shell.t("用外部程序打开")
            onTriggered: popup.controller.songs.fileAction("open", popup.fileMenuRow.path)
        }
        UiMenuItem {
            text: popup.shell.t("复制文件路径")
            onTriggered: popup.controller.songs.fileAction("copy", popup.fileMenuRow.path)
        }
        UiMenuItem {
            text: popup.shell.t("移除关联（不删原文件）")
            visible: !!popup.fileMenuRow.removable
            enabled: visible
            height: visible ? implicitHeight : 0
            onTriggered: popup.controller.songs.unlinkFile(popup.fileMenuRow.path)
        }
    }

    VwaFileDialog {
        id: peekAttachDialog
        title: popup.shell.t("关联外部文件")
        fileMode: FileDialog.OpenFiles
        onChosenFiles: files => popup.controller.songs.linkFiles(files)
    }
}
