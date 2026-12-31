import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import VwaTheme
import "core"
import "core/liquidGlassSpring.js" as LiquidSpring

// Shell navigation sidebar with G2 Liquid Glass sliding navigation capsule
// (zero idle GPU capture, 2-frame cold/font warmup) and dual-entry Song Hub card.
Rectangle {
    id: sidebar
    objectName: "shellSidebar"
    property QtObject theme: VwaTheme
    required property var shell
    required property QtObject controller
    required property url assets

    readonly property alias songAnchor: songButton
    signal songHubRequested(int initialTab)

    width: shell.compact ? 66 : 198
    color: theme.glassSidebar
    Behavior on width {
        enabled: !sidebar.theme.reduceMotion
        NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
    }

    Rectangle {
        visible: sidebar.theme.glassEnabled
        anchors.fill: parent
        gradient: Gradient {
            GradientStop { position: 0.0; color: sidebar.theme.glassSheenTop }
            GradientStop { position: 0.3; color: "transparent" }
            GradientStop { position: 1.0; color: sidebar.theme.glassSheenBottom }
        }
    }

    // Top brand strip doubles as frameless drag handle
    Item {
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        height: 44
        DragHandler {
            target: null
            onActiveChanged: if (active) sidebar.shell.startSystemMove()
        }
        TapHandler {
            onDoubleTapped: sidebar.shell.toggleMaximized()
        }
    }

    Rectangle {
        visible: sidebar.theme.glassEnabled
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.right: parent.right
        width: 1
        gradient: Gradient {
            GradientStop { position: 0.00; color: "transparent" }
            GradientStop { position: 0.10; color: sidebar.theme.glassDivider }
            GradientStop { position: 0.50; color: sidebar.theme.glassBorderSubtle }
            GradientStop { position: 0.90; color: sidebar.theme.glassDivider }
            GradientStop { position: 1.00; color: "transparent" }
        }
    }
    UiDivider {
        visible: !sidebar.theme.glassEnabled
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.right: parent.right
        theme: sidebar.theme
        vertical: true
    }

    // Vertical Liquid Glass sliding navigation capsule state (declarative rest lock, zero idle GPU)
    property Item activeNavItem: null
    property Item selectedNavItem: null
    property real navTargetX: 0
    property real navTargetY: 0
    property real navTargetW: 0
    property real navTargetH: 38
    property var _navMotion: LiquidSpring.createPillMotion(0)
    property bool _navInitialized: false
    property bool navMotionActive: false
    property real _animNavY: 0
    readonly property real navPillY: navMotionActive ? _animNavY : navTargetY
    property real navPillPress: 0.0
    property real navPillScaleX: 1.0
    property real navPillScaleY: 1.0
    property bool navSyncScheduled: false
    property bool navSyncAnimate: false
    // First-frame / content-change warmup for the Liquid Glass lens. While
    // this is non-zero the ShaderEffectSource stays live, then it flushes
    // one final cached snapshot before returning to zero-idle capture.
    property int navGlassWarmupFrames: 0
    readonly property bool navLiquidActive: Boolean(
        theme.backdropBlurEnabled
        && activeNavItem !== null
        && navTargetW > 12
        && navTargetH > 12
        && sidebar.width > 20
        && sidebar.height > 100
    )
    readonly property bool navGlassLive: Boolean(
        navLiquidActive && (navMotionActive || navGlassWarmupFrames > 0
            || (activeNavItem !== null && activeNavItem.down))
    )

    function syncNavTarget(animate) {
        if (!activeNavItem || !sidebarNavContent)
            return
        const pt = activeNavItem.mapToItem(sidebarNavContent, 0, 0)
        if (!isFinite(pt.x) || !isFinite(pt.y) || activeNavItem.width <= 0 || activeNavItem.height <= 0)
            return
        const prevY = navTargetY
        navTargetX = pt.x
        navTargetY = pt.y
        navTargetW = activeNavItem.width
        navTargetH = activeNavItem.height
        const pressedNow = Boolean(activeNavItem && activeNavItem.down)
        const inFlight = navMotionActive || pressedNow || navPillPress > 0.001
            || Math.abs(_animNavY - pt.y) >= 0.5
        if (!animate || !navLiquidActive || !_navInitialized) {
            LiquidSpring.snapPillMotion(_navMotion, pt.y)
            _animNavY = pt.y
            navPillPress = 0.0
            navPillScaleX = 1.0
            navPillScaleY = 1.0
            navMotionActive = false
            _navInitialized = true
            scheduleNavGlassSnapshot()
        } else if (Math.abs(prevY - pt.y) < 0.5 && !inFlight) {
            LiquidSpring.snapPillMotion(_navMotion, pt.y)
            _animNavY = pt.y
            navPillPress = 0.0
            navPillScaleX = 1.0
            navPillScaleY = 1.0
            navMotionActive = false
            scheduleNavGlassSnapshot()
        } else {
            if (!navMotionActive) {
                _navMotion.x.value = prevY
                _navMotion.lastX = prevY
                _animNavY = prevY
            }
            navMotionActive = true
        }
    }

    function scheduleNavSync(animate) {
        navSyncAnimate = navSyncAnimate || !!animate
        if (navSyncScheduled)
            return
        navSyncScheduled = true
        Qt.callLater(function() {
            const animateNow = sidebar.navSyncAnimate
            sidebar.navSyncScheduled = false
            sidebar.navSyncAnimate = false
            sidebar.syncNavTarget(animateNow)
        })
    }

    function noteNavSelected(item, animate) {
        if (!item)
            return
        sidebar.selectedNavItem = item
        sidebar.activeNavItem = item
        sidebar.scheduleNavSync(animate !== false)
    }

    function noteNavPressed(item) {
        if (!item || !item.down)
            return
        sidebar.activeNavItem = item
        sidebar.syncNavTarget(true)
        if (sidebar.navLiquidActive)
            sidebar.navMotionActive = true
    }

    function releaseNavPress(item) {
        if (item && item.down)
            return
        const selected = sidebar.selectedNavItem
        if (!selected)
            return
        if (sidebar.activeNavItem !== selected) {
            sidebar.activeNavItem = selected
            sidebar.syncNavTarget(true)
        } else if (sidebar.navLiquidActive && (sidebar.navMotionActive || sidebar.navPillPress > 0.001)) {
            sidebar.navMotionActive = true
        }
    }

    function scheduleNavGlassSnapshot() {
        if (!sidebar.navLiquidActive)
            return
        sidebar.navGlassWarmupFrames = 2
    }

    function finishNavGlassWarmup() {
        sidebar.navGlassWarmupFrames = 0
        if (sidebarNavGlassLoader.item && typeof sidebarNavGlassLoader.item.flushSnapshot === "function")
            sidebarNavGlassLoader.item.flushSnapshot()
    }

    onWidthChanged: sidebar.scheduleNavSync(false)
    onHeightChanged: sidebar.scheduleNavSync(false)
    onNavLiquidActiveChanged: {
        if (!sidebar.navLiquidActive)
            sidebar.navGlassWarmupFrames = 0
        sidebar.scheduleNavSync(false)
    }

    Connections {
        target: sidebar.theme
        ignoreUnknownSignals: true
        function onDarkChanged() { sidebar.scheduleNavGlassSnapshot() }
        function onMaterialModeChanged() { sidebar.scheduleNavGlassSnapshot() }
        function onScaleChanged() { sidebar.scheduleNavSync(false) }
    }

    Connections {
        target: sidebar.shell
        ignoreUnknownSignals: true
        function onFontChanged() {
            if (sidebar.navLiquidActive)
                sidebar.scheduleNavGlassSnapshot()
        }
    }

    FrameAnimation {
        id: sidebarNavSpring
        running: sidebar.navLiquidActive && sidebar.navMotionActive
        onTriggered: {
            const pressed = Boolean(sidebar.activeNavItem && sidebar.activeNavItem.down)
            const step = LiquidSpring.stepPillMotion(
                sidebar._navMotion,
                frameTime,
                sidebar.navTargetY,
                pressed || Math.abs(sidebar._animNavY - sidebar.navTargetY) > 1,
                sidebar.navTargetY,
                false,
                1.10,
                1.06
            )
            sidebar._animNavY = step.x
            sidebar.navPillPress = step.press
            sidebar.navPillScaleX = step.scaleY
            sidebar.navPillScaleY = step.scaleX
            if (step.settled) {
                sidebar.navMotionActive = false
                sidebar.scheduleNavGlassSnapshot()
            }
        }
    }

    FrameAnimation {
        id: sidebarNavGlassWarmup
        running: sidebar.navGlassLive && sidebar.navGlassWarmupFrames > 0
        onTriggered: {
            if (!sidebar.navLiquidActive || sidebar.navGlassWarmupFrames <= 0) {
                sidebar.navGlassWarmupFrames = 0
                return
            }
            sidebar.navGlassWarmupFrames -= 1
            if (sidebar.navGlassWarmupFrames === 0)
                sidebar.finishNavGlassWarmup()
        }
    }

    Item {
        id: sidebarNavContent
        anchors.fill: parent

        ColumnLayout {
            anchors.fill: parent
            anchors.leftMargin: sidebar.shell.compact ? 6 : 12
            anchors.rightMargin: sidebar.shell.compact ? 6 : 12
            anchors.topMargin: 15
            anchors.bottomMargin: 12
            spacing: sidebar.shell.compact ? 5 : 8

            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: 32
                Layout.leftMargin: sidebar.shell.compact ? 0 : 5
                spacing: 8
                Item { visible: sidebar.shell.compact; Layout.fillWidth: true }
                Image {
                    Layout.preferredWidth: 28
                    Layout.preferredHeight: 28
                    source: String(sidebar.assets) + "app.png"
                    sourceSize: Qt.size(56, 56)
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                }
                Text {
                    visible: !sidebar.shell.compact
                    text: "VWA"
                    color: sidebar.theme.text
                    font.family: sidebar.theme.uiFont
                    font.pixelSize: 18
                    font.weight: Font.Bold
                }
                Item { Layout.fillWidth: true }
            }

            // Dual-entry Song Hub card: main click opens Song Switcher; files pill opens Song Files tab directly.
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 44

                UiButton {
                    id: songButton
                    objectName: "shellSongButton"
                    anchors.fill: parent
                    theme: sidebar.theme
                    leftAligned: !sidebar.shell.compact
                    glyph: sidebar.shell.compact ? "music_note" : ""
                    leadingGlyph: sidebar.shell.compact ? "" : "music_note"
                    leadingIconSize: 17
                    trailingGlyph: sidebar.shell.compact ? "" : "chevron_down"
                    detail: sidebar.shell.compact ? "" : (sidebar.controller.songs.current.id
                        ? sidebar.shell.t("产物 {0} 项").replace("{0}", sidebar.controller.songs.fileCount)
                        : sidebar.shell.t("从这里开始准备歌曲"))
                    topPadding: 4
                    bottomPadding: 4
                    rightPadding: (!sidebar.shell.compact && sidebar.controller.songs.current.id) ? 30 : 12
                    text: sidebar.controller.songs.current.title || sidebar.shell.t("选择或新建歌曲")
                    helpText: text + "\n" + sidebar.shell.withKey(sidebar.shell.t("搜索歌曲与操作"), "spotlight")
                    onClicked: sidebar.songHubRequested(0)
                }

                // Direct hit-area over the lower "产物 N 项" subtitle line to jump straight to Song Files tab
                MouseArea {
                    id: songFilesHitArea
                    objectName: "shellSongFilesBadge"
                    visible: !sidebar.shell.compact && !!sidebar.controller.songs.current.id
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.leftMargin: 32
                    anchors.rightMargin: 28
                    anchors.bottomMargin: 2
                    height: 18
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    ToolTip.visible: containsMouse
                    ToolTip.delay: 350
                    ToolTip.text: sidebar.shell.withKey(sidebar.shell.t("打开本曲文件"), "artifacts")
                    onClicked: sidebar.songHubRequested(1)

                    UiG2Rect {
                        anchors.fill: parent
                        radius: VwaTheme.radiusSm
                        visible: songFilesHitArea.containsMouse || songFilesHitArea.pressed
                        fillColor: songFilesHitArea.pressed
                            ? Qt.rgba(sidebar.theme.accent.r, sidebar.theme.accent.g, sidebar.theme.accent.b, 0.22)
                            : Qt.rgba(sidebar.theme.accent.r, sidebar.theme.accent.g, sidebar.theme.accent.b, 0.12)
                    }
                }
            }

            NavGroup { group: sidebar.shell.navGroups[0]; Layout.topMargin: sidebar.shell.compact ? 2 : 10 }
            UiDivider { theme: sidebar.theme; Layout.fillWidth: true }
            NavGroup { group: sidebar.shell.navGroups[1] }
            Item { Layout.fillHeight: true; Layout.minimumHeight: 8 }
            UiDivider { theme: sidebar.theme; Layout.fillWidth: true }
            NavGroup { group: sidebar.shell.navGroups[2] }

            // Seasonal 2026 Creative Recap keepsake entry (visible only 2026-12-31 .. 2027-01-10)
            UiButton {
                id: sidebarYearRecapButton
                objectName: "shellYearRecapButton"
                visible: !!sidebar.controller.yearRecapBannerVisible
                Layout.fillWidth: true
                Layout.topMargin: 2
                implicitHeight: sidebar.shell.compact ? 32 : 34
                theme: sidebar.theme
                quiet: true
                leftAligned: !sidebar.shell.compact
                glyph: sidebar.shell.compact ? "sparkles" : ""
                leadingGlyph: sidebar.shell.compact ? "" : "sparkles"
                leftPadding: sidebar.shell.compact ? 0 : 10
                rightPadding: sidebar.shell.compact ? 0 : 10
                font.pixelSize: 12
                text: sidebar.shell.t("2026 创作小记")
                helpText: sidebar.shell.t("回顾 2026 年在 VWA 的本机创作足迹（仅本机统计，不上传数据）")
                onClicked: sidebar.controller.openYearRecap()
                UiG2Rect {
                    visible: sidebar.theme.glassEnabled
                    z: -1
                    anchors.fill: parent
                    radius: sidebar.theme.radiusMd
                    fillColor: sidebar.theme.dark
                        ? Qt.rgba(0.96, 0.78, 0.48, 0.085)
                        : Qt.rgba(0.86, 0.58, 0.18, 0.075)
                    borderWidth: 1
                    borderColor: sidebar.theme.dark
                        ? Qt.rgba(0.98, 0.84, 0.58, 0.24)
                        : Qt.rgba(0.82, 0.54, 0.14, 0.22)
                }
            }

            // Permanent one-click online feedback entry (highlights on active error)
            UiButton {
                id: sidebarFeedbackButton
                objectName: "shellFeedbackButton"
                Layout.fillWidth: true
                Layout.topMargin: 2
                implicitHeight: sidebar.shell.compact ? 32 : 34
                theme: sidebar.theme
                quiet: !sidebar.shell.issue.id && !(sidebar.controller.shellFeedbackUnread > 0)
                warning: !!sidebar.shell.issue.id
                primary: !sidebar.shell.issue.id && sidebar.controller.shellFeedbackUnread > 0
                leftAligned: !sidebar.shell.compact
                glyph: sidebar.shell.compact ? "feedback" : ""
                leadingGlyph: sidebar.shell.compact ? "" : "feedback"
                trailingGlyph: ""
                leftPadding: sidebar.shell.compact ? 0 : 10
                rightPadding: sidebar.shell.compact ? 0 : 10
                font.pixelSize: 12
                text: sidebar.shell.compact ? sidebar.shell.t("在线反馈")
                    : (sidebar.shell.issue.id
                        ? sidebar.shell.t("反馈当前异常")
                        : (sidebar.controller.shellFeedbackUnread > 0
                            ? sidebar.shell.t("反馈有新动态 ({0})").replace("{0}", String(sidebar.controller.shellFeedbackUnread))
                            : sidebar.shell.t("在线反馈与建议")))
                helpText: sidebar.shell.t("在应用内直接提交反馈与脱敏诊断包，或查看历史工单的处理进度与回复")
                onClicked: {
                    if (sidebar.shell.issue.id) sidebar.controller.support.openFailureFeedbackDialog("app_error_bar")
                    else if (sidebar.controller.shellFeedbackUnread > 0) sidebar.controller.support.feedback.openMyFeedbackSection()
                    else sidebar.controller.support.openFeedbackDialog("bug", "", "app_settings")
                }
            }

            // Compact frosted sidebar footer: accelerator pill + theme toggle + sidebar collapse
            UiG2Rect {
                id: sidebarFooter
                objectName: "shellSidebarFooter"
                Layout.fillWidth: true
                Layout.topMargin: 4
                implicitHeight: sidebar.shell.compact ? 68 : 34
                radius: sidebar.shell.compact ? sidebar.theme.radiusMd : height / 2
                fillColor: sidebar.theme.glassPill
                borderWidth: 1
                borderColor: sidebar.theme.glassBorderSubtle
                Rectangle {
                    visible: sidebar.theme.glassEnabled
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.leftMargin: Math.min(parent.radius, parent.width / 3)
                    anchors.rightMargin: Math.min(parent.radius, parent.width / 3)
                    anchors.topMargin: 1
                    height: 1; color: sidebar.theme.glassSpecular
                }
                RowLayout {
                    visible: !sidebar.shell.compact
                    anchors.fill: parent
                    anchors.leftMargin: 4; anchors.rightMargin: 4
                    spacing: 2
                    UiButton {
                        objectName: "shellAcceleratorPill"
                        theme: sidebar.theme
                        quiet: true
                        leftAligned: true
                        Layout.fillWidth: true
                        implicitHeight: 26
                        leftPadding: 6; rightPadding: 6; topPadding: 0; bottomPadding: 0
                        font.pixelSize: 11
                        text: sidebar.shell.status.acceleratorBadge || (sidebar.shell.status.accelerator === "NVIDIA CUDA" ? "CUDA" : "CPU")
                        helpText: sidebar.shell.t("当前计算引擎：{0}（点击打开硬件设置）").replace(
                            "{0}",
                            (sidebar.shell.status.accelerator || "CPU")
                            + (sidebar.shell.status.acceleratorGpu && sidebar.shell.status.acceleratorGpuName
                               ? " · " + sidebar.shell.status.acceleratorGpuName : "")
                        )
                        onClicked: sidebar.controller.openSettingsTab("hardware")
                        UiStatusDot {
                            theme: sidebar.theme
                            state: sidebar.shell.status.acceleratorGpu ? "ready" : "idle"
                            size: 6
                            anchors.right: parent.right; anchors.rightMargin: 6
                            anchors.verticalCenter: parent.verticalCenter
                        }
                    }
                    UiButton {
                        objectName: "shellHelpButton"
                        theme: sidebar.theme
                        quiet: true
                        glyph: "help_circle"
                        padding: 0
                        implicitWidth: 26; implicitHeight: 26
                        text: sidebar.shell.t("使用指南")
                        helpText: sidebar.shell.t("打开快速上手指南")
                        onClicked: sidebar.shell.openUserManual()
                    }
                    UiButton {
                        objectName: "shellThemeToggleButton"
                        theme: sidebar.theme
                        quiet: true
                        glyph: sidebar.theme.dark ? "sun" : "moon"
                        padding: 0
                        implicitWidth: 26; implicitHeight: 26
                        text: sidebar.theme.dark ? sidebar.shell.t("切换为浅色") : sidebar.shell.t("切换为深色")
                        onClicked: sidebar.controller.support.setSetting("theme", sidebar.theme.dark ? "light" : "dark")
                    }
                    UiButton {
                        objectName: "shellSidebarCollapseButton"
                        theme: sidebar.theme
                        quiet: true
                        glyph: "panel_left"
                        padding: 0
                        implicitWidth: 26; implicitHeight: 26
                        text: sidebar.shell.t("折叠侧边栏")
                        helpText: sidebar.shell.withKey(sidebar.shell.t("折叠或展开侧边栏"), "sidebar_toggle")
                        onClicked: sidebar.shell.toggleSidebar()
                    }
                }
                ColumnLayout {
                    visible: sidebar.shell.compact
                    anchors.fill: parent
                    anchors.margins: 4
                    spacing: 4
                    UiButton {
                        objectName: "shellThemeToggleCompactButton"
                        theme: sidebar.theme
                        quiet: true
                        Layout.fillWidth: true
                        glyph: sidebar.theme.dark ? "sun" : "moon"
                        padding: 0
                        implicitHeight: 28
                        text: sidebar.theme.dark ? sidebar.shell.t("切换为浅色") : sidebar.shell.t("切换为深色")
                        onClicked: sidebar.controller.support.setSetting("theme", sidebar.theme.dark ? "light" : "dark")
                    }
                    UiButton {
                        objectName: "shellSidebarExpandButton"
                        theme: sidebar.theme
                        quiet: true
                        Layout.fillWidth: true
                        glyph: "panel_left"
                        padding: 0
                        implicitHeight: 28
                        text: sidebar.shell.t("展开侧边栏")
                        helpText: sidebar.shell.withKey(sidebar.shell.t("折叠或展开侧边栏"), "sidebar_toggle")
                        onClicked: sidebar.shell.toggleSidebar()
                    }
                }
            }
        }
    }

    // Real-time Liquid Glass lens overlay for the active navigation item.
    // Stays mounted with zero idle live capture so rest keeps a crisp translucent
    // glass capsule (uStaticGlass = 0.42) and press/slide surges instantaneously to full
    // optical refraction + dispersion without cold FBO mount flicker.
    Loader {
        id: sidebarNavGlassLoader
        objectName: "sidebarNavLiquidGlassLoader"
        active: sidebar.navLiquidActive
        anchors.fill: parent
        z: 5
        onLoaded: {
            sidebar.scheduleNavGlassSnapshot()
            Qt.callLater(function() {
                if (sidebar.navLiquidActive)
                    sidebar.scheduleNavGlassSnapshot()
            })
        }
        sourceComponent: Item {
            id: navGlassOverlay
            anchors.fill: parent
            readonly property real dpr: (Screen.devicePixelRatio > 0 && isFinite(Screen.devicePixelRatio))
                ? Math.max(1.0, Screen.devicePixelRatio) : 1.0

            function flushSnapshot() {
                Qt.callLater(function() {
                    if (navGlassSource && sidebar.navLiquidActive)
                        navGlassSource.scheduleUpdate()
                })
            }

            ShaderEffectSource {
                id: navGlassSource
                objectName: "sidebarNavLiquidGlassSource"
                sourceItem: sidebarNavContent
                textureSize: Qt.size(
                    Math.max(1, Math.ceil(sidebar.width * navGlassOverlay.dpr)),
                    Math.max(1, Math.ceil(sidebar.height * navGlassOverlay.dpr))
                )
                hideSource: false
                smooth: true
                mipmap: false
                live: sidebar.navGlassLive
            }

            ShaderEffect {
                id: navGlassPill
                objectName: "sidebarNavLiquidGlassShader"
                anchors.fill: parent
                blending: true
                fragmentShader: Qt.resolvedUrl("core/liquid_glass_pill.frag.qsb")

                readonly property var source: navGlassSource
                readonly property size uSize: Qt.size(width, height)
                readonly property point uPillCenter: Qt.point(
                    sidebar.navTargetX + sidebar.navTargetW * 0.5,
                    sidebar.navPillY + sidebar.navTargetH * 0.5
                )
                readonly property size uPillHalf: Qt.size(
                    Math.max(8.0, sidebar.navTargetW * 0.5),
                    Math.max(8.0, sidebar.navTargetH * 0.5)
                )
                readonly property point uPillScale: Qt.point(sidebar.navPillScaleX, sidebar.navPillScaleY)
                readonly property real uRadius: sidebar.theme.radiusMd
                readonly property real uStaticGlass: 0.55
                readonly property real uPress: sidebar.navPillPress
                readonly property real uLensH: sidebar.theme.glassLensHeight * 1.05
                readonly property real uLensA: sidebar.theme.glassLensAmplitude * 1.05
                readonly property real uChroma: sidebar.theme.glassChromaStrength * 1.05
                readonly property real uHighlightAlpha: sidebar.theme.glassRimStrength * (sidebar.theme.dark ? 0.96 : 0.90)
                readonly property real uDark: sidebar.theme.dark ? 1.0 : 0.0
                readonly property point uLight: sidebar.theme.glassLightDir
                readonly property color uTint: sidebar.theme.dark
                    ? (sidebar.theme.prismFrost
                        ? Qt.rgba(0.42, 0.54, 0.86, sidebar.theme.richGlass ? 0.28 : 0.22)
                        : Qt.rgba(0.46, 0.40, 0.82, sidebar.theme.richGlass ? 0.30 : 0.24))
                    : Qt.rgba(1.0, 1.0, 1.0, sidebar.theme.richGlass ? 0.72 : 0.80)
                readonly property color uAccentTint: Qt.rgba(
                    sidebar.theme.accent.r, sidebar.theme.accent.g, sidebar.theme.accent.b,
                    sidebar.theme.dark ? 0.28 : 0.22
                )
                readonly property color uBackdrop: sidebar.theme.sidebar
            }
        }
    }

    component NavGroup: ColumnLayout {
        required property var group
        Layout.fillWidth: true
        spacing: 2
        Text {
            visible: !sidebar.shell.compact
            Layout.leftMargin: 8
            text: parent.group.label
            color: sidebar.theme.muted
            opacity: sidebar.theme.dark ? 0.78 : 0.94
            font.family: sidebar.theme.uiFont
            font.pixelSize: 11
            font.weight: Font.DemiBold
        }
        Repeater {
            model: parent.group.pages
            delegate: UiButton {
                id: nav
                required property var modelData
                readonly property var activity: {
                    const item = sidebar.shell.pipeline.find(step => step.route === modelData.route)
                    return item ? sidebar.shell.operationFor(item.stage) : ({})
                }
                readonly property bool playing: modelData.route === "audio_mixdown" && sidebar.shell.status.mixPlaying
                    || modelData.route === "chorus" && sidebar.shell.status.chorusPlaying
                readonly property int reviewCount: modelData.route === "chorus" ? sidebar.shell.status.chorusReviews : 0
                objectName: modelData.icon
                theme: sidebar.theme
                quiet: true
                borderlessSelected: true
                liquidSelected: sidebar.navLiquidActive
                leftAligned: !sidebar.shell.compact
                navIndicator: true
                stackedIcon: sidebar.shell.compact
                leadingGlyph: modelData.icon
                leadingIconSize: sidebar.shell.compact ? 19 : 18
                fixedLeadingSize: true
                text: sidebar.shell.compact ? modelData.short : modelData.label
                Accessible.name: modelData.label
                helpText: sidebar.shell.withKey(Accessible.name, ({audio_mixdown:"nav_mixdown", video_mixdown:"nav_delivery"})[modelData.route]
                                        || "nav_" + modelData.route)
                selected: sidebar.shell.sameSection(sidebar.shell.activeWorkPage, modelData.route)
                onSelectedChanged: {
                    if (selected)
                        sidebar.noteNavSelected(nav, true)
                }
                onYChanged: {
                    if (selected) sidebar.scheduleNavSync(false)
                }
                onTextChanged: {
                    if (selected && sidebar.navLiquidActive) sidebar.scheduleNavGlassSnapshot()
                }
                onPlayingChanged: if (selected && sidebar.navLiquidActive) sidebar.scheduleNavGlassSnapshot()
                onReviewCountChanged: if (selected && sidebar.navLiquidActive) sidebar.scheduleNavGlassSnapshot()
                onActivityChanged: if (selected && sidebar.navLiquidActive) sidebar.scheduleNavGlassSnapshot()
                onDownChanged: {
                    if (down) {
                        sidebar.noteNavPressed(nav)
                    } else {
                        Qt.callLater(function() { sidebar.releaseNavPress(nav) })
                    }
                }
                Component.onCompleted: {
                    if (selected)
                        sidebar.noteNavSelected(nav, false)
                }
                Layout.fillWidth: true
                Layout.preferredHeight: 38
                font.pixelSize: 14
                leftPadding: sidebar.shell.compact ? 2 : 11
                rightPadding: sidebar.shell.compact ? 2 : reviewCount > 0 ? 37 : 18
                topPadding: 0
                bottomPadding: 0
                onClicked: sidebar.shell.go(modelData.route)

                UiStatusDot {
                    visible: !!nav.activity.id || nav.playing
                        || (modelData.route === "updates" && (sidebar.shell.status.updateReadyInSession || sidebar.shell.status.silentDownloading))
                    theme: sidebar.theme
                    state: (nav.playing || (modelData.route === "updates" && sidebar.shell.status.updateReadyInSession)) ? "ready" : "running"
                    anchors.right: parent.right
                    anchors.rightMargin: sidebar.shell.compact ? 3 : 7
                    y: sidebar.shell.compact ? 3 : (parent.height - height) / 2
                }
                UiBadge {
                    visible: !sidebar.shell.compact && !nav.activity.id && !nav.playing && nav.reviewCount > 0
                    theme: sidebar.theme
                    ink: sidebar.theme.warning
                    text: String(nav.reviewCount)
                    anchors.right: parent.right
                    anchors.rightMargin: 6
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
        }
    }
}
