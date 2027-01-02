import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

ColumnLayout {
    required property var page
    objectName: "settingsAbout"
    spacing: 16
    SettingsControls.Group {
        title: page.t("软件更新")
        SettingsControls.Setting {
            title: page.t("当前版本")
            detail: page.controller.currentVersionDisplay
            action: SettingsControls.Action { leadingGlyph: "refresh"; text: page.t("检查更新"); onClicked: page.controller.checkForUpdates() }
        }
        SettingsControls.Setting { title: page.t("启动时自动检查更新"); action: SettingsControls.Check { settingsPage: page; key: "check_for_updates"; Accessible.name: page.t("启动时自动检查更新") } }
        SettingsControls.Setting {
            title: page.t("自动静默下载小体积更新")
            helpText: page.t("小于 150 MB 的程序更新会在后台低优先级自动下载（支持断点续传），下次启动时提示安装。")
            action: SettingsControls.Check { settingsPage: page; objectName: "autoDownloadUpdatesCheck"; key: "auto_download_updates"; Accessible.name: page.t("自动静默下载小体积更新") }
        }
        SettingsControls.Setting {
            title: page.t("下载更新后自动倒计时重启安装")
            helpText: page.t("更新包下载并校验完成后，在无运行任务时自动倒计时重启并完成安装；关闭后需手动点击重启。")
            action: SettingsControls.Check { settingsPage: page; objectName: "settingsAutoRestartUpdates"; key: "auto_restart_updates"; Accessible.name: page.t("下载更新后自动倒计时重启安装") }
        }
        SettingsControls.Setting {
            title: page.t("更新频道")
            helpText: page.t("正式版与内测版可随时切换；从内测版切回正式版后，将在下一更高正式版发布时自动并轨。")
            action: SettingsControls.Choice { settingsPage: page; objectName: "updateChannelChoice"; key: "update_channel"; model: page.options(["正式版", "内测版"], ["stable", "beta"]) }
        }
        SettingsControls.Hint {
            visible: page.update.silent_download_state === "downloading" || page.update.silent_download_state === "paused"
            text: page.update.silent_download_state === "paused"
                ? page.t("后台静默更新已避让当前任务暂停，空闲后自动断点续传。")
                : page.t("正在后台静默下载更新（支持断点续传）…")
        }
        UiProgressBar {
            Layout.fillWidth: true; Layout.margins: 12
            theme: page.theme
            visible: page.update.silent_download_state === "downloading"
            indeterminate: !page.update.silent_download_total
            value: page.update.silent_download_total ? page.update.silent_download_done / page.update.silent_download_total : 0
        }
        SettingsControls.Hint { visible: !!page.update.message; text: String(page.update.message || "") }
        UiProgressBar {
            Layout.fillWidth: true; Layout.margins: 12
            theme: page.theme
            visible: page.update.update_state === "downloading"
            indeterminate: !page.update.total
            value: page.update.total ? page.update.done / page.update.total : 0
        }
        SettingsControls.Hint { objectName: "updateReleaseNotes"; visible: !!page.update.notes; text: String(page.update.notes || "") }
        RowLayout {
            id: updateActions
            objectName: "settingsUpdateActions"
            Layout.margins: 12
            readonly property bool actionable: page.update.update_state !== "failed"
            readonly property bool showDownload: !!page.update.can_update && !page.update.apply_ready
                && actionable && page.update.update_state !== "downloading"
                && page.update.silent_download_state !== "downloading"
            readonly property bool showApply: !!page.update.apply_ready
            readonly property bool showFullMigrate: !!page.update.can_full_migrate && !page.update.apply_ready && actionable
            readonly property bool showRelease: !showFullMigrate
                && (!page.update.can_update && !!page.update.url && page.update.update_state === "available")
            readonly property bool showCancel: (page.update.update_state === "downloading"
                || !!page.update.auto_restart_active) && !!page.update.can_cancel
            visible: showDownload || showApply || showFullMigrate || showRelease || showCancel
            SettingsControls.Action { id: download; objectName: "settingsDownloadUpdate"; primary: true; leadingGlyph: "export_file"; visible: updateActions.showDownload; text: page.t("下载更新"); onClicked: page.controller.downloadUpdate() }
            SettingsControls.Action { id: applyUpdate; objectName: "settingsApplyUpdate"; primary: true; leadingGlyph: "refresh"; visible: updateActions.showApply; enabled: !page.controller.workBusy; text: page.t("立即重启并安装"); onClicked: page.controller.applyUpdate() }
            SettingsControls.Action { id: fullMigrate; objectName: "settingsFullMigrate"; primary: true; leadingGlyph: "sparkles"; visible: updateActions.showFullMigrate; enabled: !page.controller.workBusy; text: page.t("一键下载并自动迁移"); onClicked: page.controller.startFullMigration() }
            SettingsControls.Action { id: release; objectName: "settingsOpenRelease"; leadingGlyph: "external"; visible: updateActions.showRelease; text: page.t("查看发布页"); onClicked: page.controller.openRelease() }
            SettingsControls.Action { id: cancel; objectName: "settingsCancelUpdate"; leadingGlyph: "close"; visible: updateActions.showCancel; text: page.t("取消下载"); onClicked: page.controller.cancelUpdate() }
        }
    }
    SettingsControls.Group {
        title: page.t("问题排查与在线反馈")
        SettingsControls.Setting {
            title: page.t("在线反馈与建议")
            helpText: page.t("在应用内直接填写并一键附带脱敏诊断包，提交后可在本页随时查看处理进度与修复版本。")
            action: RowLayout {
                spacing: 6
                SettingsControls.Action {
                    objectName: "settingsOpenFeedback"
                    primary: true
                    leadingGlyph: "feedback"
                    text: page.t("应用内提交反馈")
                    onClicked: page.controller.openFeedbackDialog("bug", "", "app_settings")
                }
                SettingsControls.Action {
                    objectName: "settingsOpenWebFeedback"
                    quiet: true
                    trailingGlyph: "external"
                    text: page.t("网页版")
                    onClicked: page.controller.openFeedback("bug", "", "app_settings")
                }
            }
        }
        SettingsControls.Setting {
            title: page.t("本机诊断")
            action: RowLayout {
                spacing: 6
                SettingsControls.Action { objectName: "showLocalDiagnostics"; leadingGlyph: "activity"; text: page.t("打开本机诊断与导出"); onClicked: page.controller.showDiagnostics() }
                SettingsControls.Action { glyph: "copy"; quiet: true; text: page.t("复制环境摘要"); helpText: page.t("复制环境摘要"); onClicked: page.controller.copyDiagnosticsWhenReady() }
            }
        }
    }
    SettingsControls.Group {
        title: page.t("我的反馈进度")
        Item {
            Layout.fillWidth: true
            Layout.margins: 12
            implicitHeight: ticketsPanel.implicitHeight
            FeedbackTicketsPanel {
                id: ticketsPanel
                anchors.left: parent.left
                anchors.right: parent.right
                theme: page.theme
                feedback: page.controller.feedback
            }
        }
    }
    SettingsControls.Group {
        title: page.t("关于与交流")
        SettingsControls.Setting {
            title: page.t("快速引导")
            action: SettingsControls.Action { leadingGlyph: "help_circle"; text: page.t("重新查看快速引导"); onClicked: page.workspace.showQuickGuide() }
        }
        SettingsControls.Setting { title: page.t("官方交流 QQ 群"); detail: page.controller.qqGroup; action: SettingsControls.Action { leadingGlyph: "copy"; text: page.t("复制群号"); onClicked: page.controller.copyCommunity() } }
        SettingsControls.Setting {
            title: page.t("项目主页与许可")
            action: RowLayout {
                spacing: 6
                SettingsControls.Action { objectName: "openWebsite"; leadingGlyph: "external"; text: page.t("访问官网"); onClicked: page.controller.openWebsite() }
                SettingsControls.Action { leadingGlyph: "external"; text: page.t("访问 GitHub 主页"); onClicked: Qt.openUrlExternally("https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant") }
                SettingsControls.Action { text: page.t("开源许可"); onClicked: Qt.openUrlExternally("https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/blob/main/LICENSE") }
            }
        }
    }
}
