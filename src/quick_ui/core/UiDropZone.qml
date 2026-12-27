import QtQuick
import VwaTheme
import QtQuick.Shapes

UiSurface {
    id: zone
    property bool dragActive: false
    property string message: ""
    tier: "recessed"
    implicitHeight: hint.implicitHeight + Math.round(32 * theme.scale)
    implicitWidth: hint.implicitWidth + Math.round(32 * theme.scale)
    tintColor: dragActive ? theme.selected : "transparent"

    Shape {
        anchors.fill: parent
        visible: zone.dragActive
        ShapePath {
            strokeColor: zone.theme.accent
            strokeWidth: 2
            strokeStyle: ShapePath.DashLine
            dashPattern: [4, 3]
            fillColor: "transparent"
            PathRectangle {
                x: 1; y: 1
                width: Math.max(0, zone.width - 2)
                height: Math.max(0, zone.height - 2)
                radius: zone.radius
            }
        }
    }
    UiText {
        id: hint
        anchors.centerIn: parent
        width: Math.max(0, parent.width - 24)
        horizontalAlignment: Text.AlignHCenter
        theme: zone.theme
        tone: zone.dragActive ? "accent" : "muted"
        text: zone.message
        wrapMode: Text.Wrap
    }
}
