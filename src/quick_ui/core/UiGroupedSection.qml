import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: group
    required property QtObject theme
    property string title: ""
    readonly property alias surface: background
    default property alias rows: content.data
    spacing: 8

    Text {
        Layout.fillWidth: true
        Layout.leftMargin: 4
        visible: !!text
        text: group.title
        textFormat: Text.PlainText
        font.family: group.theme.uiFont
        font.pixelSize: group.theme.fontSm
        font.weight: Font.DemiBold
        font.letterSpacing: 0.3
        color: group.theme.muted
    }
    Rectangle {
        id: background
        Layout.fillWidth: true
        implicitHeight: content.implicitHeight + 8
        radius: group.theme.radiusLg
        color: group.theme.glassSurface
        border.width: 1
        border.color: group.theme.glassBorderSubtle

        // Soft ambient card elevation
        Rectangle {
            z: -1
            anchors.fill: parent
            anchors.leftMargin: -1
            anchors.rightMargin: -1
            anchors.topMargin: 1
            anchors.bottomMargin: -2
            radius: parent.radius + 1
            color: group.theme.glassShadowSoft
        }
        // Restrained top-edge glass sheen
        Rectangle {
            visible: group.theme.glassEnabled
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, parent.radius - 1)
            gradient: Gradient {
                GradientStop { position: 0.0; color: group.theme.glassSheenTop }
                GradientStop { position: 0.35; color: "transparent" }
                GradientStop { position: 1.0; color: group.theme.glassSheenBottom }
            }
        }
        // Crisp 1px top specular catch-light
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: parent.radius
            anchors.rightMargin: parent.radius
            anchors.topMargin: 1
            height: 1
            color: group.theme.glassSpecular
        }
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
