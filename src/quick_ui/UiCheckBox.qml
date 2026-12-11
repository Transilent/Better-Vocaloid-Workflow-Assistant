import QtQuick
import QtQuick.Controls
import QtQuick.Window
import VwaTheme
import "core/liquidGlassSpring.js" as LiquidSpring

CheckBox {
    id: control
    property QtObject theme: VwaTheme
    // Standalone row toggles (empty label) automatically render as a Liquid Glass Switch;
    // labeled checklist items remain compact rounded checkboxes unless opted in explicitly.
    property bool switchStyle: text.length === 0

    implicitHeight: Math.max(Math.round(32 * theme.scale), implicitContentHeight + Math.round(6 * theme.scale))
    spacing: Math.round(8 * theme.scale)
    font.family: theme.uiFont || "Microsoft YaHei UI"
    font.pixelSize: Math.max(12, Math.round(13 * theme.scale))
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    Accessible.name: text
    HoverHandler {
        enabled: control.enabled
        cursorShape: Qt.PointingHandCursor
    }

    indicator: Item {
        id: indicatorRoot
        readonly property real swWidth: Math.round(44 * control.theme.scale)
        readonly property real swHeight: Math.round(24 * control.theme.scale)
        readonly property real cbSize: Math.round(16 * control.theme.scale)
        implicitWidth: control.switchStyle ? swWidth : cbSize
        implicitHeight: control.switchStyle ? swHeight : cbSize
        x: control.leftPadding
        y: (control.height - height) / 2
        opacity: control.enabled ? 1.0 : 0.48

        // --- Mode 1: Liquid Glass Capsule Switch ---
        Item {
            id: switchTrackHost
            visible: control.switchStyle
            anchors.fill: parent

            readonly property real pad: 3
            readonly property real thumbW: Math.round(22 * control.theme.scale)
            readonly property real thumbH: Math.max(12, height - pad * 2)
            readonly property real targetThumbX: control.checked
                ? (width - pad - thumbW)
                : pad

            property var _motion: LiquidSpring.createPillMotion(0)
            property bool _initialized: false
            property bool motionActive: false
            property real _animX: 0
            readonly property real thumbX: motionActive ? _animX : targetThumbX
            property real thumbPress: 0.0
            property real thumbScaleX: 1.0
            property real thumbScaleY: 1.0

            readonly property bool liquidLensActive: Boolean(
                control.switchStyle
                && control.theme.backdropBlurEnabled
                && (motionActive || control.down)
                && width > 10 && height > 10
            )

            function snapToTarget() {
                const tx = control.checked ? (width - pad - thumbW) : pad
                LiquidSpring.snapPillMotion(_motion, tx)
                _animX = tx
                thumbPress = 0.0
                thumbScaleX = 1.0
                thumbScaleY = 1.0
                motionActive = false
                _initialized = width > 0
            }

            function wake() {
                if (!control.switchStyle || control.theme.reduceMotion || !_initialized) {
                    snapToTarget()
                    return
                }
                if (!motionActive) {
                    const startX = control.checked ? pad : (width - pad - thumbW)
                    _motion.x.value = startX
                    _motion.lastX = startX
                    _animX = startX
                }
                motionActive = true
            }

            Component.onCompleted: snapToTarget()
            onWidthChanged: if (!motionActive) snapToTarget()

            Connections {
                target: control
                function onCheckedChanged() { switchTrackHost.wake() }
                function onDownChanged() {
                    if (control.switchStyle && !control.theme.reduceMotion && switchTrackHost._initialized) {
                        if (!switchTrackHost.motionActive) {
                            const tx = switchTrackHost.targetThumbX
                            switchTrackHost._motion.x.value = tx
                            switchTrackHost._motion.lastX = tx
                            switchTrackHost._animX = tx
                        }
                        switchTrackHost.motionActive = true
                    }
                }
            }

            FrameAnimation {
                running: control.switchStyle && switchTrackHost.motionActive && !control.theme.reduceMotion
                onTriggered: {
                    const step = LiquidSpring.stepPillMotion(
                        switchTrackHost._motion,
                        frameTime,
                        switchTrackHost.targetThumbX,
                        control.down,
                        switchTrackHost.targetThumbX,
                        false,
                        1.18,
                        1.14
                    )
                    switchTrackHost._animX = step.x
                    switchTrackHost.thumbPress = step.press
                    switchTrackHost.thumbScaleX = step.scaleX
                    switchTrackHost.thumbScaleY = step.scaleY
                    if (step.settled) {
                        switchTrackHost.motionActive = false
                    }
                }
            }

            Rectangle {
                id: switchTrack
                anchors.fill: parent
                radius: height / 2
                color: control.checked
                    ? (control.down ? control.theme.accentPressed : control.theme.accent)
                    : (control.theme.glassEnabled ? control.theme.segmentTrack
                       : (control.hovered ? control.theme.hover : control.theme.raised))
                border.width: control.visualFocus ? 2 : 1
                border.color: control.visualFocus
                    ? control.theme.accent
                    : (control.checked ? Qt.rgba(1, 1, 1, control.theme.dark ? 0.22 : 0.28)
                       : (control.theme.glassEnabled ? control.theme.glassBorder : control.theme.line))
                Behavior on color {
                    enabled: !control.theme.reduceMotion
                    ColorAnimation { duration: 140 }
                }
                Rectangle {
                    visible: control.theme.glassEnabled
                    anchors.fill: parent
                    anchors.margins: 1
                    radius: Math.max(0, parent.radius - 1)
                    gradient: Gradient {
                        GradientStop { position: 0.0; color: Qt.rgba(0, 0, 0, control.checked ? 0.08 : 0.14) }
                        GradientStop { position: 0.55; color: "transparent" }
                        GradientStop { position: 1.0; color: Qt.rgba(1, 1, 1, control.theme.dark ? 0.06 : 0.24) }
                    }
                }
            }

            // Resting crisp crystal thumb (zero GPU shader cost when idle)
            Rectangle {
                id: switchRestThumb
                visible: !switchTrackHost.liquidLensActive
                x: switchTrackHost.thumbX
                y: switchTrackHost.pad
                width: switchTrackHost.thumbW
                height: switchTrackHost.thumbH
                radius: height / 2
                color: control.theme.dark ? "#f1f3fa" : "#ffffff"
                border.width: 1
                border.color: control.theme.dark ? Qt.rgba(1, 1, 1, 0.36) : Qt.rgba(0.12, 0.15, 0.28, 0.12)
                Rectangle {
                    z: -1
                    anchors.fill: parent
                    anchors.topMargin: 1
                    anchors.bottomMargin: -2
                    radius: parent.radius + 1
                    color: control.theme.glassShadow
                }
                Rectangle {
                    visible: control.theme.glassEnabled
                    anchors.fill: parent
                    anchors.margins: 1
                    radius: Math.max(0, parent.radius - 1)
                    gradient: Gradient {
                        GradientStop { position: 0.0; color: Qt.rgba(1, 1, 1, 0.90) }
                        GradientStop { position: 0.55; color: "transparent" }
                        GradientStop { position: 1.0; color: Qt.rgba(0.32, 0.36, 0.54, 0.12) }
                    }
                }
            }

            // Active Liquid Glass refracting lens while toggling / pressing (auto-unloads when settled)
            Loader {
                id: switchGlassLoader
                objectName: "switchLiquidGlassLoader"
                active: switchTrackHost.liquidLensActive
                readonly property real pad: 6
                x: -pad
                y: -pad
                width: switchTrackHost.width + pad * 2
                height: switchTrackHost.height + pad * 2
                sourceComponent: Item {
                    id: swOverlay
                    anchors.fill: parent
                    readonly property real dpr: (Screen.devicePixelRatio > 0 && isFinite(Screen.devicePixelRatio))
                        ? Math.max(1.0, Screen.devicePixelRatio) : 1.0

                    ShaderEffectSource {
                        id: swSource
                        sourceItem: switchTrack
                        sourceRect: Qt.rect(
                            -switchGlassLoader.pad,
                            -switchGlassLoader.pad,
                            switchTrackHost.width + switchGlassLoader.pad * 2,
                            switchTrackHost.height + switchGlassLoader.pad * 2
                        )
                        textureSize: Qt.size(
                            Math.max(1, Math.ceil((switchTrackHost.width + switchGlassLoader.pad * 2) * swOverlay.dpr)),
                            Math.max(1, Math.ceil((switchTrackHost.height + switchGlassLoader.pad * 2) * swOverlay.dpr))
                        )
                        hideSource: false
                        smooth: true
                        mipmap: false
                        live: true
                    }

                    ShaderEffect {
                        id: swShader
                        anchors.fill: parent
                        blending: true
                        fragmentShader: Qt.resolvedUrl("core/liquid_glass_pill.frag.qsb")

                        readonly property var source: swSource
                        readonly property size uSize: Qt.size(width, height)
                        readonly property point uPillCenter: Qt.point(
                            switchTrackHost.thumbX + switchTrackHost.thumbW * 0.5 + switchGlassLoader.pad,
                            switchTrackHost.height * 0.5 + switchGlassLoader.pad
                        )
                        readonly property size uPillHalf: Qt.size(
                            Math.max(5.0, switchTrackHost.thumbW * 0.5),
                            Math.max(5.0, switchTrackHost.thumbH * 0.5)
                        )
                        readonly property point uPillScale: Qt.point(switchTrackHost.thumbScaleX, switchTrackHost.thumbScaleY)
                        readonly property real uRadius: switchTrackHost.thumbH * 0.5
                        readonly property real uPress: Math.max(switchTrackHost.thumbPress, 0.55)
                        readonly property real uLensH: (control.theme.glassLensHeight !== undefined ? control.theme.glassLensHeight : 6.6) * 0.85
                        readonly property real uLensA: (control.theme.glassLensAmplitude !== undefined ? control.theme.glassLensAmplitude : 3.8) * 1.15
                        readonly property real uChroma: (control.theme.glassChromaStrength !== undefined ? control.theme.glassChromaStrength : 0.40) * 1.0
                        readonly property real uHighlightAlpha: control.theme.dark ? 0.72 : 0.95
                        readonly property real uDark: control.theme.dark ? 1.0 : 0.0
                        readonly property point uLight: control.theme.glassLightDir !== undefined ? control.theme.glassLightDir : Qt.point(-0.52, -0.85)
                        readonly property color uTint: control.theme.dark
                            ? Qt.rgba(0.84, 0.88, 0.98, 0.36)
                            : Qt.rgba(1.0, 1.0, 1.0, 0.68)
                        readonly property color uAccentTint: Qt.rgba(
                            control.theme.accent.r, control.theme.accent.g, control.theme.accent.b, 0.25
                        )
                        readonly property color uBackdrop: control.theme.bgSurface
                    }
                }
            }
        }

        // --- Mode 2: Compact Rounded Checkbox (labeled multi-select items) ---
        Rectangle {
            visible: !control.switchStyle
            anchors.fill: parent
            radius: Math.min(5, Math.round(height * 0.30))
            color: control.checked
                ? (control.down ? control.theme.accentPressed : control.theme.accent)
                : (control.hovered ? control.theme.hover : control.theme.raised)
            border.width: control.visualFocus ? 2 : 1
            border.color: control.visualFocus
                ? control.theme.accent
                : (control.checked ? control.theme.accent : control.theme.line)
            Behavior on color {
                enabled: !control.theme.reduceMotion
                ColorAnimation { duration: 100 }
            }
            Rectangle {
                x: 4; y: 1; width: parent.width - 8; height: 1
                color: control.theme.highlightTop || "transparent"
            }
            UiIcon {
                anchors.centerIn: parent
                width: Math.round(12 * control.theme.scale)
                height: width
                visible: control.checked
                glyph: "check"
                tint: control.theme.accentInk !== undefined ? control.theme.accentInk : VwaTheme.accentInk
            }
        }
    }

    contentItem: Text {
        leftPadding: control.indicator.width + (control.text.length > 0 ? control.spacing : 0)
        text: control.text
        font: control.font
        color: control.enabled ? control.theme.text : control.theme.muted
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
    }
}
