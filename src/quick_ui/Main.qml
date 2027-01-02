import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import VwaTheme
import "core"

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
        focusMode = !focusMode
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
        {stage: "delivery", route: "video_mixdown", label: window.t("PV 制作")}
    ].filter(step => window.showChorus || step.route !== "chorus")

    readonly property var navGroups: [
        {label: window.t("前期与人声"), pages: [
            {route: "processing", label: window.t("分离与扒谱"), short: window.t("扒谱"), icon: "nav_processing"},
            {route: "tuning", label: window.t("校对与快速调教"), short: window.t("校对"), icon: "nav_tuning"},
            {route: "chorus", label: window.t("真人人声修音"), short: window.t("修音"), icon: "nav_chorus"}
        ].filter(item => window.showChorus || item.route !== "chorus")},
        {label: window.t("混音与 PV"), pages: [
            {route: "audio_mixdown", label: window.t("混音"), short: window.t("混音"), icon: "nav_mixdown"},
            {route: "video_mixdown", label: window.t("PV 制作"), short: window.t("PV"), icon: "nav_video"},
            {route: "publishing", label: window.t("投稿打包"), short: window.t("投稿"), icon: "nav_publishing"}
        ]},
        {label: window.t("工具与系统"), pages: [
            {route: "project_convert", label: window.t("格式互转"), short: window.t("互转"), icon: "nav_convert"},
            {route: "results", label: window.t("历史工程"), short: window.t("历史"), icon: "nav_results"},
            {route: "updates", label: window.t("设置"), short: window.t("设置"), icon: "nav_settings"}
        ]}
    ]

    property string workPage: controller.isStageTool(controller.route) ? "processing" : controller.route
    readonly property string stageTool: controller.isStageTool(controller.route) ? controller.route : ""
    // Local, optimistic navigation state coalescing rapid clicks to the latest target.
    property string requestedRoute: ""
    readonly property string pendingRoute: window.navCommitQueued ? window.navQueuedRoute : ""
    readonly property string targetRoute: window.requestedRoute !== ""
        ? window.requestedRoute
        : (window.stageTool || window.workPage)
    readonly property string activeWorkPage: {
        const route = window.requestedRoute !== "" ? window.requestedRoute : window.workPage
        if (window.controller.isStageTool(route))
            return window.workPage
        return route
    }
    property int navRequestId: 0
    property int navQueuedId: 0
    property string navQueuedRoute: ""
    property bool navCommitQueued: false
    property bool navCalling: false
    property bool navSignalDuringCall: false
    property var pageReadyActions: []

    property bool closingAfterTask: false
    property bool discardChorusOnExit: false
    property bool allowClose: false
    property bool closingAnimRunning: false
    property bool pendingExitConfirmation: false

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
    function openSafeExit() { exitDialogs.openSafeExit() }
    function openChorusNextIssue() {
        go("chorus")
        afterPageReady("chorus", () => {
            const item = chorusLoader.item
            if (item) item.nextIssue()
        })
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
    Binding { target: VwaTheme; property: "accentPalette"; value: String(window.preferences.accent_palette || "prism_frost") }
    Binding { target: VwaTheme; property: "hardwareEffects"; value: window.hardwareEffects }
    Binding { target: VwaTheme; property: "translator"; value: window.controller }
    Binding { target: VwaTheme; property: "backdropSource"; value: shellBackdropProxy }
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
        return a === b
    }
    function normalizeRoute(route) {
        const value = String(route || "")
        if (value === "tuning_workshop") return "tuning"
        return value
    }
    function go(route) {
        songPopover.close()
        spotlight.close()
        stagePeekPopover.close()
        if (!route) return
        VwaTheme.closePageModalsRequested()
        const raw = String(route)
        window.navRequestId += 1
        window.requestedRoute = window.normalizeRoute(raw)
        window.navQueuedId = window.navRequestId
        window.navQueuedRoute = raw
        if (!window.navCommitQueued) {
            window.navCommitQueued = true
            Qt.callLater(function() { window.commitNavigation() })
        }
    }
    function commitNavigation() {
        if (!window.navCommitQueued) return
        window.navCommitQueued = false
        const raw = window.navQueuedRoute
        const seq = window.navQueuedId
        window.navQueuedRoute = ""
        if (!raw) return
        window.navCalling = true
        window.navSignalDuringCall = false
        try {
            window.controller.navigate(raw)
        } finally {
            window.navCalling = false
        }
        if (window.navRequestId === seq && !window.navSignalDuringCall) {
            Qt.callLater(function() {
                if (window.navCommitQueued || window.navRequestId !== seq) return
                window.reconcileNavigation()
            })
        }
    }
    function reconcileNavigation() {
        if (window.navCommitQueued) return
        const route = window.normalizeRoute(window.controller.route)
        if (window.requestedRoute !== route)
            window.requestedRoute = route
    }
    function afterPageReady(route, action) {
        if (typeof action !== "function") return
        const loader = pages.loaderFor(route)
        if (loader && loader.selected && loader.item && loader.status === Loader.Ready) {
            action()
            return
        }
        window.pageReadyActions = window.pageReadyActions.concat([{ route: route, action: action }])
    }
    function flushPageReadyActions(route) {
        if (!window.pageReadyActions.length) return
        const pending = []
        for (const entry of window.pageReadyActions) {
            if (entry.route === route) entry.action()
            else pending.push(entry)
        }
        window.pageReadyActions = pending
    }
    function setTool(route) {
        if (stageTool === route) controller.navigate(workPage)
        else controller.openStageTool(route, workPage)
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
        songPopover.openTab(1, stage || "")
    }
    function toggleArtifacts() {
        if (songPopover.item && songPopover.item.visible && songPopover.item.currentTab === 1)
            songPopover.close()
        else
            songPopover.openTab(1, "")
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

    // --- Global Application Shortcuts (all gated by !VwaTheme.hasActiveModal) ---
    Shortcut {
        sequences: window.standardShortcutKeys.spotlight
        context: Qt.ApplicationShortcut
        enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording
        onActivated: {
            if (spotlight.item && spotlight.item.visible) spotlight.close()
            else { songPopover.close(); spotlight.open() }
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
        enabled: !VwaTheme.hasActiveModal && !window.keyboard.shortcutRecording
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
        enabled: !VwaTheme.hasActiveModal && !VwaTheme.hasActiveOverlay && !window.keyboard.shortcutRecording && !!window.stageTool
            && !(songPopover.item && songPopover.item.visible)
            && !exitDialogs.anyExitDialogVisible
            && !(spotlight.item && spotlight.item.visible)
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

    // --- Shared Backdrop Proxy (z: 0): Ambient Field + Workspace Stage ---
    // Aligned 1:1 to window (0, 0) so all Layer 2 Liquid Glass overlays on Overlay.overlay
    // or higher z-layers sample beneath themselves without recursion or coordinate drift.
    Item {
        id: shellBackdropProxy
        objectName: "shellBackdropProxy"
        anchors.fill: parent
        z: 0
        Component.onDestruction: {
            if (VwaTheme.backdropSource === shellBackdropProxy)
                VwaTheme.backdropSource = null
        }

        ShellAmbientBackdrop {
            anchors.fill: parent
            theme: window.tokens
            assets: window.assets
        }

        Item {
            id: shellBody
            anchors.top: parent.top
            anchors.topMargin: topBar.height
            anchors.bottom: parent.bottom
            anchors.left: parent.left
            anchors.leftMargin: sidebar.width
            anchors.right: parent.right

            ColumnLayout {
                id: stage
                objectName: "workspaceStage"
                anchors.fill: parent
                spacing: 0

                // Pending ready-to-install update banner
                UiSurface {
                    id: pendingUpdateBanner; objectName: "shellPendingUpdateBanner"
                    readonly property var up: window.controller.shellUpdateBanner
                    readonly property bool active: !window.stageTool && !!up.pending_banner_visible
                    visible: active; Layout.fillWidth: true; theme: window.tokens; tier: "elevated"; radius: 0; showShadow: false
                    implicitHeight: active ? pendingUpdateRow.implicitHeight + Math.round(14 * theme.scale) : 0
                    Rectangle { anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom; width: 3; color: theme.success }
                    RowLayout {
                        id: pendingUpdateRow; anchors.fill: parent
                        anchors.leftMargin: Math.round(14 * theme.scale); anchors.rightMargin: Math.round(14 * theme.scale)
                        spacing: Math.round(10 * theme.scale)
                        UiStatusDot { theme: window.tokens; state: "ready" }
                        UiText {
                            Layout.fillWidth: true; theme: window.tokens; font.pixelSize: theme.fontSm; elide: Text.ElideRight
                            text: window.t("新版本 v{0} 更新已准备就绪").replace("{0}", String(pendingUpdateBanner.up.pending_version || pendingUpdateBanner.up.version || "").replace(/^v/, ""))
                        }
                        UiButton {
                            objectName: "pendingUpdateInstallButton"; theme: window.tokens; primary: true
                            enabled: !!pendingUpdateBanner.up.pending_banner_visible && !pendingUpdateBanner.up.work_busy
                            implicitHeight: Math.round(28 * theme.scale); text: window.t("立即重启并安装")
                            onClicked: window.controller.support.applyUpdate()
                        }
                        UiButton {
                            objectName: "pendingUpdateLaterButton"; theme: window.tokens; quiet: true
                            implicitHeight: Math.round(28 * theme.scale); text: window.t("稍后")
                            onClicked: window.controller.support.dismissPendingBanner()
                        }
                    }
                }

                // Large resumable background update banner
                UiSurface {
                    id: largeUpdateBanner; objectName: "shellLargeUpdateBanner"
                    property bool dismissed: false
                    readonly property var up: window.controller.shellUpdateBanner
                    readonly property bool active: !window.stageTool && !pendingUpdateBanner.active
                        && !dismissed && !!up.large_update_available && up.silent_download_state !== "downloading"
                    visible: active; Layout.fillWidth: true; theme: window.tokens; tier: "elevated"; radius: 0; showShadow: false
                    implicitHeight: active ? largeUpdateRow.implicitHeight + Math.round(14 * theme.scale) : 0
                    Rectangle { anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom; width: 3; color: theme.warning }
                    RowLayout {
                        id: largeUpdateRow; anchors.fill: parent
                        anchors.leftMargin: Math.round(14 * theme.scale); anchors.rightMargin: Math.round(14 * theme.scale)
                        spacing: Math.round(10 * theme.scale)
                        UiStatusDot { theme: window.tokens; state: "warning" }
                        UiText {
                            Layout.fillWidth: true; theme: window.tokens; font.pixelSize: theme.fontSm; elide: Text.ElideRight
                            text: window.t("发现较大体积更新 v{0}（{1}），可开启后台断点续传下载")
                                .replace("{0}", String(largeUpdateBanner.up.version || "").replace(/^v/, ""))
                                .replace("{1}", String(largeUpdateBanner.up.large_update_size || ""))
                        }
                        UiButton {
                            objectName: "largeUpdateDownloadButton"; theme: window.tokens; primary: true
                            implicitHeight: Math.round(28 * theme.scale); text: window.t("后台下载")
                            onClicked: { largeUpdateBanner.dismissed = true; window.controller.support.startBackgroundUpdateDownload() }
                        }
                        UiButton {
                            objectName: "largeUpdateLaterButton"; theme: window.tokens; quiet: true
                            implicitHeight: Math.round(28 * theme.scale); text: window.t("稍后")
                            onClicked: largeUpdateBanner.dismissed = true
                        }
                    }
                }

                // Auto software-rendering fallback notice with one-click hardware acceleration reset
                UiSurface {
                    id: renderFallbackBanner; objectName: "shellRenderFallbackBanner"
                    readonly property var up: window.controller.shellUpdateBanner
                    readonly property bool active: !window.stageTool && !!up.render_fallback_active
                    visible: active; Layout.fillWidth: true; theme: window.tokens; tier: "elevated"; radius: 0; showShadow: false
                    implicitHeight: active ? renderFallbackRow.implicitHeight + Math.round(14 * theme.scale) : 0
                    Rectangle { anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom; width: 3; color: theme.warning }
                    RowLayout {
                        id: renderFallbackRow; anchors.fill: parent
                        anchors.leftMargin: Math.round(14 * theme.scale); anchors.rightMargin: Math.round(14 * theme.scale)
                        spacing: Math.round(10 * theme.scale)
                        UiStatusDot { theme: window.tokens; state: "warning" }
                        UiText {
                            Layout.fillWidth: true; theme: window.tokens; font.pixelSize: theme.fontSm; elide: Text.ElideRight
                            text: window.t("检测到多次启动渲染异常，当前已自动切换为软件兼容渲染。")
                        }
                        UiButton {
                            objectName: "renderFallbackResetButton"; theme: window.tokens; primary: true
                            implicitHeight: Math.round(28 * theme.scale); text: window.t("重试硬件加速")
                            onClicked: window.controller.support.resetRenderFallback()
                        }
                        UiButton {
                            objectName: "renderFallbackDismissButton"; theme: window.tokens; quiet: true
                            implicitHeight: Math.round(28 * theme.scale); text: window.t("稍后")
                            onClicked: window.controller.support.dismissRenderFallbackBanner()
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

                    readonly property string displayed: window.targetRoute
                    property string currentRoute: ""
                    property string retainedRoute: ""
                    property string revealingRoute: ""
                    property string visibleRoute: ""
                    property string revealTarget: ""
                    property int transitionSeq: 0
                    property int revealSeq: 0
                    property bool targetReady: false
                    onTargetReadyChanged: {
                        if (targetReady && window.waitForPage)
                            Qt.callLater(window.revealWorkspace)
                    }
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
                            if (Date.now() - lastActivityMs < 1200 || pages.hasLoadingPage(""))
                                return
                            const c = window.controller
                            if (c.loading || c.workBusy || c.componentBusy || c.taskLoading
                                    || (c.activeOperations || []).length > 0)
                                return
                            if (!warmed) { warmed = true; c.warmPanelModules(); return }
                            while (cursor < prefetchRoutes.length) {
                                const loader = pages.loaderFor(prefetchRoutes[cursor])
                                if (!loader) { cursor += 1; continue }
                                if (!loader.prefetched) { loader.prefetch(); return }
                                if (loader.status === Loader.Loading) return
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
                        processing: processingLoader, tuning: tuningLoader, chorus: chorusLoader,
                        audio_mixdown: audiomixdownLoader, video_mixdown: videomixdownLoader, publishing: publishingLoader,
                        results: resultsLoader, updates: updatesLoader,
                        components: componentsLoader, project_convert: projectconvertLoader
                    })
                    function loaderFor(route) { return routeLoaders[route] || null }
                    function hasLoadingPage(excludeRoute) {
                        for (const route in routeLoaders) {
                            const loader = routeLoaders[route]
                            if (loader && route !== excludeRoute && loader.status === Loader.Loading)
                                return true
                        }
                        return false
                    }
                    function drainPendingPageLoad() {
                        if (pages.hasLoadingPage("")) return
                        const target = pages.loaderFor(pages.displayed)
                        if (target && target.completed && !target.visited)
                            target.preload()
                    }
                    function scheduleReveal(route, seq) {
                        Qt.callLater(function() { pages.tryReveal(route, seq) })
                    }
                    function beginTransition(route) {
                        if (!route) return
                        pages.transitionSeq += 1
                        const seq = pages.transitionSeq
                        revealTimer.stop()
                        const old = pages.visibleRoute || pages.revealingRoute || pages.currentRoute
                        pages.revealTarget = ""
                        pages.revealSeq = 0
                        pages.revealingRoute = ""
                        for (const child of pages.children) {
                            if (child && typeof child.finishRevealVisual === "function" && child.route !== route)
                                child.finishRevealVisual()
                        }
                        const targetLoader = pages.loaderFor(route)
                        const targetLoaded = !!targetLoader && targetLoader.status === Loader.Ready && !!targetLoader.item
                        if (route === pages.currentRoute && targetLoaded) {
                            if (targetLoader && typeof targetLoader.finishRevealVisual === "function")
                                targetLoader.finishRevealVisual()
                            pages.retainedRoute = ""
                            pages.visibleRoute = route
                            pages.targetReady = true
                            return
                        }
                        pages.targetReady = false
                        if (targetLoaded) {
                            pages.retainedRoute = ""
                            pages.visibleRoute = route
                            pages.targetReady = true
                            if (window.theme.reduceMotion) pages.settleDirect(route, seq)
                            else { targetLoader.prepareReveal(); pages.scheduleReveal(route, seq) }
                            return
                        }
                        const oldLoader = old !== "" ? pages.loaderFor(old) : null
                        pages.retainedRoute = (old !== "" && old !== route
                            && oldLoader && oldLoader.status === Loader.Ready && oldLoader.item)
                            ? old : ""
                        pages.visibleRoute = pages.retainedRoute
                        if (targetLoader && !targetLoader.visited)
                            targetLoader.loadWhenVisible()
                    }
                    function notePageReady(route) {
                        if (route !== pages.displayed) return
                        const loader = pages.loaderFor(route)
                        if (!loader || loader.status !== Loader.Ready || !loader.item) return
                        pages.targetReady = true
                        pages.tryReveal(route, pages.transitionSeq)
                    }
                    function tryReveal(route, seq) {
                        if (!route || seq !== pages.transitionSeq || route !== pages.displayed) return
                        const loader = pages.loaderFor(route)
                        if (!loader || loader.status !== Loader.Ready || !loader.item) return
                        if (!loader.selected) { pages.scheduleReveal(route, seq); return }
                        pages.retainedRoute = ""
                        pages.visibleRoute = route
                        pages.targetReady = true
                        window.flushPageReadyActions(route)
                        if (pages.revealingRoute === route) return
                        if (window.theme.reduceMotion) { pages.settleDirect(route, seq); return }
                        pages.revealingRoute = route
                        pages.revealTarget = route
                        pages.revealSeq = seq
                        loader.startReveal()
                        revealTimer.restart()
                    }
                    function settleDirect(route, seq) {
                        if (seq !== pages.transitionSeq || route !== pages.displayed) return
                        const loader = pages.loaderFor(route)
                        if (loader) loader.finishRevealVisual()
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
                        if (!route || seq !== pages.revealSeq || seq !== pages.transitionSeq || route !== pages.displayed) return
                        const loader = pages.loaderFor(route)
                        if (loader) loader.finishRevealVisual()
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

                    Rectangle {
                        id: pagePlaceholder
                        objectName: "shellPagePlaceholder"
                        anchors.fill: parent
                        z: 0
                        visible: pages.placeholderVisible
                        color: theme.pageBackground
                        Column {
                            x: Math.round(26 * theme.scale); y: Math.round(24 * theme.scale)
                            width: Math.max(0, parent.width - Math.round(52 * theme.scale))
                            spacing: Math.round(12 * theme.scale)
                            UiG2Rect { width: Math.min(Math.round(240 * theme.scale), Math.max(80, parent.width * 0.32)); height: Math.round(22 * theme.scale); radius: VwaTheme.radiusSm; fillColor: theme.dark ? Qt.rgba(1, 1, 1, 0.07) : Qt.rgba(0.08, 0.1, 0.16, 0.055) }
                            UiG2Rect { width: Math.min(Math.round(420 * theme.scale), Math.max(120, parent.width * 0.52)); height: Math.round(12 * theme.scale); radius: VwaTheme.radiusSm; fillColor: theme.dark ? Qt.rgba(1, 1, 1, 0.045) : Qt.rgba(0.08, 0.1, 0.16, 0.038) }
                            UiG2Rect { width: parent.width; height: Math.max(120, parent.height * 0.38); radius: VwaTheme.radiusLg; fillColor: theme.dark ? Qt.rgba(1, 1, 1, 0.032) : Qt.rgba(0.08, 0.1, 0.16, 0.025); borderWidth: 1; borderColor: theme.lineSubtle }
                        }
                    }

                    PageLoader { id: processingLoader; route: "processing"; file: "PreparationPage.qml" }
                    PageLoader { id: tuningLoader; route: "tuning"; file: "TuningPage.qml"; panel: "tuning" }
                    PageLoader { id: chorusLoader; route: "chorus"; file: "ChorusPage.qml"; panel: "chorus" }
                    PageLoader { id: audiomixdownLoader; route: "audio_mixdown"; file: "MixdownPage.qml"; panel: "mixdown" }
                    PageLoader { id: videomixdownLoader; route: "video_mixdown"; file: "DeliveryPage.qml"; panel: "delivery" }
                    PageLoader { id: publishingLoader; route: "publishing"; file: "PublishingPage.qml"; panel: "delivery" }
                    PageLoader { id: resultsLoader; route: "results"; file: "ResultsPage.qml" }
                    PageLoader { id: updatesLoader; route: "updates"; file: "SettingsPage.qml"; panel: "support" }
                    PageLoader { id: componentsLoader; route: "components"; file: "ComponentsPage.qml" }
                    PageLoader { id: projectconvertLoader; route: "project_convert"; file: "ProjectConvertPage.qml"; panel: "converter" }
                }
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
        z: selected ? 2 : 1
        readonly property bool selected: pages.displayed === route
        readonly property bool pageActive: selected
        property bool completed: false
        property bool visited: false
        property bool prefetched: false
        property real revealShift: Math.max(4, Math.min(6, 5 * theme.scale))
        asynchronous: false
        active: visited
        enabled: selected
        visible: (selected && status === Loader.Ready && pages.visibleRoute === route)
            || (!selected && route === pages.retainedRoute && pages.visibleRoute === route
                && status === Loader.Ready && route !== pages.displayed)
        NumberAnimation {
            id: pageReveal
            target: pageLoader; property: "y"
            from: pageLoader.revealShift; to: 0
            duration: 145; easing.type: Easing.OutCubic
        }
        function prepareReveal() { pageReveal.stop(); opacity = 1; y = revealShift }
        function startReveal() { pageReveal.stop(); opacity = 1; y = revealShift; pageReveal.start() }
        function finishRevealVisual() { pageReveal.stop(); opacity = 1; y = 0 }
        function prefetch() {
            if (prefetched || !completed) return
            prefetched = true
            if (!visited && !source.toString()) preload()
        }
        function preload() {
            if (!completed || visited) return
            visited = true
            if (!source.toString()) {
                const properties = { theme: window.theme, controller: panel ? window.controller[panel] : window.controller }
                if (["tuning", "chorus", "audio_mixdown"].includes(route))
                    properties.pageActive = Qt.binding(() => pageLoader.pageActive)
                setSource(Qt.resolvedUrl(file), properties)
            }
        }
        property bool _loadDeferred: false
        function loadWhenVisible() {
            if (!completed || !selected || visited) return
            if (pages.hasLoadingPage(route)) return
            if (_loadDeferred) return
            _loadDeferred = true
            Qt.callLater(function() {
                pageLoader._loadDeferred = false
                if (!pageLoader.completed || !pageLoader.selected || pageLoader.visited) return
                pageLoader.preload()
            })
        }
        onLoaded: {
            if (item && "keyboard" in item) item.keyboard = window.keyboard
            pages.notePageReady(route)
        }
        onStatusChanged: {
            if (status === Loader.Ready && item) pages.notePageReady(route)
            if (status !== Loader.Loading) Qt.callLater(pages.drainPendingPageLoad)
        }
        onSelectedChanged: {
            if (selected) loadWhenVisible()
            else { pageReveal.stop(); opacity = 1; y = 0 }
        }
        Component.onCompleted: { completed = true; loadWhenVisible() }
        Connections {
            target: pageLoader.item
            ignoreUnknownSignals: true
            function onTaskVideoRequested() { window.go("results") }
        }
    }

    // --- Extracted Shell Chrome (z: 10) ---
    ShellTopBar {
        id: topBar
        z: 10
        anchors.top: parent.top
        anchors.left: sidebar.right
        anchors.right: parent.right
        theme: window.tokens
        shell: window
        controller: window.controller
        peekOpen: Boolean(stagePeekPopover.item && stagePeekPopover.item.visible)
        activePeekStage: stagePeekPopover.item ? stagePeekPopover.item.stageKey : ""
        onStagePeekRequested: (step, anchor) => stagePeekPopover.openFor(step, anchor)
        onSearchRequested: { songPopover.close(); spotlight.open() }
        onSafeExitRequested: exitDialogs.openSafeExit()
    }

    ShellSidebar {
        id: sidebar
        z: 10
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.left: parent.left
        theme: window.tokens
        shell: window
        controller: window.controller
        assets: window.assets
        onSongHubRequested: initialTab => {
            if (songPopover.item && songPopover.item.visible && songPopover.item.currentTab === initialTab) {
                songPopover.close()
            } else if (!songPopover.item || Date.now() - songPopover.item._closedAtMs > 120) {
                songPopover.openTab(initialTab, "")
            }
        }
    }

    // --- Lazy Layer 2 Liquid Glass Overlays ---
    Loader {
        id: stagePeekPopover
        active: false
        function openFor(step, anchor) { active = true; item.openFor(step, anchor) }
        function close() { if (item) item.close() }
        sourceComponent: StagePeekPopover {
            stageLeft: sidebar.width
            stageTop: topBar.height
            theme: window.tokens
            shell: window
            controller: window.controller
            backdropSource: shellBackdropProxy
            onCloseOtherOverlays: { songPopover.close(); spotlight.close() }
            onOpenAllFilesRequested: stageKey => songPopover.openTab(1, stageKey)
        }
    }

    Loader {
        id: songPopover
        active: false
        property int _pendingTab: 0
        property string _pendingStage: ""
        function open() { openTab(0, "") }
        function openTab(tabIndex, stageKey) {
            _pendingTab = tabIndex === 1 ? 1 : 0
            _pendingStage = stageKey || ""
            if (item) item.openTab(_pendingTab, _pendingStage)
            else active = true
        }
        onLoaded: item.openTab(_pendingTab, _pendingStage)
        function close() { if (item) item.close() }
        sourceComponent: SongHubPopover {
            stageLeft: sidebar.width
            stageTop: topBar.height
            theme: window.tokens
            shell: window
            controller: window.controller
            anchorItem: sidebar.songAnchor
            backdropSource: shellBackdropProxy
            onCloseOtherOverlays: { spotlight.close(); stagePeekPopover.close() }
        }
    }

    Loader {
        id: spotlight
        active: false
        function open() { if (item) item.open(); else active = true }
        onLoaded: item.open()
        function close() { if (item) item.close() }
        sourceComponent: SpotlightPalette {
            theme: window.tokens
            shell: window
            controller: window.controller
            backdropSource: shellBackdropProxy
            onCloseOtherOverlays: { stagePeekPopover.close(); songPopover.close() }
        }
    }

    // --- Background Activity Timers & G2 Liquid Glass Activity Island (z: 40) ---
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

    ShellActivityIsland {
        id: island
        z: 40
        anchors.bottom: shellBackdropProxy.bottom
        x: sidebar.width + Math.round((stageWidth - width) / 2)
        theme: window.tokens
        shell: window
        controller: window.controller
        stageWidth: Math.max(0, stage.width - VwaTheme.activeDrawerWidth)
        backdropSource: shellBackdropProxy
    }

    // --- Lazy Auxiliary Dialogs & Global Overlays ---
    Loader {
        id: shortcutSheet
        objectName: "shellShortcutSheetLoader"
        active: false
        Component.onCompleted: setSource(Qt.resolvedUrl("ShortcutSheetDialog.qml"), {
            theme: window.tokens, controller: window.keyboard, blurSource: shellBackdropProxy, pageScoped: false
        })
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
    Loader {
        id: yearRecapLoader
        objectName: "shellYearRecapLoader"
        active: false
        sourceComponent: YearRecapDialog {
            theme: window.tokens
            shell: window
            controller: window.controller
            backdropSource: shellBackdropProxy
        }
        onLoaded: item.open()
    }
    Connections {
        target: window.controller
        function onQuickGuideRequested() {
            if (startupCards.item) startupCards.item.openGuide()
            else startupCards.showingGuide = true
        }
        function onUserManualRequested() { window.openUserManual() }
        function onUpdateReminderRequested() {
            if (startupCards.item) startupCards.item.openUpdate()
            else startupCards.showingUpdate = true
        }
        function onYearRecapRequested() {
            if (yearRecapLoader.item) yearRecapLoader.item.open()
            else yearRecapLoader.active = true
        }
    }

    GlobalDropOverlay {
        theme: window.tokens; controller: window.controller
        z: ["video_mixdown", "publishing"].includes(window.controller.route) || window.controller.route === "tuning" ? -1 : 0
    }
    UiToastStack { theme: window.tokens; controller: window.controller }

    Loader {
        id: userManualLoader
        active: false
        sourceComponent: UiInspectorDrawer {
            id: userManualDialog
            objectName: "quickUserManualDialog"
            theme: window.tokens
            blurSource: shellBackdropProxy
            pageScoped: false
            preferredWidth: 640
            property bool showFullGuide: false
            title: window.t("VWA 使用指南")
            onClosed: userManualDialog.showFullGuide = false
            contentItem: ColumnLayout {
                spacing: 10
                ScrollView {
                    id: manualScroll
                    Layout.fillWidth: true; Layout.fillHeight: true; clip: true
                    Text {
                        width: userManualDialog.availableWidth - 16
                        wrapMode: Text.Wrap; textFormat: Text.RichText
                        color: window.theme.text; linkColor: window.theme.accent
                        font.family: window.theme.uiFont; font.pixelSize: window.theme.fontBody
                        text: userManualDialog.visible ? window.controller.userManualHtml(window.theme.dark, userManualDialog.showFullGuide) : ""
                        onLinkActivated: function(link) {
                            if (link && link.indexOf("http") === 0) Qt.openUrlExternally(link)
                            else if (link && link.indexOf("UserGuide") >= 0) { userManualDialog.showFullGuide = true; manualScroll.ScrollBar.vertical.position = 0 }
                            else if (link && link.indexOf("QuickStart") >= 0) { userManualDialog.showFullGuide = false; manualScroll.ScrollBar.vertical.position = 0 }
                            else if (link && link.indexOf("ROADMAP") >= 0) Qt.openUrlExternally("https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/blob/main/docs/ROADMAP.md")
                        }
                    }
                }
                Flow {
                    Layout.fillWidth: true; spacing: 8
                    UiButton {
                        theme: window.tokens; quiet: true
                        text: userManualDialog.showFullGuide ? window.t("返回快速上手") : window.t("打开完整指南")
                        onClicked: { userManualDialog.showFullGuide = !userManualDialog.showFullGuide; manualScroll.ScrollBar.vertical.position = 0 }
                    }
                    UiButton {
                        theme: window.tokens; quiet: true; text: window.t("在线图文版")
                        onClicked: Qt.openUrlExternally("https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/blob/main/docs/UserGuide.zh-CN.md")
                    }
                    UiButton {
                        theme: window.tokens; quiet: true; text: window.t("查看快捷键")
                        onClicked: userManualDialog.openAfterClosed(() => window.showShortcutSheet(false))
                    }
                    UiButton {
                        objectName: "manualFeedbackButton"
                        theme: window.tokens; quiet: true; leadingGlyph: "feedback"; text: window.t("在线反馈")
                        onClicked: userManualDialog.openAfterClosed(() => window.controller.support.openFeedbackDialog("help", "", "app_settings"))
                    }
                    UiButton { theme: window.tokens; primary: true; text: window.t("关闭"); onClicked: userManualDialog.close() }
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
            theme: window.tokens, controller: Qt.binding(() => window.controller.support),
            blurSource: shellBackdropProxy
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

    ShellExitDialogs {
        id: exitDialogs
        theme: window.tokens
        shell: window
        controller: window.controller
    }

    // --- Window Enter/Exit Lifecycle ---
    ParallelAnimation {
        id: shellEnterAnim
        NumberAnimation { target: window.contentItem; property: "opacity"; from: 0; to: 1; duration: 150; easing.type: Easing.OutCubic }
        NumberAnimation { target: window.contentItem; property: "scale"; from: 0.985; to: 1.0; duration: 150; easing.type: Easing.OutCubic }
    }
    ParallelAnimation {
        id: shellExitAnim
        NumberAnimation { target: window.contentItem; property: "opacity"; to: 0; duration: 120; easing.type: Easing.InCubic }
        NumberAnimation { target: window.contentItem; property: "scale"; to: 0.985; duration: 120; easing.type: Easing.InCubic }
        onFinished: { window.closingAnimRunning = false; window.allowClose = true; window.close() }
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
        songPopover.close()
        stagePeekPopover.close()
        spotlight.close()
        if (userManualLoader.item && userManualLoader.item.visible) userManualLoader.item.close()
        if (shortcutSheet.item && shortcutSheet.item.visible) shortcutSheet.item.close()
        if (diagnosticsLoader.item && diagnosticsLoader.item.visible) diagnosticsLoader.item.close()
        if (window.controller.shellDiagnosticsOpen) window.controller.support.closeDiagnostics()
        let closedAuxModal = false
        if (yearRecapLoader.item && yearRecapLoader.item.visible) {
            closedAuxModal = true
            yearRecapLoader.item.close()
        }
        const hadOnlyPageModals = VwaTheme.hasPageScopedModal && VwaTheme.activeModalCount === VwaTheme.activePageModalCount
        VwaTheme.closePageModalsRequested()
        if (!VwaTheme.hasActiveModal) {
            pendingExitConfirmation = false
            prompt.open()
        } else if (hadOnlyPageModals || closedAuxModal) {
            // One or more page-scoped/auxiliary modals are finishing their async exit transition;
            // re-enter window.close() as soon as activeModalCount drops to 0.
            pendingExitConfirmation = true
        } else {
            // A shell-scoped dialog (e.g. Feedback/SafeExit) is open; do not arm
            // a surprise delayed close when the user later dismisses or cancels that dialog.
            pendingExitConfirmation = false
        }
    }
    onClosing: function(event) {
        if (window.closingAnimRunning) { event.accepted = false; return }
        if ((controller.hasActiveOperations || controller.mixPreviewLoading) && !closingAfterTask) {
            event.accepted = false
            exitDialogs.openActiveTaskExit()
        } else if (controller.chorusHasUnsavedChanges && !discardChorusOnExit) {
            event.accepted = false
            exitDialogs.openChorusExit()
        } else if (!window.allowClose && window.showWindow && !VwaTheme.reduceMotion) {
            event.accepted = false
            window.closingAnimRunning = true
            controller.flushDraftsForClose()
            window.contentItem.transformOrigin = Item.Center
            shellExitAnim.start()
        } else if (!window.allowClose) {
            controller.flushDraftsForClose()
        }
    }
    Connections {
        target: window.controller
        function onCloseReady() {
            if (window.closingAnimRunning) return
            window.closingAfterTask = true
            window.close()
        }
        function onUpdateExitNeedsDecision() {
            exitDialogs.openChorusExit()
        }
    }

    // Native 8-edge resize zones for non-Windows frameless mode + outer hairline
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
    Rectangle {
        anchors.fill: parent
        visible: !window.isMaximized
        z: 101
        color: "transparent"
        border.width: 1
        border.color: theme.glassBorder
    }
}
