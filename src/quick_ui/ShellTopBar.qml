import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme
import "core"

// Unified frameless shell top bar: Liquid Glass pipeline capsule, Spotlight trigger,
// 4 semantic status/action buttons (Diagnostics, Components, Safe Exit, Focus Mode),
// and integrated frameless window controls.
Rectangle {
    id: topBar
    objectName: "shellTopBar"
    property QtObject theme: VwaTheme
    required property var shell
    required property QtObject controller
    property string activePeekStage: ""
    property bool peekOpen: false

    signal stagePeekRequested(var step, Item anchor)
    signal searchRequested()
    signal safeExitRequested()

    height: 44
    color: theme.glassChrome

    Rectangle {
        visible: topBar.theme.glassEnabled
        anchors.fill: parent
        gradient: Gradient {
            GradientStop { position: 0.0; color: topBar.theme.glassSheenTop }
            GradientStop { position: 1.0; color: "transparent" }
        }
    }

    // Native Windows frameless drag, Aero Snap & double-click maximize/restore
    Item {
        id: titleDragZone
        anchors.fill: parent
        DragHandler {
            target: null
            onActiveChanged: if (active) topBar.shell.startSystemMove()
        }
        TapHandler {
            onDoubleTapped: topBar.shell.toggleMaximized()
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
            color: topBar.theme.glassPill
            border.width: 1
            border.color: topBar.theme.glassBorder
            Rectangle {
                visible: topBar.theme.glassEnabled
                z: -1
                anchors.fill: parent
                anchors.topMargin: 1
                anchors.bottomMargin: -2
                radius: parent.radius + 1
                color: topBar.theme.glassShadowSoft
            }
            Rectangle {
                visible: topBar.theme.glassEnabled
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.leftMargin: 14
                anchors.rightMargin: 14
                anchors.topMargin: 1
                height: 1
                opacity: 0.85
                color: topBar.theme.glassSpecular
            }
            RowLayout {
                id: pipelineRow
                objectName: "shellPipeline"
                anchors.centerIn: parent
                spacing: 0
                Repeater {
                    model: topBar.shell.pipeline
                    delegate: RowLayout {
                        id: pipeItem
                        required property var modelData
                        required property int index
                        readonly property var prevStep: index > 0 ? topBar.shell.pipeline[index - 1] : null
                        readonly property var prevRow: prevStep ? (topBar.controller.songs.pipeline[prevStep.stage] || ({})) : ({})
                        readonly property bool prevReady: prevRow.state === "ready" || (prevRow.count || 0) > 0
                        spacing: 0
                        Rectangle {
                            visible: pipeItem.index > 0
                            Layout.preferredWidth: topBar.shell.compact ? 8 : 16
                            Layout.preferredHeight: pipeItem.prevReady ? 2 : 1
                            Layout.leftMargin: 2
                            Layout.rightMargin: 2
                            radius: 1
                            color: pipeItem.prevReady
                                ? Qt.rgba(topBar.theme.accent.r, topBar.theme.accent.g, topBar.theme.accent.b, topBar.theme.dark ? 0.55 : 0.45)
                                : topBar.theme.lineSubtle
                        }
                        UiPipelineNode {
                            id: pipeNode
                            readonly property var step: pipeItem.modelData
                            readonly property var dataRow: topBar.controller.songs.pipeline[step.stage] || ({})
                            readonly property var task: topBar.shell.operationFor(step.stage)
                            readonly property string failure: topBar.shell.issue.route === step.route && topBar.shell.issue.id
                                ? String(topBar.shell.issue.hint || topBar.shell.issue.title || "") : ""
                            objectName: "pipeline_" + step.stage
                            theme: topBar.theme
                            active: topBar.peekOpen && topBar.activePeekStage === step.stage
                            currentStage: topBar.shell.sameSection(topBar.shell.workPage, step.route)
                            text: step.label
                            status: task.id ? "running" : failure ? "error" : dataRow.state || "idle"
                            count: dataRow.count || 0
                            fraction: task.total ? task.fraction : -1
                            summary: task.id ? [task.label, task.remaining || task.timing].filter(Boolean).join(" · ")
                                : failure || topBar.shell.pipelineFiles(step.stage) || topBar.shell.t("查看这一阶段的文件")
                            onClicked: topBar.stagePeekRequested(step, pipeNode)
                        }
                    }
                }
            }
        }

        Item { Layout.fillWidth: true }

        // Quick Spotlight search glass pill
        UiButton {
            objectName: "shellSearchButton"
            theme: topBar.theme
            quiet: false
            leadingGlyph: "search"
            leadingIconSize: 13
            implicitHeight: 30
            leftPadding: 9
            rightPadding: topBar.shell.compact ? 9 : 8
            topPadding: 0
            bottomPadding: 0
            font.pixelSize: 12
            text: topBar.shell.compact ? "" : topBar.shell.t("快速搜索")
            helpText: topBar.shell.withKey(topBar.shell.t("搜索歌曲与操作"), "spotlight")
            onClicked: topBar.searchRequested()
        }

        UiStatusIconAtom {
            id: activityButton
            objectName: "shellActivityButton"
            theme: topBar.theme
            selected: topBar.controller.shellDiagnosticsOpen
            glyph: topBar.shell.mixAway ? "headphones" : "activity"
            status: topBar.shell.issue.id ? "error"
                : topBar.shell.componentBusy || topBar.shell.operationCount > 0 ? "running"
                : topBar.shell.mixAway ? "ready" : "idle"
            text: topBar.shell.t("本机诊断")
            ToolTip.text: topBar.shell.issue.id ? topBar.shell.t("检测到异常，点击打开本机诊断并导出诊断包")
                : topBar.shell.componentBusy ? topBar.shell.t("正在下载模型（点击查看本机诊断）")
                : topBar.shell.mixAway ? topBar.shell.t("混音正在播放（点击查看本机诊断）")
                : topBar.shell.t("本机诊断与导出排障包")
            onClicked: topBar.controller.support.showDiagnostics()
        }

        UiStatusIconAtom {
            objectName: "shellModelsButton"
            theme: topBar.theme
            selected: topBar.shell.stageTool === "components"
            glyph: "nav_components"
            status: topBar.shell.componentState
            text: topBar.shell.t("模型与组件")
            ToolTip.text: topBar.shell.modelSummary()
            onClicked: topBar.shell.setTool("components")
        }

        UiButton {
            objectName: "shellSafeExitButton"
            theme: topBar.theme
            quiet: true
            glyph: "save"
            padding: 0
            implicitWidth: 32
            implicitHeight: 30
            text: topBar.shell.t("安全保存并退出")
            helpText: topBar.shell.t("安全保存当前全部进度并退出（保存草稿与工程，安全收尾后台任务）")
            onClicked: topBar.safeExitRequested()
        }

        UiButton {
            objectName: "shellFocusModeButton"
            theme: topBar.theme
            quiet: true
            selected: topBar.shell.focusMode
            borderlessSelected: true
            glyph: topBar.shell.focusMode ? "restore" : "expand"
            padding: 0
            implicitWidth: 32
            implicitHeight: 30
            text: topBar.shell.focusMode ? topBar.shell.t("恢复侧栏") : topBar.shell.t("隐藏侧栏（专注模式）")
            helpText: topBar.shell.withKey(text, "focus_mode")
            onClicked: topBar.shell.toggleFocusMode()
        }

        UiDivider {
            theme: topBar.theme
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
                theme: topBar.theme
                quiet: true
                glyph: "window_minimize"
                padding: 0
                implicitWidth: 34
                implicitHeight: 30
                text: topBar.shell.t("最小化")
                onClicked: topBar.shell.showMinimized()
            }
            UiButton {
                objectName: "windowMaximizeButton"
                theme: topBar.theme
                quiet: true
                glyph: topBar.shell.isMaximized ? "window_restore" : "window_maximize"
                padding: 0
                implicitWidth: 34
                implicitHeight: 30
                text: topBar.shell.isMaximized ? topBar.shell.t("还原窗口") : topBar.shell.t("最大化")
                onClicked: topBar.shell.toggleMaximized()
            }
            UiButton {
                id: windowCloseBtn
                objectName: "windowCloseButton"
                theme: topBar.theme
                quiet: !hovered && !down
                destructive: hovered || down
                glyph: "close"
                padding: 0
                implicitWidth: 34
                implicitHeight: 30
                text: topBar.shell.t("关闭")
                onClicked: topBar.shell.close()
            }
        }
    }

    UiDivider {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        theme: topBar.theme
        opacity: topBar.theme.glassEnabled ? 0.55 : 1.0
    }
}
