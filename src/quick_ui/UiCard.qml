import QtQuick

Rectangle {
    id: card
    required property QtObject theme
    property bool elevated: false
    property bool highlighted: false
    readonly property bool isGlass: theme.glassEnabled !== undefined ? theme.glassEnabled : false

    radius: theme.radiusLg !== undefined ? theme.radiusLg : Math.round(12 * theme.scale)
    color: isGlass
        ? (elevated ? theme.glassElevated : theme.glassSurface)
        : (elevated ? theme.raised : theme.surface)
    border.width: 1
    border.color: highlighted
        ? theme.selectedLine
        : (isGlass ? (elevated ? theme.glassBorder : theme.glassBorderSubtle)
                   : (theme.lineSubtle !== undefined ? theme.lineSubtle : theme.line))

    // Soft ambient contact shadow
    Rectangle {
        visible: card.isGlass || card.elevated
        z: -1
        anchors.fill: parent
        anchors.leftMargin: -1
        anchors.rightMargin: -1
        anchors.topMargin: 1
        anchors.bottomMargin: card.elevated ? -3 : -2
        radius: parent.radius + 1
        color: card.elevated ? card.theme.glassShadow : card.theme.glassShadowSoft
    }

    // Subtle glass vertical optical sheen
    Rectangle {
        visible: card.isGlass
        anchors.fill: parent
        anchors.margins: 1
        radius: Math.max(0, parent.radius - 1)
        gradient: Gradient {
            GradientStop { position: 0.0; color: card.theme.glassSheenTop }
            GradientStop { position: 0.4; color: "transparent" }
            GradientStop { position: 1.0; color: card.theme.glassSheenBottom }
        }
    }

    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.leftMargin: Math.min(parent.radius, parent.width / 3)
        anchors.rightMargin: Math.min(parent.radius, parent.width / 3)
        anchors.topMargin: 1
        height: 1
        color: card.theme.glassSpecular !== undefined ? card.theme.glassSpecular
            : (card.theme.highlightTop !== undefined ? card.theme.highlightTop : (card.theme.dark ? "#14ffffff" : "#99ffffff"))
    }
}
