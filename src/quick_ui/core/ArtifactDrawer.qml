import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import ".."

Rectangle {
    id: drawer
    objectName: "shellArtifactDrawer"
    property QtObject theme: VwaTheme
    required property QtObject controller
    readonly property QtObject song: controller.songs
    property var operations: []
    property string focusedStage: ""
    property var fileMenuRow: ({})
    signal closeRequested()
    signal stageRequested(string route)
    color: theme.glassChrome
    clip: true

    Rectangle {
        visible: drawer.theme.glassEnabled
        anchors.fill: parent
        gradient: Gradient {
            GradientStop { position: 0.0; color: drawer.theme.glassSheenTop }
            GradientStop { position: 0.35; color: "transparent" }
            GradientStop { position: 1.0; color: drawer.theme.glassSheenBottom }
        }
    }

    function t(label) { return controller.text(label) }
    function goToFocus() {
        for (let i = 0; i < groups.count; ++i) {
            const group = groups.itemAt(i)
            if (group && group.modelData.stage === focusedStage) {
                fileScroll.contentY = Math.max(0, Math.min(group.y - 4,
                    fileScroll.contentHeight - fileScroll.height))
                return
            }
        }
    }

    onFocusedStageChanged: Qt.callLater(goToFocus)
    onVisibleChanged: if (visible) {
        song.refreshFiles()
        Qt.callLater(goToFocus)
    }
    Connections {
        target: drawer.song
        function onChanged() { if (drawer.focusedStage) Qt.callLater(drawer.goToFocus) }
    }

    UiDivider { theme: drawer.theme; vertical: true; anchors.top: parent.top; anchors.bottom: parent.bottom }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            Label {
                Layout.fillWidth: true
                text: drawer.t("本曲文件")
                color: drawer.theme.text
                font.family: drawer.theme.uiFont
                font.pixelSize: 15
                font.weight: Font.DemiBold
            }
            UiButton {
                theme: drawer.theme
                quiet: true
                glyph: "close"
                padding: 0
                implicitWidth: 32
                implicitHeight: 32
                text: drawer.t("收起本曲文件")
                onClicked: drawer.closeRequested()
            }
        }
        UiDivider { theme: drawer.theme; Layout.fillWidth: true }

        Flickable {
            id: fileScroll
            objectName: "artifactScroll"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: width
            contentHeight: listing.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: UiScrollBar { theme: drawer.theme; policy: ScrollBar.AsNeeded }

            ColumnLayout {
                id: listing
                width: fileScroll.width
                spacing: 8

                UiEmptyState {
                    Layout.fillWidth: true
                    Layout.topMargin: 24
                    theme: drawer.theme
                    glyph: "music_note"
                    visible: !drawer.song.current.id && !drawer.focusedStage
                    title: drawer.t("先选择一首歌")
                    detail: drawer.t("每一步产出的文件会集中显示在这里。")
                }

                Repeater {
                    id: groups
                    model: drawer.song.files.length ? drawer.song.files : drawer.operations
                    onItemAdded: if (drawer.focusedStage) Qt.callLater(drawer.goToFocus)
                    delegate: ColumnLayout {
                        id: group
                        required property var modelData
                        objectName: "artifacts_" + modelData.stage
                        readonly property bool highlighted: modelData.stage === drawer.focusedStage
                        readonly property var step: drawer.operations.find(step => step.stage === modelData.stage) || ({})
                        readonly property var task: step.operation || ({})
                        readonly property var files: modelData.files || []
                        visible: !!drawer.song.current.id || highlighted || !!task.id
                        Layout.fillWidth: true
                        spacing: 3

                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: 34
                            radius: drawer.theme.radiusMd
                            color: group.highlighted ? drawer.theme.selected : drawer.theme.bgRaised
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 9
                                anchors.rightMargin: 4
                                spacing: 5
                                Label {
                                    Layout.fillWidth: true
                                    text: group.modelData.title
                                    textFormat: Text.PlainText
                                    elide: Text.ElideRight
                                    color: group.highlighted ? drawer.theme.accent : drawer.theme.text
                                    font.family: drawer.theme.uiFont
                                    font.pixelSize: 13
                                    font.weight: Font.DemiBold
                                }
                                UiBadge {
                                    theme: drawer.theme
                                    visible: group.files.length > 0
                                    text: String(group.files.length)
                                }
                                UiButton {
                                    theme: drawer.theme
                                    quiet: true
                                    visible: !!group.step.route
                                    padding: 4
                                    implicitHeight: 29
                                    trailingGlyph: "arrow_right"
                                    text: drawer.t("前往")
                                    onClicked: drawer.stageRequested(group.step.route)
                                }
                            }
                        }

                        UiGroupedSection {
                            theme: drawer.theme
                            Layout.fillWidth: true
                            visible: !!group.task.id
                            UiSettingRow {
                                Layout.fillWidth: true
                                theme: drawer.theme
                                title: group.task.label || ""
                                detail: group.task.remaining || group.task.timing || ""
                                action: UiButton {
                                    theme: drawer.theme
                                    implicitWidth: 56
                                    quiet: true
                                    visible: !!group.task.canCancel
                                    enabled: !group.task.cancelling
                                    text: drawer.t("取消")
                                    onClicked: drawer.controller.cancelActiveOperation(group.task.id)
                                }
                            }
                            UiProgressBar {
                                Layout.fillWidth: true
                                Layout.leftMargin: 12
                                Layout.rightMargin: 12
                                Layout.bottomMargin: 5
                                theme: drawer.theme
                                value: group.task.fraction || 0
                                indeterminate: !group.task.total
                            }
                        }

                        Label {
                            visible: group.files.length === 0 && !group.task.id && group.highlighted
                            Layout.fillWidth: true
                            Layout.leftMargin: 9
                            Layout.topMargin: 4
                            Layout.bottomMargin: 3
                            text: drawer.t("这个阶段还没有文件")
                            color: drawer.theme.muted
                            font.family: drawer.theme.uiFont
                            font.pixelSize: drawer.theme.fontSm
                        }

                        Repeater {
                            model: group.files
                            delegate: UiFileRow {
                                required property var modelData
                                theme: drawer.theme
                                Layout.fillWidth: true
                                fileIcon: modelData.glyph || "file"
                                text: modelData.name
                                sizeText: modelData.sizeText || ""
                                url: modelData.url
                                onRevealRequested: drawer.song.fileAction("reveal", modelData.path)
                                onOpenRequested: drawer.song.fileAction("open", modelData.path)
                                onContextRequested: {
                                    drawer.fileMenuRow = modelData
                                    fileMenu.popup()
                                }
                            }
                        }
                    }
                }
            }
        }
        UiDivider { theme: drawer.theme; Layout.fillWidth: true }
        UiButton {
            Layout.fillWidth: true
            theme: drawer.theme
            leftAligned: true
            leadingGlyph: "link"
            enabled: !!drawer.song.current.id
            text: drawer.t("关联外部文件…")
            onClicked: attachDialog.open()
        }
    }

    UiMenu {
        id: fileMenu
        theme: drawer.theme
        Repeater {
            model: drawer.fileMenuRow.actions || []
            delegate: UiMenuItem {
                required property var modelData
                text: modelData.label || ""
                onTriggered: drawer.song.sendFileTo(modelData.id, drawer.fileMenuRow.path)
            }
        }
        UiMenuSeparator {
            visible: (drawer.fileMenuRow.actions || []).length > 0
            height: visible ? implicitHeight : 0
        }
        UiMenuItem {
            text: drawer.t("在资源管理器定位")
            onTriggered: drawer.song.fileAction("reveal", drawer.fileMenuRow.path)
        }
        UiMenuItem {
            text: drawer.t("用外部程序打开")
            onTriggered: drawer.song.fileAction("open", drawer.fileMenuRow.path)
        }
        UiMenuItem {
            text: drawer.t("复制文件路径")
            onTriggered: drawer.song.fileAction("copy", drawer.fileMenuRow.path)
        }
        UiMenuItem {
            text: drawer.t("移除关联（不删原文件）")
            visible: !!drawer.fileMenuRow.removable
            enabled: visible
            height: visible ? implicitHeight : 0
            onTriggered: drawer.song.unlinkFile(drawer.fileMenuRow.path)
        }
    }

    VwaFileDialog {
        id: attachDialog
        title: drawer.t("关联外部文件")
        fileMode: FileDialog.OpenFiles
        onChosenFiles: files => drawer.song.linkFiles(files)
    }
}
