import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: group
    required property QtObject theme
    property string title: ""
    readonly property alias surface: background
    default property alias rows: content.data
    spacing: 7

    Text {
        Layout.fillWidth: true
        Layout.leftMargin: 3
        visible: !!text
        text: group.title
        textFormat: Text.PlainText
        font.family: group.theme.uiFont
        font.pixelSize: group.theme.fontBody
        font.weight: Font.DemiBold
        color: group.theme.muted
    }
    Rectangle {
        id: background
        Layout.fillWidth: true
        implicitHeight: content.implicitHeight + 8
        radius: group.theme.radiusLg
        color: group.theme.bgSurface
        border.color: group.theme.lineSubtle
        ColumnLayout {
            id: content
            anchors.left: parent.left
            anchors.right: parent.right
            y: 4
            spacing: 1
        }
        Repeater {
            model: content.visibleChildren
            delegate: UiDivider {
                required property int index
                required property Item modelData
                theme: group.theme
                visible: index > 0
                inset: 16
                width: content.width - 16
                height: 1
                y: content.y + modelData.y - 1
            }
        }
    }
}
