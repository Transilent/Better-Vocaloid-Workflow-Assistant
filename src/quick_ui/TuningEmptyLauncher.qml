import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Item {
    id: launcher
    objectName: "tuningEmptyLauncher"
    required property QtObject controller
    required property QtObject theme
    required property var projectFiles
    required property bool dragging
    signal openProjectRequested()
    signal chooseProjectRequested(url projectUrl)
    signal navigateRequested(string route)
    signal openLibraryRequested()

    function t(value) { return controller.text(value) }
    component Button: UiButton { theme: launcher.theme; font.pixelSize: 12 }

    ScrollView {
        id: emptyScroll
        anchors.fill: parent
        clip: true
        contentWidth: availableWidth
        ScrollBar.vertical: UiScrollBar { theme: launcher.theme }
        Item {
            width: emptyScroll.availableWidth
            height: Math.max(emptyScroll.availableHeight, emptyShell.implicitHeight + 56)
            ColumnLayout {
                id: emptyShell
                anchors.centerIn: parent
                width: Math.min(680, parent.width - 48)
                spacing: 16

                UiCard {
                    Layout.fillWidth: true
                    theme: launcher.theme
                    highlighted: launcher.dragging
                    implicitHeight: heroCol.implicitHeight + 40
                    ColumnLayout {
                        id: heroCol
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.margins: 20
                        spacing: 14
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 14
                            Rectangle {
                                width: 44; height: 44; radius: 12
                                color: Qt.alpha(launcher.theme.accent, 0.16)
                                border.width: 1
                                border.color: Qt.alpha(launcher.theme.accent, 0.45)
                                UiIcon {
                                    anchors.centerIn: parent
                                    glyph: "nav_tuning"
                                    tint: launcher.theme.accent
                                    implicitWidth: 22; implicitHeight: 22
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4
                                Label {
                                    Layout.fillWidth: true
                                    text: launcher.t("打开虚拟歌手工程开始校对与调教")
                                    color: launcher.theme.text
                                    font.weight: Font.DemiBold
                                    font.pixelSize: 17
                                    wrapMode: Text.Wrap
                                }
                                Label {
                                    Layout.fillWidth: true
                                    text: launcher.dragging
                                        ? launcher.t("松开即可打开虚拟歌手工程。")
                                        : launcher.t("按乐句核对音符与歌词、挂钩汉字对照、套用白盒风格卡片，并一键交棒外部编辑器。")
                                    color: launcher.dragging ? launcher.theme.accent : launcher.theme.muted
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                        }
                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: dropRow.implicitHeight + 24
                            radius: 10
                            color: launcher.dragging
                                ? Qt.alpha(launcher.theme.accent, 0.12)
                                : Qt.alpha(launcher.theme.bgRaised, 0.65)
                            border.width: 1
                            border.color: launcher.dragging ? launcher.theme.accent : launcher.theme.line
                            RowLayout {
                                id: dropRow
                                anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                                anchors.margins: 14
                                spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 3
                                    Label {
                                        Layout.fillWidth: true
                                        text: launcher.t("将工程文件拖入此窗口，或点击右侧按钮选择")
                                        color: launcher.theme.text
                                        font.pixelSize: 13
                                        font.weight: Font.Medium
                                        wrapMode: Text.Wrap
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: launcher.t("支持 SVP · USTX · VPR · VPRX · VSQX · ACEP · UFData")
                                        color: launcher.theme.muted
                                        font.pixelSize: 11
                                        wrapMode: Text.Wrap
                                    }
                                }
                                Button {
                                    primary: true
                                    leadingGlyph: "file"
                                    text: launcher.t("选择工程文件…")
                                    onClicked: launcher.openProjectRequested()
                                }
                            }
                        }
                        ColumnLayout {
                            visible: launcher.projectFiles.length > 0
                            Layout.fillWidth: true
                            spacing: 6
                            Label {
                                text: launcher.t("当前歌曲已有工程")
                                color: launcher.theme.muted
                                font.pixelSize: 11
                                font.weight: Font.Medium
                            }
                            Flow {
                                Layout.fillWidth: true
                                spacing: 6
                                Repeater {
                                    model: launcher.projectFiles
                                    delegate: Button {
                                        required property var modelData
                                        quiet: true
                                        leadingGlyph: "file"
                                        text: modelData.name
                                        onClicked: launcher.chooseProjectRequested(modelData.url)
                                    }
                                }
                            }
                        }
                    }
                }

                GridLayout {
                    Layout.fillWidth: true
                    columns: emptyShell.width >= 560 ? 3 : 1
                    columnSpacing: 10
                    rowSpacing: 10

                    UiCard {
                        theme: launcher.theme
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        implicitHeight: prepCardCol.implicitHeight + 24
                        ColumnLayout {
                            id: prepCardCol
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 12; spacing: 6
                            RowLayout {
                                spacing: 6
                                UiIcon { glyph: "nav_processing"; tint: launcher.theme.accent; implicitWidth: 15; implicitHeight: 15 }
                                Label {
                                    text: launcher.t("从音频扒谱 / 注入原唱")
                                    color: launcher.theme.text; font.weight: Font.DemiBold; font.pixelSize: 12
                                    Layout.fillWidth: true; elide: Text.ElideRight
                                }
                            }
                            Label {
                                Layout.fillWidth: true
                                text: launcher.t("还没有工程？去准备页自动扒谱，或给已有干工程注入原唱白盒参数。")
                                color: launcher.theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap
                            }
                            Button {
                                quiet: true
                                text: launcher.t("前往分离与扒谱")
                                onClicked: launcher.navigateRequested("processing")
                            }
                        }
                    }

                    UiCard {
                        theme: launcher.theme
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        implicitHeight: styleCardCol.implicitHeight + 24
                        ColumnLayout {
                            id: styleCardCol
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 12; spacing: 6
                            RowLayout {
                                spacing: 6
                                UiIcon { glyph: "palette"; tint: launcher.theme.accent; implicitWidth: 15; implicitHeight: 15 }
                                Label {
                                    text: launcher.t("白盒风格卡片库")
                                    color: launcher.theme.text; font.weight: Font.DemiBold; font.pixelSize: 12
                                    Layout.fillWidth: true; elide: Text.ElideRight
                                }
                            }
                            Label {
                                Layout.fillWidth: true
                                text: launcher.t("提前整理、导入或管理从原唱蒸馏出的风格卡片，方便跨歌复用。")
                                color: launcher.theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap
                            }
                            Button {
                                quiet: true
                                objectName: "launcherStyleLibrary"
                                text: launcher.t("打开风格卡片库")
                                onClicked: launcher.openLibraryRequested()
                            }
                        }
                    }

                    UiCard {
                        theme: launcher.theme
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        implicitHeight: chorusCardCol.implicitHeight + 24
                        ColumnLayout {
                            id: chorusCardCol
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 12; spacing: 6
                            RowLayout {
                                spacing: 6
                                UiIcon { glyph: "nav_chorus"; tint: launcher.theme.accent; implicitWidth: 15; implicitHeight: 15 }
                                Label {
                                    text: launcher.t("真人人声修音")
                                    color: launcher.theme.text; font.weight: Font.DemiBold; font.pixelSize: 12
                                    Layout.fillWidth: true; elide: Text.ElideRight
                                }
                            }
                            Label {
                                Layout.fillWidth: true
                                text: launcher.t("如果要修真人录音干声 WAV 的音准与节奏，请使用专门的修音台。")
                                color: launcher.theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap
                            }
                            Button {
                                quiet: true
                                text: launcher.t("前往真人人声修音")
                                onClicked: launcher.navigateRequested("chorus")
                            }
                        }
                    }
                }
            }
        }
    }
}
