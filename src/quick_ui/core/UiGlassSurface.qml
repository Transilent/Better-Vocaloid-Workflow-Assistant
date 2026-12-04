import QtQuick

// Reusable frosted glass surface layer with soft outer shadow, subtle optical sheen,
// hairline border, and crisp top specular catch-light. Degrades cleanly in solid mode.
Item {
    id: surface
    required property QtObject theme
    property real radius: theme.radiusLg
    property bool elevated: false
    property bool highlighted: false
    property bool showShadow: true
    property color tintColor: "transparent"

    // Soft outer contact + ambient shadow (zero GPU shader overhead)
    Rectangle {
        visible: surface.showShadow
        anchors.fill: body
        anchors.leftMargin: -1
        anchors.rightMargin: -1
        anchors.topMargin: 1
        anchors.bottomMargin: surface.elevated ? -4 : -2
        radius: surface.radius + 1
        color: surface.elevated ? surface.theme.glassShadow : surface.theme.glassShadowSoft
    }

    Rectangle {
        id: body
        anchors.fill: parent
        radius: surface.radius
        color: surface.tintColor.a > 0
            ? surface.tintColor
            : (surface.elevated ? surface.theme.glassElevated : surface.theme.glassSurface)
        border.width: 1
        border.color: surface.highlighted
            ? surface.theme.selectedLine
            : (surface.elevated ? surface.theme.glassBorder : surface.theme.glassBorderSubtle)

        // Subtle optical sheen across glass body
        Rectangle {
            visible: surface.theme.glassEnabled
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, parent.radius - 1)
            gradient: Gradient {
                GradientStop { position: 0.0; color: surface.theme.glassSheenTop }
                GradientStop { position: 0.45; color: "transparent" }
                GradientStop { position: 1.0; color: surface.theme.glassSheenBottom }
            }
        }

        // Top 1px specular glass catch-light
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: Math.min(parent.radius, parent.width / 3)
            anchors.rightMargin: Math.min(parent.radius, parent.width / 3)
            anchors.topMargin: 1
            height: 1
            color: surface.theme.glassSpecular
        }
    }
}
