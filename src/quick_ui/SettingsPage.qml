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
    readonly property var tabs: ["general", "hardware", "storage", "agent", "presets", "about"]
    readonly property string tab: workspace.settingsTab
    readonly property var disposable: (storage.rows || []).filter(row =>
        !row.protected && (row.kind === "temp" || row.kind === "cache" || row.kind === "component" || row.kind === "publication"))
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
        workflow.flickable.contentY = 0
        refreshVisibleTab()
    }
    onVisibleChanged: refreshVisibleTab()

    WorkflowFormScaffold {
        id: workflow
        anchors.fill: parent
        theme: page.theme
        maxContentWidth: 760
        flickableObjectName: "settingsContentFlickable"
        headerContent: Item {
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
                    labels: ["常规与外观", "硬件与引擎", "下载与存储", "AI 助手", "预设库", "更新与关于"].map(page.t)
                    currentIndex: page.tabs.indexOf(page.tab)
                    onActivated: index => page.workspace.openSettingsTab(page.tabs[index])
                }
                Item { Layout.fillWidth: true }
            }
        }
        formContent: ColumnLayout {
            objectName: "settingsFormContent"
            spacing: 0
            TabPane { key: "general"; sourceComponent: SettingsGeneralTab { page: workflow.parent } }
            TabPane { key: "hardware"; sourceComponent: SettingsHardwareTab { page: workflow.parent } }
            TabPane { key: "storage"; sourceComponent: SettingsStorageTab { page: workflow.parent } }
            TabPane { key: "agent"; sourceComponent: SettingsAgentTab { page: workflow.parent } }
            TabPane { key: "about"; sourceComponent: SettingsAboutTab { page: workflow.parent } }
            TabPane {
                key: "presets"
                sourceComponent: SettingsPresetLibrary { theme: page.theme; controller: page.controller }
            }
        }
    }

    component TabPane: Loader {
        required property string key
        property bool visited: false
        Layout.fillWidth: true
        Layout.preferredHeight: item ? item.implicitHeight : 0
        visible: page.tab === key
        active: visible || visited
        asynchronous: false
        onLoaded: visited = true
    }
}
