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
        readonly property bool useFresnelBevel: Boolean(
            visible && group.theme.glassEnabled === true && group.theme.backdropBlurEnabled === true
            && width > 8 && height > 8
        )
        color: group.theme.glassSurface
        border.width: useFresnelBevel ? 0 : 1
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
        // Subtle uniform top diffuse sheen (no muddy dark bottom gradient)
        Rectangle {
            visible: group.theme.glassEnabled
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, parent.radius - 1)
            gradient: Gradient {
                GradientStop { position: 0.0; color: group.theme.glassSheenTop }
                GradientStop { position: 0.55; color: "transparent" }
            }
        }
        // Fallback 1px top specular line when Fresnel bevel shader is inactive
        Rectangle {
            visible: !background.useFresnelBevel
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: parent.radius
            anchors.rightMargin: parent.radius
            anchors.topMargin: 1
            height: 1
            color: group.theme.glassSpecular
        }
        // Analytic 360-degree directional Fresnel bevel rim (zero FBO / zero texture sampling)
        Loader {
            anchors.fill: parent
            z: 2
            active: background.useFresnelBevel
            sourceComponent: ShaderEffect {
                anchors.fill: parent
                blending: true
                fragmentShader: Qt.resolvedUrl("liquid_glass_bevel.frag.qsb")

                readonly property size uSize: Qt.size(width, height)
                readonly property real uRadius: background.radius
                readonly property real uRimStrength: {
                    const base = group.theme.glassRimStrength !== undefined
                        ? group.theme.glassRimStrength
                        : (group.theme.dark ? 0.44 : 0.80)
                    return base * 0.58
                }
                readonly property real uDark: group.theme.dark ? 1.0 : 0.0
                readonly property real uHighlighted: 0.0
                readonly property point uLight: group.theme.glassLightDir !== undefined
                    ? group.theme.glassLightDir : Qt.point(-0.52, -0.85)
                readonly property color uAccent: group.theme.accent
            }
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
