import QtQuick
import QtQuick.Effects

// Reusable L2 Liquid Glass panel surface: optional hardware-accelerated MultiEffect
// backdrop blur + analytic 360-degree directional Fresnel bevel rim (zero FBO overhead)
// + soft ambient shadow. Degrades cleanly in solid / software / reduced-motion modes.
Item {
    id: surface
    required property QtObject theme
    property real radius: theme.radiusLg
    property bool elevated: false
    property bool highlighted: false
    property bool showShadow: true
    property color tintColor: "transparent"
    property Item blurSource: null
    property real blurOffsetX: 0
    property real blurOffsetY: 0
    readonly property bool useBackdropBlur: surface.visible && blurSource !== null
        && theme.backdropBlurEnabled === true
        && width > 4 && height > 4
    readonly property bool useFresnelBevel: surface.visible
        && theme.backdropBlurEnabled === true
        && width > 8 && height > 8

    // Soft outer contact + ambient shadow (zero GPU shader overhead)
    Rectangle {
        visible: surface.showShadow
        anchors.fill: body
        anchors.leftMargin: surface.elevated ? -2 : -1
        anchors.rightMargin: surface.elevated ? -2 : -1
        anchors.topMargin: surface.elevated ? 2 : 1
        anchors.bottomMargin: surface.elevated ? -6 : -3
        radius: surface.radius + (surface.elevated ? 2 : 1)
        color: surface.elevated ? surface.theme.glassShadow : surface.theme.glassShadowSoft
    }

    // Optional rounded-corner hardware backdrop blur sampled from underlying workspace
    Loader {
        id: blurLoader
        anchors.fill: body
        active: surface.useBackdropBlur
        sourceComponent: Item {
            anchors.fill: parent
            ShaderEffectSource {
                id: backdropSample
                visible: false
                sourceItem: surface.blurSource
                sourceRect: Qt.rect(surface.blurOffsetX, surface.blurOffsetY, surface.width, surface.height)
                live: surface.visible
                hideSource: false
                smooth: true
            }
            Item {
                id: roundedMask
                anchors.fill: parent
                visible: false
                layer.enabled: true
                Rectangle {
                    anchors.fill: parent
                    radius: surface.radius
                    color: "#ffffff"
                }
            }
            MultiEffect {
                anchors.fill: parent
                source: backdropSample
                blurEnabled: true
                blurMax: 52
                blur: surface.theme.richGlass ? 0.94 : 0.84
                autoPaddingEnabled: false
                maskEnabled: true
                maskSource: roundedMask
                opacity: surface.theme.dark ? 0.74 : 0.60
            }
        }
    }

    Rectangle {
        id: body
        anchors.fill: parent
        radius: surface.radius
        color: surface.tintColor.a > 0
            ? surface.tintColor
            : (surface.elevated ? surface.theme.glassElevated : surface.theme.glassSurface)
        border.width: surface.useFresnelBevel ? 0 : 1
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

        // Fallback 1px top catch-light when Fresnel bevel shader is inactive
        Rectangle {
            visible: !surface.useFresnelBevel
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

    // Analytic 360-degree directional Fresnel bevel rim (zero FBO / zero texture sampling)
    Loader {
        id: bevelLoader
        objectName: "glassSurfaceFresnelBevel"
        anchors.fill: body
        active: surface.useFresnelBevel
        sourceComponent: ShaderEffect {
            anchors.fill: parent
            blending: true
            fragmentShader: Qt.resolvedUrl("liquid_glass_bevel.frag.qsb")

            readonly property size uSize: Qt.size(width, height)
            readonly property real uRadius: surface.radius
            readonly property real uRimStrength: {
                const base = surface.theme.glassRimStrength !== undefined
                    ? surface.theme.glassRimStrength
                    : (surface.theme.dark ? 0.44 : 0.80)
                return base * (surface.elevated ? 1.0 : 0.78)
            }
            readonly property real uDark: surface.theme.dark ? 1.0 : 0.0
            readonly property real uHighlighted: surface.highlighted ? 1.0 : 0.0
            readonly property point uLight: surface.theme.glassLightDir !== undefined
                ? surface.theme.glassLightDir : Qt.point(-0.52, -0.85)
            readonly property color uAccent: surface.theme.accent
        }
    }
}
