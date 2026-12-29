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

    ColumnLayout {
        anchors.fill: parent
        anchors.bottomMargin: scaffold.theme.shellDockOccupiedHeight > 0
            ? (scaffold.theme.shellDockOccupiedHeight + 4) : 0
        spacing: 0

        Control {
            id: header
            contentItem: scaffold.headerContent
            Layout.fillWidth: true
            Layout.preferredHeight: 46
            visible: !!contentItem
            background: Rectangle {
                color: scaffold.theme.glassChrome
                Rectangle {
                    anchors.fill: parent
                    visible: scaffold.theme.glassEnabled
                    gradient: Gradient {
                        GradientStop { position: 0; color: scaffold.theme.glassSheenTop }
                        GradientStop { position: 1; color: "transparent" }
                    }
                }
                UiDivider {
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
        }
    }
}
