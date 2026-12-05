import QtQuick
import QtQuick.Effects

// Reusable frosted glass surface layer with optional hardware-accelerated MultiEffect
// backdrop blur, soft outer shadow, subtle optical sheen, hairline border, and crisp
// top specular catch-light. Degrades cleanly in solid / software / reduced-motion modes.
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
                blurMax: 48
                blur: surface.theme.richGlass ? 0.92 : 0.80
                autoPaddingEnabled: false
                maskEnabled: true
                maskSource: roundedMask
                opacity: surface.theme.dark ? 0.70 : 0.55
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
