import QtQuick
import VwaTheme
import QtQuick.Layouts

RowLayout {
    id: header
    property QtObject theme: VwaTheme
    property string title: ""
    property string subtitle: ""
    property alias actions: trailing.data
    spacing: Math.round(12 * theme.scale)

    ColumnLayout {
        Layout.fillWidth: true
        spacing: 3
        UiText {
            theme: header.theme
            Layout.fillWidth: true
            role: "display"
            text: header.title
            elide: Text.ElideRight
        }
        UiText {
            theme: header.theme
            Layout.fillWidth: true
            visible: !!text
            tone: "muted"
            text: header.subtitle
            wrapMode: Text.Wrap
        }
    }
    RowLayout { id: trailing; visible: children.length > 0 }
}
