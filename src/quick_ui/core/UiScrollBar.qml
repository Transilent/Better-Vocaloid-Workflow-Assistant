import QtQuick
import VwaTheme
import QtQuick.Controls

ScrollBar {
    id: bar
    property QtObject theme: VwaTheme

    implicitWidth: orientation === Qt.Vertical ? Math.round(10 * theme.scale) : 0
    implicitHeight: orientation === Qt.Horizontal ? Math.round(10 * theme.scale) : 0
    padding: Math.round(2 * theme.scale)
    hoverEnabled: true

    contentItem: Rectangle {
        implicitWidth: Math.round((bar.hovered || bar.pressed ? 7 : 4) * bar.theme.scale)
        implicitHeight: Math.round((bar.hovered || bar.pressed ? 7 : 4) * bar.theme.scale)
        radius: Math.min(width, height) / 2
        color: bar.pressed ? bar.theme.accent : bar.theme.muted
        opacity: (bar.policy === ScrollBar.AlwaysOn || bar.active || bar.hovered || bar.pressed)
            ? (bar.pressed ? 0.88 : bar.hovered ? 0.66 : 0.34) : 0.0
        Behavior on implicitWidth {
            enabled: !bar.theme.reduceMotion
            NumberAnimation { duration: 120; easing.type: Easing.OutCubic }
        }
        Behavior on implicitHeight {
            enabled: !bar.theme.reduceMotion
            NumberAnimation { duration: 120; easing.type: Easing.OutCubic }
        }
        Behavior on color {
            enabled: !bar.theme.reduceMotion
            ColorAnimation { duration: 120 }
        }
        Behavior on opacity {
            enabled: !bar.theme.reduceMotion
            NumberAnimation { duration: 150 }
        }
    }
    background: Item {}
}
