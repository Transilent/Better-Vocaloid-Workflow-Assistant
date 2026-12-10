import QtQuick

Rectangle {
    id: card
    required property QtObject theme
    property bool elevated: false
    property bool highlighted: false
    readonly property bool isGlass: theme.glassEnabled !== undefined ? theme.glassEnabled : false
    readonly property bool useFresnelBevel: Boolean(
        visible && isGlass && theme.backdropBlurEnabled === true && width > 8 && height > 8
    )

    radius: theme.radiusLg !== undefined ? theme.radiusLg : Math.round(14 * theme.scale)
    color: isGlass
        ? (elevated ? theme.glassElevated : theme.glassSurface)
        : (elevated ? theme.raised : theme.surface)
    border.width: useFresnelBevel ? 0 : 1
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
        anchors.bottomMargin: card.elevated ? -4 : -2
        radius: parent.radius + 1
        color: card.elevated ? card.theme.glassShadow : card.theme.glassShadowSoft
    }

    // Ultra-subtle diffuse top light (no muddy dark bottom gradient)
    Rectangle {
        visible: card.isGlass
        anchors.fill: parent
        anchors.margins: 1
        radius: Math.max(0, parent.radius - 1)
        gradient: Gradient {
            GradientStop { position: 0.0; color: card.theme.glassSheenTop }
            GradientStop { position: 0.55; color: "transparent" }
        }
    }

    // Fallback 1px top highlight when Fresnel bevel shader is inactive
    Rectangle {
        visible: !card.useFresnelBevel
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.leftMargin: Math.min(parent.radius, parent.width / 3)
        anchors.rightMargin: Math.min(parent.radius, parent.width / 3)
        anchors.topMargin: 1
        height: 1
        opacity: card.elevated ? 0.92 : (card.isGlass ? 0.68 : 0.85)
        color: card.theme.glassSpecular !== undefined ? card.theme.glassSpecular
            : (card.theme.highlightTop !== undefined ? card.theme.highlightTop : card.theme.lineSubtle)
    }

    // Analytic 360-degree directional Fresnel bevel rim (zero FBO / zero texture sampling)
    Loader {
        anchors.fill: parent
        active: card.useFresnelBevel
        sourceComponent: ShaderEffect {
            anchors.fill: parent
            blending: true
            fragmentShader: Qt.resolvedUrl("core/liquid_glass_bevel.frag.qsb")

            readonly property size uSize: Qt.size(width, height)
            readonly property real uRadius: card.radius
            readonly property real uRimStrength: {
                const base = card.theme.glassRimStrength !== undefined
                    ? card.theme.glassRimStrength
                    : (card.theme.dark ? 0.44 : 0.80)
                return base * (card.elevated ? 0.86 : 0.60)
            }
            readonly property real uDark: card.theme.dark ? 1.0 : 0.0
            readonly property real uHighlighted: card.highlighted ? 1.0 : 0.0
            readonly property point uLight: card.theme.glassLightDir !== undefined
                ? card.theme.glassLightDir : Qt.point(-0.52, -0.85)
            readonly property color uAccent: card.theme.accent
        }
    }
}
