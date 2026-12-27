import QtQuick
import VwaTheme
import "core"

// Layer 1 calm matte content card backed by the unified UiSurface primitive.
// Exposes drop-in color / border.color / radius compatibility without double-painting.
Item {
    id: card
    property QtObject theme: VwaTheme
    property string tier: elevated ? "elevated" : "card"
    property bool elevated: false
    property bool highlighted: false
    property real radius: theme.radiusLg !== undefined ? theme.radiusLg : Math.round(14 * theme.scale)
    property color color: "transparent"
    property color borderColor: "transparent"
    readonly property bool isGlass: theme.glassEnabled !== undefined ? theme.glassEnabled : false

    UiSurface {
        z: -1
        anchors.fill: parent
        theme: card.theme
        tier: card.tier
        radius: card.radius
        elevated: card.elevated
        highlighted: card.highlighted
        showShadow: card.elevated
        tintColor: card.color
        borderColor: card.borderColor
    }
}
