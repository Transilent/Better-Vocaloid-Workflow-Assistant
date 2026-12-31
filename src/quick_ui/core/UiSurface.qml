import QtQuick
import QtQuick.Shapes
import QtQuick.Effects
import VwaTheme

// Canonical surface primitive across VWA's visual optical tiers:
//   "recessed" - Layer 1 quiet inset slot (no shadow, minimal contour, zero shader)
//   "card"     - Layer 1 calm matte content container (1px subtle hairline, zero bevel/blur)
//   "elevated" - Layer 1 raised matte container (soft contact shadow, zero heavy bevel)
//   "glass"    - Layer 2 Liquid Glass floating panel (G2 squircle, backdrop blur + edge
//                refraction + dark vibrancy lift + sharp-core/halo Fresnel rim).
// Degrades cleanly in solid / software / reduced-motion modes.
Item {
    id: surface
    property QtObject theme: VwaTheme
    property string tier: "card"
    property real radius: theme.radiusLg
    property bool elevated: tier === "elevated"
    property bool highlighted: false
    property bool showShadow: tier === "glass" || tier === "elevated" || elevated
    property color tintColor: "transparent"
    property color borderColor: "transparent"
    property Item blurSource: null
    property real blurOffsetX: 0
    property real blurOffsetY: 0
    property bool blurLive: true
    property bool keepBlurMounted: false

    readonly property bool isGlassTier: tier === "glass"
    readonly property bool isRecessedTier: tier === "recessed"
    readonly property bool isElevatedTone: elevated || tier === "elevated"
    readonly property bool hasHardwareGlass: Boolean(
        isGlassTier && visible && theme.backdropBlurEnabled === true && width > 8 && height > 8
    )
    readonly property bool useBackdropGlass: Boolean(
        hasHardwareGlass && blurSource !== null
    )
    // Keep persistent shell overlay FBOs mounted once created so rapid page switching
    // never tears down and recreates D3D11 ShaderEffectSource + MultiEffect chains.
    property bool _blurMountedLatch: false
    onUseBackdropGlassChanged: if (useBackdropGlass && keepBlurMounted) _blurMountedLatch = true
    readonly property bool _backdropLoaderActive: keepBlurMounted
        ? Boolean((useBackdropGlass || _blurMountedLatch) && isGlassTier && theme.backdropBlurEnabled === true && blurSource !== null)
        : useBackdropGlass
    readonly property bool useFresnelBevel: Boolean(
        hasHardwareGlass && !useBackdropGlass
    )

    readonly property color resolvedFillColor: {
        if (tintColor.a > 0)
            return tintColor
        if (isGlassTier) {
            // Path B has no Gaussian backdrop blur behind it: keep panels opaque enough
            // so crisp underlying page text never bleeds through and degrades legibility.
            if (theme.dark) {
                return isElevatedTone
                    ? Qt.rgba(0.148, 0.172, 0.232, theme.glassEnabled ? 0.94 : 1.0)
                    : Qt.rgba(0.155, 0.178, 0.242, theme.glassEnabled ? 0.86 : 1.0)
            }
            return isElevatedTone
                ? Qt.rgba(0.992, 0.994, 1.0, theme.glassEnabled ? 0.97 : 1.0)
                : Qt.rgba(0.985, 0.988, 0.996, theme.glassEnabled ? 0.93 : 1.0)
        }
        if (isRecessedTier)
            return theme.surfaceRecessed !== undefined ? theme.surfaceRecessed : theme.bgBase
        if (isElevatedTone)
            return theme.surfaceElevated !== undefined ? theme.surfaceElevated : theme.raised
        return theme.surfaceCard !== undefined ? theme.surfaceCard : theme.surface
    }

    readonly property color resolvedBorderColor: {
        if (borderColor.a > 0)
            return borderColor
        if (highlighted)
            return theme.selectedLine
        if (isGlassTier)
            return isElevatedTone ? theme.glassBorder : theme.glassBorderSubtle
        return theme.surfaceBorderSubtle !== undefined ? theme.surfaceBorderSubtle : theme.lineSubtle
    }

    readonly property color resolvedGlassShaderTint: {
        if (tintColor.a > 0) {
            const cappedAlpha = Math.min(tintColor.a, theme.dark ? 0.68 : 0.72)
            return Qt.rgba(tintColor.r, tintColor.g, tintColor.b, cappedAlpha)
        }
        if (theme.dark) {
            const alpha = isElevatedTone
                ? (theme.richGlass ? 0.50 : 0.62)
                : (theme.richGlass ? 0.38 : 0.48)
            return Qt.rgba(0.095, 0.115, 0.165, alpha)
        }
        const lightAlpha = isElevatedTone
            ? (theme.richGlass ? 0.58 : 0.68)
            : (theme.richGlass ? 0.46 : 0.58)
        return Qt.rgba(1.0, 1.0, 1.0, lightAlpha)
    }

    // Soft outer contact shadow (zero GPU shader overhead)
    UiG2Rect {
        visible: surface.showShadow && !surface.isRecessedTier
        anchors.fill: parent
        anchors.leftMargin: surface.isElevatedTone ? 0 : 2
        anchors.rightMargin: surface.isElevatedTone ? 0 : 2
        anchors.topMargin: surface.isElevatedTone ? 4 : 3
        anchors.bottomMargin: surface.isElevatedTone ? -5 : -3
        radius: surface.radius + (surface.isElevatedTone ? 1 : 0)
        fillColor: surface.isGlassTier && surface.isElevatedTone ? surface.theme.glassShadow : surface.theme.glassShadowSoft
    }

    // Path A: True L2 Liquid Glass panel with blurred backdrop refraction, vibrancy lift,
    // G2 continuous-curvature squircle clip, and sharp-core/halo Fresnel rim in a single pass.
    Loader {
        id: backdropGlassLoader
        objectName: "glassSurfaceBackdropShader"
        anchors.fill: parent
        active: surface._backdropLoaderActive
        visible: surface.useBackdropGlass
        sourceComponent: Item {
            anchors.fill: parent
            ShaderEffectSource {
                id: backdropSample
                visible: false
                sourceItem: surface.blurSource
                sourceRect: Qt.rect(surface.blurOffsetX, surface.blurOffsetY, Math.max(1, surface.width), Math.max(1, surface.height))
                live: surface.visible && surface.blurLive && surface.useBackdropGlass
                hideSource: false
                smooth: true
            }
            MultiEffect {
                id: blurredBackdrop
                anchors.fill: parent
                visible: false
                layer.enabled: true
                layer.smooth: true
                source: backdropSample
                blurEnabled: true
                blurMax: 48
                blur: surface.theme.richGlass ? 0.90 : 0.80
                autoPaddingEnabled: false
            }
            ShaderEffect {
                id: glassSurfaceShader
                anchors.fill: parent
                blending: true
                fragmentShader: Qt.resolvedUrl("liquid_glass_surface.frag.qsb")

                readonly property var source: blurredBackdrop
                readonly property size uSize: Qt.size(width, height)
                readonly property real uRadius: surface.radius
                readonly property real uRimStrength: {
                    const base = surface.theme.glassRimStrength !== undefined
                        ? surface.theme.glassRimStrength
                        : (surface.theme.dark ? 0.44 : 0.80)
                    return base * (surface.isElevatedTone ? 1.0 : 0.80)
                }
                readonly property real uDark: surface.theme.dark ? 1.0 : 0.0
                readonly property real uHighlighted: surface.highlighted ? 1.0 : 0.0
                readonly property real uElevated: surface.isElevatedTone ? 1.0 : 0.0
                readonly property real uLensH: surface.theme.glassSurfaceLensHeight !== undefined
                    ? surface.theme.glassSurfaceLensHeight : 8.5
                readonly property real uLensA: surface.theme.glassSurfaceLensAmplitude !== undefined
                    ? surface.theme.glassSurfaceLensAmplitude : 2.8
                readonly property real uVibrancy: surface.theme.glassSurfaceVibrancy !== undefined
                    ? surface.theme.glassSurfaceVibrancy : (surface.theme.dark ? 1.35 : 1.12)
                readonly property point uLight: surface.theme.glassLightDir !== undefined
                    ? surface.theme.glassLightDir : Qt.point(-0.52, -0.85)
                readonly property color uTint: surface.resolvedGlassShaderTint
                readonly property color uAccent: surface.theme.accent
            }
        }
    }

    // Path B: Calm L1 matte surface (recessed/card/elevated) OR L2 glass fallback when no blurSource
    UiG2Rect {
        id: surfaceBody
        anchors.fill: parent
        anchors.margins: surface.useFresnelBevel ? 0.5 : 0
        visible: !surface.useBackdropGlass
        radius: surface.radius
        fillColor: surface.resolvedFillColor
        borderWidth: (surface.useFresnelBevel && surface.borderColor.a === 0) ? 0 : 1
        borderColor: surface.resolvedBorderColor
        Behavior on borderColor {
            enabled: !surface.theme.reduceMotion
            ColorAnimation { duration: 120 }
        }

        // Only the L2 fallback gets a sheen.
        UiG2Rect {
            visible: surface.isGlassTier && surface.theme.glassEnabled
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, parent.radius - 1)
            fillGradient: LinearGradient {
                y2: surfaceBody.height
                GradientStop {
                    position: 0.0
                    color: surface.theme.dark
                        ? Qt.rgba(0.88, 0.93, 1.0, 0.095)
                        : surface.theme.glassSheenTop
                }
                GradientStop {
                    position: 0.42
                    color: surface.theme.dark
                        ? Qt.rgba(0.86, 0.92, 1.0, 0.030)
                        : "transparent"
                }
                GradientStop {
                    position: 1.0
                    color: surface.theme.dark
                        ? Qt.rgba(0.82, 0.88, 1.0, 0.012)
                        : surface.theme.glassSheenBottom
                }
            }
        }
    }

    // Analytic G2 continuous-curvature Fresnel bevel rim for L2 glass without backdrop blurSource
    Loader {
        id: bevelLoader
        objectName: "glassSurfaceFresnelBevel"
        anchors.fill: parent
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
                return base * (surface.isElevatedTone ? 1.0 : 0.78)
            }
            readonly property real uDark: surface.theme.dark ? 1.0 : 0.0
            readonly property real uHighlighted: surface.highlighted ? 1.0 : 0.0
            readonly property point uLight: surface.theme.glassLightDir !== undefined
                ? surface.theme.glassLightDir : Qt.point(-0.52, -0.85)
            readonly property color uAccent: surface.theme.accent
        }
    }
}
