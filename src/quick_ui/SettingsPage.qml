import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Rectangle {
    id: page
    objectName: "settingsPage"
    required property QtObject theme
    required property QtObject controller
    readonly property QtObject workspace: controller.workspace
    readonly property var settings: controller.settings
    readonly property var update: controller.startup
    readonly property bool detailStorage: tab === "storage"
    readonly property var storage: controller.storage
    readonly property var tabs: ["general", "hardware", "storage", "agent", "about"]
    readonly property string tab: workspace.settingsTab
    readonly property var disposable: (storage.rows || []).filter(row =>
        !row.protected && (row.kind === "temp" || row.kind === "cache"))
    color: theme.pageBackground ?? theme.bgBase
    clip: true
    function t(text) { return controller.text(text) }
    function options(labels, values) {
        return labels.map((label, index) => ({label: t(label), value: values[index]}))
    }
    function indexOf(rows, value) { return Math.max(0, rows.findIndex(row => row.value === value)) }

    function refreshVisibleTab() {
        if (!controller) return
        controller.setMonitorActive(visible && tab === "about")
        if (visible && tab === "about" && controller.feedback)
            controller.feedback.markTicketsSeen()
        if (visible && detailStorage && !storage.scanned && !storage.busy)
            controller.refreshStorage()
    }
    onTabChanged: {
        scroll.contentY = 0
        refreshVisibleTab()
    }
    onVisibleChanged: refreshVisibleTab()

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 46
            color: page.theme.glassChrome
            Rectangle {
                visible: page.theme.glassEnabled
                anchors.fill: parent
                gradient: Gradient {
                    GradientStop { position: 0.0; color: page.theme.glassSheenTop }
                    GradientStop { position: 1.0; color: "transparent" }
                }
            }
            RowLayout {
                anchors.centerIn: parent
                width: Math.min(1180, parent.width - 32)
                spacing: 16
                Label { text: page.t("设置"); color: page.theme.text; font.pixelSize: 18; font.bold: true }
                UiSegmentedControl {
                    objectName: "settingsTabs"
                    Layout.fillWidth: true
                    Layout.maximumWidth: Math.max(840, implicitWidth)
                    theme: page.theme
                    labels: ["常规与外观", "硬件与引擎", "下载与存储", "AI 助手", "更新与关于"].map(page.t)
                    currentIndex: page.tabs.indexOf(page.tab)
                    onActivated: index => page.workspace.openSettingsTab(page.tabs[index])
                }
                Item { Layout.fillWidth: true }
            }
            UiDivider { anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom; theme: page.theme }
        }
        Flickable {
            id: scroll
            objectName: "settingsContentFlickable"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: width
            contentHeight: pane.height + 40
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: UiScrollBar { theme: page.theme }
            Item {
                id: pane
                y: 20
                anchors.horizontalCenter: parent.horizontalCenter
                width: Math.min(760, scroll.width - 40)
                height: (page.tab === "hardware" ? hardwarePane
                    : page.tab === "storage" ? storagePane : page.tab === "agent" ? agentPane : page.tab === "about" ? aboutPane : generalPane).height
                TabPane { id: generalPane; key: "general"; sourceComponent: general }
                TabPane { id: hardwarePane; key: "hardware"; sourceComponent: hardware }
                TabPane { id: storagePane; key: "storage"; sourceComponent: storageTab }
                TabPane { id: agentPane; key: "agent"; sourceComponent: agentTab }
                TabPane { id: aboutPane; key: "about"; sourceComponent: about }
            }
        }
    }

    component TabPane: Loader {
        required property string key
        property bool visited: false
        width: pane.width
        visible: page.tab === key
        active: visible || visited
        asynchronous: true
        onLoaded: visited = true
    }

    component Group: UiGroupedSection { theme: page.theme; Layout.fillWidth: true }
    component Setting: UiSettingRow {
        theme: page.theme; Layout.fillWidth: true
        explainTruncation: true
    }
    component Choice: UiComboBox {
        property string key
        theme: page.theme
        implicitWidth: 245
        currentIndex: page.indexOf(model, page.settings[key])
        ToolTip.visible: (hovered || visualFocus) && !!currentText
        ToolTip.delay: 500
        ToolTip.text: currentText
        onActivated: page.controller.setSetting(key, currentValue)
    }
    component Segments: UiSegmentedControl {
        property string key
        property var values
        theme: page.theme
        currentIndex: Math.max(0, values.indexOf(page.settings[key]))
        onActivated: index => page.controller.setSetting(key, values[index])
    }
    component Check: UiCheckBox {
        property string key
        theme: page.theme
        checked: !!page.settings[key]
        onToggled: page.controller.setSetting(key, checked)
    }
    component Action: UiButton { theme: page.theme; explainTruncation: true }
    component Hint: Label {
        Layout.fillWidth: true
        Layout.leftMargin: 12
        Layout.rightMargin: 12
        color: page.theme.muted
        font.pixelSize: page.theme.fontSm
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }

    FolderDialog {
        id: exchangePicker
        title: page.t("选择交换目录")
        onAccepted: page.controller.setMcpExchangeDir(selectedFolder.toString())
    }
    Component {
        id: agentTab
        ColumnLayout {
            id: agent
            objectName: "agentSettings"
            spacing: 12
            readonly property var info: page.controller.mcpInfo
            readonly property var result: info.result || ({})
            property int selectedClient: 0
            Group {
                title: page.t("本地 AI 助手 (MCP)")
                Setting {
                    title: page.t("交换目录")
                    detail: agent.info.exchangeDir
                    action: RowLayout {
                        Action { text: page.t("选择交换目录"); onClicked: exchangePicker.open() }
                        Action { enabled: !agent.info.busy; text: page.t("打开"); onClicked: page.controller.openMcpExchange() }
                        Action { text: page.t("重置"); onClicked: page.controller.setMcpExchangeDir("") }
                    }
                }
            }
            RowLayout {
                UiComboBox {
                    id: client
                    objectName: "mcpClient"
                    theme: page.theme
                    Layout.fillWidth: true
                    model: page.options(agent.info.clients, agent.info.clients)
                    currentIndex: agent.selectedClient
                    onActivated: index => agent.selectedClient = index
                }
                Action { enabled: !agent.info.busy; text: page.t("一键复制配置"); onClicked: page.controller.copyMcpConfig(client.currentText) }
            }
            UiTextArea {
                theme: page.theme
                Layout.fillWidth: true
                readOnly: true
                selectByMouse: true
                wrapMode: TextEdit.WrapAnywhere
                color: page.theme.text
                background: Rectangle { color: page.theme.base; radius: 8 }
                text: agent.info.exchangeDir
                      ? page.controller.mcpConfigSnippet(client.currentText) : ""
            }
            Action {
                text: page.t("一键自检本机 MCP 就绪状态")
                enabled: !agent.info.busy
                onClicked: page.controller.runMcpSelfCheck()
            }
            Flow {
                Layout.fillWidth: true
                spacing: 6
                visible: agent.result.ok !== undefined
                Repeater {
                    model: [["Python", agent.result.python], ["MCP", agent.result.server],
                            [page.t("MCP 握手"), agent.result.handshake],
                            [page.t("工具") + " " + (agent.result.toolCount || 0) + "/10", agent.result.toolCount === 10],
                            [page.t("交换目录"), agent.result.writable]]
                    delegate: UiBadge {
                        required property var modelData
                        theme: page.theme
                        text: (modelData[1] ? "✓ " : "× ") + modelData[0]
                        ink: modelData[1] ? theme.success : theme.error
                    }
                }
            }
            Hint {
                text: agent.info.busy ? page.t("正在自检…") : agent.result.ok === undefined ? ""
                    : (agent.result.ok ? page.t("自检通过") : page.t("自检失败")) + " · " + agent.result.latencyMs + " ms"
            }
        }
    }

    Component {
        id: general
        ColumnLayout {
            spacing: 16
            Group {
                title: page.t("界面与语言")
                Setting {
                    title: page.t("界面语言")
                    detail: page.t("重新打开软件后显示所选语言。")
                    action: Choice { key: "ui_language"; model: page.options(["简体中文", "English", "日本語"], ["zh-CN", "en", "ja"]) }
                }
            }
            Group {
                title: page.t("外观主题")
                Setting {
                    title: page.t("外观模式")
                    action: Segments { key: "theme"; labels: ["跟随系统", "浅色", "深色"].map(page.t); values: ["system", "light", "dark"] }
                }
                Setting {
                    title: page.t("窗口材质")
                    action: Segments { key: "material"; labels: ["自动", "纯色", "半透明"].map(page.t); values: ["auto", "solid", "glass"] }
                }
            }
            Group {
                title: page.t("创作工具")
                Setting {
                    title: page.t("键盘快捷键")
                    detail: page.t("按工作区查看键位，或录制自己习惯的组合。")
                    action: Action {
                        objectName: "settingsShortcutButton"
                        leadingGlyph: "sliders"
                        text: page.t("管理快捷键")
                        onClicked: shortcutSettings.open()
                    }
                }
                Setting {
                    title: page.t("全局预设库")
                    detail: page.t("管理准备方案、唱腔风格和混音预设。")
                    action: Action {
                        objectName: "settingsPresetLibraryButton"
                        leadingGlyph: "layers"
                        text: page.t("打开预设库")
                        onClicked: presetLibrary.open()
                    }
                }
            }
            Group {
                title: page.t("显示与动效")
                Setting {
                    title: page.t("界面缩放")
                    action: Segments {
                        key: "ui_scale"
                        values: [100, 110, 125].includes(page.settings.ui_scale) ? [100, 110, 125] : [100, 110, 125, page.settings.ui_scale]
                        labels: values.map(value => value + "%")
                    }
                }
                Setting {
                    title: page.t("显示「真人人声修音」工作区")
                    detail: page.t("只用虚拟歌手时，可以隐藏修音入口，简化导航。随时可在这里重新开启。")
                    action: Check {
                        objectName: "settingsShowChorusWorkspace"
                        key: "show_chorus_workspace"
                        Accessible.name: page.t("显示「真人人声修音」工作区")
                    }
                }
                Setting { title: page.t("减少界面动画"); action: Check { key: "reduce_motion"; Accessible.name: page.t("减少界面动画") } }
            }
        }
    }

    Component {
        id: hardware
        ColumnLayout {
            objectName: "settingsHardware"
            spacing: 16
            Group {
                title: page.t("音频输出")
                Setting {
                    title: page.t("输出设备")
                    action: RowLayout {
                        implicitWidth: 320
                        UiComboBox {
                            theme: page.theme
                            Layout.fillWidth: true
                            model: page.workspace.ux.audioOutputDevices
                            valueRole: "name"
                            currentIndex: indexOfValue(page.workspace.ux.selectedAudioOutputDevice)
                            ToolTip.visible: (hovered || visualFocus) && !!currentText
                            ToolTip.delay: 500
                            ToolTip.text: currentText
                            onActivated: page.workspace.ux.selectAudioOutputDevice(currentValue)
                        }
                        Action {
                            text: page.t("测试发声"); leadingGlyph: "play"
                            helpText: page.t("在当前输出设备上播放测试音。")
                            enabled: !page.controller.workBusy
                            onClicked: page.controller.testAudioOutput()
                        }
                    }
                }
                Setting {
                    title: page.t("缓冲档位")
                    action: Choice {
                        objectName: "settingsAudioBufferProfile"
                        key: "audio_buffer_profile"
                        model: page.options(["低延迟", "标准（推荐）", "稳健防卡顿"], ["low", "balanced", "safe"])
                    }
                }
                Setting {
                    title: page.t("WASAPI 独占模式")
                    detail: page.t("降低播放延迟；开启期间其他软件可能暂时无声，不可用时自动回退共享模式。")
                    action: Check {
                        objectName: "settingsAudioExclusiveMode"
                        key: "audio_exclusive_mode"
                    }
                }
            }
            Group {
                title: page.t("显卡与算力")
                Setting {
                    title: page.t("显卡加速")
                    detail: page.t("已识别的分离设备") + " · " + page.workspace.shellStatus.accelerator
                        + (page.workspace.shellStatus.acceleratorGpu && page.workspace.shellStatus.acceleratorGpuName
                           ? " (" + page.workspace.shellStatus.acceleratorGpuName + ")" : "")
                    action: Choice {
                        key: "gpu_backend"
                        model: page.options(["自动推荐", "NVIDIA CUDA", "WebGPU（跨品牌显卡）", "DirectML", "仅使用 CPU"],
                                            ["auto", "cuda", "webgpu", "dml", "cpu"])
                    }
                }
                Setting {
                    title: page.t("CPU 并行线程")
                    action: Choice { key: "cpu_threads"; model: page.options(["自动", "2", "4", "8", "12", "16"], [0, 2, 4, 8, 12, 16]) }
                }
                Setting {
                    title: page.t("界面渲染方式")
                    detail: page.t("仅在画面闪烁或黑屏时修改，重启生效。")
                    action: Choice { key: "render_backend"; model: page.options(["自动", "Direct3D 11", "OpenGL", "软件兼容渲染"],
                                                                             ["auto", "d3d11", "opengl", "software"]) }
                }
            }
        }
    }

    Component {
        id: storageTab
        ColumnLayout {
            objectName: "settingsStorage"
            spacing: 16
            Group {
                title: page.t("网络与下载")
                Setting {
                    title: page.t("网络代理")
                    action: Segments { key: "network_proxy_mode"; labels: ["跟随系统", "直连不走代理", "自定义代理"].map(page.t); values: ["system", "direct", "custom"] }
                }
                Setting {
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
                        Action { text: page.t("测试连接"); onClicked: page.controller.testConnection() }
                    }
                }
                Setting {
                    title: page.t("首选下载源")
                    detail: page.t("程序更新与模型组件下载默认共用此设置。")
                    action: Choice {
                        objectName: "downloadSourceChoice"
                        key: "download_source"
                        model: page.controller.downloadSources
                    }
                }
                Setting {
                    title: page.t("同时下载任务数")
                    action: Segments { key: "download_workers"; labels: ["1", "2", "3", "4"]; values: [1, 2, 3, 4] }
                }
            }
            Group {
                title: page.t("存储与缓存")
                Setting {
                    title: page.t("默认工程目录")
                    helpText: detail
                    detail: String(page.settings.output_directory || "")
                    action: RowLayout {
                        spacing: 6
                        Action { leadingGlyph: "folder"; text: page.t("更改目录…"); onClicked: outputDialog.open() }
                        Action { glyph: "refresh"; quiet: true; text: page.t("恢复默认"); helpText: page.t("恢复默认"); onClicked: page.controller.resetOutputDirectory() }
                        Action { glyph: "external"; quiet: true; text: page.t("打开目录"); helpText: page.t("打开目录"); onClicked: page.controller.openOutputDirectory() }
                    }
                }
                Setting {
                    title: page.t("额外扫描的歌曲文件夹")
                    detail: page.t("历史工程列表会自动扫描默认目录与以下文件夹；移出列表不会删除本地文件。")
                    action: Action {
                        objectName: "registerJobFolderButton"
                        leadingGlyph: "folder"
                        text: page.t("添加文件夹…")
                        onClicked: registerJobDialog.open()
                    }
                }
                Repeater {
                    model: page.controller.registeredJobRoots || []
                    Setting {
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
                            Action {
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
                Setting {
                    title: page.t("临时缓存空间")
                    detail: page.storage.busy ? page.t("正在统计…") : page.storage.scanned
                        ? page.t("可清理 {0} 项").replace("{0}", page.disposable.length)
                        : page.t("统计后可清理可重新生成的文件。")
                    action: RowLayout {
                        spacing: 6
                        Action { glyph: "refresh"; quiet: true; text: page.t("重新统计"); helpText: page.t("重新统计"); enabled: !page.storage.busy; onClicked: page.controller.refreshStorage() }
                        Action {
                            leadingGlyph: "eraser"
                            text: page.t("一键清理临时缓存")
                            enabled: !page.storage.busy && !page.workspace.workBusy && page.disposable.length > 0
                            helpText: page.workspace.workBusy ? page.t("当前有任务正在运行，请等待完成后再清理缓存。") : ""
                            onClicked: cleanDialog.open()
                        }
                    }
                }
                Setting {
                    title: page.t("旧版工程与设置")
                    detail: page.t("从旧目录复制歌曲和设置，保留这里已有的文件。")
                    action: Action {
                        objectName: "importLegacyFolder"
                        leadingGlyph: "folder"
                        text: page.t("从旧版目录迁入数据…")
                        enabled: !page.storage.busy
                        onClicked: migrationFolder.open()
                    }
                }
                Hint {
                    visible: !!page.storage.migrationMessage
                    text: page.storage.migrationMessage || ""
                }
                Repeater {
                    model: page.storage.rows || []
                    Setting {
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
                Hint { visible: !!page.storage.freed_label; text: page.t("已释放") + " " + String(page.storage.freed_label || "") }
                Hint { visible: !!page.storage.error; text: String(page.storage.error || "") }
            }
        }
    }

    Component {
        id: about
        ColumnLayout {
            objectName: "settingsAbout"
            spacing: 16
            Group {
                title: page.t("软件更新")
                Setting {
                    title: page.t("当前版本")
                    detail: page.controller.currentVersionDisplay
                    action: Action { leadingGlyph: "refresh"; text: page.t("检查更新"); onClicked: page.controller.checkForUpdates() }
                }
                Setting { title: page.t("启动时自动检查更新"); action: Check { key: "check_for_updates"; Accessible.name: page.t("启动时自动检查更新") } }
                Setting {
                    title: page.t("自动静默下载小体积更新")
                    detail: page.t("小于 150 MB 的程序更新会在后台低优先级自动下载（支持断点续传），下次启动时提示安装。")
                    action: Check { objectName: "autoDownloadUpdatesCheck"; key: "auto_download_updates"; Accessible.name: page.t("自动静默下载小体积更新") }
                }
                Setting {
                    title: page.t("更新频道")
                    detail: page.t("正式版与内测版可随时切换；从内测版切回正式版后，将在下一更高正式版发布时自动并轨。")
                    action: Choice { objectName: "updateChannelChoice"; key: "update_channel"; model: page.options(["正式版", "内测版"], ["stable", "beta"]) }
                }
                Hint {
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
                Hint { visible: !!page.update.message; text: String(page.update.message || "") }
                UiProgressBar {
                    Layout.fillWidth: true; Layout.margins: 12
                    theme: page.theme
                    visible: page.update.update_state === "downloading"
                    indeterminate: !page.update.total
                    value: page.update.total ? page.update.done / page.update.total : 0
                }
                Hint { objectName: "updateReleaseNotes"; visible: !!page.update.notes; text: String(page.update.notes || "") }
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
                    Action { id: download; objectName: "settingsDownloadUpdate"; primary: true; leadingGlyph: "export_file"; visible: updateActions.showDownload; text: page.t("下载更新"); onClicked: page.controller.downloadUpdate() }
                    Action { id: applyUpdate; objectName: "settingsApplyUpdate"; primary: true; leadingGlyph: "refresh"; visible: updateActions.showApply; enabled: !page.controller.workBusy; text: page.t("立即重启并安装"); onClicked: page.controller.applyUpdate() }
                    Action { id: fullMigrate; objectName: "settingsFullMigrate"; primary: true; leadingGlyph: "sparkles"; visible: updateActions.showFullMigrate; enabled: !page.controller.workBusy; text: page.t("一键下载并自动迁移"); onClicked: page.controller.startFullMigration() }
                    Action { id: release; objectName: "settingsOpenRelease"; leadingGlyph: "external"; visible: updateActions.showRelease; text: page.t("查看发布页"); onClicked: page.controller.openRelease() }
                    Action { id: cancel; objectName: "settingsCancelUpdate"; leadingGlyph: "close"; visible: updateActions.showCancel; text: page.t("取消下载"); onClicked: page.controller.cancelUpdate() }
                }
            }
            Group {
                title: page.t("问题排查与在线反馈")
                Setting {
                    title: page.t("在线反馈与建议")
                    detail: page.t("在应用内直接填写并一键附带脱敏诊断包，提交后可在本页随时查看处理进度与修复版本。")
                    action: RowLayout {
                        spacing: 6
                        Action {
                            objectName: "settingsOpenFeedback"
                            primary: true
                            leadingGlyph: "feedback"
                            text: page.t("应用内提交反馈")
                            onClicked: page.controller.openFeedbackDialog("bug", "", "app_settings")
                        }
                        Action {
                            objectName: "settingsOpenWebFeedback"
                            quiet: true
                            trailingGlyph: "external"
                            text: page.t("网页版")
                            onClicked: page.controller.openFeedback("bug", "", "app_settings")
                        }
                    }
                }
                Setting {
                    title: page.t("本机诊断")
                    action: RowLayout {
                        spacing: 6
                        Action { objectName: "showLocalDiagnostics"; leadingGlyph: "activity"; text: page.t("打开本机诊断与导出"); onClicked: page.controller.showDiagnostics() }
                        Action { glyph: "copy"; quiet: true; text: page.t("复制环境摘要"); helpText: page.t("复制环境摘要"); onClicked: page.controller.copyDiagnosticsWhenReady() }
                    }
                }
            }
            Group {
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
            Group {
                title: page.t("关于与交流")
                Setting {
                    title: page.t("快速引导")
                    action: Action { leadingGlyph: "help_circle"; text: page.t("重新查看快速引导"); onClicked: page.workspace.showQuickGuide() }
                }
                Setting { title: page.t("官方交流 QQ 群"); detail: page.controller.qqGroup; action: Action { leadingGlyph: "copy"; text: page.t("复制群号"); onClicked: page.controller.copyCommunity() } }
                Setting {
                    title: page.t("项目主页与许可")
                    action: RowLayout {
                        spacing: 6
                        Action { objectName: "openWebsite"; leadingGlyph: "external"; text: page.t("访问官网"); onClicked: page.controller.openWebsite() }
                        Action { leadingGlyph: "external"; text: page.t("访问 GitHub 主页"); onClicked: Qt.openUrlExternally("https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant") }
                        Action { text: page.t("开源许可"); onClicked: Qt.openUrlExternally("https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/blob/main/LICENSE") }
                    }
                }
            }
        }
    }
    ShortcutSheetDialog { id: shortcutSettings; theme: page.theme; controller: page.workspace.ux; editable: true }
    SettingsPresetLibrary { id: presetLibrary; theme: page.theme; controller: page.controller }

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
