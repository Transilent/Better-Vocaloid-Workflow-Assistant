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
    readonly property real _dockClearance: dock.shellHosted
        ? scaffold.theme.shellDockOccupiedHeight
        : (scaffold._showDock ? dock.height + dock.anchors.bottomMargin : 0)
    readonly property real _headerHeight: header.visible ? header.height : 0
    readonly property real _bannersHeight: banners.implicitHeight
    readonly property real _topInset: _headerHeight + _bannersHeight
    readonly property real _veilFade: Math.round(32 * scaffold.theme.scale)
    property real dockWidth: dock.implicitWidth
    property Item headerContent: null
    property alias bannerContent: banners.data

    Flickable {
        id: scroll
        objectName: scaffold.flickableObjectName
        anchors.fill: parent
        clip: true
        contentWidth: width
        contentHeight: form.y + form.height + 36 + Math.max(scaffold.bottomClearance, scaffold._dockClearance)
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: UiScrollBar {
            theme: scaffold.theme
            policy: ScrollBar.AsNeeded
            topPadding: scaffold._topInset + 4
        }

        Control {
            id: form
            contentItem: scaffold.formContent
            anchors.horizontalCenter: parent.horizontalCenter
            y: scaffold._topInset + 18
            width: Math.max(0, Math.min(scaffold.maxContentWidth, scroll.width - 36))
            height: implicitContentHeight
        }
    }

    // Permanent Apple-style feathered progressive header veil (pure 2D gradient,
    // zero nested ShaderEffectSource / MultiEffect FBOs inside shellBackdropProxy).
    Item {
        id: headerVeil
        objectName: "workflowHeaderVeil"
        z: 10
        visible: header.visible
        enabled: false
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        height: scaffold._headerHeight + scaffold._veilFade

        Rectangle {
            id: veilTintRect
            anchors.fill: parent
            readonly property color veilTone: scaffold.theme.glassEnabled
                ? (scaffold.theme.dark ? Qt.rgba(0.082, 0.098, 0.140, 1.0) : Qt.rgba(0.965, 0.972, 0.992, 1.0))
                : scaffold.theme.bgBase
            readonly property real peakAlpha: scaffold.theme.glassEnabled
                ? (scaffold.theme.dark ? 0.92 : 0.95)
                : 0.97
            gradient: Gradient {
                GradientStop { position: 0.00; color: Qt.rgba(veilTintRect.veilTone.r, veilTintRect.veilTone.g, veilTintRect.veilTone.b, veilTintRect.peakAlpha) }
                GradientStop { position: 0.56; color: Qt.rgba(veilTintRect.veilTone.r, veilTintRect.veilTone.g, veilTintRect.veilTone.b, veilTintRect.peakAlpha * 0.84) }
                GradientStop { position: 0.80; color: Qt.rgba(veilTintRect.veilTone.r, veilTintRect.veilTone.g, veilTintRect.veilTone.b, veilTintRect.peakAlpha * 0.32) }
                GradientStop { position: 1.00; color: "transparent" }
            }
        }
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            height: scaffold._headerHeight
            visible: scaffold.theme.glassEnabled
            gradient: Gradient {
                GradientStop { position: 0.0; color: scaffold.theme.glassSheenTop }
                GradientStop { position: 1.0; color: "transparent" }
            }
        }
    }

    Control {
        id: header
        z: 11
        contentItem: scaffold.headerContent
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        height: 46
        visible: !!contentItem
        background: MouseArea {
            acceptedButtons: Qt.AllButtons
            hoverEnabled: false
            onWheel: wheel => wheel.accepted = false
        }
    }

    ColumnLayout {
        id: banners
        z: 11
        anchors.top: header.visible ? header.bottom : parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        spacing: 0
    }

    UiFloatingDock {
        id: dock
        z: 12
        contentItem: scaffold.dockContent
        theme: scaffold.theme
        dockToParent: true
        dockActive: scaffold.enabled && scaffold.visible
        dockRequested: scaffold._showDock
        preferredWidth: scaffold.dockWidth
        preferredBottomMargin: Math.round(14 * scaffold.theme.scale)
        width: dock.isHostedActive && dock.parent
            ? dock.parent.width
            : Math.max(0, Math.min(scaffold.width - 24, scaffold.dockWidth))
    }
}
