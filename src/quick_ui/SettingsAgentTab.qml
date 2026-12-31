import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

ColumnLayout {
    required property var page
    id: agent
    objectName: "agentSettings"
    spacing: 12
    readonly property var info: page.controller.mcpInfo
    readonly property var result: info.result || ({})
    property int selectedClient: 0
    SettingsControls.Group {
        title: page.t("本地 AI 助手 (MCP)")
        SettingsControls.Setting {
            title: page.t("交换目录")
            detail: agent.info.exchangeDir
            action: RowLayout {
                SettingsControls.Action { text: page.t("选择交换目录"); onClicked: exchangePicker.open() }
                SettingsControls.Action { enabled: !agent.info.busy; text: page.t("打开"); onClicked: page.controller.openMcpExchange() }
                SettingsControls.Action { text: page.t("重置"); onClicked: page.controller.setMcpExchangeDir("") }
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
        SettingsControls.Action { enabled: !agent.info.busy; text: page.t("一键复制配置"); onClicked: page.controller.copyMcpConfig(client.currentText) }
    }
    UiTextArea {
        theme: page.theme
        Layout.fillWidth: true
        readOnly: true
        selectByMouse: true
        wrapMode: TextEdit.WrapAnywhere
        color: page.theme.text
        background: UiG2Rect { fillColor: page.theme.base; radius: VwaTheme.radiusMd }
        text: agent.info.exchangeDir
              ? page.controller.mcpConfigSnippet(client.currentText) : ""
    }
    SettingsControls.Action {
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
    SettingsControls.Hint {
        text: agent.info.busy ? page.t("正在自检…") : agent.result.ok === undefined ? ""
            : (agent.result.ok ? page.t("自检通过") : page.t("自检失败")) + " · " + agent.result.latencyMs + " ms"
    }
    FolderDialog {
        id: exchangePicker
        title: page.t("选择交换目录")
        onAccepted: page.controller.setMcpExchangeDir(selectedFolder.toString())
    }
}
