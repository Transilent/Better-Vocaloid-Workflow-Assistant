import QtQuick
import VwaTheme
import QtQuick.Layouts
import ".."

ColumnLayout {
    id: empty
    property QtObject theme: VwaTheme
    property string glyph: "file"
    property string title: ""
    property string detail: ""
    property string actionText: ""
    signal triggered()
    spacing: 9

    Rectangle {
        Layout.alignment: Qt.AlignHCenter
        width: 54; height: 54; radius: 27
        color: empty.theme.bgRaised
        UiIcon {
            anchors.centerIn: parent
            width: 32; height: 32
            glyph: empty.glyph
            tint: empty.theme.muted
        }
    }
    Text {
        Layout.fillWidth: true
        text: empty.title
        textFormat: Text.PlainText
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.Wrap
        color: empty.theme.text
        font.family: empty.theme.uiFont
        font.weight: Font.DemiBold
        font.pixelSize: 15
    }
    Text {
        Layout.fillWidth: true
        visible: !!text
        text: empty.detail
        textFormat: Text.PlainText
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.Wrap
        color: empty.theme.muted
        font.family: empty.theme.uiFont
        font.pixelSize: 13
    }
    UiButton {
        Layout.alignment: Qt.AlignHCenter
        visible: !!text
        theme: empty.theme
        primary: true
        text: empty.actionText
        onClicked: empty.triggered()
    }
}
