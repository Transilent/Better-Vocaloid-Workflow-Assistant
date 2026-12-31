import QtQuick
import QtQuick.Shapes
import VwaTheme

// Restrained dual-glow radial atmospheric light field + optional rich-glass artwork
// behind the workspace stage and Layer 2 Liquid Glass overlays.
Item {
    id: root
    property QtObject theme: VwaTheme
    required property url assets

    Item {
        id: ambientField
        anchors.fill: parent
        visible: root.theme.glassEnabled
        Shape {
            anchors.fill: parent
            ShapePath {
                strokeColor: "transparent"
                strokeWidth: 0
                fillGradient: RadialGradient {
                    centerX: ambientField.width * 0.22
                    centerY: ambientField.height * 0.04
                    focalX: centerX
                    focalY: centerY
                    centerRadius: Math.max(520, ambientField.width * 0.62)
                    GradientStop {
                        position: 0.0
                        color: Qt.rgba(
                            root.theme.ambientGlowA.r,
                            root.theme.ambientGlowA.g,
                            root.theme.ambientGlowA.b,
                            root.theme.dark ? (root.theme.richGlass ? 0.30 : 0.24)
                                            : (root.theme.richGlass ? 0.21 : 0.125)
                        )
                    }
                    GradientStop {
                        position: 0.54
                        color: Qt.rgba(
                            root.theme.ambientGlowA.r,
                            root.theme.ambientGlowA.g,
                            root.theme.ambientGlowA.b,
                            root.theme.dark ? (root.theme.richGlass ? 0.11 : 0.085)
                                            : (root.theme.richGlass ? 0.075 : 0.04)
                        )
                    }
                    GradientStop { position: 1.0; color: "transparent" }
                }
                startX: 0; startY: 0
                PathLine { x: ambientField.width; y: 0 }
                PathLine { x: ambientField.width; y: ambientField.height }
                PathLine { x: 0; y: ambientField.height }
                PathLine { x: 0; y: 0 }
            }
            ShapePath {
                strokeColor: "transparent"
                strokeWidth: 0
                fillGradient: RadialGradient {
                    centerX: ambientField.width * 0.82
                    centerY: ambientField.height * 0.10
                    focalX: centerX
                    focalY: centerY
                    centerRadius: Math.max(480, ambientField.width * 0.58)
                    GradientStop {
                        position: 0.0
                        color: Qt.rgba(
                            root.theme.ambientGlowB.r,
                            root.theme.ambientGlowB.g,
                            root.theme.ambientGlowB.b,
                            root.theme.dark ? (root.theme.richGlass ? 0.28 : 0.22)
                                            : (root.theme.richGlass ? 0.175 : 0.105)
                        )
                    }
                    GradientStop {
                        position: 0.55
                        color: Qt.rgba(
                            root.theme.ambientGlowB.r,
                            root.theme.ambientGlowB.g,
                            root.theme.ambientGlowB.b,
                            root.theme.dark ? (root.theme.richGlass ? 0.10 : 0.075)
                                            : (root.theme.richGlass ? 0.06 : 0.032)
                        )
                    }
                    GradientStop { position: 1.0; color: "transparent" }
                }
                startX: 0; startY: 0
                PathLine { x: ambientField.width; y: 0 }
                PathLine { x: ambientField.width; y: ambientField.height }
                PathLine { x: 0; y: ambientField.height }
                PathLine { x: 0; y: 0 }
            }
            ShapePath {
                strokeColor: "transparent"
                strokeWidth: 0
                fillGradient: RadialGradient {
                    centerX: ambientField.width * 0.58
                    centerY: ambientField.height * 0.92
                    focalX: centerX
                    focalY: centerY
                    centerRadius: Math.max(440, ambientField.width * 0.50)
                    GradientStop {
                        position: 0.0
                        color: Qt.rgba(
                            root.theme.ambientGlowC.r,
                            root.theme.ambientGlowC.g,
                            root.theme.ambientGlowC.b,
                            root.theme.dark ? (root.theme.richGlass ? 0.19 : 0.14)
                                            : (root.theme.richGlass ? 0.115 : 0.055)
                        )
                    }
                    GradientStop { position: 1.0; color: "transparent" }
                }
                startX: 0; startY: 0
                PathLine { x: ambientField.width; y: 0 }
                PathLine { x: ambientField.width; y: ambientField.height }
                PathLine { x: 0; y: ambientField.height }
                PathLine { x: 0; y: 0 }
            }
        }
    }

    Image {
        objectName: "shellArtwork"
        anchors.fill: parent
        visible: root.theme.glassEnabled
        source: root.theme.glassEnabled
            ? (String(root.assets) + (root.theme.dark ? "backdrop-caustics-dark.svg" : "backdrop-caustics-light.svg"))
            : ""
        sourceSize.width: Math.max(800, Math.round(width))
        sourceSize.height: Math.max(450, Math.round(height))
        asynchronous: true
        fillMode: Image.PreserveAspectCrop
        opacity: root.theme.richGlass
            ? (root.theme.dark ? 0.68 : 0.56)
            : (root.theme.dark ? 0.42 : 0.34)
    }
}
