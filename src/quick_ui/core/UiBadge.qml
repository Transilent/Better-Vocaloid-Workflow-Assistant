import QtQuick
import VwaTheme

Rectangle {
    id: badge
    property QtObject theme: VwaTheme
    property string text: ""
    property color ink: theme.muted
    property color fill: theme.glassEnabled ? theme.glassPill : theme.bgRaised
    implicitHeight: 20
    implicitWidth: Math.max(20, label.implicitWidth + 14)
    radius: Math.round(implicitHeight / 2)
    color: fill
    border.width: theme.glassEnabled ? 1 : 0
    border.color: theme.glassBorderSubtle

    Text {
        id: label
        anchors.centerIn: parent
        text: badge.text
        textFormat: Text.PlainText
        color: badge.ink
        font.family: badge.theme.uiFont
        font.pixelSize: 11
        font.features: ({"tnum": 1})
    }
}
