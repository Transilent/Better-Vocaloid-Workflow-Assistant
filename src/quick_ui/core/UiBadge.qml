import QtQuick

Rectangle {
    id: badge
    required property QtObject theme
    property string text: ""
    property color ink: theme.muted
    property color fill: theme.glassEnabled ? theme.glassPill : theme.bgRaised
    implicitHeight: 19
    implicitWidth: Math.max(19, label.implicitWidth + 11)
    radius: 6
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
