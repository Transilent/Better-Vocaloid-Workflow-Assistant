import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

Rectangle {
    id: drawer
    objectName: "shellArtifactDrawer"
    required property QtObject theme
    required property QtObject controller
    readonly property QtObject song: controller.songs
    property var fileMenuRow: ({})
    signal closeRequested()
    color: theme.bgSurface
    clip: true
    onVisibleChanged: if (visible) song.refreshFiles()

    function t(label) { return controller.text(label) }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 10

        RowLayout {
            Layout.fillWidth: true
            Label {
                Layout.fillWidth: true
                text: drawer.t("产物栏")
                font.pixelSize: drawer.theme.fontTitle
                font.weight: Font.DemiBold
            }
            ShellButton {
                theme: drawer.theme
                text: "×"
                Accessible.name: drawer.t("收起产物栏")
                onClicked: drawer.closeRequested()
            }
        }
        Rectangle { Layout.fillWidth: true; height: 1; color: drawer.theme.line }

        ScrollView {
            id: fileScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: fileScroll.availableWidth
                spacing: 4
                Label {
                    visible: drawer.song.files.length === 0
                    Layout.fillWidth: true
                    text: drawer.song.current.id ? drawer.t("这首歌还没有文件") : drawer.t("先选择一首歌")
                    color: drawer.theme.muted
                    font.pixelSize: drawer.theme.fontBody
                    wrapMode: Text.Wrap
                }
                Repeater {
                    model: drawer.song.files
                    delegate: ColumnLayout {
                        id: group
                        required property var modelData
                        Layout.fillWidth: true
                        spacing: 3
                        Label {
                            Layout.topMargin: 5
                            text: group.modelData.title
                            color: drawer.theme.muted
                            font.pixelSize: drawer.theme.fontSm
                            font.weight: Font.DemiBold
                        }
                        Repeater {
                            model: group.modelData.files
                            delegate: ShellButton {
                                id: fileRow
                                required property var modelData
                                theme: drawer.theme
                                nav: true
                                glyph: "◇"
                                text: modelData.name
                                Layout.fillWidth: true
                                ToolTip.visible: hovered
                                ToolTip.text: modelData.name
                                onClicked: {
                                    drawer.fileMenuRow = modelData
                                    fileMenu.popup()
                                }
                                Drag.active: fileDrag.active
                                Drag.dragType: Drag.Automatic
                                Drag.supportedActions: Qt.CopyAction
                                Drag.mimeData: ({ "text/uri-list": modelData.url + "\r\n" })
                                DragHandler {
                                    id: fileDrag
                                    target: null
                                    acceptedButtons: Qt.LeftButton
                                }
                                TapHandler {
                                    acceptedButtons: Qt.RightButton
                                    onTapped: {
                                        drawer.fileMenuRow = fileRow.modelData
                                        fileMenu.popup()
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        Rectangle { Layout.fillWidth: true; height: 1; color: drawer.theme.line }
        ShellButton {
            Layout.fillWidth: true
            theme: drawer.theme
            nav: true
            enabled: !!drawer.song.current.id
            text: drawer.t("+ 关联文件")
            onClicked: attachDialog.open()
        }
    }

    Menu {
        id: fileMenu
        MenuItem { text: drawer.t("在资源管理器定位"); onTriggered: drawer.song.fileAction("reveal", drawer.fileMenuRow.path) }
        MenuItem { text: drawer.t("用外部程序打开"); onTriggered: drawer.song.fileAction("open", drawer.fileMenuRow.path) }
        MenuItem { text: drawer.t("复制文件路径"); onTriggered: drawer.song.fileAction("copy", drawer.fileMenuRow.path) }
        MenuItem {
            text: drawer.t("移除关联")
            visible: !!drawer.fileMenuRow.removable
            enabled: visible
            height: visible ? implicitHeight : 0
            onTriggered: drawer.song.unlinkFile(drawer.fileMenuRow.path)
        }
    }

    FileDialog {
        id: attachDialog
        title: drawer.t("关联文件")
        fileMode: FileDialog.OpenFiles
        onAccepted: drawer.song.linkFiles(selectedFiles)
    }
}
