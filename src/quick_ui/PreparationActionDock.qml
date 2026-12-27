import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

RowLayout {
    required property var page
    id: preparationActions
    objectName: "preparationActionBar"
    spacing: 7
    PreparationControls.Caption {
        id: preparationStatusCaption
        Layout.fillWidth: !page.done
        Layout.alignment: Qt.AlignVCenter
        wrapMode: page.done ? Text.NoWrap : Text.Wrap
        color: page.draftChangedAfterDone ? page.theme.warning
            : page.done ? page.theme.success
            : page.task.state === "failed" ? page.theme.error
            : page.task.state === "paused" ? page.theme.warning
            : page.theme.text
        text: page.draftChangedAfterDone ? page.t("参数已修改")
            : page.done ? page.t("已完成")
            : page.task.state === "paused" ? page.t("已安全暂停，已完成的中间步骤已保留，可随时继续。")
            : page.task.state === "failed" ? (page.task.recovery_message
                || page.task.message
                || page.t("准备未完成。可用 CPU 重试，或检查素材和模型。"))
            : page.needsComponents ? page.t("当前方案缺少 {0}。").replace("{0}", page.componentSummary)
            : page.injecting && !page.draft.score_path ? page.t("请先选择要注入原唱的工程。")
            : page.injecting && !page.injectionReady ? page.t("请选择至少一条曲线并将强度设为大于零。")
            : !page.hasInput ? page.t("请先放入歌曲或粘贴 B 站链接")
            : page.t("就绪") + " · " + page.controller.shellStatus.accelerator
    }
    Item {
        visible: page.done
        Layout.fillWidth: true
        Layout.minimumWidth: 8
    }
    RowLayout {
        id: preparationDoneActions
        objectName: "preparationDoneActions"
        visible: page.done
        Layout.alignment: Qt.AlignVCenter | Qt.AlignRight
        spacing: 6
        PreparationControls.Action {
            objectName: "redoPreparationWithCurrentSettings"
            visible: page.draftChangedAfterDone
            primary: true
            enabled: !page.locked && page.hasInput && (!page.injecting || page.injectionReady)
            leadingGlyph: "refresh"
            text: page.injecting ? page.t("以当前设置重新注入") : page.t("以当前设置重新准备")
            helpText: page.t("按刚才调整的新参数重新生成工程，自动复用已完成的下载与缓存步骤。")
            onClicked: page.redo()
        }
        UiBadge {
            objectName: "preparationReviewCountBadge"
            visible: !page.draftChangedAfterDone && page.projectMode && page.preparedReviewHighCount > 0 && !page.preparedHasReviewTarget
            theme: page.theme
            implicitHeight: 34
            radius: page.theme.radiusMd
            fill: page.theme.warningFill
            ink: page.theme.warningInk
            text: page.t("待核对 {0} 处").replace("{0}", page.preparedReviewHighCount)
        }
        PreparationControls.Action {
            objectName: "preparationReviewNotesButton"
            visible: !page.draftChangedAfterDone && page.projectMode && page.preparedHasReviewTarget
                && (page.preparedReviewHighCount > 0 || page.preparedReviewSecondaryCount > 0)
            enabled: !page.locked
            warning: page.preparedReviewHighCount > 0
            quiet: page.preparedReviewHighCount === 0
            leadingGlyph: "issues"
            trailingGlyph: "arrow_right"
            text: page.preparedReviewHighCount > 0
                ? page.t("待核对 {0} 处").replace("{0}", page.preparedReviewHighCount)
                : page.t("次要提示 {0} 处").replace("{0}", page.preparedReviewSecondaryCount)
            helpText: page.preparedReviewHighCount > 0
                ? page.t("检测到 {0} 处建议核对的音符，点击可前往“校对与快速调教”检查（非必须，也可直接打开目录获取工程）。").replace("{0}", page.preparedReviewHighCount)
                : page.t("检测到 {0} 处次要提示，点击可前往“校对与快速调教”查看（非必须，也可直接打开目录获取工程）。").replace("{0}", page.preparedReviewSecondaryCount)
            onClicked: page.controller.openPreparedReview()
        }
        PreparationControls.Action {
            objectName: "preparationSaveStyle"
            visible: !page.draftChangedAfterDone && page.projectMode && page.preparedStyle.available === true
                && page.preparedStyle.jobId === page.task.job
            enabled: !page.locked
            leadingGlyph: "sparkles"
            text: page.t("收藏风格")
            helpText: page.t("收藏原唱风格…")
            onClicked: page.preparedStyleDialogLoader.ensure().showProfile(page.preparedStyle)
        }
        PreparationControls.Action {
            visible: !page.draftChangedAfterDone && (page.projectMode || page.injected)
            primary: !(page.preparedHasReviewTarget && page.preparedReviewHighCount > 0)
            leadingGlyph: "nav_tuning"; trailingGlyph: "arrow_right"
            text: (page.preparedHasReviewTarget && page.preparedReviewHighCount > 0)
                ? page.t("前往调教") : page.t("前往校对与快速调教")
            helpText: page.t("前往校对与快速调教")
            enabled: !page.locked
            onClicked: page.controller.openPreparedIn("tuning")
        }
        PreparationControls.Action {
            visible: !page.draftChangedAfterDone && !page.projectMode && !page.injected
            primary: true
            leadingGlyph: "nav_chorus"; trailingGlyph: "arrow_right"
            text: page.t("去真人人声修音"); enabled: !page.locked
            onClicked: page.controller.openPreparedIn("chorus")
        }
        PreparationControls.Action {
            objectName: "preparationOpenFolder"
            quiet: true
            leadingGlyph: "folder"
            text: page.draftChangedAfterDone ? page.t("上次目录") : page.t("打开目录")
            helpText: page.t("工程已生成，无需等待核对即可直接打开输出目录使用。")
            onClicked: page.controller.openPreparationFolder()
        }
        PreparationControls.Action {
            objectName: "preparationMoreDoneActions"
            quiet: true
            trailingGlyph: "chevron_down"
            enabled: !page.locked
            text: page.injected ? page.t("外部编辑器") : page.t("更多")
            helpText: page.injected ? page.t("发送到外部编辑器") : page.t("更多操作")
            onClicked: doneActionsMenu.open()
            UiMenu {
                id: doneActionsMenu
                theme: page.theme
                y: -implicitHeight - 4
                UiMenuItem {
                    objectName: "preparationRedoMenuItem"
                    visible: !page.draftChangedAfterDone
                    height: visible ? implicitHeight : 0
                    text: page.injecting ? page.t("以当前设置重新注入") : page.t("以当前设置重新准备")
                    onTriggered: page.redo()
                }
                UiMenuItem {
                    visible: page.draftChangedAfterDone && (page.projectMode || page.injected)
                    height: visible ? implicitHeight : 0
                    text: page.t("前往校对与快速调教")
                    onTriggered: page.controller.openPreparedIn("tuning")
                }
                UiMenuSeparator { visible: page.projectMode || page.injected; height: visible ? implicitHeight : 0 }
                UiMenuItem {
                    objectName: "preparationSendAce"
                    visible: page.projectMode || page.injected
                    height: visible ? implicitHeight : 0
                    text: page.t("发送到 ACE Studio")
                    onTriggered: page.controller.openPreparedIn("ace")
                }
                UiMenuItem {
                    objectName: "preparationSendTuneLab"
                    visible: page.projectMode || page.injected
                    height: visible ? implicitHeight : 0
                    text: page.t("发送到 TuneLab")
                    onTriggered: page.controller.openPreparedIn("tunelab")
                }
                UiMenuSeparator { visible: page.projectMode && !page.injected; height: visible ? implicitHeight : 0 }
                UiMenuItem {
                    visible: page.projectMode
                    height: visible ? implicitHeight : 0
                    text: page.t("去真人人声修音")
                    onTriggered: page.controller.openPreparedIn("chorus")
                }
                UiMenuItem {
                    visible: !page.injected
                    height: visible ? implicitHeight : 0
                    text: page.t("去混音")
                    onTriggered: page.controller.openPreparedIn("audio_mixdown")
                }
                UiMenuItem {
                    visible: page.queue.length > 0
                    height: visible ? implicitHeight : 0
                    text: page.t("继续处理下一首")
                    onTriggered: page.begin()
                }
            }
        }
    }
    PreparationControls.Action {
        objectName: "preparationReviewComponents"
        visible: page.needsComponents
        enabled: !page.locked
        quiet: true
        leadingGlyph: "nav_components"
        text: page.t("查看所需组件")
        onClicked: page.reviewComponents()
    }
    PreparationControls.Action {
        objectName: "preparationUseCoreOptions"
        visible: page.needsComponents && page.canUseCoreOptions
        enabled: !page.locked
        quiet: true
        text: page.t("改用内置选项")
        onClicked: page.useCoreOptions()
    }
    PreparationControls.PresetButton {
        owner: page
        visible: !page.injecting && page.presetInDock
    }
    PreparationControls.Action {
        visible: !page.done && !page.canRetryCpu && !page.needsComponents
        quiet: true; glyph: "sliders"
        padding: 0
        implicitWidth: 34; implicitHeight: 34
        text: page.t("去设置调整")
        onClicked: page.controller.openSettingsTab("hardware")
    }
    PreparationControls.Action {
        objectName: "preparationFixOutputDir"
        visible: !page.busy && page.task.state === "failed" && page.task.recovery_action === "output_directory"
        enabled: !page.locked
        primary: true
        leadingGlyph: "folder"
        text: page.t("更改输出目录…")
        onClicked: page.output.open()
    }
    PreparationControls.Action {
        objectName: "preparationFixComponents"
        visible: !page.busy && page.task.state === "failed" && page.task.recovery_action === "components"
        enabled: !page.locked
        primary: true
        leadingGlyph: "nav_components"
        text: page.canOfferQuickInstall ? page.t("一键安装缺失组件") : page.t("前往补齐组件")
        onClicked: {
            if (page.canOfferQuickInstall && typeof page.controller.installMissingPreparationComponents === "function")
                page.controller.installMissingPreparationComponents()
            else
                page.reviewComponents()
        }
    }
    PreparationControls.Action {
        objectName: "preparationFailureFeedback"
        visible: !page.busy && page.task.state === "failed"
        leadingGlyph: "feedback"
        text: page.t("诊断与反馈")
        helpText: page.t("打开本机诊断弹窗，一键导出脱敏 .zip 日志并直达在线反馈页。")
        onClicked: page.controller.support.showDiagnostics()
    }
    PreparationControls.Action {
        objectName: "retryPreparationCpu"
        visible: page.canRetryCpu
        leadingGlyph: "refresh"
        text: page.t("改用 CPU 重试")
        helpText: page.t("继续原来的歌曲，从未完成的步骤改用 CPU，保留已完成的文件。")
        onClicked: page.controller.retryPreparation(true)
    }
    PreparationControls.Action {
        objectName: "startPreparation"
        visible: !page.busy && !page.done
        primary: true
        enabled: !page.locked && (page.task.can_retry || (page.hasInput && (!page.injecting || page.injectionReady)) || page.queue.length > 0)
        leadingGlyph: "play"
        text: page.task.can_retry
            ? (["paused", "partial", "cancelled"].includes(page.task.state) ? page.t("继续处理") : page.t("重新准备"))
            : page.injecting ? page.t("注入原唱曲线")
            : page.queue.length ? page.t("开始排队处理（{0} 首）").replace("{0}", page.queue.length) : page.t("开始准备")
        onClicked: if (page.task.can_retry) page.controller.retryPreparation(false); else page.begin()
    }
}
