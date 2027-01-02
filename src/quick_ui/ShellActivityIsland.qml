import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme
import "core"

// Layer 2 Unified Bottom Morphing Liquid Glass Dock (merges global activity
// status/progress/background-audio with the active page's floating action or
// transport bar into one continuous glass capsule).
// Never renders an empty ghost pill when neither activities nor a page dock are active.
Item {
    id: island
    readonly property bool glassHost: true
    objectName: "shellActivityIsland"
    property QtObject theme: VwaTheme
    required property var shell
    required property QtObject controller
    required property real stageWidth
    property Item backdropSource: VwaTheme.backdropSource

    // Priority order: foreground operation -> mix preview -> issue -> background playback
    readonly property var shownRows: [bgTaskRow, mixPreviewRow, issueRow, mixAwayRow, chorusAwayRow]
        .filter(row => row.requested)
    property bool activitiesExpanded: false
    onShownRowsChanged: if (shownRows.length <= 1 && activitiesExpanded) activitiesExpanded = false
    readonly property var visibleActivityRows: (!activitiesExpanded && shownRows.length > 1)
        ? [shownRows[0]] : shownRows

    readonly property Item activeDock: island.theme.activeBottomDock
    readonly property bool hasActivities: shownRows.length > 0
    readonly property bool hasPageDock: !!activeDock && activeDock.implicitHeight > 0
    readonly property bool merged: hasActivities && hasPageDock

    readonly property int padX: Math.round(16 * theme.scale)
    readonly property int padY: Math.round(8 * theme.scale)
    readonly property real activityContentWidth: hasActivities
        ? Math.max(0, ...visibleActivityRows.map(row => row.implicitWidth)) : 0
    readonly property real pageDockTargetWidth: hasPageDock
        ? Math.max(activeDock.implicitContentWidth,
                   activeDock.preferredWidth > 0 ? activeDock.preferredWidth - padX * 2 : 0)
        : 0
    readonly property real targetWidth: (hasActivities || hasPageDock)
        ? Math.max(0, Math.min(stageWidth - 24, Math.max(activityContentWidth, pageDockTargetWidth) + padX * 2))
        : 0
    readonly property real activityBlockHeight: hasActivities
        ? (visibleActivityRows.reduce((sum, row) => sum + row.height, 0)
           + Math.max(0, visibleActivityRows.length - 1) * activityBody.spacing)
        : 0
    readonly property real dividerBlockHeight: merged ? (Math.round(12 * theme.scale) + 1) : 0
    readonly property real pageDockBlockHeight: hasPageDock ? activeDock.implicitHeight : 0
    readonly property real targetHeight: (hasActivities || hasPageDock)
        ? (padY * 2 + activityBlockHeight + dividerBlockHeight + pageDockBlockHeight)
        : 0

    visible: (hasActivities || hasPageDock) && targetWidth > 0 && targetHeight > 0
    anchors.bottomMargin: hasPageDock && activeDock
        ? activeDock.preferredBottomMargin : Math.round(14 * theme.scale)
    property real animatedWidth: targetWidth
    width: Math.max(0, Math.min(animatedWidth, stageWidth - 24))
    height: targetHeight
    transformOrigin: Item.Bottom
    property real _enterShift: 0
    transform: Translate { y: island._enterShift }

    Component.onCompleted: island.theme.shellDockSlot = pageDockSlot
    Component.onDestruction: {
        if (island.theme.shellDockSlot === pageDockSlot)
            island.theme.shellDockSlot = null
        island.theme.shellDockOccupiedHeight = 0
    }
    Binding {
        target: island.theme
        property: "shellDockOccupiedHeight"
        value: island.visible ? (Math.max(island.height, island.targetHeight) + island.anchors.bottomMargin) : 0
    }

    Behavior on animatedWidth {
        enabled: island.visible && !island.theme.reduceMotion && island.width > 0 && island.targetWidth > 0
        NumberAnimation { duration: 170; easing.type: Easing.OutCubic }
    }
    Behavior on height {
        enabled: island.visible && !island.theme.reduceMotion && island.height > 0 && island.targetHeight > 0
        NumberAnimation { duration: 170; easing.type: Easing.OutCubic }
    }
    Behavior on anchors.bottomMargin {
        enabled: island.visible && !island.theme.reduceMotion
        NumberAnimation { duration: 150; easing.type: Easing.OutCubic }
    }
    ParallelAnimation {
        id: islandReveal
        NumberAnimation { target: island; property: "opacity"; from: 0.0; to: 1.0; duration: 150; easing.type: Easing.OutCubic }
        NumberAnimation { target: island; property: "scale"; from: 0.96; to: 1.0; duration: 175; easing.type: Easing.OutBack; easing.overshoot: 1.06 }
        NumberAnimation { target: island; property: "_enterShift"; from: 10; to: 0; duration: 165; easing.type: Easing.OutCubic }
    }
    onVisibleChanged: {
        islandReveal.stop()
        if (visible && !island.theme.reduceMotion) {
            opacity = 0.0
            scale = 0.96
            _enterShift = 10
            islandReveal.start()
        } else {
            opacity = 1.0
            scale = 1.0
            _enterShift = 0
        }
    }

    UiSurface {
        anchors.fill: parent
        theme: island.theme
        tier: "glass"
        elevated: true
        highlighted: island.hasActivities
        radius: (!island.merged && island.targetHeight <= Math.round(58 * island.theme.scale))
            ? height / 2
            : island.theme.radiusXl
        Behavior on radius {
            enabled: island.visible && !island.theme.reduceMotion
            NumberAnimation { duration: 150; easing.type: Easing.OutCubic }
        }
        blurSource: island.backdropSource
        blurOffsetX: island.x
        blurOffsetY: island.y
        blurLive: island.visible
        keepBlurMounted: true
    }

    Column {
        id: dockStack
        anchors.top: parent.top
        anchors.topMargin: island.padY
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.leftMargin: island.padX
        anchors.rightMargin: island.padX
        spacing: 0

        Column {
            id: activityBody
            width: parent.width
            visible: island.hasActivities
            spacing: 6

            IslandRow {
                id: bgTaskRow
                objectName: "shellBackgroundTask"
                readonly property var task: island.shell.foregroundOperation
                requested: !!task.id
                controlPrefix: "operation"
                title: [task.label, task.stepCount ? island.shell.t("步骤 {0}").replace("{0}", task.stepCount) : "",
                        (task.cancelling || task.pausing) ? task.detail : (task.stepTitle || task.detail) === task.label
                            ? "" : task.stepTitle || task.detail].filter(Boolean).join(" · ")
                detail: [task.timing, task.stepCount || (task.unit !== "fraction" ? task.count : ""),
                         task.total ? Math.round(100 * task.fraction) + "%" : "", task.remaining]
                    .filter(Boolean).join(" · ")
                tone: "running"
                showProgress: true
                fraction: task.total ? task.fraction : -1
                diagnosticLabel: island.shell.diagnosticsLabel()
                pauseLabel: task.canPause ? island.shell.t("安全暂停") : ""
                pauseEnabled: !task.pausing && !task.cancelling
                primaryLabel: task.route && !island.shell.sameSection(task.route, island.controller.route)
                    ? island.shell.t("查看进度") : ""
                secondaryLabel: task.canCancel ? island.shell.t("取消") : ""
                secondaryEnabled: !task.cancelling
                onPause: island.controller.pauseActiveOperation(task.id)
                onPrimary: island.shell.openProgress(task)
                onSecondary: island.controller.cancelActiveOperation(task.id)
            }
            IslandRow {
                id: mixPreviewRow
                objectName: "shellMixPreviewActivity"
                requested: island.shell.previewLoading
                controlPrefix: "preview"
                title: island.shell.t("正在准备混音试听")
                detail: island.shell.elapsedText(island.shell.previewElapsed)
                tone: "running"
                showProgress: !island.shell.foregroundOperation.id
                diagnosticLabel: island.shell.foregroundOperation.id ? "" : island.shell.diagnosticsLabel()
                primaryLabel: island.shell.previewAway ? island.shell.t("查看进度") : ""
                secondaryLabel: island.shell.t("取消")
                onPrimary: island.shell.go("audio_mixdown")
                onSecondary: island.controller.cancelBackgroundMixPreview()
            }
            IslandRow {
                id: issueRow
                requested: !!island.shell.issue.id || (!!island.shell.shellNotice && !island.shell.operationCount)
                controlPrefix: "issue"
                readonly property bool isErrorNotice: !!island.shell.issue.id
                    || String(island.shell.shellNotice || "").indexOf("未完成") >= 0
                    || String(island.shell.shellNotice || "").indexOf("失败") >= 0
                title: island.shell.issue.title || island.shell.shellNotice
                detail: island.shell.issue.hint || ""
                tone: isErrorNotice ? "error" : "ready"
                diagnosticLabel: isErrorNotice ? island.shell.t("本机诊断") : ""
                feedbackLabel: isErrorNotice ? island.shell.t("反馈此问题") : ""
                primaryLabel: island.shell.issue.route && !island.shell.sameSection(island.shell.issue.route, island.controller.route)
                    ? island.shell.t("查看工作区") : ""
                secondaryLabel: island.shell.t("关闭")
                onPrimary: island.shell.openProgress(island.shell.issue)
                onSecondary: island.controller.dismissOperationIssue(island.shell.issue.id || "")
            }
            IslandRow {
                id: mixAwayRow
                requested: island.shell.mixAway
                audioLive: true
                seekable: island.shell.bgPlayback.kind === "mixdown" && island.shell.bgPlayback.durationSec > 0
                showProgress: seekable
                fraction: island.shell.bgPlayback.kind === "mixdown" ? island.shell.bgPlayback.fraction : 0
                title: (island.shell.bgPlayback.title ? island.shell.bgPlayback.title + " · " : "") + island.shell.t("混音正在后台试听")
                detail: seekable ? (island.shell.formatClock(island.shell.bgPlayback.positionSec) + " / " + island.shell.formatClock(island.shell.bgPlayback.durationSec)) : ""
                tone: "ready"
                primaryLabel: island.shell.t("返回混音")
                secondaryLabel: island.shell.t("暂停")
                onPrimary: island.shell.go("audio_mixdown")
                onSecondary: island.controller.pauseBackgroundMix()
                onSeekRequested: frac => island.controller.seekBackgroundPlayback(frac)
            }
            IslandRow {
                id: chorusAwayRow
                requested: island.shell.chorusAway
                audioLive: true
                seekable: island.shell.bgPlayback.kind === "chorus" && island.shell.bgPlayback.durationSec > 0
                showProgress: seekable
                fraction: island.shell.bgPlayback.kind === "chorus" ? island.shell.bgPlayback.fraction : 0
                title: (island.shell.bgPlayback.title ? island.shell.bgPlayback.title + " · " : "") + island.shell.t("人声修音正在后台试听")
                detail: seekable ? (island.shell.formatClock(island.shell.bgPlayback.positionSec) + " / " + island.shell.formatClock(island.shell.bgPlayback.durationSec)) : ""
                tone: "ready"
                primaryLabel: island.shell.t("返回人声修音")
                secondaryLabel: island.shell.t("暂停")
                onPrimary: island.shell.go("chorus")
                onSecondary: island.controller.pauseBackgroundChorus()
                onSeekRequested: frac => island.controller.seekBackgroundPlayback(frac)
            }
        }

        // Hairline glass divider shown only when activity header & page dock are merged
        Item {
            id: mergedDivider
            objectName: "shellMergedDockDivider"
            width: parent.width
            height: island.dividerBlockHeight
            visible: island.merged
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                height: 1
                color: island.theme.glassDivider
                Rectangle {
                    anchors.fill: parent
                    opacity: island.theme.dark ? 0.35 : 0.65
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.0; color: "transparent" }
                        GradientStop { position: 0.5; color: island.theme.glassSpecular }
                        GradientStop { position: 1.0; color: "transparent" }
                    }
                }
            }
        }

        // Lower slot hosting the active page's UiFloatingDock (transport or action bar)
        Item {
            id: pageDockSlot
            objectName: "shellPageDockSlot"
            width: parent.width
            height: island.pageDockBlockHeight
            visible: island.hasPageDock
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
        readonly property bool isPrimaryRow: island.shownRows.length > 0 && island.shownRows[0] === islandRow
        readonly property bool displayed: requested && (island.activitiesExpanded || island.shownRows.length <= 1 || isPrimaryRow)
        signal pause()
        signal primary()
        signal secondary()
        signal seekRequested(real fraction)
        visible: displayed
        width: parent.width
        height: displayed ? Math.max(implicitHeight, (showProgress ? 44 : 30) * island.theme.scale) : 0
        spacing: 9

        UiStatusDot {
            visible: !islandRow.audioLive
            theme: island.theme; state: islandRow.tone
            pulse: state === "ready" || state === "running"
        }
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
                        height: island.theme.reduceMotion ? Math.round((modelData.lo + modelData.hi) / 2) : modelData.lo
                        radius: width / 2
                        color: island.theme.accent
                        SequentialAnimation on height {
                            running: islandRow.audioLive && islandRow.displayed && !island.theme.reduceMotion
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
            Layout.preferredWidth: islandRow.showProgress ? 440 : 340
            Layout.minimumWidth: 110
            spacing: 3
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Label {
                    Layout.fillWidth: true
                    objectName: islandRow.controlPrefix + "Headline"
                    text: islandRow.title; color: island.theme.text; font.pixelSize: 13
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
                    color: island.theme.muted
                    font.family: island.theme.monoFont
                    font.pixelSize: 11
                    font.features: ({"tnum": 1})
                }
            }
            Label {
                visible: !islandRow.audioLive && !!text
                Layout.fillWidth: true
                objectName: islandRow.controlPrefix + "Timing"
                text: islandRow.detail; color: island.theme.muted; font.pixelSize: 12
                font.family: islandRow.showProgress ? island.theme.monoFont : island.theme.uiFont
                wrapMode: Text.Wrap
            }
            Item {
                visible: islandRow.showProgress
                Layout.fillWidth: true
                implicitHeight: islandRow.seekable ? 12 : 6
                UiProgressBar {
                    anchors.left: parent.left; anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    theme: island.theme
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
            onGlass: true
            objectName: islandRow.isPrimaryRow ? "islandExpandToggle" : ""
            visible: islandRow.isPrimaryRow && island.shownRows.length > 1
            theme: island.theme
            quiet: true
            text: island.activitiesExpanded
                ? island.shell.t("收起")
                : ("+" + (island.shownRows.length - 1))
            helpText: island.activitiesExpanded
                ? island.shell.t("收起其余活动状态")
                : island.shell.t("展开其余 {0} 项活动状态").replace("{0}", island.shownRows.length - 1)
            onClicked: island.activitiesExpanded = !island.activitiesExpanded
        }
        UiButton {
            onGlass: true
            objectName: islandRow.controlPrefix + "Diagnostics"
            visible: !!text
            theme: island.theme; quiet: true; leadingGlyph: "activity"; text: islandRow.diagnosticLabel
            onClicked: island.controller.support.showDiagnostics()
        }
        UiButton {
            onGlass: true
            objectName: islandRow.controlPrefix + "Feedback"
            visible: !!text
            theme: island.theme; primary: islandRow.tone === "error"; quiet: islandRow.tone !== "error"
            leadingGlyph: "feedback"; text: islandRow.feedbackLabel
            onClicked: island.controller.support.openFailureFeedbackDialog("app_error_bar")
        }
        UiButton {
            onGlass: true
            objectName: islandRow.controlPrefix + "Pause"
            visible: !!text; enabled: islandRow.pauseEnabled
            theme: island.theme; quiet: true; text: islandRow.pauseLabel
            onClicked: islandRow.pause()
        }
        UiButton {
            onGlass: true
            objectName: islandRow.controlPrefix + "Secondary"
            visible: !!text; enabled: islandRow.secondaryEnabled
            theme: island.theme; quiet: true; text: islandRow.secondaryLabel
            onClicked: islandRow.secondary()
        }
        UiButton {
            onGlass: true
            objectName: islandRow.controlPrefix + "Primary"
            visible: !!text; theme: island.theme; text: islandRow.primaryLabel
            onClicked: islandRow.primary()
        }
    }
}
