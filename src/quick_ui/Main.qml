import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Shapes
import QtQuick.Window
import VwaTheme
import "core"
import "core/liquidGlassSpring.js" as LiquidSpring

ApplicationWindow {
    id: window
    objectName: "quickWorkspace"
    required property QtObject controller
    required property url assets
    required property int initialWidth
    required property int initialHeight
    required property real initialScale
    required property bool initialReducedMotion
    required property bool systemDark
    required property bool showWindow
    property bool waitForPage: false
    property bool maximizeOnReveal: false
    function revealWorkspace() {
        if (!waitForPage) return
        waitForPage = false
        if (maximizeOnReveal) showMaximized()
        showWindow = true
    }
    Timer {
        interval: 6000
        running: window.waitForPage
        onTriggered: window.revealWorkspace()
    }
    property bool hardwareEffects: true
    readonly property QtObject theme: VwaTheme
    readonly property var tokens: VwaTheme
    readonly property bool isMaximized: window.visibility === Window.Maximized
    function toggleMaximized() {
        if (window.isMaximized) window.showNormal()
        else window.showMaximized()
    }
    readonly property var preferences: controller.shellAppearance
    property bool userCompact: false
    property bool focusMode: false
    property bool drawerBeforeFocus: false
    property real userDrawerWidth: 310
    property bool resizingDrawer: false
    property var bgPlayback: ({active: false, kind: "", title: "", positionSec: 0, durationSec: 0, fraction: 0})
    readonly property bool compact: width < 1110 || userCompact || focusMode
    readonly property bool useArtwork: preferences.material !== "solid"
    function toggleSidebar() {
        if (focusMode) {
            focusMode = false
            userCompact = false
        } else {
            userCompact = !userCompact
        }
    }
    function toggleFocusMode() {
        if (!focusMode) {
            drawerBeforeFocus = drawerRequested
            drawerRequested = false
            focusMode = true
        } else {
            focusMode = false
            if (drawerBeforeFocus) drawerRequested = true
        }
    }
    function formatClock(seconds) {
        const s = Math.max(0, Math.floor(Number(seconds) || 0))
        return String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0")
    }
    readonly property bool showChorus: preferences.show_chorus_workspace !== false
    readonly property bool hiddenChorusActive: !showChorus && controller.route === "chorus"
    onHiddenChorusActiveChanged: if (hiddenChorusActive) Qt.callLater(() => {
        if (window.hiddenChorusActive) window.controller.navigate("processing")
    })
    readonly property var pipeline: [
        {stage: "preparation", route: "processing", label: window.t("分离/扒谱")},
        {stage: "tuning", route: "tuning", label: window.t("校对")},
        {stage: "chorus", route: "chorus", label: window.t("修音")},
        {stage: "mixdown", route: "audio_mixdown", label: window.t("混音")},
        {stage: "delivery", route: "video_mixdown", label: window.t("导出")}
    ].filter(step => window.showChorus || step.route !== "chorus")
    readonly property var navGroups: [
        {label: window.t("前期与人声"), pages: [
            {route: "processing", label: window.t("分离与扒谱"), short: window.t("扒谱"), icon: "nav_processing"},
            {route: "tuning", label: window.t("校对与快速调教"), short: window.t("校对"), icon: "nav_tuning"},
            {route: "chorus", label: window.t("真人人声修音"), short: window.t("修音"), icon: "nav_chorus"}
        ].filter(item => window.showChorus || item.route !== "chorus")},
        {label: window.t("混音与导出"), pages: [
            {route: "audio_mixdown", label: window.t("混音"), short: window.t("混音"), icon: "nav_mixdown"},
            {route: "video_mixdown", label: window.t("导出视频"), short: window.t("导出"), icon: "nav_publishing"}
        ]},
        {label: window.t("工具与系统"), pages: [
            {route: "project_convert", label: window.t("格式互转"), short: window.t("互转"), icon: "nav_convert"},
            {route: "results", label: window.t("历史工程"), short: window.t("历史"), icon: "nav_results"},
            {route: "updates", label: window.t("设置"), short: window.t("设置"), icon: "nav_settings"}
        ]}
    ]
    property string workPage: controller.isStageTool(controller.route) ? "processing" : controller.route
    readonly property string stageTool: controller.isStageTool(controller.route) ? controller.route : ""
    // Local, optimistic navigation state. `requestedRoute` follows the user's last
    // click in the same input frame; `controller.navigate` is committed on the next
    // event-loop turn so rapid clicks coalesce to the last route.
    property string requestedRoute: ""
    readonly property string pendingRoute: window.navCommitQueued ? window.navQueuedRoute : ""
    readonly property string targetRoute: window.requestedRoute !== ""
        ? window.requestedRoute
        : (window.stageTool || (window.workPage === "publishing" ? "video_mixdown" : window.workPage))
    readonly property string activeWorkPage: {
        const route = window.requestedRoute !== "" ? window.requestedRoute : window.workPage
        // Stage tools (e.g. components) overlay the page the user came from;
        // keep its sidebar entry highlighted immediately instead of flashing processing.
        if (window.controller.isStageTool(route))
            return window.workPage === "publishing" ? "video_mixdown" : window.workPage
        return route === "publishing" ? "video_mixdown" : route
    }
    property int navRequestId: 0
    property int navQueuedId: 0
    property string navQueuedRoute: ""
    property bool navCommitQueued: false
    property bool navCalling: false
    property bool navSignalDuringCall: false
    property var pageReadyActions: []
    readonly property bool drawerDocked: drawerRequested && !stageTool
    property bool drawerRequested: false
    property bool closingAfterTask: false
    property bool discardChorusOnExit: false
    property bool allowClose: false
    property bool closingAnimRunning: false
    readonly property QtObject keyboard: controller.ux
    readonly property var standardShortcutKeys: keyboard.shortcutKeys
    readonly property var mixNavigationKeys: keyboard.mixNavigationKeys
    readonly property bool mixNavigation: controller.route === "audio_mixdown"
    readonly property var spotlightHelpActions: [
        {label: t("打开使用指南"), icon: "help_circle", run: () => window.openUserManual()},
        {label: t("查看快捷键"), icon: "help_circle", key: keyLabel("help"), run: () => window.showShortcutSheet(false)},
        {label: t("打开快速引导"), icon: "nav_processing", run: () => controller.showQuickGuide()}
    ]
    function openUserManual() {
        if (userManualLoader.item) userManualLoader.item.open()
        else userManualLoader.active = true
    }
    function showShortcutSheet(toggle) {
        if (!shortcutSheet.active) shortcutSheet.active = true
        else if (shortcutSheet.item) {
            if (toggle && shortcutSheet.item.visible) shortcutSheet.item.close()
            else shortcutSheet.item.open()
        }
    }
    function shortcutKeys(action) {
        const mixKeys = mixNavigationKeys[action]
        return mixKeys !== undefined && mixNavigation ? mixKeys : standardShortcutKeys[action] ?? []
    }
    function keyLabel(action) { return shortcutKeys(action).join(" / ") }
    function withKey(text, action) {
        const keys = keyLabel(action)
        return keys ? text + " (" + keys + ")" : text
    }
    property string focusedStage: ""
    readonly property var activities: controller.activeOperations
    readonly property var status: controller.shellStatus
    readonly property var componentDownload: activities.find(row => row.kind === "component"
        && row.action !== "verify") || ({})
    readonly property bool mixAway: status.mixPlaying && !status.mixLoading && controller.route !== "audio_mixdown"
    readonly property bool chorusAway: status.chorusPlaying && controller.route !== "chorus"
    readonly property var foregroundOperation: {
        const cancellable = activities.filter(row => row.canCancel)
        const candidates = cancellable.length ? cancellable : activities
        return candidates.find(row => sameSection(row.route, controller.route)) || candidates[0] || ({})
    }
    readonly property bool previewLoading: status.mixLoading
    readonly property bool previewAway: previewLoading && controller.route !== "audio_mixdown"
    readonly property bool transportPage: !stageTool && (["chorus", "audio_mixdown"].includes(workPage)
        || (workPage === "processing" && !controller.preparationBusy))
    readonly property string shellNotice: issue.id ? "" : controller.notice
    readonly property int operationCount: activities.length + (previewLoading ? 1 : 0)
    property double previewStartedAt: 0
    property int previewElapsed: 0
    onPreviewLoadingChanged: {
        previewStartedAt = previewLoading ? Date.now() : 0
        previewElapsed = 0
    }
    function elapsedText(seconds) {
        const minutes = Math.floor(seconds / 60)
        return t("已用时 {0}").replace("{0}", String(minutes).padStart(2, "0")
            + ":" + String(seconds % 60).padStart(2, "0"))
    }
    function diagnosticsLabel() {
        return operationCount > 1 ? t("{0} 项操作").replace("{0}", operationCount) : t("本机诊断")
    }
    readonly property bool componentBusy: !!componentDownload.id
    readonly property string componentState: componentBusy ? "running"
        : status.catalogError || (status.missingRequired && status.catalogLoaded) ? "error"
        : status.optionalMissing ? "warning" : status.catalogLoaded ? "ready" : "idle"
    readonly property var issue: controller.latestOperationIssue

    width: initialWidth
    height: initialHeight
    minimumWidth: 960
    minimumHeight: 640
    flags: Qt.Window | Qt.FramelessWindowHint | Qt.WindowMinimizeButtonHint | Qt.WindowMaximizeButtonHint | Qt.WindowSystemMenuHint
    visible: showWindow
    title: "VWA"
    font.family: theme.uiFont
    font.pixelSize: theme.fontBody
    color: theme.bgBase
    Binding { target: VwaTheme; property: "showArtwork"; value: window.useArtwork }
    Binding { target: VwaTheme; property: "materialMode"; value: String(window.preferences.material || "auto") }
    Binding { target: VwaTheme; property: "hardwareEffects"; value: window.hardwareEffects }
    Binding { target: VwaTheme; property: "translator"; value: window.controller }
    Binding {
        target: VwaTheme; property: "dark"
        value: window.preferences.theme === "dark"
            || (window.preferences.theme === "system" && window.systemDark)
    }
    Binding {
        target: VwaTheme; property: "scale"
        value: window.initialScale || (window.preferences.ui_scale || 100) / 100
    }
    Binding {
        target: VwaTheme; property: "reduceMotion"
        value: window.initialReducedMotion || !!window.preferences.reduce_motion
    }
    palette.window: VwaTheme.bgSurface
    palette.windowText: VwaTheme.text
    palette.base: VwaTheme.bgBase
    palette.alternateBase: VwaTheme.bgRaised
    palette.text: VwaTheme.text
    palette.button: VwaTheme.bgRaised
    palette.buttonText: VwaTheme.text
    palette.brightText: VwaTheme.text
    palette.highlight: VwaTheme.selected
    palette.highlightedText: VwaTheme.text
    palette.placeholderText: VwaTheme.muted
    palette.mid: VwaTheme.line
    palette.toolTipBase: VwaTheme.bgRaised
    palette.toolTipText: VwaTheme.text
    palette.link: VwaTheme.accent
    palette.linkVisited: VwaTheme.accent

    function t(label) { return controller.text(label) }
    function sameSection(a, b) {
        if (a === "publishing") a = "video_mixdown"
        if (b === "publishing") b = "video_mixdown"
        return a === b
    }
    function normalizeRoute(route) {
        const value = String(route || "")
        if (value === "tuning_workshop") return "tuning"
        if (value === "publishing") return "video_mixdown"
        return value
    }
    function go(route) {
        songPopover.close()
        spotlight.close()
        stagePeekPopover.close()
        if (!route)
            return
        VwaTheme.closePageModalsRequested()
        const raw = String(route)
        window.navRequestId += 1
        window.requestedRoute = window.normalizeRoute(raw)
        window.navQueuedId = window.navRequestId
        window.navQueuedRoute = raw
        // Coalesce rapid clicks: a single deferred commit always uses the last click.
        if (!window.navCommitQueued) {
            window.navCommitQueued = true
            Qt.callLater(function() { window.commitNavigation() })
        }
    }
    function commitNavigation() {
        if (!window.navCommitQueued)
            return
        window.navCommitQueued = false
        const raw = window.navQueuedRoute
        const seq = window.navQueuedId
        window.navQueuedRoute = ""
        if (!raw)
            return
        window.navCalling = true
        window.navSignalDuringCall = false
        try {
            window.controller.navigate(raw)
        } finally {
            window.navCalling = false
        }
        // If the controller rejected or normalized the route without emitting,
        // fall back to the backend route after the event loop has settled.
        if (window.navRequestId === seq && !window.navSignalDuringCall) {
            Qt.callLater(function() {
                if (window.navCommitQueued || window.navRequestId !== seq)
                    return
                window.reconcileNavigation()
            })
        }
    }
    function reconcileNavigation() {
        // A newer local click waiting for the next event-loop turn always wins;
        // otherwise follow backend truth (including direct state.navigate + emit).
        if (window.navCommitQueued)
            return
        const route = window.normalizeRoute(window.controller.route)
        if (window.requestedRoute !== route)
            window.requestedRoute = route
    }
    function afterPageReady(route, action) {
        if (typeof action !== "function")
            return
        const loader = pages.loaderFor(route)
        if (loader && loader.selected && loader.item && loader.status === Loader.Ready) {
            action()
            return
        }
        window.pageReadyActions = window.pageReadyActions.concat([{ route: route, action: action }])
    }
    function flushPageReadyActions(route) {
        if (!window.pageReadyActions.length)
            return
        const pending = []
        for (const entry of window.pageReadyActions) {
            if (entry.route === route) entry.action()
            else pending.push(entry)
        }
        window.pageReadyActions = pending
    }
    function setTool(route) {
        if (stageTool === route)
            controller.navigate(workPage)
        else
            controller.openStageTool(route, workPage)
    }
    function operationFor(stage) {
        return activities.find(row => {
            const route = row.route || ""
            if (stage === "preparation") return row.kind === "preparation"
            if (stage === "tuning") return route === "tuning"
            if (stage === "chorus") return route === "chorus"
            if (stage === "mixdown") return route === "audio_mixdown"
            return route === "video_mixdown" || route === "publishing"
        }) || ({})
    }
    function pipelineFiles(stage) {
        const group = controller.songs.files.find(row => row.stage === stage)
        return group ? group.files.slice(0, 3).map(file => file.name).join("\n") : ""
    }
    function openProgress(operation) {
        if (operation.route === "components") {
            if (stageTool !== "components") setTool("components")
        } else if (operation.route) {
            go(operation.route)
        }
    }
    function focusArtifacts(stage) {
        if (stageTool)
            controller.navigate(workPage)
        if (drawerRequested && focusedStage === stage) {
            drawerRequested = false
            focusedStage = ""
        } else {
            focusedStage = stage
            drawerRequested = true
        }
    }
    function toggleArtifacts() {
        focusedStage = ""
        drawerRequested = !drawerRequested
    }
    function modelSummary() {
        if (componentBusy)
            return t("正在下载模型") + (componentDownload.total
                ? " · " + Math.round(componentDownload.fraction * 100) + "%" : "")
                + (componentDownload.remaining ? " · " + componentDownload.remaining : "")
        if (componentState === "error") return t("请检查模型与组件。")
        if (componentState === "warning") return t("核心模型已就绪，部分可选模型未安装。")
        if (componentState === "ready") return t("核心模型已就绪") + " · " + status.accelerator
        return t("查看模型与组件")
    }
    // Controller-driven navigation can bypass go().
    readonly property string currentRoute: controller.route
    onCurrentRouteChanged: VwaTheme.closePageModalsRequested()
    Connections {
        target: window.controller
        function onNavigationChanged() {
            const route = window.controller.route
            if (!window.controller.isStageTool(route))
                window.workPage = route
            if (window.navCalling)
                window.navSignalDuringCall = true
            window.reconcileNavigation()
        }
    }

    Shortcut {
        sequences: window.standardShortcutKeys.spotlight
        context: Qt.ApplicationShortcut
        enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording
        onActivated: {
            if (spotlight.item && spotlight.item.visible) spotlight.close()
            else {
                songPopover.close()
                spotlight.open()
            }
        }
    }
    Shortcut {
        sequence: "Ctrl+Shift+S"
        context: Qt.ApplicationShortcut
        enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording
        onActivated: window.controller.saveAllAndFlush()
    }
    Shortcut {
        sequences: window.standardShortcutKeys.artifacts
        enabled: !VwaTheme.hasActiveModal && !window.stageTool && !window.keyboard.shortcutRecording
        onActivated: window.toggleArtifacts()
    }
    Shortcut {
        sequences: window.standardShortcutKeys.sidebar_toggle
        context: Qt.ApplicationShortcut
        enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording
        onActivated: window.toggleSidebar()
    }
    Shortcut {
        sequences: window.standardShortcutKeys.focus_mode
        context: Qt.ApplicationShortcut
        enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording
        onActivated: window.toggleFocusMode()
    }
    Shortcut {
        sequence: "Esc"
        enabled: !VwaTheme.hasActiveModal && !!window.stageTool && !(songPopover.item && songPopover.item.visible)
            && !exitDialog.visible && !chorusExitDialog.visible && !(spotlight.item && spotlight.item.visible)
        onActivated: window.controller.navigate(window.workPage)
    }
    Shortcut { sequences: window.shortcutKeys("nav_processing"); enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording; onActivated: window.go("processing") }
    Shortcut { sequences: window.shortcutKeys("nav_tuning"); enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording; onActivated: window.go("tuning") }
    Shortcut { sequences: window.shortcutKeys("nav_chorus"); enabled: !VwaTheme.hasActiveModal && window.showChorus && !window.keyboard.shortcutRecording; onActivated: window.go("chorus") }
    Shortcut { sequences: window.shortcutKeys("nav_mixdown"); enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording; onActivated: window.go("audio_mixdown") }
    Shortcut { sequences: window.standardShortcutKeys.nav_delivery; enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording; onActivated: window.go("video_mixdown") }

    Shortcut {
        sequences: window.standardShortcutKeys.help
        enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording
        onActivated: window.showShortcutSheet(true)
    }

    // Restrained dual-glow radial atmospheric light field behind frosted & liquid glass chrome
    Item {
        id: ambientBackdrop
        anchors.fill: parent
        visible: theme.glassEnabled
        Shape {
            anchors.fill: parent
            ShapePath {
                strokeColor: "transparent"
                strokeWidth: 0
                fillGradient: RadialGradient {
                    centerX: ambientBackdrop.width * 0.22
                    centerY: ambientBackdrop.height * 0.04
                    focalX: centerX
                    focalY: centerY
                    centerRadius: Math.max(480, ambientBackdrop.width * 0.58)
                    GradientStop {
                        position: 0.0
                        color: theme.dark
                            ? Qt.rgba(0.47, 0.34, 0.94, theme.richGlass ? 0.30 : 0.19)
                            : Qt.rgba(0.46, 0.36, 0.94, theme.richGlass ? 0.21 : 0.125)
                    }
                    GradientStop {
                        position: 0.50
                        color: theme.dark
                            ? Qt.rgba(0.33, 0.26, 0.76, theme.richGlass ? 0.11 : 0.06)
                            : Qt.rgba(0.38, 0.32, 0.86, theme.richGlass ? 0.075 : 0.04)
                    }
                    GradientStop { position: 1.0; color: "transparent" }
                }
                startX: 0; startY: 0
                PathLine { x: ambientBackdrop.width; y: 0 }
                PathLine { x: ambientBackdrop.width; y: ambientBackdrop.height }
                PathLine { x: 0; y: ambientBackdrop.height }
                PathLine { x: 0; y: 0 }
            }
            ShapePath {
                strokeColor: "transparent"
                strokeWidth: 0
                fillGradient: RadialGradient {
                    centerX: ambientBackdrop.width * 0.84
                    centerY: ambientBackdrop.height * 0.08
                    focalX: centerX
                    focalY: centerY
                    centerRadius: Math.max(420, ambientBackdrop.width * 0.50)
                    GradientStop {
                        position: 0.0
                        color: theme.dark
                            ? Qt.rgba(0.20, 0.58, 0.94, theme.richGlass ? 0.26 : 0.16)
                            : Qt.rgba(0.22, 0.60, 0.96, theme.richGlass ? 0.175 : 0.105)
                    }
                    GradientStop {
                        position: 0.54
                        color: theme.dark
                            ? Qt.rgba(0.18, 0.44, 0.82, theme.richGlass ? 0.085 : 0.045)
                            : Qt.rgba(0.22, 0.52, 0.90, theme.richGlass ? 0.06 : 0.032)
                    }
                    GradientStop { position: 1.0; color: "transparent" }
                }
                startX: 0; startY: 0
                PathLine { x: ambientBackdrop.width; y: 0 }
                PathLine { x: ambientBackdrop.width; y: ambientBackdrop.height }
                PathLine { x: 0; y: ambientBackdrop.height }
                PathLine { x: 0; y: 0 }
            }
            ShapePath {
                strokeColor: "transparent"
                strokeWidth: 0
                fillGradient: RadialGradient {
                    centerX: ambientBackdrop.width * 0.62
                    centerY: ambientBackdrop.height * 0.96
                    focalX: centerX
                    focalY: centerY
                    centerRadius: Math.max(380, ambientBackdrop.width * 0.44)
                    GradientStop {
                        position: 0.0
                        color: theme.dark
                            ? Qt.rgba(0.42, 0.30, 0.88, theme.richGlass ? 0.17 : 0.085)
                            : Qt.rgba(0.46, 0.36, 0.92, theme.richGlass ? 0.115 : 0.055)
                    }
                    GradientStop { position: 1.0; color: "transparent" }
                }
                startX: 0; startY: 0
                PathLine { x: ambientBackdrop.width; y: 0 }
                PathLine { x: ambientBackdrop.width; y: ambientBackdrop.height }
                PathLine { x: 0; y: ambientBackdrop.height }
                PathLine { x: 0; y: 0 }
            }
        }
    }

    Image {
        objectName: "shellArtwork"
        anchors.fill: parent
        source: theme.richGlass ? String(window.assets) + "moonlight-background.png" : ""
        asynchronous: true
        fillMode: Image.PreserveAspectCrop
        opacity: theme.dark ? .10 : .055
    }

    Rectangle {
        id: topBar
        objectName: "shellTopBar"
        anchors.top: parent.top
        anchors.left: sidebar.right
        anchors.right: parent.right
        height: 44
        color: theme.glassChrome

        // Subtle glass sheen across unified titlebar
        Rectangle {
            visible: theme.glassEnabled
            anchors.fill: parent
            gradient: Gradient {
                GradientStop { position: 0.0; color: theme.glassSheenTop }
                GradientStop { position: 1.0; color: "transparent" }
            }
        }

        // Native Windows frameless drag, Aero Snap & double-click maximize/restore on empty topbar chrome
        Item {
            id: titleDragZone
            anchors.fill: parent
            DragHandler {
                target: null
                onActiveChanged: if (active) window.startSystemMove()
            }
            TapHandler {
                onDoubleTapped: window.toggleMaximized()
            }
        }

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 12
            anchors.rightMargin: 8
            spacing: 6

            Rectangle {
                id: pipelineCapsule
                objectName: "shellPipelineCapsule"
                Layout.alignment: Qt.AlignVCenter
                implicitWidth: pipelineRow.implicitWidth + 14
                implicitHeight: 32
                radius: Math.round(implicitHeight / 2)
                color: theme.glassPill
                border.width: 1
                border.color: theme.glassBorder
                Rectangle {
                    visible: theme.glassEnabled
                    z: -1
                    anchors.fill: parent
                    anchors.topMargin: 1
                    anchors.bottomMargin: -2
                    radius: parent.radius + 1
                    color: theme.glassShadowSoft
                }
                Rectangle {
                    visible: theme.glassEnabled
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.leftMargin: 14
                    anchors.rightMargin: 14
                    anchors.topMargin: 1
                    height: 1
                    opacity: 0.85
                    color: theme.glassSpecular
                }
                RowLayout {
                    id: pipelineRow
                    objectName: "shellPipeline"
                    anchors.centerIn: parent
                    spacing: 0
                    Repeater {
                        model: window.pipeline
                        delegate: RowLayout {
                            id: pipeItem
                            required property var modelData
                            required property int index
                            readonly property var prevStep: index > 0 ? window.pipeline[index - 1] : null
                            readonly property var prevRow: prevStep ? (window.controller.songs.pipeline[prevStep.stage] || ({})) : ({})
                            readonly property bool prevReady: prevRow.state === "ready" || (prevRow.count || 0) > 0
                            spacing: 0
                            Rectangle {
                                visible: pipeItem.index > 0
                                Layout.preferredWidth: window.compact ? 8 : 16
                                Layout.preferredHeight: pipeItem.prevReady ? 2 : 1
                                Layout.leftMargin: 2
                                Layout.rightMargin: 2
                                radius: 1
                                color: pipeItem.prevReady
                                    ? Qt.rgba(theme.accent.r, theme.accent.g, theme.accent.b, theme.dark ? 0.55 : 0.45)
                                    : theme.lineSubtle
                            }
                            UiPipelineNode {
                                id: pipeNode
                                readonly property var step: pipeItem.modelData
                                readonly property var dataRow: window.controller.songs.pipeline[step.stage] || ({})
                                readonly property var task: window.operationFor(step.stage)
                                readonly property string failure: window.issue.route === step.route && window.issue.id
                                    ? String(window.issue.hint || window.issue.title || "") : ""
                                objectName: "pipeline_" + step.stage
                                theme: window.tokens
                                active: (window.drawerDocked && window.focusedStage === step.stage)
                                    || (stagePeekPopover.item && stagePeekPopover.item.visible && stagePeekPopover.item.stageKey === step.stage)
                                currentStage: window.sameSection(window.workPage, step.route)
                                text: step.label
                                status: task.id ? "running" : failure ? "error" : dataRow.state || "idle"
                                count: dataRow.count || 0
                                fraction: task.total ? task.fraction : -1
                                summary: task.id ? [task.label, task.remaining || task.timing].filter(Boolean).join(" · ")
                                    : failure || window.pipelineFiles(step.stage) || window.t("查看这一阶段的文件")
                                onClicked: stagePeekPopover.openFor(step, pipeNode)
                            }
                        }
                    }
                }
            }
            Item { Layout.fillWidth: true }
            // Quick Spotlight search glass pill
            UiButton {
                objectName: "shellSearchButton"
                theme: window.tokens
                quiet: false
                leadingGlyph: "search"
                leadingIconSize: 13
                implicitHeight: 30
                leftPadding: 9
                rightPadding: window.compact ? 9 : 8
                topPadding: 0
                bottomPadding: 0
                font.pixelSize: 12
                text: window.compact ? "" : window.t("快速搜索")
                helpText: window.withKey(window.t("搜索歌曲与操作"), "spotlight")
                onClicked: {
                    songPopover.close()
                    spotlight.open()
                }
            }
            UiStatusIconAtom {
                id: activityButton
                objectName: "shellActivityButton"
                theme: window.tokens
                selected: window.controller.shellDiagnosticsOpen
                glyph: window.mixAway ? "headphones" : "activity"
                status: window.issue.id ? "error"
                    : window.componentBusy || window.operationCount > 0 ? "running"
                    : window.mixAway ? "ready" : "idle"
                text: window.t("本机诊断")
                ToolTip.text: window.issue.id ? window.t("检测到异常，点击打开本机诊断并导出诊断包")
                    : window.componentBusy ? window.t("正在下载模型（点击查看本机诊断）")
                    : window.mixAway ? window.t("混音正在播放（点击查看本机诊断）")
                    : window.t("本机诊断与导出排障包")
                onClicked: window.controller.support.showDiagnostics()
            }
            UiStatusIconAtom {
                objectName: "shellModelsButton"
                theme: window.tokens
                selected: window.stageTool === "components"
                glyph: "nav_components"
                status: window.componentState
                text: window.t("模型与组件")
                ToolTip.text: window.modelSummary()
                onClicked: window.setTool("components")
            }
            UiButton {
                objectName: "shellSafeExitButton"
                theme: window.tokens
                quiet: true
                glyph: "save"
                padding: 0
                implicitWidth: 32
                implicitHeight: 30
                text: window.t("安全保存并退出")
                helpText: window.t("安全保存当前全部进度并退出（保存草稿与工程，安全收尾后台任务）")
                onClicked: safeExitDialog.open()
            }
            UiButton {
                objectName: "shellFocusModeButton"
                theme: window.tokens
                quiet: true
                selected: window.focusMode
                borderlessSelected: true
                glyph: window.focusMode ? "restore" : "expand"
                padding: 0
                implicitWidth: 32
                implicitHeight: 30
                text: window.focusMode ? window.t("恢复侧栏") : window.t("隐藏侧栏（专注模式）")
                helpText: window.withKey(text, "focus_mode")
                onClicked: window.toggleFocusMode()
            }
            UiButton {
                objectName: "shellDrawerButton"
                theme: window.tokens
                quiet: true
                selected: window.drawerDocked
                borderlessSelected: true
                enabled: !window.stageTool
                glyph: "panel_right"
                padding: 0
                implicitWidth: 32
                implicitHeight: 30
                text: window.t("本曲文件")
                helpText: window.withKey(window.drawerDocked ? window.t("收起本曲文件") : window.t("打开本曲文件"), "artifacts")
                onClicked: window.toggleArtifacts()
            }
            UiDivider {
                theme: window.tokens
                vertical: true
                Layout.preferredHeight: 16
                Layout.leftMargin: 2
                Layout.rightMargin: 2
            }
            // Integrated frameless window controls (Minimize / Maximize-Restore / Close)
            RowLayout {
                objectName: "shellWindowControls"
                spacing: 3
                UiButton {
                    objectName: "windowMinimizeButton"
                    theme: window.tokens
                    quiet: true
                    glyph: "window_minimize"
                    padding: 0
                    implicitWidth: 34
                    implicitHeight: 30
                    text: window.t("最小化")
                    onClicked: window.showMinimized()
                }
                UiButton {
                    objectName: "windowMaximizeButton"
                    theme: window.tokens
                    quiet: true
                    glyph: window.isMaximized ? "window_restore" : "window_maximize"
                    padding: 0
                    implicitWidth: 34
                    implicitHeight: 30
                    text: window.isMaximized ? window.t("还原窗口") : window.t("最大化")
                    onClicked: window.toggleMaximized()
                }
                UiButton {
                    id: windowCloseBtn
                    objectName: "windowCloseButton"
                    theme: window.tokens
                    quiet: !hovered && !down
                    destructive: hovered || down
                    glyph: "close"
                    padding: 0
                    implicitWidth: 34
                    implicitHeight: 30
                    text: window.t("关闭")
                    onClicked: window.close()
                }
            }
        }
        UiDivider { anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom; theme: window.tokens; opacity: theme.glassEnabled ? 0.55 : 1.0 }
    }

    // Frosted glass Stage Quick Peek Popover anchored under pipeline nodes
    Loader {
        id: stagePeekPopover
        active: false
        function openFor(step, anchor) {
            active = true
            item.openFor(step, anchor)
        }
        function close() { if (item) item.close() }
        sourceComponent: Popup {
            id: stagePeekPopup
            objectName: "shellStagePeekPopover"
            parent: Overlay.overlay
            width: 348
            padding: 12
            focus: true
            property string stageKey: ""
            property string stageRoute: ""
            property string stageTitle: ""
            property Item anchorItem: null
            readonly property var stageGroup: window.controller.songs.files.find(row => row.stage === stageKey) || ({files: []})
            readonly property var stageFiles: stageGroup.files || []
            readonly property var stageTask: stageKey ? window.operationFor(stageKey) : ({})
            function openFor(step, anchor) {
                if (visible && stageKey === step.stage) {
                    close()
                    return
                }
                songPopover.close()
                spotlight.close()
                stageKey = step.stage
                stageRoute = step.route
                stageTitle = step.label
                anchorItem = anchor
                window.controller.songs.refreshFiles()
                reposition()
                open()
            }
            function reposition() {
                const host = Overlay.overlay || window.contentItem
                if (!host || !anchorItem) return
                const pt = anchorItem.mapToItem(host, 0, anchorItem.height + 10)
                const maxX = Math.max(8, host.width - width - 8)
                x = Math.max(8, Math.min(Math.round(pt.x), maxX))
                y = Math.max(48, Math.round(pt.y))
            }
            enter: Transition {
                enabled: !VwaTheme.reduceMotion
                NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 110; easing.type: Easing.OutCubic }
                NumberAnimation { property: "scale"; from: .97; to: 1; duration: 110; easing.type: Easing.OutCubic }
            }
            background: UiGlassSurface {
                theme: VwaTheme; elevated: true; highlighted: true; radius: 13
                blurSource: shellBody
                blurOffsetX: Math.max(0, stagePeekPopup.x - shellBody.x)
                blurOffsetY: Math.max(0, stagePeekPopup.y - shellBody.y)
            }
            contentItem: ColumnLayout {
                spacing: 8
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Label {
                        text: stagePeekPopup.stageTitle
                        color: VwaTheme.text
                        font.pixelSize: VwaTheme.fontTitle
                        font.weight: Font.DemiBold
                    }
                    UiBadge {
                        theme: VwaTheme
                        visible: stagePeekPopup.stageFiles.length > 0
                        text: String(stagePeekPopup.stageFiles.length)
                    }
                    Item { Layout.fillWidth: true }
                    UiButton {
                        objectName: "stagePeekGoWorkspace"
                        theme: VwaTheme
                        primary: true
                        implicitHeight: 28
                        leftPadding: 10; rightPadding: 10; topPadding: 0; bottomPadding: 0
                        font.pixelSize: 12
                        text: window.t("进入工作区")
                        onClicked: {
                            const r = stagePeekPopup.stageRoute
                            stagePeekPopup.close()
                            if (r) window.go(r)
                        }
                    }
                }
                UiDivider { theme: VwaTheme; Layout.fillWidth: true }
                Label {
                    visible: !!stagePeekPopup.stageTask.id
                    Layout.fillWidth: true
                    color: VwaTheme.accent
                    font.pixelSize: 12
                    text: [stagePeekPopup.stageTask.label, stagePeekPopup.stageTask.remaining || stagePeekPopup.stageTask.timing].filter(Boolean).join(" · ")
                    elide: Text.ElideRight
                }
                ColumnLayout {
                    visible: stagePeekPopup.stageFiles.length > 0
                    Layout.fillWidth: true
                    spacing: 3
                    Repeater {
                        model: stagePeekPopup.stageFiles.slice(0, 5)
                        delegate: Rectangle {
                            id: peekRow
                            required property var modelData
                            Layout.fillWidth: true
                            implicitHeight: 34
                            radius: 8
                            color: peekHover.hovered ? VwaTheme.glassControlHover : "transparent"
                            HoverHandler { id: peekHover }
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 6; anchors.rightMargin: 4
                                spacing: 6
                                UiIcon { glyph: peekRow.modelData.glyph || "file"; tint: VwaTheme.muted; width: 15; height: 15 }
                                Label {
                                    Layout.fillWidth: true
                                    text: peekRow.modelData.name || ""
                                    color: VwaTheme.text
                                    font.pixelSize: 12
                                    elide: Text.ElideMiddle
                                    textFormat: Text.PlainText
                                }
                                Label {
                                    visible: !!peekRow.modelData.sizeText && !peekHover.hovered
                                    text: peekRow.modelData.sizeText || ""
                                    color: VwaTheme.muted
                                    font.family: VwaTheme.monoFont
                                    font.pixelSize: 11
                                    font.features: ({"tnum": 1})
                                }
                                UiButton {
                                    visible: peekHover.hovered && (peekRow.modelData.actions || []).length > 0
                                    theme: VwaTheme
                                    quiet: true
                                    implicitHeight: 24
                                    leftPadding: 6; rightPadding: 6; topPadding: 0; bottomPadding: 0
                                    font.pixelSize: 11
                                    text: (peekRow.modelData.actions && peekRow.modelData.actions.length > 0) ? peekRow.modelData.actions[0].label : ""
                                    onClicked: {
                                        const act = peekRow.modelData.actions[0]
                                        stagePeekPopup.close()
                                        window.controller.songs.sendFileTo(act.id, peekRow.modelData.path)
                                    }
                                }
                                UiButton {
                                    visible: peekHover.hovered
                                    theme: VwaTheme
                                    quiet: true
                                    glyph: "folder"
                                    padding: 0
                                    implicitWidth: 24; implicitHeight: 24
                                    text: window.t("在文件夹中显示")
                                    onClicked: window.controller.songs.fileAction("reveal", peekRow.modelData.path)
                                }
                            }
                        }
                    }
                }
                Label {
                    visible: stagePeekPopup.stageFiles.length === 0 && !stagePeekPopup.stageTask.id
                    Layout.fillWidth: true
                    padding: 6
                    color: VwaTheme.muted
                    font.pixelSize: 12
                    text: window.t("暂无此阶段文件，可进入工作区开始创作。")
                    wrapMode: Text.Wrap
                }
                UiDivider { theme: VwaTheme; Layout.fillWidth: true }
                UiButton {
                    objectName: "stagePeekOpenDrawer"
                    theme: VwaTheme
                    leftAligned: true
                    quiet: true
                    Layout.fillWidth: true
                    implicitHeight: 30
                    leadingGlyph: "panel_right"
                    text: window.t("在右侧产物栏展开全部")
                    onClicked: {
                        const key = stagePeekPopup.stageKey
                        stagePeekPopup.close()
                        window.focusArtifacts(key)
                    }
                }
            }
        }
    }

    Loader {
        id: songPopover
        active: false
        function open() { if (item) item.open(); else active = true }
        onLoaded: item.open()
        function close() { if (item) item.close() }
        sourceComponent: Popup {
            id: songPopoverPopup
            objectName: "shellSongPopover"
            parent: Overlay.overlay
            width: 356
            padding: 10
            focus: true
            closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
            property double _closedAtMs: 0
            function reposition() {
                const host = Overlay.overlay || window.contentItem
                if (!host || !songButton) return
                const pt = songButton.mapToItem(host, songButton.width + 8, 0)
                const maxX = Math.max(8, host.width - width - 8)
                const maxY = Math.max(8, host.height - Math.max(implicitHeight, 200) - 8)
                x = Math.max(8, Math.min(Math.round(pt.x), maxX))
                y = Math.max(8, Math.min(Math.round(pt.y), maxY))
            }
            background: UiGlassSurface {
                theme: VwaTheme; elevated: true; highlighted: true; radius: 13
                blurSource: songPopoverPopup.x >= shellBody.x ? shellBody : null
                blurOffsetX: Math.max(0, songPopoverPopup.x - shellBody.x)
                blurOffsetY: Math.max(0, songPopoverPopup.y - shellBody.y)
            }
            onAboutToShow: {
                spotlight.close()
                stagePeekPopover.close()
                window.controller.songs.refreshRecent()
                reposition()
            }
            onOpened: {
                reposition()
                songSearch.forceActiveFocus()
            }
            onClosed: {
                _closedAtMs = Date.now()
                songSearch.clear()
            }
            Connections {
                target: window
                function onWidthChanged() { if (songPopoverPopup.visible) songPopoverPopup.reposition() }
                function onHeightChanged() { if (songPopoverPopup.visible) songPopoverPopup.reposition() }
            }
            contentItem: ColumnLayout {
                spacing: 4
                UiTextField {
                    id: songSearch
                    theme: VwaTheme
                    leadingGlyph: "search"
                    objectName: "shellSongSearch"
                    Layout.fillWidth: true
                    Layout.preferredHeight: 34
                    font.pixelSize: VwaTheme.fontBody
                    placeholderText: window.t("搜最近歌曲…")
                }
                ScrollView {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.min(276, songRecentCol.implicitHeight)
                    clip: true
                    contentWidth: availableWidth
                    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                    ColumnLayout {
                        id: songRecentCol
                        width: parent.width
                        spacing: 2
                        Repeater {
                            model: window.controller.songs.recent.filter(song =>
                                song.title.toLocaleLowerCase().includes(songSearch.text.trim().toLocaleLowerCase()))
                            delegate: Item {
                                id: songRowWrap
                                required property var modelData
                                Layout.fillWidth: true
                                implicitHeight: 36
                                HoverHandler { id: songRowHover }
                                UiButton {
                                    anchors.fill: parent
                                    theme: VwaTheme
                                    leftAligned: true
                                    quiet: true
                                    selected: songRowWrap.modelData.id === window.controller.songs.current.id
                                    text: songRowWrap.modelData.title
                                    explainTruncation: true
                                    rightPadding: songRowHover.hovered ? 86 : 62
                                    onClicked: {
                                        if (window.controller.songs.switchSong(songRowWrap.modelData.id))
                                            songPopoverPopup.close()
                                    }
                                }
                                Row {
                                    anchors.right: songFolderBtn.visible ? songFolderBtn.left : parent.right
                                    anchors.rightMargin: songFolderBtn.visible ? 4 : 10
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 4
                                    Repeater {
                                        model: songRowWrap.modelData.stages || []
                                        delegate: Rectangle {
                                            required property string modelData
                                            width: 6; height: 6; radius: 3
                                            color: modelData === "ready" ? VwaTheme.success
                                                : modelData === "error" ? VwaTheme.error
                                                : "transparent"
                                            border.width: modelData === "idle" ? 1 : 0
                                            border.color: VwaTheme.muted
                                            opacity: modelData === "idle" ? 0.45 : 0.92
                                        }
                                    }
                                }
                                UiButton {
                                    id: songFolderBtn
                                    visible: songRowHover.hovered
                                    anchors.right: parent.right
                                    anchors.rightMargin: 4
                                    anchors.verticalCenter: parent.verticalCenter
                                    theme: VwaTheme
                                    quiet: true
                                    glyph: "folder"
                                    padding: 0
                                    implicitWidth: 26; implicitHeight: 26
                                    text: window.t("打开歌曲目录")
                                    onClicked: window.controller.songs.openSongFolder(songRowWrap.modelData.id)
                                }
                            }
                        }
                        Label {
                            visible: window.controller.songs.recent.length === 0
                            Layout.fillWidth: true
                            padding: 8
                            color: VwaTheme.muted
                            font.pixelSize: 12
                            text: window.t("暂无最近歌曲，可在准备页新建。")
                        }
                    }
                }
                Rectangle { Layout.fillWidth: true; height: 1; color: VwaTheme.glassBorderSubtle }
                UiButton {
                    theme: VwaTheme
                    leftAligned: true
                    quiet: true
                    Layout.fillWidth: true
                    leadingGlyph: "plus"
                    text: window.t("新建歌曲（去准备）")
                    onClicked: if (window.controller.songs.newSong()) window.go("processing")
                }
                UiButton {
                    theme: VwaTheme
                    leftAligned: true
                    quiet: true
                    Layout.fillWidth: true
                    leadingGlyph: "arrow_right"
                    text: window.t("查看全部历史工程")
                    onClicked: window.go("results")
                }
            }
        }
    }

    Loader {
        id: spotlight
        active: false
        function open() { if (item) item.open(); else active = true }
        onLoaded: item.open()
        function close() { if (item) item.close() }
        sourceComponent: UiDialog {
            id: spotlightPopup
            objectName: "shellSpotlight"
            x: Math.max(16, Math.round(((parent ? parent.width : window.width) - width) / 2))
            y: Math.max(24, Math.round(((parent ? parent.height : window.height) - height) * .26))
            width: Math.min(620, (parent ? parent.width : window.width) - 48)
            padding: 12
            enter: Transition {
                enabled: !VwaTheme.reduceMotion
                NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 110; easing.type: Easing.OutCubic }
                NumberAnimation { property: "scale"; from: .97; to: 1; duration: 110; easing.type: Easing.OutCubic }
            }
            background: UiGlassSurface {
                theme: VwaTheme; elevated: true; highlighted: true; radius: 16
                blurSource: shellBody
                blurOffsetX: Math.max(0, spotlightPopup.x - shellBody.x)
                blurOffsetY: Math.max(0, spotlightPopup.y - shellBody.y)
            }
            readonly property var actions: {
                const nav = []
                for (const group of window.navGroups) {
                    for (const row of group.pages) {
                        nav.push({
                            group: window.t("工作区"),
                            label: row.label, hint: window.t("打开工作区"), icon: row.icon,
                            key: window.keyLabel(({audio_mixdown:"nav_mixdown", video_mixdown:"nav_delivery"})[row.route] || "nav_" + row.route),
                            run: () => window.go(row.route)
                        })
                    }
                }
                const cmds = [
                    {group: window.t("快捷命令"), label: window.t("打开风格卡片库"), icon: "palette",
                        run: () => window.go("tuning_workshop")},
                    {group: window.t("快捷命令"), label: window.t("新建歌曲（去准备）"), icon: "plus",
                        run: () => { if (window.controller.songs.newSong()) window.go("processing") }},
                    {group: window.t("快捷命令"), label: window.t("切换深色或浅色"), icon: VwaTheme.dark ? "sun" : "moon",
                        run: () => window.controller.support.setSetting("theme", VwaTheme.dark ? "light" : "dark")},
                    {group: window.t("快捷命令"), label: window.t("切换玻璃或纯色材质"), icon: "sparkles",
                        run: () => window.controller.support.setSetting("material", VwaTheme.glassEnabled ? "solid" : "auto")},
                    {group: window.t("快捷命令"), label: window.t("折叠或展开侧边栏"), icon: "panel_left", key: window.keyLabel("sidebar_toggle"),
                        run: () => window.toggleSidebar()},
                    {group: window.t("快捷命令"), label: window.t("专注画布模式"), icon: "expand", key: window.keyLabel("focus_mode"),
                        run: () => window.toggleFocusMode()},
                    {group: window.t("快捷命令"), label: window.t("模型与组件"), icon: "nav_components", run: () => {
                        if (window.stageTool !== "components") window.setTool("components")
                    }},
                    {group: window.t("快捷命令"), label: window.t("检查更新"), icon: "refresh", run: () => {
                        window.controller.openSettingsTab("about")
                        window.controller.support.checkForUpdates()
                    }},
                    {group: window.t("快捷命令"), label: window.t("切换混音 A/B"), icon: "nav_mixdown",
                        run: () => {
                            window.go("audio_mixdown")
                            // Wait until the mixdown page is ready & settled before toggling A/B.
                            window.afterPageReady("audio_mixdown", () => {
                                Qt.callLater(() => window.controller.mixdown.toggleStudioBypass())
                            })
                        }},
                    {group: window.t("快捷命令"), label: window.t("跳到下一处待核对"), icon: "nav_chorus", key: window.keyLabel("chorus_review"),
                        run: () => {
                            window.go("chorus")
                            // The page is created asynchronously now; run the command once it is ready.
                            window.afterPageReady("chorus", () => {
                                const item = chorusLoader.item
                                if (item) item.nextIssue()
                            })
                        }},
                    {group: window.t("快捷命令"), label: window.t("安全保存当前全部进度"), icon: "save", key: "Ctrl+Shift+S",
                        run: () => window.controller.saveAllAndFlush()},
                    {group: window.t("快捷命令"), label: window.t("安全保存并退出"), icon: "save",
                        run: () => safeExitDialog.open()},
                    {group: window.t("快捷命令"), label: window.t("查看诊断信息"), icon: "activity",
                        run: () => window.controller.support.showDiagnostics()},
                    {group: window.t("快捷命令"), label: window.t("在线反馈问题"), icon: "feedback",
                        run: () => window.controller.support.openFeedbackDialog("bug", "", "app_command")}
                ].filter(cmd => window.showChorus || cmd.icon !== "nav_chorus")
                if (window.controller.songs.current.id) {
                    cmds.unshift({
                        group: window.t("快捷命令"), label: window.t("打开当前歌曲目录"), icon: "folder",
                        run: () => window.controller.songs.openSongFolder("")
                    })
                }
                const help = window.spotlightHelpActions.map(row => Object.assign({group: window.t("快捷命令")}, row))
                return nav.concat(cmds, help)
            }
            readonly property var matches: {
                if (!spotlightPopup.visible) return []
                const query = spotlightSearch.text.trim().toLocaleLowerCase()
                const songs = window.controller.songs.recent.map(song => ({
                    group: window.t("最近歌曲"),
                    label: song.title, hint: window.t("最近歌曲"), icon: "music_note",
                    run: () => window.controller.songs.switchSong(song.id)
                }))
                return songs.concat(actions).filter(row =>
                    (row.label + " " + (row.hint || "") + " " + (row.group || "") + " " + (row.key || "")).toLocaleLowerCase().includes(query))
            }
            function run(row) {
                if (!row) return
                spotlightPopup.openAfterClosed(() => row.run())
            }
            function move(step) {
                if (!matches.length) return
                spotlightList.currentIndex = (spotlightList.currentIndex + step + matches.length) % matches.length
                spotlightList.positionViewAtIndex(spotlightList.currentIndex, ListView.Contain)
            }
            onAboutToShow: {
                stagePeekPopover.close()
                window.controller.songs.refreshRecent()
            }
            onOpened: spotlightSearch.forceActiveFocus()
            onClosed: spotlightSearch.clear()
            onMatchesChanged: if (spotlightList) spotlightList.currentIndex = matches.length ? 0 : -1
            contentItem: ColumnLayout {
                spacing: 8
                UiTextField {
                    id: spotlightSearch
                    objectName: "shellSpotlightSearch"
                    theme: VwaTheme
                    leadingGlyph: "search"
                    Layout.fillWidth: true
                    placeholderText: window.t("搜索最近歌曲与快捷操作…")
                    Keys.onDownPressed: event => { spotlightPopup.move(1); event.accepted = true }
                    Keys.onUpPressed: event => { spotlightPopup.move(-1); event.accepted = true }
                    Keys.onReturnPressed: event => { spotlightPopup.run(spotlightPopup.matches[spotlightList.currentIndex]); event.accepted = true }
                    Keys.onEnterPressed: event => { spotlightPopup.run(spotlightPopup.matches[spotlightList.currentIndex]); event.accepted = true }
                }
                Label {
                    visible: !spotlightPopup.matches.length
                    Layout.fillWidth: true
                    text: window.t("没有找到歌曲或操作")
                    color: VwaTheme.muted
                    font.pixelSize: 13
                    padding: 10
                }
                ListView {
                    id: spotlightList
                    objectName: "shellSpotlightResults"
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.min(344, Math.max(0, spotlightPopup.matches.length * (rowHeight + spacing) + 52))
                    Layout.maximumHeight: 344
                    readonly property int rowHeight: 40
                    model: spotlightPopup.matches
                    spacing: 2
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds
                    ScrollBar.vertical: UiScrollBar { theme: VwaTheme }
                    section.property: "group"
                    section.criteria: ViewSection.FullString
                    section.delegate: Item {
                        required property string section
                        width: ListView.view.width
                        height: 24
                        Text {
                            anchors.left: parent.left; anchors.leftMargin: 8
                            anchors.bottom: parent.bottom; anchors.bottomMargin: 3
                            text: section
                            color: VwaTheme.muted
                            font.family: VwaTheme.uiFont
                            font.pixelSize: 11
                            font.weight: Font.DemiBold
                            font.letterSpacing: 0.3
                        }
                    }
                    delegate: UiButton {
                        required property var modelData
                        required property int index
                        width: ListView.view.width
                        height: spotlightList.rowHeight
                        theme: VwaTheme; leftAligned: true; quiet: true
                        selected: ListView.isCurrentItem
                        leadingGlyph: modelData.icon
                        text: modelData.label
                        explainTruncation: true
                        detail: modelData.hint || ""
                        rightPadding: modelData.key ? 78 : 12
                        onHoveredChanged: if (hovered) spotlightList.currentIndex = index
                        onClicked: spotlightPopup.run(modelData)
                        UiBadge {
                            visible: !!text; text: modelData.key || ""
                            theme: VwaTheme
                            anchors.right: parent.right; anchors.rightMargin: 10; anchors.verticalCenter: parent.verticalCenter
                        }
                    }
                }
            }
        }
    }

    Rectangle {
        id: sidebar
        objectName: "shellSidebar"
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.left: parent.left
        width: window.compact ? 66 : 198
        color: theme.glassSidebar
        Behavior on width {
            enabled: !theme.reduceMotion
            NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
        }

        Rectangle {
            visible: theme.glassEnabled
            anchors.fill: parent
            gradient: Gradient {
                GradientStop { position: 0.0; color: theme.glassSheenTop }
                GradientStop { position: 0.3; color: "transparent" }
                GradientStop { position: 1.0; color: theme.glassSheenBottom }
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
                onActiveChanged: if (active) window.startSystemMove()
            }
            TapHandler {
                onDoubleTapped: window.toggleMaximized()
            }
        }

        UiDivider { anchors.top: parent.top; anchors.bottom: parent.bottom; anchors.right: parent.right; theme: window.tokens; vertical: true; opacity: theme.glassEnabled ? 0.65 : 1.0 }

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
        // First-frame / content-change warmup for the Liquid Glass lens.  While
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

        // Coalesce layout/selection syncs so rapid clicks never snap the spring mid-flight.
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

        // A newly selected item becomes the pill target in the same input frame.
        function noteNavSelected(item, animate) {
            if (!item)
                return
            sidebar.selectedNavItem = item
            sidebar.activeNavItem = item
            sidebar.scheduleNavSync(animate !== false)
        }

        // Press feedback: any nav item (not only the selected one) claims the pill and wakes the spring.
        function noteNavPressed(item) {
            if (!item || !item.down)
                return
            sidebar.activeNavItem = item
            sidebar.syncNavTarget(true)
            if (sidebar.navLiquidActive)
                sidebar.navMotionActive = true
        }

        // If press/release does not commit a selection change, settle back on the selected item.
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
            // Keep live capture across two rendered frames so glyphs from a
            // just-created/relaid-out row are present in the texture.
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
            target: theme
            ignoreUnknownSignals: true
            function onDarkChanged() { sidebar.scheduleNavGlassSnapshot() }
            function onMaterialModeChanged() { sidebar.scheduleNavGlassSnapshot() }
            function onScaleChanged() { sidebar.scheduleNavSync(false) }
        }

        Connections {
            target: window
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
                    pressed,
                    sidebar.navTargetY,
                    false,
                    1.06,
                    1.04
                )
                sidebar._animNavY = step.x
                sidebar.navPillPress = step.press
                // Swap axes: vertical slide stretches Y and subtly narrows X.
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
                anchors.leftMargin: window.compact ? 6 : 12
                anchors.rightMargin: window.compact ? 6 : 12
                anchors.topMargin: 15
                anchors.bottomMargin: 12
                spacing: window.compact ? 5 : 8

            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: 32
                Layout.leftMargin: window.compact ? 0 : 5
                spacing: 8
                Item { visible: window.compact; Layout.fillWidth: true }
                Image {
                    Layout.preferredWidth: 28
                    Layout.preferredHeight: 28
                    source: String(window.assets) + "app.png"
                    sourceSize: Qt.size(56, 56)
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                }
                Text {
                    visible: !window.compact
                    text: "VWA"
                    color: theme.text
                    font.family: theme.uiFont
                    font.pixelSize: 18
                    font.weight: Font.Bold
                }
                Item { Layout.fillWidth: true }
            }
            UiButton {
                id: songButton
                objectName: "shellSongButton"
                Layout.fillWidth: true
                Layout.preferredHeight: 44
                theme: window.tokens
                leftAligned: !window.compact
                glyph: window.compact ? "music_note" : ""
                leadingGlyph: window.compact ? "" : "music_note"
                leadingIconSize: 17
                trailingGlyph: window.compact ? "" : "chevron_down"
                detail: window.compact ? "" : (window.controller.songs.current.id
                    ? window.t("产物 {0} 项").replace("{0}", window.controller.songs.fileCount)
                    : window.t("从这里开始准备歌曲"))
                topPadding: 4
                bottomPadding: 4
                text: window.controller.songs.current.title || window.t("选择或新建歌曲")
                helpText: text + "\n" + window.withKey(window.t("搜索歌曲与操作"), "spotlight")
                onClicked: {
                    if (songPopover.item && songPopover.item.visible) songPopover.close()
                    else if (!songPopover.item || Date.now() - songPopover.item._closedAtMs > 120) songPopover.open()
                }
            }

            NavGroup { group: window.navGroups[0]; Layout.topMargin: window.compact ? 2 : 10 }
            UiDivider { theme: window.tokens; Layout.fillWidth: true }
            NavGroup { group: window.navGroups[1] }
            Item { Layout.fillHeight: true; Layout.minimumHeight: 8 }
            UiDivider { theme: window.tokens; Layout.fillWidth: true }
            NavGroup { group: window.navGroups[2] }

            // Permanent one-click online feedback entry (highlights on active error)
            UiButton {
                id: sidebarFeedbackButton
                objectName: "shellFeedbackButton"
                Layout.fillWidth: true
                Layout.topMargin: 2
                implicitHeight: window.compact ? 32 : 34
                theme: window.tokens
                quiet: !window.issue.id && !(window.controller.shellFeedbackUnread > 0)
                warning: !!window.issue.id
                primary: !window.issue.id && window.controller.shellFeedbackUnread > 0
                leftAligned: !window.compact
                glyph: window.compact ? "feedback" : ""
                leadingGlyph: window.compact ? "" : "feedback"
                trailingGlyph: ""
                leftPadding: window.compact ? 0 : 10
                rightPadding: window.compact ? 0 : 10
                font.pixelSize: 12
                text: window.compact ? window.t("在线反馈")
                    : (window.issue.id
                        ? window.t("反馈当前异常")
                        : (window.controller.shellFeedbackUnread > 0
                            ? window.t("反馈有新动态 ({0})").replace("{0}", String(window.controller.shellFeedbackUnread))
                            : window.t("在线反馈与建议")))
                helpText: window.t("在应用内直接提交反馈与脱敏诊断包，或查看历史工单的处理进度与回复")
                onClicked: {
                    if (window.issue.id) window.controller.support.openFailureFeedbackDialog("app_error_bar")
                    else if (window.controller.shellFeedbackUnread > 0) window.controller.support.feedback.openMyFeedbackSection()
                    else window.controller.support.openFeedbackDialog("bug", "", "app_settings")
                }
            }

            // Compact frosted sidebar footer: accelerator pill + theme toggle + sidebar collapse
            Rectangle {
                id: sidebarFooter
                objectName: "shellSidebarFooter"
                Layout.fillWidth: true
                Layout.topMargin: 4
                implicitHeight: window.compact ? 68 : 34
                radius: window.compact ? 12 : 17
                color: theme.glassPill
                border.width: 1
                border.color: theme.glassBorderSubtle
                Rectangle {
                    visible: theme.glassEnabled
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                    height: 1; color: theme.glassSpecular
                }
                RowLayout {
                    visible: !window.compact
                    anchors.fill: parent
                    anchors.leftMargin: 4; anchors.rightMargin: 4
                    spacing: 2
                    UiButton {
                        objectName: "shellAcceleratorPill"
                        theme: window.tokens
                        quiet: true
                        leftAligned: true
                        Layout.fillWidth: true
                        implicitHeight: 26
                        leftPadding: 6; rightPadding: 6; topPadding: 0; bottomPadding: 0
                        font.pixelSize: 11
                        text: window.status.acceleratorBadge || (window.status.accelerator === "NVIDIA CUDA" ? "CUDA" : "CPU")
                        helpText: window.t("当前计算引擎：{0}（点击打开硬件设置）").replace(
                            "{0}",
                            (window.status.accelerator || "CPU")
                            + (window.status.acceleratorGpu && window.status.acceleratorGpuName
                               ? " · " + window.status.acceleratorGpuName : "")
                        )
                        onClicked: window.controller.openSettingsTab("hardware")
                        UiStatusDot {
                            theme: window.tokens
                            state: window.status.acceleratorGpu ? "ready" : "idle"
                            size: 6
                            anchors.right: parent.right; anchors.rightMargin: 6
                            anchors.verticalCenter: parent.verticalCenter
                        }
                    }
                    UiButton {
                        objectName: "shellHelpButton"
                        theme: window.tokens
                        quiet: true
                        glyph: "help_circle"
                        padding: 0
                        implicitWidth: 26; implicitHeight: 26
                        text: window.t("使用指南")
                        helpText: window.t("打开快速上手指南")
                        onClicked: window.openUserManual()
                    }
                    UiButton {
                        objectName: "shellThemeToggleButton"
                        theme: window.tokens
                        quiet: true
                        glyph: theme.dark ? "sun" : "moon"
                        padding: 0
                        implicitWidth: 26; implicitHeight: 26
                        text: theme.dark ? window.t("切换为浅色") : window.t("切换为深色")
                        onClicked: window.controller.support.setSetting("theme", theme.dark ? "light" : "dark")
                    }
                    UiButton {
                        objectName: "shellSidebarCollapseButton"
                        theme: window.tokens
                        quiet: true
                        glyph: "panel_left"
                        padding: 0
                        implicitWidth: 26; implicitHeight: 26
                        text: window.t("折叠侧边栏")
                        helpText: window.withKey(window.t("折叠或展开侧边栏"), "sidebar_toggle")
                        onClicked: window.toggleSidebar()
                    }
                }
                ColumnLayout {
                    visible: window.compact
                    anchors.fill: parent
                    anchors.margins: 4
                    spacing: 4
                    UiButton {
                        objectName: "shellThemeToggleCompactButton"
                        theme: window.tokens
                        quiet: true
                        Layout.fillWidth: true
                        glyph: theme.dark ? "sun" : "moon"
                        padding: 0
                        implicitHeight: 28
                        text: theme.dark ? window.t("切换为浅色") : window.t("切换为深色")
                        onClicked: window.controller.support.setSetting("theme", theme.dark ? "light" : "dark")
                    }
                    UiButton {
                        objectName: "shellSidebarExpandButton"
                        theme: window.tokens
                        quiet: true
                        Layout.fillWidth: true
                        glyph: "panel_left"
                        padding: 0
                        implicitHeight: 28
                        text: window.t("展开侧边栏")
                        helpText: window.withKey(window.t("折叠或展开侧边栏"), "sidebar_toggle")
                        onClicked: window.toggleSidebar()
                    }
                }
            }
            }
        }

        // Real-time Liquid Glass lens overlay for the active navigation item.
        // The captured source is the full sidebar content (including labels/icons),
        // so the lens refracts text and icons exactly like the 4.1.0 baseline.
        // `live` runs only while the spring moves, a pointer is pressed, or the
        // two-frame warmup is active; at rest the cached texture is reused.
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
                    // Live only during spring motion, pointer press, or the 2-frame
                    // warmup; otherwise reuse the cached texture (zero idle capture).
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
                    readonly property real uRadius: window.compact ? 11.0 : 12.0
                    readonly property real uPress: Math.max(sidebar.navPillPress, sidebar.navMotionActive ? 0.35 : 0.0)
                    readonly property real uLensH: theme.glassLensHeight * 0.9
                    readonly property real uLensA: theme.glassLensAmplitude * 0.85
                    readonly property real uChroma: theme.glassChromaStrength * 0.8
                    readonly property real uHighlightAlpha: theme.glassRimStrength * (theme.dark ? 0.92 : 0.88)
                    readonly property real uDark: theme.dark ? 1.0 : 0.0
                    readonly property point uLight: theme.glassLightDir
                    readonly property color uTint: theme.dark
                        ? Qt.rgba(0.46, 0.40, 0.82, theme.richGlass ? 0.30 : 0.24)
                        : Qt.rgba(1.0, 1.0, 1.0, theme.richGlass ? 0.72 : 0.80)
                    readonly property color uAccentTint: Qt.rgba(
                        theme.accent.r, theme.accent.g, theme.accent.b,
                        theme.dark ? 0.28 : 0.22
                    )
                    readonly property color uBackdrop: theme.sidebar
                }
            }
        }

    }

    component NavGroup: ColumnLayout {
        required property var group
        Layout.fillWidth: true
        spacing: 2
        Text {
            visible: !window.compact
            Layout.leftMargin: 8
            text: parent.group.label
            color: theme.muted
            opacity: theme.dark ? 0.78 : 0.94
            font.family: theme.uiFont
            font.pixelSize: 11
            font.weight: Font.DemiBold
        }
        Repeater {
            model: parent.group.pages
            delegate: UiButton {
                id: nav
                required property var modelData
                readonly property var activity: {
                    const item = window.pipeline.find(step => step.route === modelData.route)
                    return item ? window.operationFor(item.stage) : ({})
                }
                readonly property bool playing: modelData.route === "audio_mixdown" && window.status.mixPlaying
                    || modelData.route === "chorus" && window.status.chorusPlaying
                readonly property int reviewCount: modelData.route === "chorus" ? window.status.chorusReviews : 0
                objectName: modelData.icon
                theme: window.tokens
                quiet: true
                borderlessSelected: true
                liquidSelected: theme.backdropBlurEnabled
                leftAligned: !window.compact
                navIndicator: true
                stackedIcon: window.compact
                leadingGlyph: modelData.icon
                leadingIconSize: window.compact ? 19 : 18
                fixedLeadingSize: true
                text: window.compact ? modelData.short : modelData.label
                Accessible.name: modelData.label
                helpText: window.withKey(Accessible.name, ({audio_mixdown:"nav_mixdown", video_mixdown:"nav_delivery"})[modelData.route]
                                        || "nav_" + modelData.route)
                // Selection follows the optimistic requested route first, so the
                // capsule and highlight respond in the same input frame as the click.
                selected: window.sameSection(window.activeWorkPage, modelData.route)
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
                        // Let a pending click/selection commit first; otherwise restore
                        // the highlight to the actually selected item on the next tick.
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
                leftPadding: window.compact ? 2 : 11
                rightPadding: window.compact ? 2 : reviewCount > 0 ? 37 : 18
                topPadding: 0
                bottomPadding: 0
                onClicked: window.go(modelData.route)

                UiStatusDot {
                    visible: !!nav.activity.id || nav.playing
                        || (modelData.route === "updates" && (window.status.updateReadyInSession || window.status.silentDownloading))
                    theme: window.tokens
                    state: (nav.playing || (modelData.route === "updates" && window.status.updateReadyInSession)) ? "ready" : "running"
                    anchors.right: parent.right
                    anchors.rightMargin: window.compact ? 3 : 7
                    y: window.compact ? 3 : (parent.height - height) / 2
                }
                UiBadge {
                    visible: !window.compact && !nav.activity.id && !nav.playing && nav.reviewCount > 0
                    theme: window.tokens
                    ink: theme.warning
                    text: String(nav.reviewCount)
                    anchors.right: parent.right
                    anchors.rightMargin: 6
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
        }
    }

    RowLayout {
        id: shellBody
        anchors.top: topBar.bottom
        anchors.bottom: parent.bottom
        anchors.left: sidebar.right
        anchors.right: parent.right
        spacing: 0

        ColumnLayout {
            id: stage
            objectName: "workspaceStage"
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 0

            Rectangle {
                id: pendingUpdateBanner
                objectName: "shellPendingUpdateBanner"
                readonly property var up: window.controller.shellUpdateBanner
                readonly property bool active: !window.stageTool && !!up.pending_banner_visible
                visible: active
                Layout.fillWidth: true
                implicitHeight: active ? pendingUpdateRow.implicitHeight + Math.round(14 * theme.scale) : 0
                color: theme.glassElevated
                Rectangle {
                    visible: theme.glassEnabled
                    anchors.fill: parent
                    gradient: Gradient {
                        GradientStop { position: 0.0; color: theme.glassSheenTop }
                        GradientStop { position: 1.0; color: "transparent" }
                    }
                }
                Rectangle { anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom; width: 3; color: theme.success }
                Rectangle { anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; height: 1; color: theme.glassSpecular }
                Rectangle {
                    anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                    height: 1; color: theme.glassBorderSubtle
                }
                RowLayout {
                    id: pendingUpdateRow
                    anchors.fill: parent
                    anchors.leftMargin: Math.round(14 * theme.scale)
                    anchors.rightMargin: Math.round(14 * theme.scale)
                    spacing: Math.round(10 * theme.scale)
                    UiStatusDot { theme: window.tokens; state: "ready" }
                    Label {
                        Layout.fillWidth: true
                        text: window.t("新版本 v{0} 更新已准备就绪").replace("{0}", String(pendingUpdateBanner.up.pending_version || pendingUpdateBanner.up.version || "").replace(/^v/, ""))
                        color: theme.text
                        font.pixelSize: theme.fontSm
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                    }
                    UiButton {
                        objectName: "pendingUpdateInstallButton"
                        theme: window.tokens
                        primary: true
                        enabled: !!pendingUpdateBanner.up.pending_banner_visible && !pendingUpdateBanner.up.work_busy
                        implicitHeight: Math.round(28 * theme.scale)
                        text: window.t("立即重启并安装")
                        onClicked: {
                            window.discardChorusOnExit = true
                            window.controller.support.applyUpdate()
                        }
                    }
                    UiButton {
                        objectName: "pendingUpdateLaterButton"
                        theme: window.tokens
                        quiet: true
                        implicitHeight: Math.round(28 * theme.scale)
                        text: window.t("稍后")
                        onClicked: window.controller.support.dismissPendingBanner()
                    }
                }
            }

            Rectangle {
                id: largeUpdateBanner
                objectName: "shellLargeUpdateBanner"
                property bool dismissed: false
                readonly property var up: window.controller.shellUpdateBanner
                readonly property bool active: !window.stageTool && !pendingUpdateBanner.active
                    && !dismissed && !!up.large_update_available && up.silent_download_state !== "downloading"
                visible: active
                Layout.fillWidth: true
                implicitHeight: active ? largeUpdateRow.implicitHeight + Math.round(14 * theme.scale) : 0
                color: theme.glassElevated
                Rectangle {
                    visible: theme.glassEnabled
                    anchors.fill: parent
                    gradient: Gradient {
                        GradientStop { position: 0.0; color: theme.glassSheenTop }
                        GradientStop { position: 1.0; color: "transparent" }
                    }
                }
                Rectangle { anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom; width: 3; color: theme.warning }
                Rectangle { anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; height: 1; color: theme.glassSpecular }
                Rectangle {
                    anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                    height: 1; color: theme.glassBorderSubtle
                }
                RowLayout {
                    id: largeUpdateRow
                    anchors.fill: parent
                    anchors.leftMargin: Math.round(14 * theme.scale)
                    anchors.rightMargin: Math.round(14 * theme.scale)
                    spacing: Math.round(10 * theme.scale)
                    UiStatusDot { theme: window.tokens; state: "warning" }
                    Label {
                        Layout.fillWidth: true
                        text: window.t("发现较大体积更新 v{0}（{1}），可开启后台断点续传下载")
                            .replace("{0}", String(largeUpdateBanner.up.version || "").replace(/^v/, ""))
                            .replace("{1}", String(largeUpdateBanner.up.large_update_size || ""))
                        color: theme.text
                        font.pixelSize: theme.fontSm
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                    }
                    UiButton {
                        objectName: "largeUpdateDownloadButton"
                        theme: window.tokens
                        primary: true
                        implicitHeight: Math.round(28 * theme.scale)
                        text: window.t("后台下载")
                        onClicked: {
                            largeUpdateBanner.dismissed = true
                            window.controller.support.startBackgroundUpdateDownload()
                        }
                    }
                    UiButton {
                        objectName: "largeUpdateLaterButton"
                        theme: window.tokens
                        quiet: true
                        implicitHeight: Math.round(28 * theme.scale)
                        text: window.t("稍后")
                        onClicked: largeUpdateBanner.dismissed = true
                    }
                }
            }

            Loader {
                Layout.fillWidth: true
                readonly property var recovery: window.controller.recovery
                active: !!recovery && (recovery.hasChorusDraft || recovery.hasMixdownDraft)
                visible: active && !window.stageTool
                sourceComponent: RecoveryBanner {
                    theme: window.tokens
                    controller: window.controller
                    visible: active && !window.stageTool
                }
            }

            Item {
                id: pages
                objectName: "shellPages"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                // Target page follows the optimistic route first, then backend truth.
                readonly property string displayed: window.targetRoute
                // Page transitions are driven by a local generation counter. A target page
                // is only revealed while its generation is still the newest request.
                property string currentRoute: ""
                property string retainedRoute: ""
                property string revealingRoute: ""
                // The one page actually on screen. It changes atomically with the
                // visibility decision (before any target reveal/animation starts).
                property string visibleRoute: ""
                property string revealTarget: ""
                property int transitionSeq: 0
                property int revealSeq: 0
                property bool targetReady: false
                onTargetReadyChanged: {
                    if (targetReady && window.waitForPage)
                        Qt.callLater(window.revealWorkspace)
                }
                // Keep the stable shell visible under the very first reveal as well,
                // so a cold page sliding into place never exposes an empty stage.
                // Only while the very first target is loading and no page is visible.
                // Once the target becomes visible (or an old page is retained), the
                // shared window background (or that page) is the only backdrop.
                readonly property bool placeholderVisible: visibleRoute === ""
                    && retainedRoute === "" && !targetReady
                Timer {
                    id: pagePreloader
                    property bool first: true
                    property double lastActivityMs: Date.now()
                    property int cursor: 0
                    property bool warmed: false
                    readonly property var prefetchRoutes: window.hardwareEffects
                        ? ["results", "tuning", "audio_mixdown", "updates"] : ["results", "updates"]
                    interval: first ? 1000 : 900
                    repeat: true
                    running: window.showWindow
                    onTriggered: {
                        first = false
                        if (Date.now() - lastActivityMs < 1200)
                            return
                        if (pages.hasLoadingPage(""))
                            return
                        const c = window.controller
                        if (c.loading || c.workBusy || c.componentBusy || c.taskLoading
                                || (c.activeOperations || []).length > 0)
                            return
                        if (!warmed) {
                            warmed = true
                            c.warmPanelModules()
                            return
                        }
                        // Incubate one hidden page at a time.
                        while (cursor < prefetchRoutes.length) {
                            const loader = pages.loaderFor(prefetchRoutes[cursor])
                            if (!loader) {
                                cursor += 1
                                continue
                            }
                            if (!loader.prefetched) {
                                loader.prefetch()
                                return
                            }
                            if (loader.status === Loader.Loading)
                                return
                            cursor += 1
                        }
                        running = false
                    }
                }
                Connections {
                    target: window
                    function onWorkPageChanged() { pagePreloader.lastActivityMs = Date.now() }
                    function onStageToolChanged() { pagePreloader.lastActivityMs = Date.now() }
                    function onRequestedRouteChanged() { pagePreloader.lastActivityMs = Date.now() }
                    function onActiveFocusItemChanged() { pagePreloader.lastActivityMs = Date.now() }
                }

                readonly property var routeLoaders: ({
                    processing: processingLoader,
                    tuning: tuningLoader,
                    chorus: chorusLoader,
                    audio_mixdown: audiomixdownLoader,
                    video_mixdown: videomixdownLoader,
                    results: resultsLoader,
                    updates: updatesLoader,
                    components: componentsLoader,
                    project_convert: projectconvertLoader
                })
                function loaderFor(route) {
                    return routeLoaders[route] || null
                }
                function hasLoadingPage(excludeRoute) {
                    for (const route in routeLoaders) {
                        const loader = routeLoaders[route]
                        if (loader && route !== excludeRoute && loader.status === Loader.Loading)
                            return true
                    }
                    return false
                }
                function drainPendingPageLoad() {
                    if (pages.hasLoadingPage(""))
                        return
                    const target = pages.loaderFor(pages.displayed)
                    if (target && target.completed && !target.visited)
                        target.preload()
                }
                function scheduleReveal(route, seq) {
                    Qt.callLater(function() { pages.tryReveal(route, seq) })
                }
                function beginTransition(route) {
                    if (!route)
                        return
                    pages.transitionSeq += 1
                    const seq = pages.transitionSeq
                    revealTimer.stop()
                    // The page actually on screen may be an in-flight target before
                    // currentRoute advances, or a prefetched target whose deferred
                    // reveal has not started yet. visibleRoute tracks that page
                    // synchronously, so it is the authoritative old page.
                    const old = pages.visibleRoute || pages.revealingRoute || pages.currentRoute
                    pages.revealTarget = ""
                    pages.revealSeq = 0
                    pages.revealingRoute = ""
                    // Stop stale transforms on every non-target page and restore a
                    // clean resting state before deciding what may remain visible.
                    for (const child of pages.children) {
                        if (child && typeof child.finishRevealVisual === "function" && child.route !== route)
                            child.finishRevealVisual()
                    }
                    const targetLoader = pages.loaderFor(route)
                    const targetLoaded = !!targetLoader && targetLoader.status === Loader.Ready && !!targetLoader.item
                    if (route === pages.currentRoute && targetLoaded) {
                        // Returning to the already settled page: restore it directly;
                        // no other page may stay retained or mid-reveal.
                        if (targetLoader && typeof targetLoader.finishRevealVisual === "function")
                            targetLoader.finishRevealVisual()
                        pages.retainedRoute = ""
                        pages.visibleRoute = route
                        pages.targetReady = true
                        return
                    }
                    pages.targetReady = false
                    if (targetLoaded) {
                        // The target is ready: hide the old page now. Never keep both
                        // visible; the target reveals over the shared window background.
                        pages.retainedRoute = ""
                        pages.visibleRoute = route
                        pages.targetReady = true
                        if (window.theme.reduceMotion) {
                            pages.settleDirect(route, seq)
                        } else {
                            targetLoader.prepareReveal()
                            pages.scheduleReveal(route, seq)
                        }
                        return
                    }
                    // Target still loading: retain only the page that was actually
                    // visible, so a stale/never-displayed route cannot leak through.
                    const oldLoader = old !== "" ? pages.loaderFor(old) : null
                    pages.retainedRoute = (old !== "" && old !== route
                        && oldLoader && oldLoader.status === Loader.Ready && oldLoader.item)
                        ? old : ""
                    pages.visibleRoute = pages.retainedRoute
                    if (targetLoader && !targetLoader.visited)
                        targetLoader.loadWhenVisible()
                }
                function notePageReady(route) {
                    if (route !== pages.displayed)
                        return
                    const loader = pages.loaderFor(route)
                    if (!loader || loader.status !== Loader.Ready || !loader.item)
                        return
                    pages.targetReady = true
                    pages.tryReveal(route, pages.transitionSeq)
                }
                function tryReveal(route, seq) {
                    if (!route || seq !== pages.transitionSeq || route !== pages.displayed)
                        return
                    const loader = pages.loaderFor(route)
                    if (!loader || loader.status !== Loader.Ready || !loader.item)
                        return
                    if (!loader.selected) {
                        pages.scheduleReveal(route, seq)
                        return
                    }
                    // Single-page invariant: old page leaves before the target reveal.
                    pages.retainedRoute = ""
                    pages.visibleRoute = route
                    pages.targetReady = true
                    window.flushPageReadyActions(route)
                    if (pages.revealingRoute === route)
                        return
                    if (window.theme.reduceMotion) {
                        pages.settleDirect(route, seq)
                        return
                    }
                    pages.revealingRoute = route
                    pages.revealTarget = route
                    pages.revealSeq = seq
                    loader.startReveal()
                    revealTimer.restart()
                }
                function settleDirect(route, seq) {
                    if (seq !== pages.transitionSeq || route !== pages.displayed)
                        return
                    const loader = pages.loaderFor(route)
                    if (loader)
                        loader.finishRevealVisual()
                    pages.currentRoute = route
                    pages.retainedRoute = ""
                    pages.visibleRoute = route
                    pages.revealingRoute = ""
                    pages.revealTarget = ""
                    pages.revealSeq = 0
                    pages.targetReady = true
                    window.flushPageReadyActions(route)
                }
                function finishReveal(route, seq) {
                    if (!route || seq !== pages.revealSeq || seq !== pages.transitionSeq || route !== pages.displayed)
                        return
                    const loader = pages.loaderFor(route)
                    if (loader)
                        loader.finishRevealVisual()
                    pages.currentRoute = route
                    pages.retainedRoute = ""
                    pages.visibleRoute = route
                    pages.revealingRoute = ""
                    pages.revealTarget = ""
                    pages.revealSeq = 0
                    pages.targetReady = true
                }
                Timer {
                    id: revealTimer
                    interval: 150
                    repeat: false
                    onTriggered: pages.finishReveal(pages.revealTarget, pages.revealSeq)
                }
                onDisplayedChanged: pages.beginTransition(pages.displayed)
                Component.onCompleted: pages.beginTransition(pages.displayed)

                // Stable cold-start shell: shown only while no page (target or retained
                // old page) can be painted yet, so navigation never flashes an empty area.
                Rectangle {
                    id: pagePlaceholder
                    objectName: "shellPagePlaceholder"
                    anchors.fill: parent
                    z: 0
                    visible: pages.placeholderVisible
                    // Shared window background, not a forced opaque page colour:
                    // keep showArtwork's transparent artwork visible behind the shell.
                    color: theme.pageBackground
                    Column {
                        x: Math.round(26 * theme.scale)
                        y: Math.round(24 * theme.scale)
                        width: Math.max(0, parent.width - Math.round(52 * theme.scale))
                        spacing: Math.round(12 * theme.scale)
                        Rectangle {
                            width: Math.min(Math.round(240 * theme.scale), Math.max(80, parent.width * 0.32))
                            height: Math.round(22 * theme.scale)
                            radius: Math.round(7 * theme.scale)
                            color: theme.dark ? Qt.rgba(1, 1, 1, 0.07) : Qt.rgba(0.08, 0.1, 0.16, 0.055)
                        }
                        Rectangle {
                            width: Math.min(Math.round(420 * theme.scale), Math.max(120, parent.width * 0.52))
                            height: Math.round(12 * theme.scale)
                            radius: Math.round(6 * theme.scale)
                            color: theme.dark ? Qt.rgba(1, 1, 1, 0.045) : Qt.rgba(0.08, 0.1, 0.16, 0.038)
                        }
                        Rectangle {
                            width: parent.width
                            height: Math.max(120, parent.height * 0.38)
                            radius: Math.round(14 * theme.scale)
                            color: theme.dark ? Qt.rgba(1, 1, 1, 0.032) : Qt.rgba(0.08, 0.1, 0.16, 0.025)
                            border.width: 1
                            border.color: theme.lineSubtle
                        }
                    }
                }
                PageLoader { id: processingLoader; route: "processing"; file: "PreparationPage.qml" }
                PageLoader { id: tuningLoader; route: "tuning"; file: "TuningPage.qml"; panel: "tuning" }
                PageLoader { id: chorusLoader; route: "chorus"; file: "ChorusPage.qml"; panel: "chorus" }
                PageLoader { id: audiomixdownLoader; route: "audio_mixdown"; file: "MixdownPage.qml"; panel: "mixdown" }
                PageLoader { id: videomixdownLoader; route: "video_mixdown"; file: "DeliveryPage.qml"; panel: "delivery" }
                PageLoader { id: resultsLoader; route: "results"; file: "ResultsPage.qml" }
                PageLoader { id: updatesLoader; route: "updates"; file: "SettingsPage.qml"; panel: "support" }
                PageLoader { id: componentsLoader; route: "components"; file: "ComponentsPage.qml" }
                PageLoader { id: projectconvertLoader; route: "project_convert"; file: "ProjectConvertPage.qml"; panel: "converter" }
            }
        }

        // Interactive left-edge resize sash for ArtifactDrawer (260px ~ 480px)
        Item {
            id: drawerResizeSash
            objectName: "shellDrawerResizeHandle"
            visible: window.drawerDocked
            Layout.fillHeight: true
            Layout.preferredWidth: visible ? 6 : 0
            Layout.minimumWidth: visible ? 6 : 0
            Layout.maximumWidth: visible ? 6 : 0
            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                width: drawerSashArea.containsMouse || window.resizingDrawer ? 2 : 1
                color: drawerSashArea.containsMouse || window.resizingDrawer ? theme.accent : theme.glassBorderSubtle
                Behavior on color { enabled: !theme.reduceMotion; ColorAnimation { duration: 100 } }
            }
            MouseArea {
                id: drawerSashArea
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.SizeHorCursor
                property real startGlobalX: 0
                property real startWidth: 310
                onPressed: mouse => {
                    window.resizingDrawer = true
                    startGlobalX = mapToGlobal(mouse.x, mouse.y).x
                    startWidth = window.userDrawerWidth
                }
                onPositionChanged: mouse => {
                    if (!pressed) return
                    const dx = startGlobalX - mapToGlobal(mouse.x, mouse.y).x
                    const maxW = Math.min(480, Math.max(260, Math.round(window.width * 0.42)))
                    window.userDrawerWidth = Math.max(260, Math.min(maxW, Math.round(startWidth + dx)))
                }
                onReleased: window.resizingDrawer = false
                onCanceled: window.resizingDrawer = false
            }
        }

        Loader {
            id: artifactLoader
            objectName: "shellArtifactLoader"
            Layout.fillHeight: true
            property real dockWidth: window.drawerDocked ? window.userDrawerWidth : 0
            Layout.preferredWidth: dockWidth
            Layout.minimumWidth: dockWidth
            Layout.maximumWidth: dockWidth
            visible: window.drawerDocked || dockWidth > 0
            property bool visited: false
            active: window.drawerDocked || visited
            asynchronous: true
            onActiveChanged: if (active && !source.toString()) {
                setSource(Qt.resolvedUrl("core/ArtifactDrawer.qml"), {
                    theme: window.tokens,
                    controller: window.controller,
                    focusedStage: Qt.binding(() => window.focusedStage),
                    operations: Qt.binding(() => window.pipeline.map(step => ({
                        stage: step.stage, route: step.route, title: step.label,
                        operation: window.operationFor(step.stage)
                    })))
                })
            }
            onLoaded: visited = true
            Connections {
                target: artifactLoader.item
                function onCloseRequested() { window.drawerRequested = false; window.focusedStage = "" }
                function onStageRequested(route) { window.go(route) }
            }
            Behavior on dockWidth {
                enabled: !window.stageTool && !window.resizingDrawer && !theme.reduceMotion
                NumberAnimation { duration: theme.panelMotionMs; easing.type: Easing.OutCubic }
            }
        }
    }

    component PageLoader: Loader {
        id: pageLoader
        required property string route
        required property string file
        property string panel: ""
        objectName: "shellLoader_" + route
        width: parent.width
        height: parent.height
        // Target page always paints above the retained old page during a transition.
        z: selected ? 2 : 1
        readonly property bool selected: pages.displayed === route
        readonly property bool pageActive: selected
        property bool completed: false
        property bool visited: false
        property bool prefetched: false
        property real revealShift: Math.max(4, Math.min(6, 5 * theme.scale))
        // Pages hibernate via pageActive=false instead of being unloaded, preserving user state across tabs.
        asynchronous: true
        active: visited
        enabled: selected
        // Only pages.visibleRoute may paint, and it is set atomically before any
        // reveal starts. The target and retained branches are mutually exclusive
        // by `selected`, so two pages can never be visible at once.
        visible: (selected && status === Loader.Ready && pages.visibleRoute === route)
            || (!selected && route === pages.retainedRoute && pages.visibleRoute === route
                && status === Loader.Ready && route !== pages.displayed)
        // Subtle vertical content settle only; no whole-page opacity over the old
        // page. Target is always opaque when it first becomes visible.
        NumberAnimation {
            id: pageReveal
            target: pageLoader
            property: "y"
            from: pageLoader.revealShift
            to: 0
            duration: 140
            easing.type: Easing.OutCubic
        }
        function prepareReveal() {
            pageReveal.stop()
            opacity = 1
            y = revealShift
        }
        function startReveal() {
            pageReveal.stop()
            opacity = 1
            y = revealShift
            pageReveal.start()
        }
        function finishRevealVisual() {
            pageReveal.stop()
            opacity = 1
            y = 0
        }
        function prefetch() {
            if (prefetched || !completed)
                return
            prefetched = true
            // Genuinely pre-instantiate the page: visited=true makes it active (hidden,
            // because selected=false) so the first click only has to reveal a ready item.
            if (!visited && !source.toString())
                preload()
        }
        function preload() {
            if (!completed || visited)
                return
            visited = true
            if (!source.toString()) {
                const properties = { theme: window.theme, controller: panel ? window.controller[panel] : window.controller }
                if (["tuning", "chorus", "audio_mixdown"].includes(route))
                    properties.pageActive = Qt.binding(() => pageLoader.pageActive)
                setSource(Qt.resolvedUrl(file), properties)
            }
        }
        function loadWhenVisible() {
            if (!completed || !selected || visited) return
            if (pages.hasLoadingPage(route)) return
            preload()
        }
        onLoaded: {
            if (item && "keyboard" in item) item.keyboard = window.keyboard
            pages.notePageReady(route)
        }
        onStatusChanged: {
            if (status === Loader.Ready && item)
                pages.notePageReady(route)
            if (status !== Loader.Loading)
                Qt.callLater(pages.drainPendingPageLoad)
        }
        onSelectedChanged: {
            if (selected) {
                loadWhenVisible()
            } else {
                // A stale target must not keep a half-finished reveal transform.
                pageReveal.stop()
                opacity = 1
                y = 0
            }
        }
        Component.onCompleted: {
            completed = true
            loadWhenVisible()
        }
        Connections {
            target: pageLoader.item
            ignoreUnknownSignals: true


            function onTaskVideoRequested() { window.go("results") }
        }
    }

    Timer {
        interval: 1000
        running: window.previewLoading
        repeat: true
        onTriggered: window.previewElapsed = Math.max(0, Math.floor((Date.now() - window.previewStartedAt) / 1000))
    }

    Timer {
        interval: 250
        running: window.mixAway || window.chorusAway
        repeat: true
        triggeredOnStart: true
        onTriggered: window.bgPlayback = window.controller.backgroundPlaybackState()
    }

    Rectangle {
        id: island
        objectName: "shellActivityIsland"
        z: 40
        anchors.bottom: shellBody.bottom
        anchors.bottomMargin: window.transportPage ? 52 : 14
        x: shellBody.x + (stage.width - width) / 2
        readonly property var shownRows: [mixAwayRow, chorusAwayRow, bgTaskRow, mixPreviewRow, issueRow]
            .filter(row => row.requested)
        // The layout can only calculate child geometry after its parent is shown.
        visible: shownRows.length > 0
        width: Math.min(stage.width - 24, Math.max(0, ...shownRows.map(row => row.implicitWidth)) + 26)
        height: 18 + shownRows.reduce((sum, row) => sum + row.height, 0)
            + Math.max(0, shownRows.length - 1) * islandBody.spacing
        radius: 15
        color: theme.glassElevated
        border.width: 1
        border.color: theme.selectedLine
        // Soft elevated shadow under floating glass island
        Rectangle {
            z: -1
            anchors.fill: parent
            anchors.leftMargin: -2; anchors.rightMargin: -2
            anchors.topMargin: 2; anchors.bottomMargin: -6
            radius: parent.radius + 2
            color: theme.glassShadow
        }
        // Subtle vertical optical glass sheen
        Rectangle {
            visible: theme.glassEnabled
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, parent.radius - 1)
            gradient: Gradient {
                GradientStop { position: 0.0; color: theme.glassSheenTop }
                GradientStop { position: 0.45; color: "transparent" }
                GradientStop { position: 1.0; color: theme.glassSheenBottom }
            }
        }
        Rectangle {
            x: 16; y: 1; width: Math.max(0, parent.width - 32); height: 1
            color: theme.glassSpecular
        }
        Column {
            id: islandBody
            anchors.top: parent.top; anchors.topMargin: 9
            anchors.left: parent.left; anchors.right: parent.right; anchors.leftMargin: 13; anchors.rightMargin: 13
            spacing: 6
            IslandRow {
                id: mixAwayRow
                requested: window.mixAway
                audioLive: true
                seekable: window.bgPlayback.kind === "mixdown" && window.bgPlayback.durationSec > 0
                showProgress: seekable
                fraction: window.bgPlayback.kind === "mixdown" ? window.bgPlayback.fraction : 0
                title: (window.bgPlayback.title ? window.bgPlayback.title + " · " : "") + window.t("混音正在后台试听")
                detail: seekable ? (window.formatClock(window.bgPlayback.positionSec) + " / " + window.formatClock(window.bgPlayback.durationSec)) : ""
                tone: "ready"
                primaryLabel: window.t("返回混音")
                secondaryLabel: window.t("暂停")
                onPrimary: window.go("audio_mixdown")
                onSecondary: window.controller.pauseBackgroundMix()
                onSeekRequested: frac => window.controller.seekBackgroundPlayback(frac)
            }
            IslandRow {
                id: chorusAwayRow
                requested: window.chorusAway
                audioLive: true
                seekable: window.bgPlayback.kind === "chorus" && window.bgPlayback.durationSec > 0
                showProgress: seekable
                fraction: window.bgPlayback.kind === "chorus" ? window.bgPlayback.fraction : 0
                title: (window.bgPlayback.title ? window.bgPlayback.title + " · " : "") + window.t("人声修音正在后台试听")
                detail: seekable ? (window.formatClock(window.bgPlayback.positionSec) + " / " + window.formatClock(window.bgPlayback.durationSec)) : ""
                tone: "ready"
                primaryLabel: window.t("返回人声修音")
                secondaryLabel: window.t("暂停")
                onPrimary: window.go("chorus")
                onSecondary: window.controller.pauseBackgroundChorus()
                onSeekRequested: frac => window.controller.seekBackgroundPlayback(frac)
            }
            IslandRow {
                id: bgTaskRow
                objectName: "shellBackgroundTask"
                readonly property var task: window.foregroundOperation
                requested: !!task.id
                controlPrefix: "operation"
                title: [task.label, task.stepCount ? window.t("步骤 {0}").replace("{0}", task.stepCount) : "",
                        (task.cancelling || task.pausing) ? task.detail : (task.stepTitle || task.detail) === task.label
                            ? "" : task.stepTitle || task.detail].filter(Boolean).join(" · ")
                detail: [task.timing, task.stepCount || (task.unit !== "fraction" ? task.count : ""),
                         task.total ? Math.round(100 * task.fraction) + "%" : "", task.remaining]
                    .filter(Boolean).join(" · ")
                tone: "running"
                showProgress: true
                fraction: task.total ? task.fraction : -1
                diagnosticLabel: window.diagnosticsLabel()
                pauseLabel: task.canPause ? window.t("安全暂停") : ""
                pauseEnabled: !task.pausing && !task.cancelling
                primaryLabel: task.route && !window.sameSection(task.route, window.controller.route)
                    ? window.t("查看进度") : ""
                secondaryLabel: task.canCancel ? window.t("取消") : ""
                secondaryEnabled: !task.cancelling
                onPause: window.controller.pauseActiveOperation(task.id)
                onPrimary: window.openProgress(task)
                onSecondary: window.controller.cancelActiveOperation(task.id)
            }
            IslandRow {
                id: mixPreviewRow
                objectName: "shellMixPreviewActivity"
                requested: window.previewLoading
                controlPrefix: "preview"
                title: window.t("正在准备混音试听")
                detail: window.elapsedText(window.previewElapsed)
                tone: "running"
                showProgress: !window.foregroundOperation.id
                diagnosticLabel: window.foregroundOperation.id ? "" : window.diagnosticsLabel()
                primaryLabel: window.previewAway ? window.t("查看进度") : ""
                secondaryLabel: window.t("取消")
                onPrimary: window.go("audio_mixdown")
                onSecondary: window.controller.cancelBackgroundMixPreview()
            }
            IslandRow {
                id: issueRow
                requested: !!window.issue.id || (!!window.shellNotice && !window.operationCount)
                controlPrefix: "issue"
                readonly property bool isErrorNotice: !!window.issue.id
                    || String(window.shellNotice || "").indexOf("未完成") >= 0
                    || String(window.shellNotice || "").indexOf("失败") >= 0
                title: window.issue.title || window.shellNotice
                detail: window.issue.hint || ""
                tone: isErrorNotice ? "error" : "ready"
                diagnosticLabel: isErrorNotice ? window.t("本机诊断") : ""
                feedbackLabel: isErrorNotice ? window.t("反馈此问题") : ""
                primaryLabel: window.issue.route && !window.sameSection(window.issue.route, window.controller.route)
                    ? window.t("查看工作区") : ""
                secondaryLabel: window.t("关闭")
                onPrimary: window.openProgress(window.issue)
                onSecondary: window.controller.dismissOperationIssue(window.issue.id || "")
            }
        }
    }

    component IslandRow: RowLayout {
        id: islandRow
        property string title
        property string detail
        property string tone
        property string controlPrefix: ""
        property string diagnosticLabel: ""
        property string feedbackLabel: ""
        property string pauseLabel: ""
        property bool pauseEnabled: true
        property string primaryLabel
        property string secondaryLabel
        property bool secondaryEnabled: true
        property bool showProgress: false
        property bool audioLive: false
        property bool seekable: false
        property real fraction: -1
        required property bool requested
        signal pause()
        signal primary()
        signal secondary()
        signal seekRequested(real fraction)
        visible: requested
        width: parent.width
        height: Math.max(implicitHeight, (showProgress ? 46 : 30) * theme.scale)
        spacing: 9
        UiStatusDot {
            visible: !islandRow.audioLive
            theme: window.tokens; state: islandRow.tone
            pulse: state === "ready" || state === "running"
        }
        // Subtle 3-bar animated mini audio visualizer for background transport
        Row {
            visible: islandRow.audioLive
            spacing: 2
            Layout.alignment: Qt.AlignVCenter
            Repeater {
                model: [
                    {lo: 4, hi: 13, dur: 460},
                    {lo: 6, hi: 15, dur: 380},
                    {lo: 3, hi: 11, dur: 520}
                ]
                delegate: Item {
                    required property var modelData
                    width: 3; height: 15
                    Rectangle {
                        id: eqBar
                        anchors.bottom: parent.bottom
                        width: 3
                        height: theme.reduceMotion ? Math.round((modelData.lo + modelData.hi) / 2) : modelData.lo
                        radius: 1.5
                        color: theme.accent
                        SequentialAnimation on height {
                            running: islandRow.audioLive && islandRow.requested && !theme.reduceMotion
                            loops: Animation.Infinite
                            NumberAnimation { to: modelData.hi; duration: modelData.dur; easing.type: Easing.InOutSine }
                            NumberAnimation { to: modelData.lo; duration: modelData.dur; easing.type: Easing.InOutSine }
                        }
                    }
                }
            }
        }
        ColumnLayout {
            Layout.fillWidth: true
            Layout.preferredWidth: islandRow.showProgress ? 410 : 285
            Layout.minimumWidth: 110
            spacing: 3
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Label {
                    Layout.fillWidth: true
                    objectName: islandRow.controlPrefix + "Headline"
                    text: islandRow.title; color: theme.text; font.pixelSize: 13
                    HoverHandler { id: islandTitleHover }
                    ToolTip.visible: islandTitleHover.hovered && truncated
                    ToolTip.delay: 500
                    ToolTip.text: text
                    wrapMode: Text.Wrap
                    Accessible.description: islandRow.detail
                }
                Label {
                    visible: islandRow.audioLive && !!islandRow.detail
                    text: islandRow.detail
                    color: theme.muted
                    font.family: theme.monoFont
                    font.pixelSize: 11
                    font.features: ({"tnum": 1})
                }
            }
            Label {
                visible: !islandRow.audioLive && !!text
                Layout.fillWidth: true
                objectName: islandRow.controlPrefix + "Timing"
                text: islandRow.detail; color: theme.muted; font.pixelSize: 12
                font.family: islandRow.showProgress ? theme.monoFont : theme.uiFont
                wrapMode: Text.Wrap
            }
            Item {
                visible: islandRow.showProgress
                Layout.fillWidth: true
                implicitHeight: islandRow.seekable ? 12 : 6
                UiProgressBar {
                    anchors.left: parent.left; anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    theme: window.tokens
                    objectName: islandRow.controlPrefix + "Progress"
                    indeterminate: islandRow.fraction < 0
                    value: Math.max(0, islandRow.fraction)
                }
                MouseArea {
                    enabled: islandRow.seekable
                    anchors.fill: parent
                    cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: mouse => {
                        if (width > 0) islandRow.seekRequested(Math.max(0, Math.min(1, mouse.x / width)))
                    }
                }
            }
        }
        UiButton {
            objectName: islandRow.controlPrefix + "Diagnostics"
            visible: !!text
            theme: window.tokens; quiet: true; leadingGlyph: "activity"; text: islandRow.diagnosticLabel
            onClicked: window.controller.support.showDiagnostics()
        }
        UiButton {
            objectName: islandRow.controlPrefix + "Feedback"
            visible: !!text
            theme: window.tokens; primary: islandRow.tone === "error"; quiet: islandRow.tone !== "error"
            leadingGlyph: "feedback"; text: islandRow.feedbackLabel
            onClicked: window.controller.support.openFailureFeedbackDialog("app_error_bar")
        }
        UiButton {
            objectName: islandRow.controlPrefix + "Pause"
            visible: !!text; enabled: islandRow.pauseEnabled
            theme: window.tokens; quiet: true; text: islandRow.pauseLabel
            onClicked: islandRow.pause()
        }
        UiButton {
            objectName: islandRow.controlPrefix + "Secondary"
            visible: !!text; enabled: islandRow.secondaryEnabled
            theme: window.tokens; quiet: true; text: islandRow.secondaryLabel
            onClicked: islandRow.secondary()
        }
        UiButton {
            objectName: islandRow.controlPrefix + "Primary"
            visible: !!text; theme: window.tokens; text: islandRow.primaryLabel
            onClicked: islandRow.primary()
        }
    }

    Loader {
        id: shortcutSheet
        objectName: "shellShortcutSheetLoader"
        active: false
        Component.onCompleted: setSource(Qt.resolvedUrl("ShortcutSheetDialog.qml"), {theme: window.tokens, controller: window.keyboard})
        onLoaded: item.open()
    }
    Loader {
        id: startupCards
        property bool showingGuide: false
        property bool showingUpdate: false
        active: showingGuide || showingUpdate
        Component.onCompleted: setSource(Qt.resolvedUrl("StartupCards.qml"), {theme: window.tokens, controller: window.controller})
        onLoaded: {
            if (showingGuide) item.openGuide()
            if (showingUpdate) item.openUpdate()
        }
    }
    Connections {
        target: window.controller
        function onQuickGuideRequested() {
            if (startupCards.item) startupCards.item.openGuide()
            else startupCards.showingGuide = true
        }
        function onUserManualRequested() {
            window.openUserManual()
        }
        function onUpdateReminderRequested() {
            if (startupCards.item) startupCards.item.openUpdate()
            else startupCards.showingUpdate = true
        }
    }
    GlobalDropOverlay {
        theme: window.tokens; controller: window.controller
        z: window.sameSection(window.controller.route, "video_mixdown") || window.controller.route === "tuning" ? -1 : 0
    }
    UiToastStack { theme: window.tokens; controller: window.controller; blurSource: shellBody }

    Loader {
        id: userManualLoader
        // Keep the callback context alive through deferred dialog handoffs.
        active: false
        sourceComponent: UiDialog {
            id: userManualDialog
            objectName: "quickUserManualDialog"
            theme: window.tokens
            property bool showFullGuide: false
            width: Math.min(720, window.width - 64)
            height: Math.min(600, window.height - 96)
            title: window.t("VWA 使用指南")
            onClosed: userManualDialog.showFullGuide = false
            contentItem: ColumnLayout {
                spacing: 10
                ScrollView {
                    id: manualScroll
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    Text {
                        width: userManualDialog.availableWidth - 16
                        wrapMode: Text.Wrap
                        textFormat: Text.RichText
                        color: window.theme.text
                        linkColor: window.theme.accent
                        font.family: window.theme.uiFont
                        font.pixelSize: window.theme.fontBody
                        text: userManualDialog.visible ? window.controller.userManualHtml(window.theme.dark, userManualDialog.showFullGuide) : ""
                        onLinkActivated: function(link) {
                            if (link && link.indexOf("http") === 0) Qt.openUrlExternally(link)
                            else if (link && link.indexOf("UserGuide") >= 0) {
                                userManualDialog.showFullGuide = true
                                manualScroll.ScrollBar.vertical.position = 0
                            } else if (link && link.indexOf("QuickStart") >= 0) {
                                userManualDialog.showFullGuide = false
                                manualScroll.ScrollBar.vertical.position = 0
                            } else if (link && link.indexOf("ROADMAP") >= 0) {
                                Qt.openUrlExternally("https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/blob/main/docs/ROADMAP.md")
                            }
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    UiButton {
                        theme: window.tokens; quiet: true
                        text: userManualDialog.showFullGuide ? window.t("返回快速上手") : window.t("打开完整指南")
                        onClicked: {
                            userManualDialog.showFullGuide = !userManualDialog.showFullGuide
                            manualScroll.ScrollBar.vertical.position = 0
                        }
                    }
                    UiButton {
                        theme: window.tokens; quiet: true
                        text: window.t("在线图文版")
                        onClicked: Qt.openUrlExternally("https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/blob/main/docs/UserGuide.zh-CN.md")
                    }
                    UiButton {
                        theme: window.tokens; quiet: true
                        text: window.t("查看快捷键")
                        onClicked: userManualDialog.openAfterClosed(() => window.showShortcutSheet(false))
                    }
                    UiButton {
                        objectName: "manualFeedbackButton"
                        theme: window.tokens; quiet: true; leadingGlyph: "feedback"
                        text: window.t("在线反馈")
                        onClicked: userManualDialog.openAfterClosed(() => window.controller.support.openFeedbackDialog("help", "", "app_settings"))
                    }
                    Item { Layout.fillWidth: true }
                    UiButton {
                        theme: window.tokens; primary: true
                        text: window.t("关闭")
                        onClicked: userManualDialog.close()
                    }
                }
            }
        }
        onLoaded: item.open()
    }

    Loader {
        id: diagnosticsLoader
        active: window.controller.shellDiagnosticsOpen || visited
        property bool visited: false
        Component.onCompleted: setSource(Qt.resolvedUrl("DiagnosticsDialog.qml"), {
            theme: window.tokens, controller: Qt.binding(() => window.controller.support)
        })
        onLoaded: visited = true
    }

    Loader {
        id: feedbackLoader
        active: window.controller.shellFeedbackOpen || visited
        property bool visited: false
        Component.onCompleted: setSource(Qt.resolvedUrl("FeedbackDialog.qml"), {
            theme: window.tokens,
            support: Qt.binding(() => window.controller.support),
            feedback: Qt.binding(() => window.controller.support.feedback)
        })
        onLoaded: visited = true
    }

    ParallelAnimation {
        id: shellEnterAnim
        NumberAnimation { target: window.contentItem; property: "opacity"; from: 0; to: 1; duration: 150; easing.type: Easing.OutCubic }
        NumberAnimation { target: window.contentItem; property: "scale"; from: 0.985; to: 1.0; duration: 150; easing.type: Easing.OutCubic }
    }

    ParallelAnimation {
        id: shellExitAnim
        NumberAnimation { target: window.contentItem; property: "opacity"; to: 0; duration: 120; easing.type: Easing.InCubic }
        NumberAnimation { target: window.contentItem; property: "scale"; to: 0.985; duration: 120; easing.type: Easing.InCubic }
        onFinished: {
            window.closingAnimRunning = false
            window.allowClose = true
            window.close()
        }
    }

    Component.onCompleted: {
        if (window.requestedRoute === "")
            window.requestedRoute = window.normalizeRoute(window.controller.route)
        if (window.showWindow && !VwaTheme.reduceMotion) {
            window.contentItem.transformOrigin = Item.Center
            window.contentItem.opacity = 0
            window.contentItem.scale = 0.985
            shellEnterAnim.start()
        }
    }

    property bool pendingExitConfirmation: false
    Connections {
        target: VwaTheme
        function onHasActiveModalChanged() {
            if (window.pendingExitConfirmation && !VwaTheme.hasActiveModal) {
                window.pendingExitConfirmation = false
                Qt.callLater(() => window.close())
            }
        }
    }
    function confirmExit(prompt) {
        if (prompt.visible) return
        VwaTheme.closePageModalsRequested()
        if (VwaTheme.hasActiveModal)
            pendingExitConfirmation = true
        else
            prompt.open()
    }

    onClosing: function(event) {
        if (window.closingAnimRunning) {
            event.accepted = false
            return
        }
        if ((controller.hasActiveOperations || controller.mixPreviewLoading) && !closingAfterTask) {
            event.accepted = false
            window.confirmExit(exitDialog)
        } else if (controller.chorusHasUnsavedChanges && !discardChorusOnExit) {
            event.accepted = false
            window.confirmExit(chorusExitDialog)
        } else if (!window.allowClose && window.showWindow && !VwaTheme.reduceMotion) {
            event.accepted = false
            window.closingAnimRunning = true
            controller.flushDraftsForClose()
            window.contentItem.transformOrigin = Item.Center
            shellExitAnim.start()
        } else {
            if (!window.allowClose)
                controller.flushDraftsForClose()
        }
    }

    UiDialog {
        id: safeExitDialog
        pageScoped: false
        objectName: "safeExitDialog"
        theme: window.tokens
        title: window.controller.text("安全保存并退出")
        standardButtons: Dialog.NoButton
        ColumnLayout {
            width: Math.min(380, window.width - 72)
            spacing: 12
            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: window.controller.text("将立即保存当前全部草稿与修音工程，安全收尾正在运行的后台任务后退出。")
                color: theme.text
                font.pixelSize: theme.fontBody
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                UiButton {
                    theme: window.tokens
                    quiet: true
                    text: window.controller.text("仅保存不退出")
                    onClicked: {
                        window.controller.saveAllAndFlush()
                        safeExitDialog.close()
                    }
                }
                Item { Layout.fillWidth: true }
                UiButton {
                    theme: window.tokens
                    text: window.controller.text("取消")
                    onClicked: safeExitDialog.close()
                }
                UiButton {
                    objectName: "safeExitConfirmButton"
                    theme: window.tokens
                    primary: true
                    text: window.controller.text("保存并退出")
                    onClicked: {
                        safeExitDialog.close()
                        if (window.controller.safeSaveAndClose())
                            window.discardChorusOnExit = true
                    }
                }
            }
        }
    }

    UiDialog {
        id: chorusExitDialog
        pageScoped: false
        objectName: "chorusExitDialog"
        theme: window.tokens
        title: window.controller.text("修音工程有未保存修改")
        standardButtons: Dialog.NoButton
        ColumnLayout {
            width: Math.min(380, window.width - 72)
            spacing: 12
            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: window.controller.text("建议先自动保存修音工程与各页草稿后再退出，避免丢失进度。")
                color: theme.text
                font.pixelSize: theme.fontBody
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                UiButton {
                    theme: window.tokens
                    quiet: true
                    text: window.controller.text("放弃修改")
                    onClicked: {
                        window.discardChorusOnExit = true
                        chorusExitDialog.close()
                        window.close()
                    }
                }
                Item { Layout.fillWidth: true }
                UiButton {
                    theme: window.tokens
                    text: window.controller.text("取消")
                    onClicked: {
                        window.closingAfterTask = false
                        window.controller.cancelPendingExit()
                        chorusExitDialog.close()
                    }
                }
                UiButton {
                    objectName: "chorusSaveAndExitButton"
                    theme: window.tokens
                    primary: true
                    text: window.controller.text("保存并退出")
                    onClicked: {
                        chorusExitDialog.close()
                        if (window.controller.safeSaveAndClose())
                            window.discardChorusOnExit = true
                    }
                }
            }
        }
        onRejected: {
            window.closingAfterTask = false
            window.controller.cancelPendingExit()
        }
    }

    UiDialog {
        id: exitDialog
        pageScoped: false
        objectName: "activeTaskExitDialog"
        closePolicy: Popup.CloseOnEscape
        width: Math.min(parent.width - 36, Math.round(430 * theme.scale))
        height: exitBody.implicitHeight + topPadding + bottomPadding
        padding: Math.round(16 * theme.scale)
        contentItem: Column {
            id: exitBody
            spacing: Math.round(12 * theme.scale)
            Text {
                width: exitDialog.availableWidth
                text: window.controller.text("任务正在运行")
                color: theme.text
                font.pixelSize: Math.round(16 * theme.scale)
                font.weight: Font.DemiBold
                wrapMode: Text.WordWrap
            }
            Text {
                width: exitDialog.availableWidth
                text: window.controller.text("可以继续等待，或安全保存各页草稿并在收尾当前任务后退出。")
                wrapMode: Text.WordWrap
                color: theme.text
                font.pixelSize: Math.round(14 * theme.scale)
            }
            RowLayout {
                width: exitDialog.availableWidth
                spacing: 8
                UiButton {
                    objectName: "activeTaskCancelAndExit"
                    theme: window.tokens
                    quiet: true
                    text: window.controller.text("直接取消退出")
                    onClicked: {
                        exitDialog.close()
                        window.controller.cancelAndClose()
                    }
                }
                Item { Layout.fillWidth: true }
                UiButton {
                    objectName: "activeTaskSafeSaveExit"
                    theme: window.tokens
                    text: window.controller.text("安全保存并退出")
                    onClicked: {
                        exitDialog.close()
                        if (window.controller.safeSaveAndClose())
                            window.discardChorusOnExit = true
                    }
                }
                UiButton {
                    id: keepRunning
                    objectName: "activeTaskKeepRunning"
                    theme: window.tokens
                    primary: true
                    text: window.controller.text("继续等待")
                    onClicked: {
                        window.closingAfterTask = false
                        window.controller.cancelPendingExit()
                        exitDialog.close()
                    }
                }
            }
        }
        onOpened: keepRunning.forceActiveFocus()
    }

    Connections {
        target: window.controller
        function onCloseReady() {
            if (window.closingAnimRunning) return
            window.closingAfterTask = true
            window.close()
        }
    }

    // Native 8-edge resize zones for frameless windowed mode (Windows uses native WM_NCHITTEST)
    Item {
        id: framelessResizeGrips
        anchors.fill: parent
        visible: !window.isMaximized && Qt.platform.os !== "windows"
        z: 100
        readonly property int edge: 5
        readonly property int corner: 10

        MouseArea { anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; anchors.leftMargin: parent.corner; anchors.rightMargin: parent.corner; height: parent.edge; cursorShape: Qt.SizeVerCursor; onPressed: window.startSystemResize(Qt.TopEdge) }
        MouseArea { anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.leftMargin: parent.corner; anchors.rightMargin: parent.corner; height: parent.edge; cursorShape: Qt.SizeVerCursor; onPressed: window.startSystemResize(Qt.BottomEdge) }
        MouseArea { anchors.top: parent.top; anchors.bottom: parent.bottom; anchors.left: parent.left; anchors.topMargin: parent.corner; anchors.bottomMargin: parent.corner; width: parent.edge; cursorShape: Qt.SizeHorCursor; onPressed: window.startSystemResize(Qt.LeftEdge) }
        MouseArea { anchors.top: parent.top; anchors.bottom: parent.bottom; anchors.right: parent.right; anchors.topMargin: parent.corner; anchors.bottomMargin: parent.corner; width: parent.edge; cursorShape: Qt.SizeHorCursor; onPressed: window.startSystemResize(Qt.RightEdge) }
        MouseArea { anchors.left: parent.left; anchors.top: parent.top; width: parent.corner; height: parent.corner; cursorShape: Qt.SizeFDiagCursor; onPressed: window.startSystemResize(Qt.TopEdge | Qt.LeftEdge) }
        MouseArea { anchors.right: parent.right; anchors.top: parent.top; width: parent.corner; height: parent.corner; cursorShape: Qt.SizeBDiagCursor; onPressed: window.startSystemResize(Qt.TopEdge | Qt.RightEdge) }
        MouseArea { anchors.left: parent.left; anchors.bottom: parent.bottom; width: parent.corner; height: parent.corner; cursorShape: Qt.SizeBDiagCursor; onPressed: window.startSystemResize(Qt.BottomEdge | Qt.LeftEdge) }
        MouseArea { anchors.right: parent.right; anchors.bottom: parent.bottom; width: parent.corner; height: parent.corner; cursorShape: Qt.SizeFDiagCursor; onPressed: window.startSystemResize(Qt.BottomEdge | Qt.RightEdge) }
    }

    // Crisp 1px studio outer hairline when windowed
    Rectangle {
        anchors.fill: parent
        visible: !window.isMaximized
        z: 101
        color: "transparent"
        border.width: 1
        border.color: theme.glassBorder
    }
}
