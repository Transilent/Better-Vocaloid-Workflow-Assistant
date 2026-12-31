import QtQuick
import "../core"
import QtQuick.Templates as T
import QtQuick.Window
import VwaTheme

T.Slider {
    id: control
    property real previewPosition: NaN
    readonly property real displayPosition: isFinite(previewPosition)
        ? Math.max(0, Math.min(1, previewPosition)) : position
    readonly property real displayVisualPosition: horizontal
        ? (mirrored ? 1 - displayPosition : displayPosition) : 1 - displayPosition

    property real lensPress: pressed && enabled && VwaTheme.backdropBlurEnabled ? 1 : 0
    Behavior on lensPress {
        enabled: VwaTheme.backdropBlurEnabled
        NumberAnimation { duration: 105; easing.type: Easing.OutCubic }
    }
    readonly property bool liquidHandleActive: Boolean(
        VwaTheme.backdropBlurEnabled
        && control.enabled
        && control.lensPress > 0
        && control.width > 12
        && control.height > 12
    )

    implicitWidth: Math.max(implicitBackgroundWidth + leftInset + rightInset,
                            implicitHandleWidth + leftPadding + rightPadding)
    implicitHeight: Math.max(implicitBackgroundHeight + topInset + bottomInset,
                             implicitHandleHeight + topPadding + bottomPadding)
    hoverEnabled: true

    background: Item {
        id: trackHost
        implicitWidth: control.horizontal ? Math.round(140 * VwaTheme.scale) : Math.round(5 * VwaTheme.scale)
        implicitHeight: control.horizontal ? Math.round(5 * VwaTheme.scale) : Math.round(140 * VwaTheme.scale)
        x: control.horizontal ? control.leftPadding + control.handle.width / 2
            : control.leftPadding + (control.availableWidth - width) / 2
        y: control.horizontal ? control.topPadding + (control.availableHeight - height) / 2
            : control.topPadding + control.handle.height / 2
        width: control.horizontal ? Math.max(0, control.availableWidth - control.handle.width) : Math.round(5 * VwaTheme.scale)
        height: control.horizontal ? Math.round(5 * VwaTheme.scale) : Math.max(0, control.availableHeight - control.handle.height)

        Rectangle {
            id: trackBg
            anchors.fill: parent
            radius: Math.min(width, height) / 2
            color: VwaTheme.glassEnabled ? VwaTheme.segmentTrack : VwaTheme.line
            border.width: VwaTheme.glassEnabled ? 1 : 0
            border.color: VwaTheme.glassBorderSubtle

            Rectangle {
                x: control.horizontal && control.mirrored ? parent.width - width : 0
                y: control.horizontal ? 0 : parent.height - height
                width: control.horizontal ? parent.width * control.displayPosition : parent.width
                height: control.horizontal ? parent.height : parent.height * control.displayPosition
                radius: parent.radius
                color: control.enabled ? VwaTheme.accent : VwaTheme.muted
            }
        }
    }

    handle: Item {
        id: handleHost
        x: control.leftPadding + (control.horizontal ? control.displayVisualPosition * (control.availableWidth - width)
            : (control.availableWidth - width) / 2)
        y: control.topPadding + (control.horizontal ? (control.availableHeight - height) / 2
            : control.displayVisualPosition * (control.availableHeight - height))
        implicitWidth: Math.round((control.horizontal ? 22 : 14) * VwaTheme.scale)
        implicitHeight: Math.round((control.horizontal ? 14 : 22) * VwaTheme.scale)

        // Flat rest thumb (zero GPU shader cost when idle)
        UiG2Rect {
            id: restThumb
            anchors.fill: parent
            radius: Math.min(width, height) / 2
            opacity: control.liquidHandleActive ? 1 - control.lensPress : 1
            fillColor: !control.enabled ? VwaTheme.muted
                : (VwaTheme.dark ? "#e8eaf5" : "#ffffff")
            borderWidth: control.visualFocus ? 2 : 1
            borderColor: control.visualFocus ? VwaTheme.accent
                : (VwaTheme.dark ? Qt.rgba(1, 1, 1, 0.35) : Qt.rgba(0.12, 0.15, 0.28, 0.16))
            scale: !control.enabled || VwaTheme.reduceMotion ? 1.0
                : control.pressed ? 1.14 : control.hovered ? 1.07 : 1.0
            Behavior on scale {
                enabled: !VwaTheme.reduceMotion
                NumberAnimation {
                    duration: control.pressed ? 85 : 140
                    easing.type: control.pressed ? Easing.OutCubic : Easing.OutBack
                    easing.overshoot: 1.12
                }
            }
        }
    }

    // On-demand Liquid Glass magnifying lens overlay: mounted through the release fade.
    Loader {
        id: sliderGlassLoader
        objectName: "sliderLiquidGlassLoader"
        active: control.liquidHandleActive
        opacity: control.lensPress
        z: 10
        readonly property real pad: 10
        x: -pad
        y: -pad
        width: control.width + pad * 2
        height: control.height + pad * 2
        sourceComponent: Item {
            id: sliderGlassOverlay
            anchors.fill: parent
            readonly property real dpr: (Screen.devicePixelRatio > 0 && isFinite(Screen.devicePixelRatio))
                ? Math.max(1.0, Screen.devicePixelRatio) : 1.0

            ShaderEffectSource {
                id: sliderTrackSource
                objectName: "sliderLiquidGlassSource"
                sourceItem: control.background
                sourceRect: Qt.rect(
                    -control.background.x - sliderGlassLoader.pad,
                    -control.background.y - sliderGlassLoader.pad,
                    control.width + sliderGlassLoader.pad * 2,
                    control.height + sliderGlassLoader.pad * 2
                )
                textureSize: Qt.size(
                    Math.max(1, Math.ceil((control.width + sliderGlassLoader.pad * 2) * sliderGlassOverlay.dpr)),
                    Math.max(1, Math.ceil((control.height + sliderGlassLoader.pad * 2) * sliderGlassOverlay.dpr))
                )
                hideSource: false
                smooth: true
                mipmap: false
                live: true
            }

            ShaderEffect {
                id: sliderGlassPill
                objectName: "sliderLiquidGlassShader"
                anchors.fill: parent
                blending: true
                fragmentShader: Qt.resolvedUrl("../core/liquid_glass_pill.frag.qsb")

                readonly property var source: sliderTrackSource
                readonly property size uSize: Qt.size(width, height)
                readonly property point uPillCenter: Qt.point(
                    handleHost.x + handleHost.width * 0.5 + sliderGlassLoader.pad,
                    handleHost.y + handleHost.height * 0.5 + sliderGlassLoader.pad
                )
                readonly property size uPillHalf: Qt.size(
                    Math.max(5.0, handleHost.width * 0.5),
                    Math.max(5.0, handleHost.height * 0.5)
                )
                readonly property point uPillScale: Qt.point(
                    1 + control.lensPress * (control.horizontal ? 0.24 : 0.28),
                    1 + control.lensPress * (control.horizontal ? 0.30 : 0.22)
                )
                readonly property real uRadius: Math.min(handleHost.width, handleHost.height) * 0.5
                readonly property real uStaticGlass: 0.0
                readonly property real uPress: control.lensPress
                readonly property real uLensH: VwaTheme.glassLensHeight * 0.85
                readonly property real uLensA: VwaTheme.glassLensAmplitude * 1.15
                readonly property real uChroma: VwaTheme.glassChromaStrength * 1.1
                readonly property real uHighlightAlpha: VwaTheme.dark ? 0.68 : 0.94
                readonly property real uDark: VwaTheme.dark ? 1.0 : 0.0
                readonly property point uLight: VwaTheme.glassLightDir
                readonly property color uTint: VwaTheme.dark
                    ? Qt.rgba(0.68, 0.72, 0.88, 0.24)
                    : Qt.rgba(1.0, 1.0, 1.0, 0.58)
                readonly property color uAccentTint: Qt.rgba(
                    VwaTheme.accent.r, VwaTheme.accent.g, VwaTheme.accent.b,
                    VwaTheme.dark ? 0.30 : 0.24
                )
                readonly property color uBackdrop: VwaTheme.bgSurface
            }
        }
    }
}
