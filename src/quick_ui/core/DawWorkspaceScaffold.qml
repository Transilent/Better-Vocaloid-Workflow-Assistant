import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme

Item {
    id: scaffold
    property QtObject theme: VwaTheme
    property alias toolbarContent: toolbar.data
    property alias bannerContent: banners.data
    property alias footerContent: footer.data
    property bool railVisible: !!leftRailContent
    property bool inspectorVisible: !!rightInspectorContent
    property bool dividersVisible: true
    property real dockBottomMargin: Math.round(16 * theme.scale)
    property real canvasBottomMargin: dock.isHostedActive
        ? (scaffold.theme.shellDockOccupiedHeight + 4)
        : (dock.shellHosted ? 0 : (_showDock ? dock.height + dockBottomMargin + 4 : 0))
    property Item leftRailContent: null
    property Item canvasContent: null
    property Item rightInspectorContent: null
    property Item emptyOverlayContent: null
    property bool emptyOverlayVisible: !!emptyOverlayContent
    property bool inspectorOpen: true
    property bool inspectorCollapsible: true
    property real railWidth: 220
    property real inspectorWidth: 320
    property Item dockContent: null
    property bool dockVisible: !!dockContent
    readonly property bool _showDock: scaffold.dockVisible && !!scaffold.dockContent && dock.implicitContentHeight > 0
    property real dockWidth: dock.implicitWidth

    ColumnLayout {
        anchors.fill: parent
        anchors.bottomMargin: scaffold.canvasBottomMargin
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
                visible: scaffold.railVisible
                Layout.preferredWidth: scaffold.railWidth
                Layout.fillHeight: true
            }
            UiDivider {
                theme: scaffold.theme
                vertical: true
                visible: scaffold.dividersVisible && rail.visible
                Layout.fillHeight: true
            }
            Control {
                id: canvas
                Layout.minimumWidth: 0
                Layout.minimumHeight: 0
                clip: true
                contentItem: scaffold.canvasContent
                Layout.fillWidth: true
                Layout.fillHeight: true
                Control {
                    id: overlay
                    z: 1
                    contentItem: scaffold.emptyOverlayContent
                    anchors.fill: parent
                    visible: scaffold.emptyOverlayVisible
                }
            }
            UiDivider {
                theme: scaffold.theme
                vertical: true
                visible: scaffold.dividersVisible && inspector.visible
                Layout.fillHeight: true
            }
            Item {
                id: inspector
                property real reveal: scaffold.inspectorOpen || !scaffold.inspectorCollapsible ? 1 : 0
                Behavior on reveal {
                    enabled: scaffold.visible && scaffold.theme.hardwareEffects && !scaffold.theme.reduceMotion
                    NumberAnimation { duration: scaffold.theme.panelMotionMs; easing.type: Easing.OutCubic }
                }
                visible: scaffold.inspectorVisible && reveal > 0
                Layout.preferredWidth: scaffold.inspectorWidth * reveal
                Layout.fillHeight: true
                clip: true
                Control {
                    width: scaffold.inspectorWidth
                    height: parent.height
                    contentItem: scaffold.rightInspectorContent
                }
            }
        }
        ColumnLayout {
            id: footer
            Layout.fillWidth: true
            Layout.fillHeight: false
        }
    }

    UiFloatingDock {
        id: dock
        contentItem: scaffold.dockContent
        theme: scaffold.theme
        dockToParent: true
        dockActive: scaffold.enabled && scaffold.visible
        dockRequested: scaffold._showDock
        preferredWidth: scaffold.dockWidth
        preferredBottomMargin: scaffold.dockBottomMargin
        anchors.bottomMargin: scaffold.dockBottomMargin
        width: dock.isHostedActive && dock.parent
            ? dock.parent.width
            : Math.max(0, Math.min(scaffold.width - 24, scaffold.dockWidth))
    }
}
