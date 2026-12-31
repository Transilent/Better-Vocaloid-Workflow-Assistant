import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import "liquidGlassSpring.js" as LiquidSpring

Item {
    id: segments
    property QtObject theme: VwaTheme
    property var labels: []
    property var tooltips: []
    property int currentIndex: 0
    signal activated(int index)

    readonly property int labelPadding: 26
    readonly property int glassPad: 6
    readonly property real minimumSegmentWidth: {
        let widest = 0
        for (const label of labels) {
            widest = Math.max(widest, metrics.advanceWidth(label))
        }
        return Math.ceil(widest + labelPadding)
    }
    implicitWidth: Math.max(128, labels.length * minimumSegmentWidth + 6)
    implicitHeight: Math.round(36 * (segments.theme && segments.theme.scale ? segments.theme.scale : 1.0))
    readonly property real trackRadius: Math.max(8, Math.round(height / 2))
    readonly property real pillRadius: Math.max(4, trackRadius - 3)
    property real segmentWidth: Math.max(0, width - 6) / Math.max(1, labels.length)

    // Keep the ShaderEffectSource mounted once initialized so hiding/showing a
    // hibernated page never tears down and recreates D3D11 FBO textures mid-switch.
    readonly property bool liquidGlassMounted: Boolean(
        segments.theme
        && segments.theme.backdropBlurEnabled
        && segments.labels.length > 0
        && segments.currentIndex >= 0
        && segments.width > 8
        && segments.height > 8
    )
    // Liquid Glass optical pilot: active only when visible + hardware effects + glass are enabled.
    readonly property bool liquidGlassActive: Boolean(
        segments.visible && segments.liquidGlassMounted
    )

    readonly property int clampedIndex: segments.labels.length > 0
        ? Math.max(0, Math.min(segments.currentIndex, segments.labels.length - 1))
        : 0
    readonly property real targetPillX: 3 + segments.segmentWidth * segments.clampedIndex
    readonly property real minPillCenterX: 3 + segments.segmentWidth * 0.5
    readonly property real maxPillCenterX: Math.max(minPillCenterX, segments.width - 3 - segments.segmentWidth * 0.5)

    property var _motion: LiquidSpring.createPillMotion(0)
    property bool _motionInitialized: false
    property real _lastRenderedX: 0
    property real _lastSegmentWidth: 0
    property bool motionActive: false
    property bool pointerPressed: false
    property bool isDragging: false
    property real dragTargetX: targetPillX
    property int hoveredIndex: -1

    property real _animPillX: 0
    // Declarative rest lock: whenever idle, the pill is mathematically guaranteed
    // to align 1:1 with targetPillX regardless of layout/resize signal ordering.
    readonly property real pillX: (motionActive || isDragging) ? _animPillX : targetPillX
    property real pillPress: 0.0
    property real pillScaleX: 1.0
    property real pillScaleY: 1.0
    // Two-frame warmup for the Liquid Glass lens so glyphs on cold-start or
    // offscreen-prefetched pages are guaranteed rasterized before idle caching.
    property int glassWarmupFrames: 0
    readonly property bool glassLive: Boolean(
        liquidGlassActive && (motionActive || pointerPressed || hoveredIndex >= 0 || glassWarmupFrames > 0)
    )

    readonly property string hoveredTooltip: {
        if (hoveredIndex < 0 || hoveredIndex >= tooltips.length)
            return ""
        return tooltips[hoveredIndex] || ""
    }

    ToolTip.visible: hoveredIndex >= 0 && !pointerPressed && !!hoveredTooltip
    ToolTip.delay: 450
    ToolTip.text: hoveredTooltip

    function indexAt(px) {
        if (segments.labels.length <= 0 || segments.segmentWidth <= 0)
            return -1
        const raw = Math.floor((px - 3) / segments.segmentWidth)
        return Math.max(0, Math.min(segments.labels.length - 1, raw))
    }

    function computeTargetX() {
        return 3 + segments.segmentWidth * segments.clampedIndex
    }

    function snapMotionToTarget() {
        const tx = computeTargetX()
        LiquidSpring.snapPillMotion(segments._motion, tx)
        segments._animPillX = tx
        segments._lastRenderedX = tx
        segments._lastSegmentWidth = segments.segmentWidth
        segments.pillPress = 0.0
        segments.pillScaleX = 1.0
        segments.pillScaleY = 1.0
        segments.motionActive = false
        segments._motionInitialized = segments.segmentWidth > 0 && segments.visible
        segments.scheduleGlassSnapshot()
    }

    function wakeMotion() {
        if (!segments.liquidGlassActive || !segments.visible || !segments._motionInitialized) {
            segments.snapMotionToTarget()
            return
        }
        // Keep current spring anchor continuous if width scaled since last rest.
        if (!segments.motionActive && !segments.isDragging) {
            let startX = segments._lastRenderedX
            if (segments._lastSegmentWidth > 0 && segments.segmentWidth > 0
                && Math.abs(segments._lastSegmentWidth - segments.segmentWidth) > 0.5) {
                const ratio = (startX - 3) / segments._lastSegmentWidth
                startX = 3 + ratio * segments.segmentWidth
            }
            segments._motion.x.value = startX
            segments._motion.lastX = startX
            segments._animPillX = startX
            segments._lastSegmentWidth = segments.segmentWidth
        }
        segments.motionActive = true
    }

    function scheduleGlassSnapshot() {
        if (!segments.liquidGlassActive)
            return
        segments.glassWarmupFrames = 2
    }

    function finishGlassWarmup() {
        segments.glassWarmupFrames = 0
        if (liquidGlassLoader.item && typeof liquidGlassLoader.item.flushSnapshot === "function") {
            liquidGlassLoader.item.flushSnapshot()
        }
    }

    Component.onCompleted: snapMotionToTarget()
    onCurrentIndexChanged: wakeMotion()
    onLabelsChanged: snapMotionToTarget()
    onTargetPillXChanged: {
        if (!motionActive && !isDragging) {
            snapMotionToTarget()
        } else {
            scheduleGlassSnapshot()
        }
    }
    onVisibleChanged: {
        if (!visible) {
            glassWarmupFrames = 0
        } else if (!isDragging) {
            snapMotionToTarget()
        }
    }
    onWidthChanged: scheduleGlassSnapshot()
    onHeightChanged: scheduleGlassSnapshot()
    onLiquidGlassActiveChanged: {
        if (!liquidGlassActive)
            glassWarmupFrames = 0
        snapMotionToTarget()
    }

    Connections {
        target: segments.theme
        ignoreUnknownSignals: true
        function onDarkChanged() { segments.scheduleGlassSnapshot() }
        function onMaterialModeChanged() { segments.scheduleGlassSnapshot() }
        function onScaleChanged() { segments.scheduleGlassSnapshot() }
    }

    Connections {
        target: segments.Window.window
        ignoreUnknownSignals: true
        function onFontChanged() {
            if (segments.liquidGlassActive)
                segments.scheduleGlassSnapshot()
        }
    }

    FontMetrics {
        id: metrics
        font.family: segments.theme.uiFont
        font.pixelSize: 13
        font.weight: Font.DemiBold
    }

    FrameAnimation {
        id: springDriver
        running: segments.liquidGlassActive && segments.motionActive
        onTriggered: {
            const pressedScaleX = segments.theme.richGlass ? 1.055 : 1.045
            const pressedScaleY = segments.theme.richGlass ? 1.11 : 1.09
            const step = LiquidSpring.stepPillMotion(
                segments._motion,
                frameTime,
                segments.targetPillX,
                segments.pointerPressed,
                segments.dragTargetX,
                segments.isDragging,
                pressedScaleX,
                pressedScaleY
            )
            segments._animPillX = step.x
            segments._lastRenderedX = step.x
            segments._lastSegmentWidth = segments.segmentWidth
            segments.pillPress = step.press
            segments.pillScaleX = step.scaleX
            segments.pillScaleY = step.scaleY
            if (step.settled) {
                segments._lastRenderedX = segments.targetPillX
                segments.motionActive = false
                segments.scheduleGlassSnapshot()
            }
        }
    }

    FrameAnimation {
        id: glassWarmupDriver
        running: segments.glassLive && segments.glassWarmupFrames > 0
        onTriggered: {
            if (!segments.liquidGlassActive || segments.glassWarmupFrames <= 0) {
                segments.glassWarmupFrames = 0
                return
            }
            segments.glassWarmupFrames -= 1
            if (segments.glassWarmupFrames === 0)
                segments.finishGlassWarmup()
        }
    }

    // Layer order (bottom -> top, matching CNDY1390/liquid-glass-surfaces optical model):
    //   z: 0   trackLayer        - track background + choices (labels); sampled by ShaderEffectSource
    //   z: 10  liquidGlassLoader - convex lens overlay refracting/dispersing track + labels beneath it
    //   z: 20  pointerArea       - unified hover/click/drag input
    Item {
        id: trackLayer
        objectName: "segmentTrackLayer"
        z: 0
        anchors.fill: parent

        Rectangle {
            anchors.fill: parent
            radius: segments.trackRadius
            color: segments.theme.segmentTrack
            border.width: 1
            border.color: segments.theme.glassBorderSubtle
        }

        // Subtle recessed hover indicator for fallback mode only.
        // In Liquid Glass mode, labels brighten on hover instead so no flat box seam
        // ever refracts through the moving glass lens.
        Rectangle {
            visible: !segments.liquidGlassActive
                && segments.hoveredIndex >= 0
                && segments.hoveredIndex !== segments.currentIndex
                && !segments.pointerPressed
                && segments.labels.length > 0
            x: 3 + segments.segmentWidth * Math.max(0, segments.hoveredIndex)
            y: 3
            width: segments.segmentWidth
            height: Math.max(0, parent.height - 6)
            radius: segments.pillRadius
            color: segments.theme.dark ? Qt.rgba(1, 1, 1, 0.055) : Qt.rgba(0.12, 0.15, 0.28, 0.045)
        }

        // Fallback crisp frosted/solid thumb when Liquid Glass shader is inactive
        // (solid material mode, software renderer, or reduceMotion).
        Rectangle {
            id: fallbackThumb
            objectName: "segmentFallbackThumb"
            visible: !segments.liquidGlassActive && segments.labels.length > 0 && segments.currentIndex >= 0
            x: segments.targetPillX
            y: 4
            width: segments.segmentWidth
            height: Math.max(0, parent.height - 5)
            radius: segments.pillRadius
            color: segments.theme.glassShadowSoft
            Behavior on x {
                enabled: !segments.theme.reduceMotion
                NumberAnimation { duration: 150; easing.type: Easing.OutCubic }
            }
            Rectangle {
                anchors.fill: parent
                anchors.bottomMargin: 2
                radius: parent.radius
                color: segments.theme.segmentThumb
                border.width: 1
                border.color: segments.theme.glassBorder
                Rectangle {
                    visible: segments.theme.glassEnabled
                    anchors.fill: parent
                    anchors.margins: 1
                    radius: Math.max(0, parent.radius - 1)
                    gradient: Gradient {
                        GradientStop { position: 0.0; color: segments.theme.glassSheenTop }
                        GradientStop { position: 0.6; color: "transparent" }
                        GradientStop { position: 1.0; color: segments.theme.glassSheenBottom }
                    }
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.leftMargin: fallbackThumb.radius
                    anchors.rightMargin: fallbackThumb.radius
                    anchors.topMargin: 1
                    height: 1
                    color: segments.theme.glassSpecular
                }
            }
        }

        RowLayout {
            id: choices
            objectName: "segmentChoices"
            anchors.fill: parent
            anchors.margins: 3
            spacing: 0
            Repeater {
                model: segments.labels
                delegate: UiActionButton {
                    required property string modelData
                    required property int index
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.preferredWidth: segments.segmentWidth
                    topPadding: 0
                    bottomPadding: 0
                    leftPadding: 11
                    rightPadding: 11
                    font.pixelSize: 13
                    theme: segments.theme
                    quiet: true
                    text: modelData
                    helpText: segments.tooltips[index] || ""
                    explainTruncation: segments.tooltips.length > 0
                    font.weight: index === segments.currentIndex ? Font.DemiBold : Font.Normal
                    opacity: index === segments.currentIndex ? 1.0
                        : (index === segments.hoveredIndex ? 0.94 : 0.74)
                    Accessible.selected: index === segments.currentIndex
                    onTextChanged: if (segments.liquidGlassActive) segments.scheduleGlassSnapshot()
                    onClicked: segments.activated(index)
                }
            }
        }
    }

    // Real-time Liquid Glass ShaderEffect lens overlay: mounted once ready so
    // page visibility flips never tear down/recreate D3D11 FBO textures; hidden
    // and non-live whenever the control is off-screen.
    Loader {
        id: liquidGlassLoader
        objectName: "segmentLiquidGlassLoader"
        active: segments.liquidGlassMounted
        visible: segments.liquidGlassActive
        z: 10
        x: -segments.glassPad
        y: -segments.glassPad
        width: segments.width + segments.glassPad * 2
        height: segments.height + segments.glassPad * 2
        onLoaded: {
            segments.scheduleGlassSnapshot()
            Qt.callLater(function() {
                if (segments.liquidGlassActive)
                    segments.scheduleGlassSnapshot()
            })
        }
        sourceComponent: Item {
            id: glassOverlay
            anchors.fill: parent

            readonly property real dpr: (Screen.devicePixelRatio > 0 && isFinite(Screen.devicePixelRatio))
                ? Math.max(1.0, Screen.devicePixelRatio) : 1.0

            function flushSnapshot() {
                Qt.callLater(function() {
                    if (glassSource && segments.visible && segments.liquidGlassActive)
                        glassSource.scheduleUpdate()
                })
            }

            ShaderEffectSource {
                id: glassSource
                objectName: "segmentLiquidGlassSource"
                sourceItem: trackLayer
                sourceRect: Qt.rect(
                    -segments.glassPad,
                    -segments.glassPad,
                    segments.width + segments.glassPad * 2,
                    segments.height + segments.glassPad * 2
                )
                textureSize: Qt.size(
                    Math.max(1, Math.ceil((segments.width + segments.glassPad * 2) * glassOverlay.dpr)),
                    Math.max(1, Math.ceil((segments.height + segments.glassPad * 2) * glassOverlay.dpr))
                )
                hideSource: false
                smooth: true
                mipmap: false
                // Zero idle GPU work: live capture runs ONLY during spring motion, pointer press/hover, or 2-frame warmup.
                live: segments.glassLive
            }

            ShaderEffect {
                id: glassPill
                objectName: "segmentLiquidGlassShader"
                anchors.fill: parent
                blending: true
                fragmentShader: Qt.resolvedUrl("liquid_glass_pill.frag.qsb")

                readonly property var source: glassSource
                readonly property size uSize: Qt.size(width, height)
                readonly property point uPillCenter: Qt.point(
                    segments.pillX + segments.segmentWidth * 0.5 + segments.glassPad,
                    segments.height * 0.5 + segments.glassPad
                )
                readonly property size uPillHalf: Qt.size(
                    Math.max(6.0, segments.segmentWidth * 0.5),
                    Math.max(6.0, (segments.height - 6.0) * 0.5)
                )
                readonly property point uPillScale: Qt.point(segments.pillScaleX, segments.pillScaleY)
                readonly property real uRadius: segments.pillRadius
                readonly property real uStaticGlass: 1.0
                readonly property real uPress: segments.pillPress
                readonly property real uLensH: segments.theme.glassLensHeight !== undefined
                    ? segments.theme.glassLensHeight : (segments.theme.richGlass ? 8.2 : 6.6)
                readonly property real uLensA: segments.theme.glassLensAmplitude !== undefined
                    ? segments.theme.glassLensAmplitude : (segments.theme.richGlass ? 5.2 : 3.8)
                readonly property real uChroma: segments.theme.glassChromaStrength !== undefined
                    ? segments.theme.glassChromaStrength : (segments.theme.richGlass ? 0.56 : 0.40)
                readonly property real uHighlightAlpha: segments.theme.glassRimStrength !== undefined
                    ? segments.theme.glassRimStrength
                    : (segments.theme.dark
                        ? (segments.theme.richGlass ? 0.54 : 0.42)
                        : (segments.theme.richGlass ? 0.90 : 0.78))
                readonly property real uDark: segments.theme.dark ? 1.0 : 0.0
                readonly property point uLight: segments.theme.glassLightDir !== undefined
                    ? segments.theme.glassLightDir : Qt.point(-0.52, -0.85)
                readonly property color uTint: segments.theme.dark
                    ? (segments.theme.richGlass ? Qt.rgba(0.42, 0.46, 0.62, 0.36) : Qt.rgba(0.38, 0.42, 0.56, 0.32))
                    : Qt.rgba(1.0, 1.0, 1.0, segments.theme.richGlass ? 0.76 : 0.84)
                readonly property color uAccentTint: Qt.rgba(
                    segments.theme.accent.r,
                    segments.theme.accent.g,
                    segments.theme.accent.b,
                    segments.theme.dark ? 0.22 : 0.18
                )
                readonly property color uBackdrop: segments.theme.dark
                    ? (segments.theme.bgSurface !== undefined ? segments.theme.bgSurface : "#171a23")
                    : (segments.theme.bgBase !== undefined ? segments.theme.bgBase : "#f5f6fa")
            }
        }
    }

    // Unified pointer handler supporting both instant clicks and smooth Liquid Glass drag-across.
    MouseArea {
        id: pointerArea
        objectName: "segmentPointerArea"
        anchors.fill: parent
        z: 20
        enabled: segments.enabled && segments.labels.length > 0
        hoverEnabled: true
        acceptedButtons: Qt.LeftButton
        preventStealing: segments.isDragging
        cursorShape: Qt.PointingHandCursor

        property real pressStartX: 0
        property real grabOffsetX: 0
        property bool dragMoved: false

        onEntered: segments.hoveredIndex = segments.indexAt(mouseX)
        onExited: segments.hoveredIndex = -1
        onPositionChanged: function(mouse) {
            segments.hoveredIndex = segments.indexAt(mouse.x)
            if (!pressed || !segments.liquidGlassActive)
                return
            if (!dragMoved && Math.abs(mouse.x - pressStartX) > 4) {
                dragMoved = true
                segments.isDragging = true
            }
            if (segments.isDragging) {
                const clampedCenter = Math.max(
                    segments.minPillCenterX,
                    Math.min(segments.maxPillCenterX, mouse.x - grabOffsetX)
                )
                segments.dragTargetX = clampedCenter - segments.segmentWidth * 0.5
                segments.wakeMotion()
            }
        }
        onPressed: function(mouse) {
            pressStartX = mouse.x
            dragMoved = false
            const hitIdx = segments.indexAt(mouse.x)
            const currentCenter = segments.pillX + segments.segmentWidth * 0.5
            grabOffsetX = (hitIdx === segments.currentIndex) ? (mouse.x - currentCenter) : 0
            segments.pointerPressed = true
            if (segments.liquidGlassActive) {
                segments.dragTargetX = segments.targetPillX
                segments.wakeMotion()
            }
        }
        onReleased: function(mouse) {
            const clampedMouseX = Math.max(3, Math.min(segments.width - 3, mouse.x))
            const targetIdx = segments.indexAt(clampedMouseX)
            segments.pointerPressed = false
            segments.isDragging = false
            dragMoved = false
            if (targetIdx >= 0 && targetIdx < segments.labels.length && targetIdx !== segments.currentIndex) {
                segments.activated(targetIdx)
            }
            if (segments.liquidGlassActive) {
                segments.wakeMotion()
            }
        }
        onCanceled: {
            segments.pointerPressed = false
            segments.isDragging = false
            dragMoved = false
            if (segments.liquidGlassActive) {
                segments.wakeMotion()
            }
        }
    }
}
