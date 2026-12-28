import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme

Item {
    id: scaffold
    property QtObject theme: VwaTheme
    property real maxContentWidth: 780
    property string flickableObjectName: ""
    readonly property alias flickable: scroll
    property Item formContent: null
    property real bottomClearance: 0
    property Item dockContent: null
    property bool dockVisible: !!dockContent
    readonly property bool _showDock: scaffold.dockVisible && !!scaffold.dockContent && dock.implicitContentHeight > 0
    property real dockWidth: dock.implicitWidth
    property Item headerContent: null
    property alias bannerContent: banners.data

    ColumnLayout {
        anchors.fill: parent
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
        Flickable {
            id: scroll
            objectName: scaffold.flickableObjectName
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.bottomMargin: scaffold.bottomClearance
            clip: true
            contentWidth: width
            contentHeight: form.height + 36 + (scaffold._showDock ? dock.height + dock.anchors.bottomMargin : 0)
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: UiScrollBar { theme: scaffold.theme; policy: ScrollBar.AsNeeded }

            Control {
                id: form
                contentItem: scaffold.formContent
                anchors.horizontalCenter: parent.horizontalCenter
                y: 18
                width: Math.max(0, Math.min(scaffold.maxContentWidth, scroll.width - 36))
                height: implicitContentHeight
            }
        }
    }

    UiFloatingDock {
        id: dock
        contentItem: scaffold.dockContent
        theme: scaffold.theme
        dockToParent: true
        visible: scaffold._showDock
        width: Math.max(0, Math.min(scaffold.width - 24, scaffold.dockWidth))
    }
}
