import QtQuick
import QtQuick.Layouts
import VwaTheme

ColumnLayout {
    id: group
    property QtObject theme: VwaTheme
    property string title: ""
    property string tier: "card"
    readonly property alias surface: background
    default property alias rows: content.data
    spacing: 10

    Text {
        Layout.fillWidth: true
        Layout.leftMargin: 4
        visible: !!text
        text: group.title
        textFormat: Text.PlainText
        font.family: group.theme.uiFont
        font.pixelSize: group.theme.fontSm
        font.weight: Font.DemiBold
        font.letterSpacing: 0.7
        color: group.theme.muted
    }
    UiSurface {
        id: background
        Layout.fillWidth: true
        implicitHeight: content.implicitHeight + 14
        theme: group.theme
        tier: group.tier
        radius: group.theme.radiusLg
        showShadow: false

        ColumnLayout {
            id: content
            anchors.left: parent.left
            anchors.right: parent.right
            y: 7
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
                opacity: 0.60
                y: content.y + modelData.y - 1
            }
        }
    }
}
