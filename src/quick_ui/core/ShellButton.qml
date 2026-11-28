import QtQuick
import QtQuick.Controls

Button {
    id: button
    required property QtObject theme
    property bool selected: false
    property bool nav: false
    property bool centered: !nav
    property string glyph: ""
    property color idleColor: "transparent"
    implicitWidth: Math.min(310, label.implicitWidth + (glyph ? 25 : 0) + leftPadding + rightPadding)
    implicitHeight: 32
    leftPadding: 10
    rightPadding: 10
    hoverEnabled: true
    font.pixelSize: Math.max(12, theme.fontBody)
    font.weight: selected ? Font.DemiBold : Font.Medium
    Accessible.name: text
    contentItem: Row {
        spacing: button.glyph ? 8 : 0
        layoutDirection: Qt.LeftToRight
        leftPadding: button.centered ? Math.max(0, (width - icon.width - label.width - spacing) / 2) : 0
        Text {
            id: icon
            visible: !!button.glyph
            width: visible ? 17 : 0
            height: parent.height
            text: button.glyph
            color: button.selected ? button.theme.accent : button.theme.muted
            font.family: "Segoe UI Symbol"
            font.pixelSize: 15
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
        Text {
            id: label
            height: parent.height
            width: Math.min(implicitWidth, Math.max(0, parent.width - icon.width - parent.spacing))
            text: button.text
            textFormat: Text.PlainText
            color: button.enabled ? (button.selected ? button.theme.accent : button.theme.text) : button.theme.muted
            font: button.font
            elide: Text.ElideRight
            verticalAlignment: Text.AlignVCenter
        }
    }
    background: Rectangle {
        radius: 6
        color: button.down ? button.theme.pressed
            : button.selected ? button.theme.selected
            : button.hovered ? button.theme.hover : button.idleColor
        border.width: button.visualFocus ? 1 : 0
        border.color: button.theme.accent
    }
}
