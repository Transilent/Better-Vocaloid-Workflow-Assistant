import QtQuick
import QtQuick.Controls

Menu {
    id: menu
    required property QtObject theme

    topPadding: Math.round(5 * (theme ? theme.scale : 1))
    bottomPadding: Math.round(5 * (theme ? theme.scale : 1))
    leftPadding: Math.round(5 * (theme ? theme.scale : 1))
    rightPadding: Math.round(5 * (theme ? theme.scale : 1))

    background: Rectangle {
        readonly property QtObject t: menu.theme
        implicitWidth: Math.round(212 * (t ? t.scale : 1))
        radius: t && t.radiusLg !== undefined ? t.radiusLg : Math.round(11 * (t ? t.scale : 1))
        color: t ? (t.glassElevated !== undefined ? t.glassElevated : t.surface) : "transparent"
        border.width: 1
        border.color: t ? (t.glassBorder !== undefined ? t.glassBorder : t.line) : "transparent"
        Rectangle {
            z: -1
            anchors.fill: parent
            anchors.leftMargin: -1
            anchors.rightMargin: -1
            anchors.topMargin: 1
            anchors.bottomMargin: -4
            radius: parent.radius + 1
            color: parent.t && parent.t.glassShadow !== undefined ? parent.t.glassShadow : "transparent"
        }
        Rectangle {
            visible: !!(parent.t && parent.t.glassEnabled)
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, parent.radius - 1)
            gradient: Gradient {
                GradientStop { position: 0.0; color: menu.theme ? menu.theme.glassSheenTop : "transparent" }
                GradientStop { position: 0.5; color: "transparent" }
                GradientStop { position: 1.0; color: menu.theme ? menu.theme.glassSheenBottom : "transparent" }
            }
        }
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: parent.radius
            anchors.rightMargin: parent.radius
            anchors.topMargin: 1
            height: 1
            color: parent.t && parent.t.glassSpecular !== undefined ? parent.t.glassSpecular : (parent.t && parent.t.dark ? "#14ffffff" : "#99ffffff")
        }
    }

    delegate: MenuItem {
        id: item
        readonly property QtObject t: menu.theme
        implicitWidth: Math.round(200 * (t ? t.scale : 1))
        implicitHeight: Math.round(32 * (t ? t.scale : 1))
        leftPadding: Math.round(10 * (t ? t.scale : 1))
        rightPadding: Math.round(10 * (t ? t.scale : 1))
        contentItem: Text {
            text: item.text
            font.pixelSize: Math.round(13 * (item.t ? item.t.scale : 1))
            color: item.t ? (item.enabled ? item.t.text : item.t.muted) : "transparent"
            opacity: item.enabled ? 1.0 : 0.55
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
        }
        background: Rectangle {
            radius: item.t && item.t.radiusSm !== undefined ? item.t.radiusSm : Math.round(6 * (item.t ? item.t.scale : 1))
            color: item.t && item.highlighted && item.enabled ? item.t.selected : "transparent"
        }
    }
}
