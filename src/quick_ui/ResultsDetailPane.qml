import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Item {
    required property var page
    required property int taskCount
    objectName: "taskDetailPanel"
    UiEmptyState {
        anchors.centerIn: parent
        width: Math.min(360, parent.width - 20)
        visible: !page.selected && taskCount > 0
        theme: page.theme
        glyph: "nav_results"
        title: qsTr("选择一首歌查看文件")
        detail: qsTr("在这里打开创作文件，或清理不再使用的工程。")
    }
    Loader {
        id: taskDetailLoader
        objectName: "resultsTaskDetailLoader"
        anchors.fill: parent
        active: !!page.selected
        sourceComponent: taskDetailComponent
    }
    Component {
        id: taskDetailComponent
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 16
            spacing: 12

            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                UiIcon { glyph: "music_note"; tint: page.theme.accent; width: 24; height: 24 }
                ResultsControls.Heading {
                    Layout.fillWidth: true
                    font.pixelSize: 20
                    text: page.detail.jobId === page.selected && page.detail.title
                        ? page.detail.title : page.selectedRow.title || ""
                    elide: Text.ElideRight
                }
                ResultsControls.Action {
                    objectName: "setCurrentProject"
                    text: page.current.id === page.selected ? qsTr("当前工程") : qsTr("设为当前工程")
                    leadingGlyph: "check_circle"
                    enabled: page.current.id !== page.selected && !page.busy
                    onClicked: page.history.use(page.selected)
                }
                ResultsControls.Action {
                    glyph: "folder"; quiet: true
                    text: qsTr("打开目录")
                    enabled: page.detail.jobId === page.selected
                    onClicked: page.controller.openSelectedTaskFolder()
                }
                ResultsControls.Action {
                    glyph: "edit"; quiet: true
                    text: qsTr("重命名")
                    enabled: !page.busy && page.detail.jobId === page.selected && !page.isRunning
                    onClicked: page.openRename()
                }
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                ResultsControls.TextNote {
                    font.features: ({"tnum": 1})
                    text: [page.selectedRow.updatedText, page.measured.sizeText,
                        qsTr("%1 项文件").arg(page.history ? page.history.fileCount : 0)].filter(Boolean).join(" · ")
                }
                ResultsControls.TextNote {
                    Layout.fillWidth: true
                    elide: Text.ElideMiddle
                    text: page.selected
                    HoverHandler { id: detailPathHover }
                    ToolTip.visible: detailPathHover.hovered && truncated
                    ToolTip.text: text
                }
            }
            Flow {
                Layout.fillWidth: true
                visible: !!page.diagnostics.bpmLabel || !!page.diagnostics.vocalHealthLabel
                    || (page.diagnostics.reviewTotalCount > 0 && page.diagnostics.hasReviewTarget !== true)
                spacing: 6
                UiBadge {
                    theme: page.theme; visible: !!page.diagnostics.bpmLabel
                    text: page.diagnostics.bpmLabel || ""
                }
                UiBadge {
                    theme: page.theme; visible: !!page.diagnostics.vocalHealthLabel
                    text: page.diagnostics.vocalHealthLabel || ""
                }
                UiBadge {
                    theme: page.theme
                    visible: page.diagnostics.reviewTotalCount > 0 && page.diagnostics.hasReviewTarget !== true
                    fill: (page.diagnostics.reviewHighCount || 0) > 0
                        ? page.theme.warningFill
                        : (page.theme.glassEnabled ? page.theme.glassPill : page.theme.bgRaised)
                    ink: (page.diagnostics.reviewHighCount || 0) > 0
                        ? page.theme.warningInk : page.theme.muted
                    text: (page.diagnostics.reviewHighCount || 0) > 0
                        ? qsTr("待核对 %1 项").arg(page.diagnostics.reviewHighCount || 0)
                        : qsTr("次要提示 %1 项").arg(page.diagnostics.reviewSecondaryCount || 0)
                }
            }
            Flow {
                Layout.fillWidth: true
                spacing: 8
                visible: page.diagnostics.hasReviewTarget === true
                    || page.preparedStyle.available === true
                    || (page.current.id === page.selected && suggestions.count > 0)
                ResultsControls.Action {
                    objectName: "resultsReviewNotesButton"
                    visible: page.diagnostics.hasReviewTarget === true
                    enabled: !page.busy && !page.isRunning
                    warning: (page.diagnostics.reviewHighCount || 0) > 0
                    leadingGlyph: "issues"
                    text: (page.diagnostics.reviewHighCount || 0) > 0
                        ? qsTr("前往校对与快速调教（%1）").arg(page.diagnostics.reviewHighCount || 0)
                        : qsTr("查看次要核对提示（%1）").arg(page.diagnostics.reviewSecondaryCount || 0)
                    onClicked: page.controller.reviewTaskNotes(page.selected)
                }
                Repeater {
                    id: suggestions
                    model: page.current.id === page.selected ? (page.controller.songs.nextSteps || []) : []
                    delegate: ResultsControls.Action {
                        required property var modelData
                        text: modelData.title
                        helpText: modelData.reason
                        onClicked: page.controller.songs.runNextStep(modelData.action_id)
                    }
                }
                ResultsControls.Action {
                    objectName: "resultsPreparedStyle"
                    visible: page.preparedStyle.available === true
                    leadingGlyph: "sparkles"
                    text: qsTr("收藏原唱风格…")
                    enabled: !page.busy && !page.isRunning
                    onClicked: page.openPreparedStyle()
                }
            }
            UiCard {
                Layout.fillWidth: true
                Layout.preferredHeight: activityContents.implicitHeight + 20
                visible: page.isRunning || page.isFailed || page.isResumableStopped
                theme: page.theme
                ColumnLayout {
                    id: activityContents
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 8
                    RowLayout {
                        Layout.fillWidth: true
                        UiStatusDot {
                            theme: page.theme
                            state: page.isRunning ? "running" : page.isFailed ? "error" : "warning"
                        }
                        ResultsControls.TextNote {
                            Layout.fillWidth: true
                            wrapMode: Text.Wrap
                            text: page.isRunning ? qsTr("这首歌正在处理。") : page.detail.creatorError || ""
                        }
                    }
                    UiProgressBar {
                        Layout.fillWidth: true
                        theme: page.theme
                        visible: page.isRunning
                        indeterminate: !page.active.total
                        value: page.active.fraction || 0
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        ResultsControls.Action {
                            leadingGlyph: "pause"
                            text: page.active.pausing ? qsTr("正在暂停…") : qsTr("安全暂停")
                            visible: page.isRunning && !!page.active.canPause
                            enabled: !page.active.pausing && !page.active.cancelling
                            onClicked: page.controller.pauseActiveOperation(page.active.id)
                        }
                        ResultsControls.Action {
                            leadingGlyph: "close"
                            text: qsTr("取消任务")
                            visible: page.isRunning && !!page.active.canCancel
                            enabled: !page.active.cancelling
                            onClicked: page.controller.cancelActiveOperation(page.active.id)
                        }
                        ResultsControls.Action {
                            leadingGlyph: page.isResumableStopped ? "play" : "refresh"
                            text: page.isResumableStopped ? qsTr("继续处理") : qsTr("一键重试")
                            visible: (page.isFailed || page.isResumableStopped) && !!page.detail.canResume
                            enabled: !page.busy
                            onClicked: page.controller.resumeSelectedTask()
                        }
                        ResultsControls.Action {
                            leadingGlyph: "file"
                            text: qsTr("查看详细日志")
                            visible: !!page.detail.hasLog
                            onClicked: page.openDetailsLog()
                        }
                    }
                }
            }

            ScrollView {
                id: detailScroll
                Layout.fillWidth: true; Layout.fillHeight: true
                clip: true
                contentWidth: availableWidth
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ColumnLayout {
                    width: detailScroll.availableWidth
                    spacing: 10
                    Repeater {
                        model: page.detailGroups
                        delegate: UiInspectorSection {
                            required property var modelData
                            Layout.fillWidth: true
                            theme: page.theme
                            title: modelData.title
                            expanded: true
                            Repeater {
                                model: modelData.files
                                delegate: RowLayout {
                                    id: fileLine
                                    required property var modelData
                                    Layout.fillWidth: true
                                    spacing: 3
                                    HoverHandler { id: fileHover; blocking: false }
                                    UiFileRow {
                                        id: file
                                        theme: page.theme
                                        Layout.fillWidth: true
                                        objectName: "historyFileRow"
                                        text: fileLine.modelData.name
                                        fullPath: fileLine.modelData.path
                                        playExternally: /\.(wav|flac|mp3|ogg|m4a|aac|opus|aif|aiff|mp4|mkv|mov|webm)$/i.test(fileLine.modelData.name)
                                        url: fileLine.modelData.url
                                        onPlayRequested: page.history.fileAction("play", fileLine.modelData.path)
                                        fileIcon: fileLine.modelData.glyph
                                        sizeText: fileLine.modelData.sizeText
                                        onOpenRequested: page.history.fileAction("open", fileLine.modelData.path)
                                        onRevealRequested: page.history.fileAction("reveal", fileLine.modelData.path)
                                        onContextRequested: fileOptions.popup()
                                    }
                                    Repeater {
                                        model: fileLine.modelData.actions || []
                                        delegate: ResultsControls.Action {
                                            required property var modelData
                                            text: modelData.text
                                            quiet: true
                                            visible: fileHover.hovered || file.showActions || activeFocus
                                            enabled: !page.busy
                                            onClicked: page.history.fileAction(modelData.id, fileLine.modelData.path)
                                        }
                                    }
                                    ResultsControls.Action {
                                        glyph: "close"; quiet: true
                                        text: qsTr("移出列表（不删本地文件）")
                                        visible: !!fileLine.modelData.removable && (fileHover.hovered || file.showActions || activeFocus)
                                        onClicked: page.history.fileAction("unlink", fileLine.modelData.path)
                                    }
                                    UiMenu {
                                        id: fileOptions
                                        theme: page.theme
                                        UiMenuItem {
                                            text: qsTr("定位文件")
                                            onTriggered: page.history.fileAction("reveal", fileLine.modelData.path)
                                        }
                                        UiMenuItem {
                                            text: file.playExternally ? qsTr("用外部播放器播放") : qsTr("打开文件")
                                            onTriggered: page.history.fileAction(file.playExternally ? "play" : "open",
                                                                                 fileLine.modelData.path)
                                        }
                                        UiMenuItem {
                                            text: qsTr("移出列表（不删本地文件）")
                                            visible: !!fileLine.modelData.removable
                                            height: visible ? implicitHeight : 0
                                            onTriggered: page.history.fileAction("unlink", fileLine.modelData.path)
                                        }
                                    }
                                }
                            }
                        }
                    }
                    UiEmptyState {
                        Layout.fillWidth: true
                        Layout.topMargin: 24
                        visible: !page.detailGroups.length
                        theme: page.theme
                        glyph: "folder_open"
                        title: qsTr("这首歌还没有文件")
                        detail: qsTr("处理后的文件会自动出现在这里，也可关联本机已有文件。")
                    }
                    NegotiationReceiptCard {
                        objectName: "resultsNegotiationReceipt"
                        Layout.fillWidth: true
                        theme: page.theme
                        receipt: page.detail.negotiationReceipt || ({})
                    }
                }
            }
            UiDivider { theme: page.theme; Layout.fillWidth: true }
            Flow {
                Layout.fillWidth: true
                Layout.preferredHeight: implicitHeight
                Layout.bottomMargin: page.theme.shellDockOccupiedHeight
                spacing: 6
                ResultsControls.Action {
                    text: qsTr("添加外部文件到此歌…")
                    leadingGlyph: "link"
                    enabled: !page.busy
                    onClicked: page.openLinkFile()
                }
                ResultsControls.Action {
                    objectName: "clearProjectCache"
                    leadingGlyph: "eraser"
                    text: qsTr("仅清中间缓存") + page.saving(page.measured.cache)
                    enabled: !page.busy && page.measured.cache > 0 && !page.isRunning
                    onClicked: page.confirmCleanup([page.selected], true)
                }
                ResultsControls.Action {
                    objectName: "deleteProjectFolder"
                    text: qsTr("删除整个目录")
                    leadingGlyph: "trash"
                    destructive: true
                    enabled: !page.busy && !!page.detail.canDelete
                    helpText: page.detail.taskBlockReason || qsTr("永久删除此工程目录")
                    onClicked: page.confirmCleanup([page.selected], false)
                }
            }
        }
    }
}
