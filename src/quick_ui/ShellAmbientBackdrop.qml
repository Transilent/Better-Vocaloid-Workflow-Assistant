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
                    centerRadius: Math.max(480, ambientField.width * 0.58)
                    GradientStop {
                        position: 0.0
                        color: root.theme.dark
                            ? Qt.rgba(0.47, 0.34, 0.94, root.theme.richGlass ? 0.30 : 0.19)
                            : Qt.rgba(0.46, 0.36, 0.94, root.theme.richGlass ? 0.21 : 0.125)
                    }
                    GradientStop {
                        position: 0.50
                        color: root.theme.dark
                            ? Qt.rgba(0.33, 0.26, 0.76, root.theme.richGlass ? 0.11 : 0.06)
                            : Qt.rgba(0.38, 0.32, 0.86, root.theme.richGlass ? 0.075 : 0.04)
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
                    centerX: ambientField.width * 0.84
                    centerY: ambientField.height * 0.08
                    focalX: centerX
                    focalY: centerY
                    centerRadius: Math.max(420, ambientField.width * 0.50)
                    GradientStop {
                        position: 0.0
                        color: root.theme.dark
                            ? Qt.rgba(0.20, 0.58, 0.94, root.theme.richGlass ? 0.26 : 0.16)
                            : Qt.rgba(0.22, 0.60, 0.96, root.theme.richGlass ? 0.175 : 0.105)
                    }
                    GradientStop {
                        position: 0.54
                        color: root.theme.dark
                            ? Qt.rgba(0.18, 0.44, 0.82, root.theme.richGlass ? 0.085 : 0.045)
                            : Qt.rgba(0.22, 0.52, 0.90, root.theme.richGlass ? 0.06 : 0.032)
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
                    centerX: ambientField.width * 0.62
                    centerY: ambientField.height * 0.96
                    focalX: centerX
                    focalY: centerY
                    centerRadius: Math.max(380, ambientField.width * 0.44)
                    GradientStop {
                        position: 0.0
                        color: root.theme.dark
                            ? Qt.rgba(0.42, 0.30, 0.88, root.theme.richGlass ? 0.17 : 0.085)
                            : Qt.rgba(0.46, 0.36, 0.92, root.theme.richGlass ? 0.115 : 0.055)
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
        source: root.theme.richGlass ? String(root.assets) + "moonlight-background.png" : ""
        asynchronous: true
        fillMode: Image.PreserveAspectCrop
        opacity: root.theme.dark ? 0.10 : 0.055
    }
}
