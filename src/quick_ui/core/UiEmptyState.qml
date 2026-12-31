import QtQuick
import QtQuick.Shapes
import VwaTheme
import QtQuick.Layouts

ColumnLayout {
    id: empty
    property QtObject theme: VwaTheme
    property string glyph: "file"
    property string title: ""
    property string detail: ""
    property string actionText: ""
    property bool compact: false
    readonly property bool isCompact: compact || (width > 0 && width < 240)
    signal triggered()
    spacing: isCompact ? 8 : 10

    // Frosted Glass Medallion (Scheme B): 3-layer offset G2 glass cards + soft ambient halo
    // + Phosphor Duotone active glyph. Adapts cleanly to dark/light & compact panes.
    Item {
        id: medallionHost
        Layout.alignment: Qt.AlignHCenter
        readonly property real cardSize: empty.isCompact ? 50 : 62
        readonly property real backSize: empty.isCompact ? 44 : 54
        implicitWidth: empty.isCompact ? 96 : 124
        implicitHeight: empty.isCompact ? 68 : 84

        // Soft ambient radial prism glow behind the glass stack
        Shape {
            anchors.centerIn: parent
            width: medallionHost.implicitWidth * 1.45
            height: medallionHost.implicitHeight * 1.35
            visible: empty.theme.glassEnabled
            ShapePath {
                strokeColor: "transparent"
                strokeWidth: 0
                fillGradient: RadialGradient {
                    centerX: medallionHost.implicitWidth * 0.725
                    centerY: medallionHost.implicitHeight * 0.675
                    focalX: centerX
                    focalY: centerY
                    centerRadius: medallionHost.implicitWidth * 0.70
                    GradientStop {
                        position: 0.0
                        color: Qt.rgba(
                            empty.theme.accent.r,
                            empty.theme.accent.g,
                            empty.theme.accent.b,
                            empty.theme.dark ? 0.20 : 0.12
                        )
                    }
                    GradientStop { position: 1.0; color: "transparent" }
                }
                startX: 0; startY: 0
                PathLine { x: medallionHost.implicitWidth * 1.45; y: 0 }
                PathLine { x: medallionHost.implicitWidth * 1.45; y: medallionHost.implicitHeight * 1.35 }
                PathLine { x: 0; y: medallionHost.implicitHeight * 1.35 }
                PathLine { x: 0; y: 0 }
            }
        }

        // Back-left tilted frosted G2 card
        UiG2Rect {
            x: Math.round((parent.width - width) / 2 - (empty.isCompact ? 13 : 17))
            y: Math.round((parent.height - height) / 2 + 2)
            width: medallionHost.backSize
            height: medallionHost.backSize
            radius: empty.theme.radiusLg
            rotation: -10
            fillColor: empty.theme.dark
                ? Qt.rgba(0.15, 0.18, 0.26, empty.theme.glassEnabled ? 0.68 : 0.90)
                : Qt.rgba(0.96, 0.97, 1.0, empty.theme.glassEnabled ? 0.78 : 0.95)
            borderWidth: 1
            borderColor: empty.theme.dark
                ? Qt.rgba(1, 1, 1, 0.11)
                : Qt.rgba(0.12, 0.15, 0.28, 0.09)
        }

        // Back-right tilted frosted G2 card
        UiG2Rect {
            x: Math.round((parent.width - width) / 2 + (empty.isCompact ? 13 : 17))
            y: Math.round((parent.height - height) / 2 + 2)
            width: medallionHost.backSize
            height: medallionHost.backSize
            radius: empty.theme.radiusLg
            rotation: 9
            fillColor: empty.theme.dark
                ? Qt.rgba(0.15, 0.18, 0.26, empty.theme.glassEnabled ? 0.68 : 0.90)
                : Qt.rgba(0.96, 0.97, 1.0, empty.theme.glassEnabled ? 0.78 : 0.95)
            borderWidth: 1
            borderColor: empty.theme.dark
                ? Qt.rgba(1, 1, 1, 0.11)
                : Qt.rgba(0.12, 0.15, 0.28, 0.09)
        }

        // Soft contact shadow under hero medallion
        UiG2Rect {
            anchors.horizontalCenter: parent.horizontalCenter
            y: Math.round((parent.height - height) / 2 + 4)
            width: medallionHost.cardSize
            height: medallionHost.cardSize
            radius: empty.theme.radiusXl
            fillColor: empty.theme.glassShadowSoft
        }

        // Center hero frosted glass G2 medallion
        UiG2Rect {
            id: heroMedallion
            anchors.centerIn: parent
            width: medallionHost.cardSize
            height: medallionHost.cardSize
            radius: empty.theme.radiusXl
            fillColor: empty.theme.dark
                ? Qt.rgba(0.135, 0.160, 0.228, empty.theme.glassEnabled ? 0.94 : 1.0)
                : Qt.rgba(1.0, 1.0, 1.0, empty.theme.glassEnabled ? 0.96 : 1.0)
            borderWidth: 1
            borderColor: empty.theme.dark
                ? Qt.rgba(1, 1, 1, 0.22)
                : Qt.rgba(0.12, 0.15, 0.28, 0.12)

            // Frosted vertical studio sheen inside the medallion
            UiG2Rect {
                visible: empty.theme.glassEnabled
                anchors.fill: parent
                inset: 1
                radius: Math.max(0, parent.radius - 1)
                fillGradient: LinearGradient {
                    y2: heroMedallion.height
                    GradientStop {
                        position: 0.0
                        color: empty.theme.dark ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.72)
                    }
                    GradientStop {
                        position: 0.55
                        color: "transparent"
                    }
                    GradientStop {
                        position: 1.0
                        color: empty.theme.dark
                            ? Qt.rgba(empty.theme.accent.r, empty.theme.accent.g, empty.theme.accent.b, 0.05)
                            : Qt.rgba(empty.theme.accent.r, empty.theme.accent.g, empty.theme.accent.b, 0.04)
                    }
                }
            }

            // Crisp top specular catchlight
            Rectangle {
                visible: empty.theme.glassEnabled
                anchors.top: parent.top
                anchors.topMargin: 1
                anchors.horizontalCenter: parent.horizontalCenter
                width: Math.round(parent.width * 0.48)
                height: 1
                radius: 0.5
                color: empty.theme.dark ? Qt.rgba(1, 1, 1, 0.46) : Qt.rgba(1, 1, 1, 0.92)
            }

            UiGlyph {
                anchors.centerIn: parent
                width: empty.isCompact ? 24 : 30
                height: width
                glyph: empty.glyph
                tint: empty.theme.accent
                active: true
            }
        }
    }

    Text {
        Layout.fillWidth: true
        text: empty.title
        textFormat: Text.PlainText
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.Wrap
        color: empty.theme.text
        font.family: empty.theme.uiFont
        font.weight: Font.DemiBold
        font.pixelSize: empty.isCompact ? 14 : 15
    }
    Text {
        Layout.fillWidth: true
        visible: !!text
        text: empty.detail
        textFormat: Text.PlainText
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.Wrap
        color: empty.theme.muted
        font.family: empty.theme.uiFont
        font.pixelSize: empty.isCompact ? 12 : 13
    }
    UiActionButton {
        Layout.alignment: Qt.AlignHCenter
        Layout.topMargin: 2
        visible: !!text
        theme: empty.theme
        primary: true
        text: empty.actionText
        onClicked: empty.triggered()
    }
}
