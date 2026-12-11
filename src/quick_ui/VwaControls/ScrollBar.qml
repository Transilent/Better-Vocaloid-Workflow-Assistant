import QtQuick
import QtQuick.Templates as T
import VwaTheme

T.ScrollBar {
    id: control
    implicitWidth: 10 * VwaTheme.scale
    implicitHeight: 10 * VwaTheme.scale
    padding: 2 * VwaTheme.scale
    minimumSize: 0.05
    hoverEnabled: true
    contentItem: Rectangle {
        implicitWidth: 6 * VwaTheme.scale
        implicitHeight: 6 * VwaTheme.scale
        radius: Math.min(width, height) / 2
        color: control.pressed ? VwaTheme.accent : VwaTheme.muted
        opacity: control.policy === T.ScrollBar.AlwaysOn || control.active || control.hovered ? 0.8 : 0
    }
    background: Item {}
}
