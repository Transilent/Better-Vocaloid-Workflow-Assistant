import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme

Item {
    id: scaffold
    property QtObject theme: VwaTheme
    property alias toolbarContent: toolbar.data
    property alias bannerContent: banners.data
    property Item leftRailContent: null
    property Item canvasContent: null
    property Item rightInspectorContent: null
    property Item emptyOverlayContent: null
    property bool inspectorOpen: true
    property bool inspectorCollapsible: true
    property real railWidth: 220
    property real inspectorWidth: 320
    property Item dockContent: null
    property bool dockVisible: !!dockContent
    property real dockWidth: dock.implicitWidth

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        RowLayout {
            id: toolbar
            Layout.fillHeight: false
            Layout.fillWidth: true
        }
        ColumnLayout {
            id: banners
            Layout.fillHeight: false
            Layout.fillWidth: true
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 0
            Control {
                id: rail
                contentItem: scaffold.leftRailContent
                visible: !!contentItem
                Layout.preferredWidth: scaffold.railWidth
                Layout.fillHeight: true
            }
            Control {
                id: canvas
                contentItem: scaffold.canvasContent
                Layout.fillWidth: true
                Layout.fillHeight: true
                Control {
                    id: overlay
                    z: 1
                    contentItem: scaffold.emptyOverlayContent
                    anchors.fill: parent
                    visible: !!contentItem
                }
            }
            Control {
                id: inspector
                contentItem: scaffold.rightInspectorContent
                visible: !!contentItem && (scaffold.inspectorOpen || !scaffold.inspectorCollapsible)
                Layout.preferredWidth: scaffold.inspectorWidth
                Layout.fillHeight: true
            }
        }
    }

    UiFloatingDock {
        id: dock
        contentItem: scaffold.dockContent
        theme: scaffold.theme
        dockToParent: true
        visible: scaffold.dockVisible
        width: Math.max(0, Math.min(scaffold.width - 24, scaffold.dockWidth))
    }
}
