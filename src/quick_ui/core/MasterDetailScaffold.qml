import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme

Item {
    id: scaffold
    property QtObject theme: VwaTheme
    property Item masterContent: null
    property Item detailContent: null
    property Item emptyOverlayContent: null
    property alias footerContent: footer.data
    property real masterWidth: 320
    property bool equalSplit: false
    property bool splitVisible: true
    property real paneMargin: 0
    property real paneSpacing: 0
    property Item headerContent: null
    property alias bannerContent: banners.data
    readonly property real dockBottomPadding: scaffold.theme.shellDockOccupiedHeight > 0
        ? (scaffold.theme.shellDockOccupiedHeight + 8) : 0

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        Control {
            id: header
            contentItem: scaffold.headerContent
            Layout.fillWidth: true
            Layout.preferredHeight: 46
            visible: !!contentItem
            background: Item {
                Rectangle {
                    anchors.fill: parent
                    color: scaffold.theme.glassEnabled ? "transparent" : scaffold.theme.bgSurface
                }
                Rectangle {
                    anchors.fill: parent
                    visible: scaffold.theme.glassEnabled
                    gradient: Gradient {
                        GradientStop { position: 0.0; color: scaffold.theme.glassSheenTop }
                        GradientStop { position: 0.72; color: "transparent" }
                        GradientStop { position: 1.0; color: "transparent" }
                    }
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 1
                    visible: scaffold.theme.glassEnabled
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.00; color: "transparent" }
                        GradientStop { position: 0.18; color: scaffold.theme.glassDivider }
                        GradientStop { position: 0.50; color: scaffold.theme.glassBorderSubtle }
                        GradientStop { position: 0.82; color: scaffold.theme.glassDivider }
                        GradientStop { position: 1.00; color: "transparent" }
                    }
                }
                UiDivider {
                    visible: !scaffold.theme.glassEnabled
                    theme: scaffold.theme
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                }
            }
        }
        ColumnLayout {
            id: banners
            Layout.fillHeight: false
            Layout.fillWidth: true
            spacing: 0
        }
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.topMargin: scaffold.paneMargin
            Layout.leftMargin: scaffold.paneMargin
            Layout.rightMargin: scaffold.paneMargin
            Layout.bottomMargin: scaffold.paneMargin

            RowLayout {
                anchors.fill: parent
                spacing: scaffold.paneSpacing / 2
                Control {
                    id: master
                    contentItem: scaffold.masterContent
                    visible: scaffold.splitVisible
                    Layout.fillHeight: true
                    Layout.preferredWidth: scaffold.equalSplit ? (parent.width - scaffold.paneSpacing - 1) / 2 : scaffold.masterWidth
                }
                UiDivider {
                    visible: scaffold.splitVisible
                    theme: scaffold.theme
                    vertical: true
                    opacity: scaffold.theme.glassEnabled ? 0.48 : 1.0
                    Layout.fillHeight: true
                }
                Control {
                    id: detail
                    contentItem: scaffold.detailContent
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                }
            }
            Control {
                id: overlay
                contentItem: scaffold.emptyOverlayContent
                anchors.fill: parent
                visible: !!contentItem
            }
        }
        ColumnLayout {
            id: footer
            Layout.fillHeight: false
            Layout.fillWidth: true
            Layout.bottomMargin: footer.implicitHeight > 0 ? scaffold.dockBottomPadding : 0
        }
    }
}
