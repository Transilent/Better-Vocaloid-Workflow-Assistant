import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme
import "core"

// Layer 2 G2 Liquid Glass floating activity island (background audio transport,
// foreground task progress, mix preview loading, and latest issue notice).
// Never renders an empty ghost pill when no activity rows are requested.
Item {
    id: island
    objectName: "shellActivityIsland"
    property QtObject theme: VwaTheme
    required property var shell
    required property QtObject controller
    required property real stageWidth
    property Item backdropSource: VwaTheme.backdropSource

    readonly property var shownRows: [mixAwayRow, chorusAwayRow, bgTaskRow, mixPreviewRow, issueRow]
        .filter(row => row.requested)

    visible: shownRows.length > 0
    width: Math.min(stageWidth - 24, Math.max(0, ...shownRows.map(row => row.implicitWidth)) + 26)
    height: 18 + shownRows.reduce((sum, row) => sum + row.height, 0)
        + Math.max(0, shownRows.length - 1) * islandBody.spacing
    transformOrigin: Item.Top
    property real _enterDrop: 0
    transform: Translate { y: island._enterDrop }

    Behavior on width {
        enabled: island.visible && !island.theme.reduceMotion && island.width > 0
        NumberAnimation { duration: 170; easing.type: Easing.OutCubic }
    }
    Behavior on height {
        enabled: island.visible && !island.theme.reduceMotion && island.height > 0
        NumberAnimation { duration: 170; easing.type: Easing.OutCubic }
    }
    ParallelAnimation {
        id: islandReveal
        NumberAnimation { target: island; property: "opacity"; from: 0.0; to: 1.0; duration: 150; easing.type: Easing.OutCubic }
        NumberAnimation { target: island; property: "scale"; from: 0.93; to: 1.0; duration: 185; easing.type: Easing.OutBack; easing.overshoot: 1.12 }
        NumberAnimation { target: island; property: "_enterDrop"; from: -10; to: 0; duration: 175; easing.type: Easing.OutCubic }
    }
    onVisibleChanged: {
        islandReveal.stop()
        if (visible && !island.theme.reduceMotion) {
            opacity = 0.0
            scale = 0.93
            _enterDrop = -10
            islandReveal.start()
        } else {
            opacity = 1.0
            scale = 1.0
            _enterDrop = 0
        }
    }

    UiSurface {
        anchors.fill: parent
        theme: island.theme
        tier: "glass"
        elevated: true
        highlighted: true
        radius: 18
        blurSource: island.visible ? island.backdropSource : null
        blurOffsetX: island.x
        blurOffsetY: island.y
        blurLive: island.visible
    }

    Column {
        id: islandBody
        anchors.top: parent.top; anchors.topMargin: 9
        anchors.left: parent.left; anchors.right: parent.right
        anchors.leftMargin: 13; anchors.rightMargin: 13
        spacing: 6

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
        height: Math.max(implicitHeight, (showProgress ? 46 : 30) * island.theme.scale)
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
                        radius: 1.5
                        color: island.theme.accent
                        SequentialAnimation on height {
                            running: islandRow.audioLive && islandRow.requested && !island.theme.reduceMotion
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
            objectName: islandRow.controlPrefix + "Diagnostics"
            visible: !!text
            theme: island.theme; quiet: true; leadingGlyph: "activity"; text: islandRow.diagnosticLabel
            onClicked: island.controller.support.showDiagnostics()
        }
        UiButton {
            objectName: islandRow.controlPrefix + "Feedback"
            visible: !!text
            theme: island.theme; primary: islandRow.tone === "error"; quiet: islandRow.tone !== "error"
            leadingGlyph: "feedback"; text: islandRow.feedbackLabel
            onClicked: island.controller.support.openFailureFeedbackDialog("app_error_bar")
        }
        UiButton {
            objectName: islandRow.controlPrefix + "Pause"
            visible: !!text; enabled: islandRow.pauseEnabled
            theme: island.theme; quiet: true; text: islandRow.pauseLabel
            onClicked: islandRow.pause()
        }
        UiButton {
            objectName: islandRow.controlPrefix + "Secondary"
            visible: !!text; enabled: islandRow.secondaryEnabled
            theme: island.theme; quiet: true; text: islandRow.secondaryLabel
            onClicked: islandRow.secondary()
        }
        UiButton {
            objectName: islandRow.controlPrefix + "Primary"
            visible: !!text; theme: island.theme; text: islandRow.primaryLabel
            onClicked: islandRow.primary()
        }
    }
}
