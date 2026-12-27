import QtQuick
import VwaTheme
import "core"

// Layer 1 calm matte content card backed by the unified UiSurface primitive.
// Keeps Rectangle root for drop-in border.color / color / radius compatibility.
Rectangle {
    id: card
    property QtObject theme: VwaTheme
    property string tier: elevated ? "elevated" : "card"
    property bool elevated: false
    property bool highlighted: false
    readonly property bool isGlass: theme.glassEnabled !== undefined ? theme.glassEnabled : false

    radius: theme.radiusLg !== undefined ? theme.radiusLg : Math.round(14 * theme.scale)
    color: "transparent"
    border.width: 0
    border.color: "transparent"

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
        borderColor: card.border.color
    }
}
