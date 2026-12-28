import QtQuick
import VwaTheme
import QtQuick.Controls

Control {
    id: dock
    property QtObject theme: VwaTheme
    property Item blurSource: null
    property real blurOffsetX: x
    property real blurOffsetY: y
    property bool dockToParent: false
    property bool dockActive: true
    property bool dockRequested: true
    property real preferredWidth: 0
    property real preferredBottomMargin: Math.round(14 * theme.scale)

    property Item _homeParent: null
    readonly property bool shellHosted: !!theme.shellDockSlot
    readonly property bool shouldRegister: shellHosted && dockActive && dockRequested
        && !!contentItem && implicitContentHeight > 0
    readonly property bool isHostedActive: shellHosted && theme.activeBottomDock === dock

    function _syncRegistration() {
        if (shouldRegister) theme.registerBottomDock(dock)
        else theme.unregisterBottomDock(dock)
    }
    function _syncParenting() {
        if (isHostedActive && theme.shellDockSlot) {
            parent = theme.shellDockSlot
            x = 0
            y = 0
        } else if (_homeParent && parent !== _homeParent) {
            parent = _homeParent
        }
    }

    Component.onCompleted: {
        _homeParent = parent
        _syncRegistration()
        _syncParenting()
    }
    Component.onDestruction: theme.unregisterBottomDock(dock)
    onShouldRegisterChanged: _syncRegistration()
    onIsHostedActiveChanged: _syncParenting()
    Connections {
        target: dock.theme
        function onShellDockSlotChanged() {
            dock._syncRegistration()
            dock._syncParenting()
        }
    }

    anchors.horizontalCenter: !isHostedActive && dockToParent && parent ? parent.horizontalCenter : undefined
    anchors.bottom: !isHostedActive && dockToParent && parent ? parent.bottom : undefined
    anchors.bottomMargin: !isHostedActive && dockToParent ? Math.round(16 * theme.scale) : 0
    topPadding: isHostedActive ? 0 : Math.round(8 * theme.scale)
    bottomPadding: isHostedActive ? 0 : Math.round(8 * theme.scale)
    leftPadding: isHostedActive ? 0 : Math.round(18 * theme.scale)
    rightPadding: isHostedActive ? 0 : Math.round(18 * theme.scale)
    implicitWidth: implicitContentWidth + leftPadding + rightPadding
    implicitHeight: implicitContentHeight + topPadding + bottomPadding
    visible: isHostedActive || (!shellHosted && dockRequested && !!contentItem && implicitContentHeight > 0)

    property real _enterShift: 0
    transform: Translate { y: dock._enterShift }
    ParallelAnimation {
        id: dockReveal
        NumberAnimation { target: dock; property: "opacity"; from: 0.0; to: 1.0; duration: 150; easing.type: Easing.OutCubic }
        NumberAnimation { target: dock; property: "_enterShift"; from: 8; to: 0; duration: 160; easing.type: Easing.OutCubic }
    }
    onVisibleChanged: {
        dockReveal.stop()
        if (visible && !isHostedActive && !dock.theme.reduceMotion) {
            opacity = 0.0
            _enterShift = 8
            dockReveal.start()
        } else {
            opacity = 1.0
            _enterShift = 0
        }
    }
    background: UiSurface {
        visible: !dock.isHostedActive
        theme: dock.theme
        tier: "glass"
        elevated: true
        radius: Math.min(height / 2, Math.round(24 * dock.theme.scale))
        blurSource: visible ? dock.blurSource : null
        blurOffsetX: dock.blurOffsetX
        blurOffsetY: dock.blurOffsetY
    }
}
