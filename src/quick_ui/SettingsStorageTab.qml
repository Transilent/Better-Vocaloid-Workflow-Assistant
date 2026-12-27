import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

ColumnLayout {
    required property var page
    objectName: "settingsStorage"
    spacing: 16
    SettingsControls.Group {
        title: page.t("网络与下载")
        SettingsControls.Setting {
            title: page.t("网络代理")
            action: SettingsControls.Segments { settingsPage: page; key: "network_proxy_mode"; labels: ["跟随系统", "直连不走代理", "自定义代理"].map(page.t); values: ["system", "direct", "custom"] }
        }
        SettingsControls.Setting {
            title: page.t("代理地址")
            visible: page.settings.network_proxy_mode === "custom"
            action: RowLayout {
                implicitWidth: 350
                UiTextField {
                    Layout.fillWidth: true
                    theme: page.theme
                    placeholderText: "http://127.0.0.1:7890"
                    hoverEnabled: true
                    ToolTip.visible: hovered && !!text
                    ToolTip.delay: 500
                    ToolTip.text: text
                    text: page.settings.proxy_url || ""
                    onEditingFinished: page.controller.setSetting("proxy_url", text)
                }
                SettingsControls.Action { text: page.t("测试连接"); onClicked: page.controller.testConnection() }
            }
        }
        SettingsControls.Setting {
            title: page.t("首选下载源")
            detail: page.t("程序更新与模型组件下载默认共用此设置。")
            action: SettingsControls.Choice { settingsPage: page;
                objectName: "downloadSourceChoice"
                key: "download_source"
                model: page.controller.downloadSources
            }
        }
        SettingsControls.Setting {
            title: page.t("同时下载任务数")
            action: SettingsControls.Segments { settingsPage: page; key: "download_workers"; labels: ["1", "2", "3", "4"]; values: [1, 2, 3, 4] }
        }
    }
    SettingsControls.Group {
        title: page.t("存储与缓存")
        SettingsControls.Setting {
            title: page.t("默认工程目录")
            helpText: detail
            detail: String(page.settings.output_directory || "")
            action: RowLayout {
                spacing: 6
                SettingsControls.Action { leadingGlyph: "folder"; text: page.t("更改目录…"); onClicked: outputDialog.open() }
                SettingsControls.Action { glyph: "refresh"; quiet: true; text: page.t("恢复默认"); helpText: page.t("恢复默认"); onClicked: page.controller.resetOutputDirectory() }
                SettingsControls.Action { glyph: "external"; quiet: true; text: page.t("打开目录"); helpText: page.t("打开目录"); onClicked: page.controller.openOutputDirectory() }
            }
        }
        SettingsControls.Setting {
            title: page.t("额外扫描的歌曲文件夹")
            detail: page.t("历史工程列表会自动扫描默认目录与以下文件夹；移出列表不会删除本地文件。")
            action: SettingsControls.Action {
                objectName: "registerJobFolderButton"
                leadingGlyph: "folder"
                text: page.t("添加文件夹…")
                onClicked: registerJobDialog.open()
            }
        }
        Repeater {
            model: page.controller.registeredJobRoots || []
            SettingsControls.Setting {
                id: rootRow
                required property var modelData
                title: modelData.isActive ? page.t("当前默认目录")
                    : modelData.isDefault ? page.t("程序内置目录") : page.t("自定义登记目录")
                detail: modelData.path
                helpText: modelData.unsafe ? page.t(modelData.warningText) : modelData.path
                action: RowLayout {
                    spacing: 6
                    UiBadge {
                        objectName: rootRow.modelData.unsafe ? "unsafeJobRootWarning" : ""
                        visible: !!rootRow.modelData.unsafe || !rootRow.modelData.exists || rootRow.modelData.isActive
                        theme: page.theme
                        ink: rootRow.modelData.unsafe || !rootRow.modelData.exists ? page.theme.warning : page.theme.success
                        text: rootRow.modelData.unsafe ? page.t("已跳过不安全目录")
                            : !rootRow.modelData.exists ? page.t("目录暂不可访问") : page.t("默认保存")
                    }
                    SettingsControls.Action {
                        objectName: rootRow.modelData.unsafe ? "unsafeJobRootAction" : ""
                        visible: !!rootRow.modelData.removable
                        quiet: true
                        glyph: rootRow.modelData.isActive ? "refresh" : "close"
                        text: rootRow.modelData.isActive ? page.t("恢复默认") : page.t("移除登记")
                        helpText: text
                        onClicked: {
                            if (rootRow.modelData.isActive)
                                page.controller.resetOutputDirectory()
                            else
                                page.controller.unregisterJobRoot(rootRow.modelData.raw)
                        }
                    }
                }
            }
        }
        SettingsControls.Setting {
            title: page.t("临时缓存空间")
            detail: page.storage.busy ? page.t("正在统计…") : page.storage.scanned
                ? page.t("可清理 {0} 项").replace("{0}", page.disposable.length)
                : page.t("统计后可清理可重新生成的文件。")
            action: RowLayout {
                spacing: 6
                SettingsControls.Action { glyph: "refresh"; quiet: true; text: page.t("重新统计"); helpText: page.t("重新统计"); enabled: !page.storage.busy; onClicked: page.controller.refreshStorage() }
                SettingsControls.Action {
                    leadingGlyph: "eraser"
                    text: page.t("一键清理临时缓存")
                    enabled: !page.storage.busy && !page.workspace.workBusy && page.disposable.length > 0
                    helpText: page.workspace.workBusy ? page.t("当前有任务正在运行，请等待完成后再清理缓存。") : ""
                    onClicked: cleanDialog.open()
                }
            }
        }
        SettingsControls.Setting {
            title: page.t("旧版工程与设置")
            detail: page.t("从旧目录复制歌曲和设置，保留这里已有的文件。")
            action: SettingsControls.Action {
                objectName: "importLegacyFolder"
                leadingGlyph: "folder"
                text: page.t("从旧版目录迁入数据…")
                enabled: !page.storage.busy
                onClicked: migrationFolder.open()
            }
        }
        SettingsControls.Hint {
            visible: !!page.storage.migrationMessage
            text: page.storage.migrationMessage || ""
        }
        Repeater {
            model: page.storage.rows || []
            SettingsControls.Setting {
                id: storageRow
                required property var modelData
                title: page.t(modelData.title)
                detail: modelData.path
                helpText: modelData.path
                action: UiBadge {
                    theme: page.theme
                    text: modelData.size + (modelData.protected ? " · " + page.t("正在使用") : "")
                }
            }
        }
        SettingsControls.Hint { visible: !!page.storage.freed_label; text: page.t("已释放") + " " + String(page.storage.freed_label || "") }
        SettingsControls.Hint { visible: !!page.storage.error; text: String(page.storage.error || "") }
    }
    FolderDialog {
        id: migrationFolder
        title: page.t("选择旧版 VWA 目录")
        onAccepted: { const d = selectedFolder; Qt.callLater(() => page.controller.startFullMigration(d)) }
    }

    FolderDialog { id: outputDialog; currentFolder: page.controller.jobFolderUrl; title: page.t("更改默认工程目录"); onAccepted: { const d = selectedFolder; Qt.callLater(() => page.controller.chooseOutput(d)) } }
    FolderDialog { id: registerJobDialog; currentFolder: page.controller.jobFolderUrl; title: page.t("登记已有工程目录"); onAccepted: { const d = selectedFolder; Qt.callLater(() => page.controller.registerJobFolder(d)) } }
    UiDialog {
        id: cleanDialog
        theme: page.theme
        title: page.t("清理临时缓存")
        standardButtons: Dialog.Ok | Dialog.Cancel
        Label {
            width: 420
            wrapMode: Text.Wrap
            text: page.t("仅清理可重新生成的中间缓存，不会删除任何歌曲工程与已下载模型。")
        }
        onAccepted: page.controller.cleanStorage(page.disposable.map(row => row.path))
    }
}
