import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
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
    readonly property QtObject tokens: theme
    readonly property var preferences: controller.shellAppearance
    readonly property bool compact: width < 1110
    readonly property bool useArtwork: preferences.material === "glass"
    readonly property var pipeline: [
        {stage: "preparation", route: "processing", label: "准备"},
        {stage: "tuning", route: "tuning", label: "调音"},
        {stage: "chorus", route: "chorus", label: "修音"},
        {stage: "mixdown", route: "audio_mixdown", label: "混音"},
        {stage: "delivery", route: "video_mixdown", label: "交付"}
    ]
    readonly property var navGroups: [
        {label: "前期与人声", pages: [
            {route: "processing", label: "准备", short: "准备", icon: "nav_processing"},
            {route: "tuning", label: "歌姬调音", short: "调音", icon: "nav_tuning"},
            {route: "chorus", label: "人声修音", short: "修音", icon: "nav_chorus"}
        ]},
        {label: "后期与交付", pages: [
            {route: "audio_mixdown", label: "混音", short: "混音", icon: "nav_mixdown"},
            {route: "video_mixdown", label: "交付", short: "交付", icon: "nav_publishing"}
        ]},
        {label: "工具与系统", pages: [
            {route: "project_convert", label: "格式互转", short: "互转", icon: "nav_convert"},
            {route: "results", label: "历史工程", short: "历史", icon: "nav_results"},
            {route: "updates", label: "设置", short: "设置", icon: "nav_settings"}
        ]}
    ]
    property string workPage: controller.isStageTool(controller.route) ? "processing" : controller.route
    property string deliveryPage: "video_mixdown"
    readonly property string stageTool: controller.isStageTool(controller.route) ? controller.route : ""
    readonly property bool drawerDocked: drawerRequested && !stageTool
    property bool drawerRequested: false
    property bool closingAfterTask: false
    property bool discardChorusOnExit: false
    property string issueSeen: ""
    property string focusedStage: ""
    readonly property var activities: controller.activeOperations
    readonly property var status: controller.shellStatus
    readonly property var componentDownload: activities.find(row => row.kind === "component"
        && row.action !== "verify") || ({})
    readonly property bool mixAway: status.mixPlaying && controller.route !== "audio_mixdown"
    readonly property bool componentBusy: !!componentDownload.id
    readonly property string componentState: componentBusy ? "running"
        : status.catalogError || (status.missingRequired && status.catalogLoaded) ? "error"
        : status.optionalMissing ? "warning" : status.catalogLoaded ? "ready" : "idle"
    readonly property var issue: controller.latestOperationIssue

    width: initialWidth
    height: initialHeight
    minimumWidth: 960
    minimumHeight: 640
    visible: showWindow
    title: "VWA"
    font.family: theme.uiFont
    font.pixelSize: theme.fontBody
    color: theme.bgBase
    palette.window: theme.bgBase
    palette.windowText: theme.text
    palette.text: theme.text
    palette.base: theme.bgSurface
    palette.button: theme.bgRaised
    palette.buttonText: theme.text
    palette.highlight: theme.accent
    palette.highlightedText: theme.accentInk
    onIssueChanged: {
        if (issue.id && issue.id !== issueSeen) {
            issueSeen = issue.id
            controller.pushToast(String(issue.title || "") + " · " + String(issue.hint || ""), "warning")
        }
    }

    WorkspaceTheme {
        id: theme
        dark: window.preferences.theme === "dark"
            || (window.preferences.theme === "system" && window.systemDark)
        scale: window.initialScale || (window.preferences.ui_scale || 100) / 100
        reduceMotion: window.initialReducedMotion || !!window.preferences.reduce_motion
    }

    function t(label) { return controller.text(label) }
    function sameSection(a, b) {
        if (a === "tuning_workshop") a = "tuning"
        if (a === "publishing") a = "video_mixdown"
        return a === b
    }
    function go(route) {
        songPopover.close()
        activityPopover.close()
        controller.navigate(route === "video_mixdown" ? deliveryPage : route)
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
            if (stage === "tuning") return route === "tuning" || route === "tuning_workshop"
            if (stage === "chorus") return route === "chorus"
            if (stage === "mixdown") return route === "audio_mixdown"
            return route === "video_mixdown" || route === "publishing"
        }) || ({})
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
    function openSubtitles() {
        subtitleLoader.active = true
        if (subtitleLoader.item)
            subtitleLoader.item.openLocal()
    }

    Connections {
        target: window.controller
        function onNavigationChanged() {
            const route = window.controller.route
            if (!window.controller.isStageTool(route))
                window.workPage = route
            if (route === "video_mixdown" || route === "publishing")
                window.deliveryPage = route
        }
        function onSubtitlesRequested() { window.openSubtitles() }
    }

    Shortcut {
        sequence: "Ctrl+K"
        onActivated: songPopover.visible ? songPopover.close() : songPopover.open()
    }
    Shortcut {
        sequence: "Ctrl+B"
        enabled: !window.stageTool
        onActivated: window.toggleArtifacts()
    }
    Shortcut {
        sequence: "Esc"
        enabled: !!window.stageTool && !songPopover.visible && !activityPopover.visible
            && !exitDialog.visible && !chorusExitDialog.visible
        onActivated: window.controller.navigate(window.workPage)
    }
    Shortcut { sequence: "Alt+1"; onActivated: window.go("processing") }
    Shortcut { sequence: "Alt+2"; onActivated: window.go("tuning") }
    Shortcut { sequence: "Alt+3"; onActivated: window.go("chorus") }
    Shortcut { sequence: "Alt+4"; onActivated: window.go("audio_mixdown") }
    Shortcut { sequence: "Alt+5"; onActivated: window.go("video_mixdown") }

    Image {
        anchors.fill: parent
        source: window.useArtwork ? String(window.assets) + "moonlight-background.png" : ""
        asynchronous: true
        fillMode: Image.PreserveAspectCrop
        opacity: theme.dark ? .13 : .11
    }

    Rectangle {
        id: topBar
        objectName: "shellTopBar"
        anchors.left: sidebar.right
        anchors.right: parent.right
        height: 40
        color: theme.bgSurface

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 14
            anchors.rightMargin: 12
            spacing: 6

            RowLayout {
                objectName: "shellPipeline"
                spacing: 0
                Repeater {
                    model: window.pipeline
                    delegate: RowLayout {
                        required property var modelData
                        required property int index
                        spacing: 0
                        UiDivider {
                            visible: parent.index > 0
                            theme: window.tokens
                            Layout.preferredWidth: window.compact ? 9 : 19
                            Layout.preferredHeight: 1
                            Layout.leftMargin: 2
                            Layout.rightMargin: 2
                        }
                        UiPipelineNode {
                            readonly property var step: parent.modelData
                            readonly property var dataRow: window.controller.songs.pipeline[step.stage] || ({})
                            readonly property var task: window.operationFor(step.stage)
                            readonly property string failure: window.issue.route === step.route && window.issue.id
                                ? String(window.issue.hint || window.issue.title || "") : ""
                            objectName: "pipeline_" + step.stage
                            theme: window.tokens
                            active: window.drawerDocked && window.focusedStage === step.stage
                            text: window.t(step.label)
                            status: task.id ? "running" : failure ? "error" : dataRow.state || "idle"
                            count: dataRow.count || 0
                            fraction: task.total ? task.fraction : -1
                            summary: task.id ? [task.label, task.remaining || task.timing].filter(Boolean).join(" · ")
                                : failure || dataRow.summary || window.t("查看这一阶段的文件")
                            onClicked: window.focusArtifacts(step.stage)
                        }
                    }
                }
            }
            Item { Layout.fillWidth: true }
            UiStatusIconAtom {
                id: activityButton
                objectName: "shellActivityButton"
                theme: window.tokens
                visible: window.componentBusy || window.mixAway
                glyph: window.mixAway ? "headphones" : "activity"
                status: window.mixAway ? "ready" : "running"
                text: window.mixAway ? window.t("混音正在播放") : window.t("正在下载模型")
                onClicked: activityPopover.visible ? activityPopover.close() : activityPopover.open()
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
                objectName: "shellDrawerButton"
                theme: window.tokens
                selected: window.drawerDocked
                enabled: !window.stageTool
                glyph: "panel_right"
                padding: 0
                implicitWidth: 32
                implicitHeight: 32
                text: window.t("产物栏")
                onClicked: window.toggleArtifacts()
            }
        }
        UiDivider { anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom; theme: window.tokens }
    }

    Popup {
        id: songPopover
        objectName: "shellSongPopover"
        parent: Overlay.overlay
        x: songButton.mapToItem(parent, songButton.width + 6, 0).x
        y: songButton.mapToItem(parent, 0, 0).y
        width: 320
        padding: 10
        focus: true
        background: Rectangle { color: theme.bgRaised; radius: 10 }
        onAboutToShow: window.controller.songs.refreshRecent()
        onOpened: songSearch.forceActiveFocus()
        onClosed: songSearch.clear()
        contentItem: ColumnLayout {
            spacing: 4
            UiTextField {
                id: songSearch
                theme: window.tokens
                leadingGlyph: "search"
                objectName: "shellSongSearch"
                Layout.fillWidth: true
                Layout.preferredHeight: 34
                font.pixelSize: theme.fontBody
                placeholderText: window.t("搜最近歌曲…")
            }
            Repeater {
                model: window.controller.songs.recent.filter(song =>
                    song.title.toLocaleLowerCase().includes(songSearch.text.trim().toLocaleLowerCase()))
                delegate: UiButton {
                    required property var modelData
                    theme: window.tokens
                    leftAligned: true
                    quiet: true
                    Layout.fillWidth: true
                    selected: modelData.id === window.controller.songs.current.id
                    text: modelData.title
                    onClicked: {
                        if (window.controller.songs.switchSong(modelData.id))
                            songPopover.close()
                    }
                }
            }
            Rectangle { Layout.fillWidth: true; height: 1; color: theme.line }
            UiButton {
                theme: window.tokens
                leftAligned: true
                quiet: true
                Layout.fillWidth: true
                leadingGlyph: "plus"
                text: window.t("新建歌曲（去准备）")
                onClicked: if (window.controller.songs.newSong()) window.go("processing")
            }
            UiButton {
                theme: window.tokens
                leftAligned: true
                quiet: true
                Layout.fillWidth: true
                leadingGlyph: "arrow_right"
                text: window.t("查看全部历史工程")
                onClicked: window.go("results")
            }
        }
    }

    Popup {
        id: activityPopover
        objectName: "shellActivityPopover"
        parent: Overlay.overlay
        x: Math.max(0, Math.min(activityButton.mapToItem(parent, 0, 0).x, parent.width - width - 12))
        y: topBar.height + 4
        width: 340
        padding: 12
        focus: true
        background: Rectangle { color: theme.bgSurface; radius: theme.radiusLg; border.color: theme.lineSubtle }

        contentItem: ColumnLayout {
            spacing: 8
            UiSettingRow {
                Layout.fillWidth: true
                visible: window.mixAway
                theme: window.tokens
                title: window.t("混音正在播放")
                action: UiButton {
                    implicitWidth: 90
                    theme: window.tokens
                    leadingGlyph: "pause"
                    text: window.t("暂停")
                    onClicked: window.controller.pauseBackgroundMix()
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                visible: window.componentBusy
                Label {
                    Layout.fillWidth: true
                    text: window.modelSummary()
                    wrapMode: Text.Wrap
                    font.family: theme.uiFont
                    font.pixelSize: theme.fontBody
                }
                UiProgressBar {
                    Layout.fillWidth: true
                    theme: window.tokens
                    indeterminate: !window.componentDownload.total
                    value: window.componentDownload.fraction || 0
                }
                RowLayout {
                    UiButton {
                        theme: window.tokens
                        quiet: true
                        enabled: window.componentBusy && !!window.componentDownload.canCancel && !window.componentDownload.cancelling
                        text: window.t("取消下载")
                        onClicked: window.controller.cancelActiveOperation(window.componentDownload.id)
                    }
                    UiButton {
                        theme: window.tokens
                        quiet: true
                        text: window.t("查看模型")
                        onClicked: { activityPopover.close(); window.setTool("components") }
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
        color: window.useArtwork ? Qt.rgba(theme.sidebar.r, theme.sidebar.g, theme.sidebar.b, .93) : theme.sidebar

        UiDivider { anchors.top: parent.top; anchors.bottom: parent.bottom; anchors.right: parent.right; theme: window.tokens; vertical: true }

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
                onClicked: songPopover.visible ? songPopover.close() : songPopover.open()
            }

            NavGroup { group: window.navGroups[0]; Layout.topMargin: window.compact ? 2 : 10 }
            UiDivider { theme: window.tokens; Layout.fillWidth: true }
            NavGroup { group: window.navGroups[1] }
            Item { Layout.fillHeight: true; Layout.minimumHeight: 8 }
            UiDivider { theme: window.tokens; Layout.fillWidth: true }
            NavGroup { group: window.navGroups[2] }
        }
    }

    component NavGroup: ColumnLayout {
        required property var group
        Layout.fillWidth: true
        spacing: 2
        Text {
            visible: !window.compact
            Layout.leftMargin: 8
            text: window.t(parent.group.label)
            color: theme.muted
            opacity: .78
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
                leftAligned: !window.compact
                navIndicator: true
                stackedIcon: window.compact
                leadingGlyph: modelData.icon
                leadingIconSize: window.compact ? 19 : 18
                fixedLeadingSize: true
                text: window.t(window.compact ? modelData.short : modelData.label)
                Accessible.name: window.t(modelData.label)
                selected: window.sameSection(window.workPage, modelData.route)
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
                    theme: window.tokens
                    state: nav.playing ? "ready" : "running"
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

            RecoveryBanner {
                theme: window.tokens
                controller: window.controller
                visible: active && !window.stageTool
            }

            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                visible: !!window.stageTool || window.sameSection(window.workPage, "video_mixdown")
                UiButton {
                    id: toolBack
                    objectName: "shellToolBack"
                    anchors.left: parent.left
                    anchors.leftMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    theme: window.tokens
                    visible: !!window.stageTool
                    leadingGlyph: "arrow_left"
                    quiet: true
                    text: window.t("返回当前工作区")
                    onClicked: window.controller.navigate(window.workPage)
                }
                UiSegmentedControl {
                    id: deliveryTabs
                    anchors.left: parent.left
                    anchors.leftMargin: 16
                    anchors.verticalCenter: parent.verticalCenter
                    theme: window.tokens
                    visible: !window.stageTool && window.sameSection(window.workPage, "video_mixdown")
                    labels: [window.t("合成视频"), window.t("发布")]
                    currentIndex: window.workPage === "publishing" ? 1 : 0
                    onActivated: index => window.controller.navigate(index === 0 ? "video_mixdown" : "publishing")
                }
            }

            Item {
                id: pages
                objectName: "shellPages"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                readonly property string displayed: window.stageTool || window.workPage
                PageLoader { route: "processing"; file: "PreparationPage.qml" }
                PageLoader { route: "tuning"; file: "TuningPage.qml"; panel: "tuning" }
                PageLoader { route: "tuning_workshop"; file: "TuningWorkshopPage.qml" }
                PageLoader { route: "chorus"; file: "ChorusPage.qml"; panel: "chorus" }
                PageLoader { route: "audio_mixdown"; file: "MixdownPage.qml"; panel: "mixdown" }
                PageLoader { route: "video_mixdown"; file: "VideoPage.qml"; panel: "video" }
                PageLoader { route: "publishing"; file: "PublicationPage.qml"; panel: "publication" }
                PageLoader { route: "results"; file: "ResultsPage.qml" }
                PageLoader { route: "updates"; file: "SettingsPage.qml"; panel: "support" }
                PageLoader { route: "components"; file: "ComponentsPage.qml" }
                PageLoader { route: "project_convert"; file: "ProjectConvertPage.qml"; panel: "converter" }
            }
        }

        Loader {
            id: artifactLoader
            objectName: "shellArtifactLoader"
            Layout.fillHeight: true
            property real dockWidth: window.drawerDocked ? 300 : 0
            Layout.preferredWidth: dockWidth
            Layout.minimumWidth: dockWidth
            Layout.maximumWidth: dockWidth
            visible: window.drawerDocked || dockWidth > 0
            property bool visited: false
            active: window.drawerDocked || visited
            onActiveChanged: if (active && !source.toString()) {
                setSource(Qt.resolvedUrl("core/ArtifactDrawer.qml"), {
                    theme: window.tokens,
                    controller: window.controller,
                    focusedStage: Qt.binding(() => window.focusedStage),
                    operations: Qt.binding(() => window.pipeline.map(step => ({
                        stage: step.stage, route: step.route, title: window.t(step.label),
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
                enabled: !window.stageTool && !theme.reduceMotion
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
        anchors.fill: parent
        readonly property bool selected: pages.displayed === route
        property bool completed: false
        property bool visited: false
        active: visited
        visible: selected && status === Loader.Ready
        enabled: visible
        function loadWhenVisible() {
            if (!completed || !selected || visited)
                return
            setSource(Qt.resolvedUrl(file), {
                theme: window.tokens,
                controller: panel ? window.controller[panel] : window.controller
            })
            visited = true
        }
        onSelectedChanged: loadWhenVisible()
        Component.onCompleted: {
            completed = true
            loadWhenVisible()
        }
        Connections {
            target: pageLoader.item
            ignoreUnknownSignals: true
            function onSubtitleRequested() { window.openSubtitles() }
            function onWorkshopRequested(pane) { window.controller.openTuningWorkshop(pane) }
            function onTaskVideoRequested() { window.go("results") }
        }
    }

    GlobalDropOverlay { theme: window.tokens; controller: window.controller }
    UiToastStack { theme: window.tokens; controller: window.controller }

    Loader {
        id: subtitleLoader
        active: false
        sourceComponent: SubtitleDialog {
            theme: window.tokens
            controller: window.controller.subtitles
            onNeteaseRequested: subtitleSources.openPane("lyrics")
            PreparationSourcesDialog {
                id: subtitleSources
                theme: window.tokens
                controller: window.controller.preparationSources
                lyricPurpose: "subtitles"
            }
        }
    }
    Loader {
        active: window.controller.shellDiagnosticsOpen
        sourceComponent: DiagnosticsDialog { theme: window.tokens; controller: window.controller.support }
    }

    onClosing: function(event) {
        if ((controller.hasActiveOperations || controller.mixPreviewLoading) && !closingAfterTask) {
            event.accepted = false
            exitDialog.open()
        } else if (controller.chorusHasUnsavedChanges && !discardChorusOnExit) {
            event.accepted = false
            chorusExitDialog.open()
        }
    }

    UiDialog {
        id: chorusExitDialog
        theme: window.tokens
        title: window.controller.text("修音工程有未保存修改")
        standardButtons: Dialog.Discard | Dialog.Cancel
        Label {
            text: window.controller.text("请先保存工程，或放弃当前修改后继续。")
            color: theme.text
            font.pixelSize: theme.fontBody
        }
        onDiscarded: {
            window.discardChorusOnExit = true
            close()
            window.close()
        }
        onRejected: window.closingAfterTask = false
    }

    Popup {
        id: exitDialog
        objectName: "activeTaskExitDialog"
        parent: Overlay.overlay
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape
        anchors.centerIn: parent
        width: Math.min(parent.width - 36, Math.round(410 * theme.scale))
        height: exitBody.implicitHeight + topPadding + bottomPadding
        padding: Math.round(16 * theme.scale)
        background: Rectangle {
            color: theme.surface
            radius: Math.round(10 * theme.scale)
            border.color: theme.line
        }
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
                text: window.controller.text("可以继续等待，或取消操作并在收尾后退出。")
                wrapMode: Text.WordWrap
                color: theme.text
                font.pixelSize: Math.round(14 * theme.scale)
            }
            RowLayout {
                width: exitDialog.availableWidth
                Item { Layout.fillWidth: true }
                UiButton {
                    objectName: "activeTaskCancelAndExit"
                    theme: window.tokens
                    text: window.controller.text("取消并退出")
                    onClicked: {
                        exitDialog.close()
                        window.controller.cancelAndClose()
                    }
                }
                UiButton {
                    id: keepRunning
                    objectName: "activeTaskKeepRunning"
                    theme: window.tokens
                    primary: true
                    text: window.controller.text("继续等待")
                    onClicked: exitDialog.close()
                }
            }
        }
        onOpened: keepRunning.forceActiveFocus()
    }

    Connections {
        target: window.controller
        function onCloseReady() { window.closingAfterTask = true; window.close() }
    }
}
