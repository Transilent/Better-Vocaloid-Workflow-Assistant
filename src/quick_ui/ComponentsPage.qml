import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Rectangle {
    id: page
    objectName: "componentsPage"
    required property QtObject theme
    required property QtObject controller
    readonly property string category: railView.category || "all"
    property string removeId: ""
    property string viewMode: "bundles"
    readonly property bool idle: !controller.componentBusy && !controller.loading
    readonly property var hardware: controller.componentHardware
    readonly property var bundles: controller.componentBundles || []
    readonly property var activeBundle: controller.activeBundleOperation || ({})
    property var railView: ({})
    property var inUse: []
    property int seenInspectionRevision: 0
    Binding {
        when: page.visible
        restoreMode: Binding.RestoreNone
        page.railView: controller.componentRail
        page.inUse: controller.componentTaskPlan.components || []
    }
    Connections {
        target: page.controller
        function onComponentInspectionRequested() {
            page.seenInspectionRevision = page.controller.componentInspectionRevision
            if (!page.activeBundle.active)
                page.viewMode = "atomic"
        }
    }
    Component.onCompleted: {
        // Async PageLoader may mount this page after a component was selected.
        // Replay the pending inspection intent instead of losing the signal.
        if (page.controller.componentInspectionRevision > page.seenInspectionRevision) {
            page.seenInspectionRevision = page.controller.componentInspectionRevision
            if (!page.activeBundle.active)
                page.viewMode = "atomic"
        }
    }
    readonly property var operation: controller.activeOperations.find(row => row.kind === "component") || ({})
    readonly property var categories: [
        {label: t("全部"), value: "all"},
        {label: t("人声分离"), value: "separation"},
        {label: t("歌词与语言"), value: "lyrics"},
        {label: t("扒谱与对齐"), value: "analysis"},
        {label: t("交付与 PV"), value: "delivery"},
        {label: t("基础引擎"), value: "runtime"}
    ]
    readonly property var current: railView.current || ({})
    readonly property var facts: railView.facts || []
    color: "transparent"

    function t(text) { return text ? controller.text(text) : "" }
    function name(row) { return row.id === "chinese" ? "Qwen3-ASR 1.7B" : t(row.title) }
    function summary(row) { return t(row.summary) }
    function size(bytes) {
        const value = Number(bytes || 0)
        return value >= 1073741824 ? (value / 1073741824).toFixed(2) + " GB"
            : value >= 1048576 ? (value / 1048576).toFixed(1) + " MB" : Math.ceil(value / 1024) + " KB"
    }
    function failedCheck(row) { return row.last_check && ["corrupt", "failed"].includes(row.last_check.state) }
    function stateText(row) {
        if (row.id && row.id === operation.component)
            return t("处理中")
        return row.status === "ready" && failedCheck(row) ? t("未通过校验") : t(row.status_text)
    }
    function stateColor(row) {
        if (row.id && row.id === operation.component)
            return theme.accent
        if (failedCheck(row) || ["error", "damaged"].includes(row.status))
            return theme.error
        return row.status === "ready" ? theme.success : theme.warning
    }
    function kindText(row) { return row.managed_kind === "builtin_core" ? t("内置核心") : t("可选组件") }
    function groupLabel(category) { return (categories.find(item => item.value === category) || {}).label || "" }
    function bundleStateColor(bundle) {
        if (activeBundle.active && activeBundle.id === bundle.id)
            return theme.accent
        if (bundle.status === "damaged")
            return theme.error
        return bundle.status === "ready" ? theme.success : theme.warning
    }
    function inspectAtomic(componentId) {
        viewMode = "atomic"
        if (componentId)
            controller.selectComponent(componentId)
    }
    function selectCurrent() { controller.selectComponent(current.id) }
    readonly property alias sourceMenu: sourceMenu
    readonly property alias removeDialog: removeDialog

    MasterDetailScaffold {
        anchors.fill: parent
        theme: page.theme
        masterWidth: 330
        paneMargin: 16
        paneSpacing: 16
        splitVisible: page.viewMode === "atomic"
        headerContent: Item {
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 16; anchors.rightMargin: 16
                spacing: 10
                ComponentsControls.Action {
                    objectName: "shellToolBack"
                    quiet: true; leadingGlyph: "arrow_left"
                    text: page.t("返回当前工作区")
                    helpText: text + " (Esc)"
                    onClicked: page.controller.returnToPreparation()
                }
                Label {
                    text: page.t("模型与组件管理")
                    color: page.theme.text; font.pixelSize: page.theme.fontDisplay; font.bold: true
                }
                Item { Layout.fillWidth: true }
                ComponentsControls.Caption {
                    Layout.fillWidth: false; Layout.maximumWidth: 180
                    text: page.t("下载源") + " · " + page.controller.sharedDownloadSourceLabel
                    elide: Text.ElideRight; wrapMode: Text.NoWrap
                    HoverHandler { id: sourceHover }
                    ToolTip.visible: sourceHover.hovered; ToolTip.delay: 500; ToolTip.text: text
                }
                ComponentsControls.Action {
                    quiet: true; trailingGlyph: "external"
                    text: page.t("更改下载源"); helpText: page.t("在设置中选择模型的默认下载源。")
                    onClicked: page.controller.openSettingsTab("storage")
                }
            }
        }
        bannerContent: [
            UiCard {
                objectName: "componentHardwareBanner"
                theme: page.theme
                Layout.fillWidth: true
                Layout.margins: 16
                implicitHeight: hardwareLine.implicitHeight + 24
                RowLayout {
                    id: hardwareLine
                    anchors.fill: parent; anchors.margins: 12
                    spacing: 10
                    UiIcon { Layout.preferredWidth: 21; Layout.preferredHeight: 21; glyph: "info_circle"; tint: page.theme.accent }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 3
                        Label {
                            text: page.t("本机硬件与推荐方案")
                            color: page.theme.text; font.pixelSize: page.theme.fontTitle; font.bold: true
                        }
                        ComponentsControls.Caption {
                            text: {
                                const gpu = page.hardware.gpu_name || (page.hardware.recommend_onnx ? "AMD" : "")
                                const vram = page.hardware.vram_gib ?? page.hardware.max_dedicated_vram_gib
                                const rec = (page.hardware.recommend_onnx || page.hardware.has_nvidia_discrete || vram >= 4)
                                    ? page.t("推荐安装「高质分离与去混响套装」（WebGPU · 约 320 MB）")
                                    : page.t("推荐先用内置 Karaoke 2，需要高精度时可按需安装高质分离套装")
                                return [gpu, vram > 0 ? vram + " GB " + page.t("独立显存") : "", rec].filter(Boolean).join(" · ")
                            }
                        }
                    }
                    ComponentsControls.Action {
                        objectName: "componentBuiltinFallback"
                        visible: page.controller.componentTaskPlan.builtinReady
                            && (page.controller.componentTaskPlan.missingIds || []).some(id => ["roformer", "roformer_onnx", "duality_kara2"].includes(id))
                        enabled: page.idle; leadingGlyph: "refresh"
                        text: page.t("改用内置分离"); helpText: page.t("保留现有素材和设置，使用内置引擎继续。")
                        onClicked: page.controller.useBuiltinComponent()
                    }
                    ComponentsControls.Action {
                        objectName: "refreshComponents"
                        quiet: true; glyph: "refresh"; enabled: page.idle
                        text: page.t("重新检查"); helpText: page.t("重新检查显卡、已安装模型和可用空间。")
                        onClicked: page.controller.refresh()
                    }
                }
            },
            RowLayout {
                objectName: "componentViewTabs"
                Layout.fillWidth: true
                Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.bottomMargin: 10
                spacing: 8
                ComponentsControls.Action {
                    objectName: "componentBundlesTab"
                    checkable: true
                    checked: page.viewMode === "bundles"
                    selected: checked
                    text: page.t("功能扩展包（推荐）")
                    onClicked: page.viewMode = "bundles"
                }
                ComponentsControls.Action {
                    objectName: "componentAtomicTab"
                    checkable: true
                    checked: page.viewMode === "atomic"
                    selected: checked
                    text: page.t("高级：单个组件管理")
                    onClicked: page.viewMode = "atomic"
                }
                Item { Layout.fillWidth: true }
                Label {
                    visible: !!page.activeBundle.active
                    color: page.theme.accent
                    font.pixelSize: page.theme.fontSm; font.bold: true
                    text: page.activeBundle.active
                        ? page.activeBundle.title + " (" + page.activeBundle.step + "/" + page.activeBundle.total + ") · " + page.t(page.operation.message || "正在安装…")
                        : ""
                }
                ComponentsControls.Action {
                    visible: !!(page.activeBundle.active && page.operation.cancellable)
                    quiet: true
                    text: page.t("取消安装")
                    onClicked: page.controller.cancelOperation()
                }
            }
        ]
        masterContent: UiCard {
            objectName: "componentList"
            theme: page.theme
            ColumnLayout {
                anchors.fill: parent; anchors.margins: 10
                spacing: 8
                RowLayout {
                    Layout.fillWidth: true
                    UiTextField {
                        objectName: "componentSearch"
                        theme: page.theme
                        Layout.fillWidth: true
                        leadingGlyph: "search"
                        placeholderText: page.t("查找组件…")
                        hoverEnabled: true
                        ToolTip.visible: hovered && !!text; ToolTip.delay: 500; ToolTip.text: text
                        text: page.controller.query
                        onTextEdited: page.controller.setQuery(text)
                    }
                    UiComboBox {
                        objectName: "componentCategory"
                        theme: page.theme
                        Layout.preferredWidth: 166
                        fieldLabel: page.t("按用途筛选组件")
                        model: page.categories
                        currentIndex: Math.max(0, page.categories.findIndex(item => item.value === page.category))
                        onActivated: index => page.controller.setComponentCategory(page.categories[index].value)
                        ToolTip.visible: hovered || visualFocus; ToolTip.delay: 500; ToolTip.text: fieldLabel
                    }
                }
                ListView {
                    id: rail
                    objectName: "componentEntries"
                    Layout.fillWidth: true; Layout.fillHeight: true
                    clip: true; spacing: 3
                    model: page.controller.componentRailModel
                    reuseItems: true
                    ScrollBar.vertical: UiScrollBar { theme: page.theme }
                    delegate: ColumnLayout {
                        id: groupEntry
                        required property var rowData
                        readonly property var row: rowData
                        width: rail.width - 5
                        spacing: 2
                        RowLayout {
                            objectName: "componentGroup_" + groupEntry.row.category
                            Layout.fillWidth: true
                            Layout.leftMargin: 8; Layout.rightMargin: 7
                            Layout.topMargin: 5
                            visible: !!groupEntry.row.startsGroup
                            Label {
                                Layout.fillWidth: true
                                text: page.groupLabel(groupEntry.row.category)
                                color: page.theme.muted; font.pixelSize: page.theme.fontSm
                                font.weight: Font.DemiBold
                            }
                            ComponentsControls.Caption {
                                Layout.fillWidth: false
                                text: String((page.railView.counts || {})[groupEntry.row.category] || 0)
                                font.family: page.theme.monoFont
                                font.features: ({"tnum": 1})
                            }
                        }
                        ComponentsControls.Action {
                            id: entry
                            readonly property var row: groupEntry.row
                            readonly property bool used: page.inUse.includes(row.id) && row.status === "ready"
                            objectName: "componentRow_" + row.id
                            Layout.fillWidth: true
                            quiet: true; navIndicator: true
                            selected: page.current.id === row.id
                            text: page.name(row)
                            helpText: [text, page.summary(row), page.stateText(row), page.kindText(row)].join("\n")
                            onClicked: page.controller.selectComponent(row.id)
                            contentItem: ColumnLayout {
                                spacing: 4
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 7
                                    UiIcon {
                                        Layout.preferredWidth: 16; Layout.preferredHeight: 16
                                        glyph: entry.row.category === "runtime" ? "nav_components"
                                            : entry.row.category === "delivery" ? "nav_video"
                                            : entry.row.category === "lyrics" ? "file" : "waveform"
                                        tint: entry.selected ? page.theme.accent : page.theme.muted
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: entry.text
                                        color: page.theme.text; font.pixelSize: page.theme.fontBody
                                        font.weight: Font.DemiBold; elide: Text.ElideRight
                                    }
                                }
                                ComponentsControls.Caption { text: page.summary(entry.row) }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 5
                                    UiBadge { theme: page.theme; text: page.stateText(entry.row); ink: page.stateColor(entry.row) }
                                    UiBadge {
                                        theme: page.theme
                                        text: entry.used ? page.t("使用中") : page.kindText(entry.row)
                                        ink: entry.used ? page.theme.accent : page.theme.muted
                                    }
                                    Item { Layout.fillWidth: true }
                                    ComponentsControls.Caption {
                                        Layout.fillWidth: false
                                        objectName: "componentRowBytes_" + entry.row.id
                                        visible: entry.row.disk_bytes > 0
                                        text: page.size(entry.row.disk_bytes)
                                        font.family: page.theme.monoFont
                                        font.features: ({"tnum": 1})
                                    }
                                }
                            }
                        }
                    }
                }
                ComponentsControls.Caption {
                    objectName: "componentInstalledTotal"
                    Layout.leftMargin: 6
                    font.features: ({"tnum": 1})
                    text: page.category === "all"
                        ? page.t("全部已安装占用 {0}").replace("{0}", page.size(page.controller.componentInstalledBytes.all))
                        : page.t("此类已安装占用 {0}").replace("{0}", page.size(page.controller.componentInstalledBytes[page.category]))
                }
            }
        }
        detailContent: Item {
            ComponentsBundleGrid { anchors.fill: parent; visible: !parent.atomic; page: page }
            ComponentsDetailPane { anchors.fill: parent; visible: parent.atomic; page: page }
            readonly property bool atomic: page.viewMode === "atomic"
        }
    }
    UiMenu {
        id: sourceMenu
        theme: page.theme
        Repeater {
            model: page.controller.downloadSources
            delegate: UiMenuItem {
                required property var modelData
                text: modelData.label
                onTriggered: page.controller.retryComponentFrom(modelData.value)
            }
        }
    }
    UiDialog {
        id: removeDialog
        theme: page.theme
        title: page.t("卸载组件")
        standardButtons: Dialog.Ok | Dialog.Cancel
        ComponentsControls.Caption { width: 360; text: page.t("卸载后可重新下载，歌曲工程会保留。") }
        onAccepted: page.controller.uninstallComponent(page.removeId)
    }
}
