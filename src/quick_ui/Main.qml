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
    readonly property var preferences: controller.support.settings
    readonly property bool compact: width < 1120
    readonly property var navPages: [
        {route: "processing", label: "准备", short: "准备", icon: "◈"},
        {route: "tuning", label: "歌姬调音", short: "调音", icon: "♫"},
        {route: "chorus", label: "人声修音", short: "修音", icon: "∿"},
        {route: "audio_mixdown", label: "混音", short: "混音", icon: "≋"},
        {route: "video_mixdown", label: "交付", short: "交付", icon: "↗"}
    ]
    readonly property var managementPages: [
        {route: "results", label: "任务", short: "任务", icon: "≡"},
        {route: "updates", label: "设置", short: "设置", icon: "⚙"}
    ]
    property string workPage: controller.isStageTool(controller.route) ? "processing" : controller.route
    property string deliveryPage: "video_mixdown"
    readonly property string stageTool: controller.isStageTool(controller.route) ? controller.route : ""
    readonly property bool drawerDocked: drawerRequested && !stageTool
    property bool drawerRequested: false
    property bool closingAfterTask: false
    property bool discardChorusOnExit: false
    property string issueSeen: ""
    readonly property var operations: controller.activeOperations.filter(row =>
        row.kind === "preparation" || (row.kind === "component" && row.action !== "verify"))
    readonly property var leadOperation: operations.length ? operations[0] : ({})
    readonly property bool downloadRunning: operations.some(row => row.kind === "component")
    readonly property var issue: controller.latestOperationIssue

    width: initialWidth
    height: initialHeight
    minimumWidth: 960
    minimumHeight: 640
    visible: showWindow
    title: "VWA"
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
        onActivated: window.drawerRequested = !window.drawerRequested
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

    Rectangle {
        id: topBar
        objectName: "shellTopBar"
        anchors.left: parent.left
        anchors.right: parent.right
        height: 44
        color: theme.bgSurface
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 12
            anchors.rightMargin: 12
            spacing: 6

            ShellButton {
                theme: window.tokens
                glyph: "◈"
                text: "VWA"
                onClicked: if (!window.controller.songs.current.id) window.go("processing")
            }
            ShellButton {
                id: songButton
                objectName: "shellSongButton"
                theme: window.tokens
                centered: false
                glyph: "♫"
                idleColor: theme.bgRaised
                Layout.maximumWidth: 310
                text: window.controller.songs.current.title
                    ? window.controller.songs.current.title + " ▾" : window.t("选择或新建歌曲") + " ▾"
                onClicked: songPopover.visible ? songPopover.close() : songPopover.open()
            }
            ShellButton {
                id: activityButton
                objectName: "shellActivityButton"
                theme: window.tokens
                visible: window.operations.length > 0
                glyph: "◌"
                text: window.leadOperation.total
                    ? Math.round(100 * window.leadOperation.fraction) + "%" : window.t("进行中")
                onClicked: activityPopover.visible ? activityPopover.close() : activityPopover.open()
            }
            Item { Layout.fillWidth: true }
            ShellButton {
                objectName: "shellConvertButton"
                theme: window.tokens
                selected: window.stageTool === "project_convert"
                text: window.t("格式互转")
                onClicked: window.setTool("project_convert")
            }
            ShellButton {
                objectName: "shellModelsButton"
                theme: window.tokens
                selected: window.stageTool === "components"
                text: window.t("模型组件")
                glyph: window.downloadRunning ? "◌" : window.controller.shellNeedsModels ? "•" : ""
                onClicked: window.setTool("components")
            }
            ShellButton {
                objectName: "shellDrawerButton"
                theme: window.tokens
                selected: window.drawerDocked
                enabled: !window.stageTool
                text: window.t("产物栏") + " ◧"
                onClicked: window.drawerRequested = !window.drawerRequested
            }
        }
    }

    Popup {
        id: songPopover
        objectName: "shellSongPopover"
        parent: Overlay.overlay
        x: songButton.mapToItem(parent, 0, 0).x
        y: 46
        width: 320
        padding: 10
        focus: true
        background: Rectangle { color: theme.bgRaised; radius: 10 }
        onAboutToShow: window.controller.songs.refreshRecent()
        onOpened: songSearch.forceActiveFocus()
        onClosed: songSearch.clear()
        contentItem: ColumnLayout {
            spacing: 4
            TextField {
                id: songSearch
                objectName: "shellSongSearch"
                Layout.fillWidth: true
                Layout.preferredHeight: 34
                font.pixelSize: theme.fontBody
                placeholderText: window.t("搜最近歌曲…")
            }
            Repeater {
                model: window.controller.songs.recent.filter(song =>
                    song.title.toLocaleLowerCase().includes(songSearch.text.trim().toLocaleLowerCase()))
                delegate: ShellButton {
                    required property var modelData
                    theme: window.tokens
                    nav: true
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
            ShellButton {
                theme: window.tokens
                nav: true
                Layout.fillWidth: true
                text: window.t("+ 新建歌曲（去准备）")
                onClicked: if (window.controller.songs.newSong()) window.go("processing")
            }
            ShellButton {
                theme: window.tokens
                nav: true
                Layout.fillWidth: true
                text: window.t("查看全部历史工程 →")
                onClicked: window.go("results")
            }
        }
    }

    Popup {
        id: activityPopover
        objectName: "shellActivityPopover"
        parent: Overlay.overlay
        x: Math.min(activityButton.mapToItem(parent, 0, 0).x, parent.width - width - 10)
        y: 46
        width: 340
        padding: 12
        focus: true
        background: Rectangle { color: theme.bgRaised; radius: 10 }
        contentItem: ColumnLayout {
            spacing: 8
            Repeater {
                model: window.operations
                delegate: ColumnLayout {
                    id: taskRow
                    required property var modelData
                    Layout.fillWidth: true
                    spacing: 5
                    Label {
                        Layout.fillWidth: true
                        text: taskRow.modelData.label
                        font.pixelSize: theme.fontBody
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }
                    ProgressBar {
                        Layout.fillWidth: true
                        indeterminate: !taskRow.modelData.total
                        value: taskRow.modelData.fraction || 0
                    }
                    Label {
                        Layout.fillWidth: true
                        font.pixelSize: theme.fontSm
                        color: theme.muted
                        elide: Text.ElideRight
                        text: taskRow.modelData.remaining || taskRow.modelData.timing || ""
                    }
                    RowLayout {
                        ShellButton {
                            theme: window.tokens
                            text: window.t("取消")
                            visible: !!taskRow.modelData.canCancel
                            enabled: !taskRow.modelData.cancelling
                            onClicked: window.controller.cancelActiveOperation(taskRow.modelData.id)
                        }
                        ShellButton {
                            theme: window.tokens
                            text: window.t("查看详情")
                            onClicked: window.go(taskRow.modelData.kind === "component" ? "components" : "processing")
                        }
                    }
                }
            }
        }
    }

    Rectangle {
        id: sidebar
        objectName: "shellSidebar"
        anchors.top: topBar.bottom
        anchors.bottom: parent.bottom
        anchors.left: parent.left
        width: window.compact ? 64 : 168
        color: theme.bgSurface

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 8
            spacing: 4
            Repeater { model: window.navPages; delegate: navButton }
            Item { Layout.fillHeight: true }
            Rectangle { Layout.fillWidth: true; height: 1; color: theme.line }
            Repeater { model: window.managementPages; delegate: navButton }
        }
        Component {
            id: navButton
            ShellButton {
                required property var modelData
                objectName: "shellNav_" + modelData.route
                theme: window.tokens
                nav: !window.compact
                glyph: window.compact ? "" : modelData.icon
                text: window.t(window.compact ? modelData.short : modelData.label)
                selected: window.sameSection(window.workPage, modelData.route)
                Layout.fillWidth: true
                Layout.preferredHeight: 38
                onClicked: window.go(modelData.route)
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
                ShellButton {
                    id: toolBack
                    objectName: "shellToolBack"
                    anchors.left: parent.left
                    anchors.leftMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    theme: window.tokens
                    visible: !!window.stageTool
                    text: window.t("← 返回当前工作区")
                    onClicked: window.controller.navigate(window.workPage)
                }
                Row {
                    id: deliveryTabs
                    anchors.left: parent.left
                    anchors.leftMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 4
                    visible: !window.stageTool && window.sameSection(window.workPage, "video_mixdown")
                    ShellButton {
                        theme: window.tokens
                        text: window.t("合成视频")
                        selected: window.workPage === "video_mixdown"
                        onClicked: window.controller.navigate("video_mixdown")
                    }
                    ShellButton {
                        theme: window.tokens
                        text: window.t("发布")
                        selected: window.workPage === "publishing"
                        onClicked: window.controller.navigate("publishing")
                    }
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
            onLoaded: visited = true
            sourceComponent: ArtifactDrawer {
                theme: window.tokens
                controller: window.controller
                onCloseRequested: window.drawerRequested = false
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
        active: !!window.controller.support.diagnostics.open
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
