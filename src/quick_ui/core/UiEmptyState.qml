import QtQuick
import VwaTheme
import QtQuick.Layouts

ColumnLayout {
    id: empty
    property QtObject theme: VwaTheme
    property string glyph: "file"
    property string title: ""
    property string detail: ""
    property string actionText: ""
    signal triggered()
    spacing: 9

    UiG2Rect {
        Layout.alignment: Qt.AlignHCenter
        width: 56; height: 56; radius: empty.theme.radiusLg
        fillColor: empty.theme.surfaceCard
        borderWidth: 1
        borderColor: empty.theme.surfaceBorderSubtle
        UiGlyph {
            anchors.centerIn: parent
            width: 30; height: 30
            glyph: empty.glyph
            tint: empty.theme.accent
            active: true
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
    UiActionButton {
        Layout.alignment: Qt.AlignHCenter
        visible: !!text
        theme: empty.theme
        primary: true
        text: empty.actionText
        onClicked: empty.triggered()
    }
}
