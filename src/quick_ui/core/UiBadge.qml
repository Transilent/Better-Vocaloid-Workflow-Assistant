import QtQuick

Rectangle {
    id: badge
    required property QtObject theme
    property string text: ""
    property color ink: theme.muted
    property color fill: theme.bgRaised
    implicitHeight: 18
    implicitWidth: Math.max(18, label.implicitWidth + 10)
    radius: 5
    color: fill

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
