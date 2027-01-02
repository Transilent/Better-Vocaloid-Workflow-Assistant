import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import VwaTheme
import "core"

// Unified frameless shell top bar: flat pipeline capsule, Spotlight trigger,
// 4 semantic status/action buttons (Diagnostics, Components, Safe Exit, Focus Mode),
// and integrated frameless window controls.
Rectangle {
    id: topBar
    readonly property bool glassHost: true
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
    color: theme.surfaceRecessed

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

        UiG2Rect {
            id: pipelineCapsule
            objectName: "shellPipelineCapsule"
            Layout.alignment: Qt.AlignVCenter
            implicitWidth: pipelineRow.implicitWidth + 14
            implicitHeight: 32
            radius: height / 2
            fillColor: topBar.theme.surfaceCard
            borderWidth: 1
            borderColor: topBar.theme.surfaceBorderSubtle
            property real activePillX: 0
            property real activePillW: 0
            property bool activePillReady: false
            property string pressedStage: ""
            function syncPipelinePill() {
                let activeRow = null
                let pressedRow = null
                let currentRow = null
                for (let i = 0; i < pipelineRepeater.count; ++i) {
                    const rowItem = pipelineRepeater.itemAt(i)
                    if (!rowItem || !rowItem.nodeItem) continue
                    const node = rowItem.nodeItem
                    if (node.active) {
                        activeRow = rowItem
                        break
                    }
                    if (!pressedRow && pressedStage !== "" && node.step && node.step.stage === pressedStage)
                        pressedRow = rowItem
                    if (!currentRow && node.currentStage)
                        currentRow = rowItem
                }
                const targetRow = activeRow || pressedRow || currentRow
                const target = targetRow ? targetRow.nodeItem : null
                if (!target || target.width <= 0) {
                    activePillReady = false
                    return
                }
                // Use layout coordinates relative to pipelineCapsule so UiButton press scale
                // animation (0.975 -> 1.0) never shifts or jitters the indicator pill.
                const nextX = pipelineRow.x + targetRow.x + target.x
                if (!isFinite(nextX)) return
                activePillX = nextX
                activePillW = target.width
                activePillReady = true
            }
            onWidthChanged: Qt.callLater(syncPipelinePill)
            onPressedStageChanged: Qt.callLater(syncPipelinePill)

            // Flat sliding indicator pill behind active pipeline stage
            UiG2Rect {
                id: pipelineActivePill
                objectName: "shellPipelineActivePill"
                z: 0
                visible: pipelineCapsule.activePillReady && pipelineCapsule.activePillW > 8
                x: pipelineCapsule.activePillX
                y: 3
                width: pipelineCapsule.activePillW
                height: pipelineCapsule.height - 6
                radius: height / 2
                fillColor: topBar.theme.glassEnabled ? topBar.theme.glassSelected : topBar.theme.selected
                borderWidth: topBar.theme.glassEnabled ? 1 : 0
                borderColor: topBar.theme.dark ? Qt.rgba(1, 1, 1, 0.14) : topBar.theme.selectedLine
                Behavior on x {
                    enabled: pipelineCapsule.activePillReady && !topBar.theme.reduceMotion
                    NumberAnimation { duration: 165; easing.type: Easing.OutCubic }
                }
                Behavior on width {
                    enabled: pipelineCapsule.activePillReady && !topBar.theme.reduceMotion
                    NumberAnimation { duration: 155; easing.type: Easing.OutCubic }
                }
            }
            RowLayout {
                id: pipelineRow
                objectName: "shellPipeline"
                z: 1
                anchors.centerIn: parent
                spacing: 0
                onXChanged: Qt.callLater(pipelineCapsule.syncPipelinePill)
                Repeater {
                    id: pipelineRepeater
                    model: topBar.shell.pipeline
                    onCountChanged: Qt.callLater(pipelineCapsule.syncPipelinePill)
                    delegate: RowLayout {
                        id: pipeItem
                        required property var modelData
                        required property int index
                        readonly property alias nodeItem: pipeNode
                        readonly property var prevStep: index > 0 ? topBar.shell.pipeline[index - 1] : null
                        readonly property var prevRow: prevStep ? (topBar.controller.songs.pipeline[prevStep.stage] || ({})) : ({})
                        readonly property bool prevReady: prevRow.state === "ready" || (prevRow.count || 0) > 0
                        spacing: 0
                        onXChanged: if (pipeNode.active || pipeNode.currentStage) Qt.callLater(pipelineCapsule.syncPipelinePill)
                        Rectangle {
                            visible: pipeItem.index > 0
                            Layout.preferredWidth: topBar.shell.compact ? 8 : 16
                            Layout.preferredHeight: pipeItem.prevReady ? 2 : 1
                            Layout.leftMargin: 2
                            Layout.rightMargin: 2
                            radius: height / 2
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
                            managedPill: true
                            active: topBar.peekOpen && topBar.activePeekStage === step.stage
                            currentStage: topBar.shell.sameSection(topBar.shell.activeWorkPage, step.route)
                                || (step.stage === "delivery" && topBar.shell.activeWorkPage === "publishing")
                            text: step.stage === "delivery" && topBar.shell.compact ? topBar.shell.t("PV") : step.label
                            status: task.id ? "running" : failure ? "error" : dataRow.state || "idle"
                            count: dataRow.count || 0
                            fraction: task.total ? task.fraction : -1
                            summary: task.id ? [task.label, task.remaining || task.timing].filter(Boolean).join(" · ")
                                : failure || topBar.shell.pipelineFiles(step.stage) || topBar.shell.t("查看这一阶段的文件")
                            onActiveChanged: Qt.callLater(pipelineCapsule.syncPipelinePill)
                            onCurrentStageChanged: Qt.callLater(pipelineCapsule.syncPipelinePill)
                            onDownChanged: {
                                if (down) {
                                    pipelineCapsule.pressedStage = step.stage
                                } else {
                                    const released = step.stage
                                    Qt.callLater(function() {
                                        if (pipelineCapsule.pressedStage === released)
                                            pipelineCapsule.pressedStage = ""
                                    })
                                }
                            }
                            onWidthChanged: if (active || currentStage) Qt.callLater(pipelineCapsule.syncPipelinePill)
                            onXChanged: if (active || currentStage) Qt.callLater(pipelineCapsule.syncPipelinePill)
                            onClicked: topBar.stagePeekRequested(step, pipeNode)
                        }
                    }
                }
            }
        }

        Item { Layout.fillWidth: true }

        // Quick Spotlight search
        UiButton {
            onGlass: true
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
            onGlass: true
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
            onGlass: true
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
                onGlass: true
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
                onGlass: true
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
                onGlass: true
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

    Rectangle {
        visible: topBar.theme.glassEnabled
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 1
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0.00; color: "transparent" }
            GradientStop { position: 0.14; color: topBar.theme.glassDivider }
            GradientStop { position: 0.50; color: topBar.theme.glassBorderSubtle }
            GradientStop { position: 0.86; color: topBar.theme.glassDivider }
            GradientStop { position: 1.00; color: "transparent" }
        }
    }
    UiDivider {
        visible: !topBar.theme.glassEnabled
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        theme: topBar.theme
    }
}
