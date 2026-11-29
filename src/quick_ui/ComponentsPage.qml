import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Rectangle {
    id: page
    objectName: "componentsPage"
    required property QtObject theme
    required property QtObject controller
    property int category: 0
    property string removeId: ""
    readonly property bool idle: !controller.workBusy && !controller.loading
    readonly property var hardware: controller.componentHardware
    readonly property var inUse: controller.componentTaskPlan.components || []
    readonly property var operation: controller.activeOperations.find(row => row.kind === "component") || ({})
    readonly property var cards: controller.componentCards.filter(row => {
        if (category === 1) return ["builtin", "roformer", "roformer_onnx"].includes(row.id)
        if (category === 2) return ["chinese", "expression"].includes(row.id)
        if (category === 3) return ["roformer", "roformer_onnx"].includes(row.id)
        return true
    })
    readonly property var current: cards.find(row => row.id === controller.selected.id) || cards[0] || ({})
    readonly property var facts: descriptions[current.id] || []
    readonly property var descriptions: ({
        builtin: ["Karaoke 2", page.t("内置的快速主唱分离"),
            page.t("把歌曲拆成干声与伴奏，适合普通编配或需要快速开始的翻唱。"),
            page.t("开箱可用。遇到复杂叠唱或较多伴奏串音时，可试试 BS-RoFormer 对听比较。"),
            page.t("无需另行下载。缺少其他分离组件时可以回到内置方案。")],
        roformer: ["BS-RoFormer", page.t("高精度人声分离，支持 CUDA 和 CPU"),
            page.t("从伴奏中分离主唱与和声，适合密集乐器、叠唱或需要细听人声细节的工程。"),
            page.t("相比内置方案，它通常耗时更长、占用更多磁盘空间，可与内置方案对听挑选。"),
            page.t("兼容的 NVIDIA 显卡可用 CUDA 加速。没有兼容显卡时可用 CPU，两个版本能同时保留。")],
        roformer_onnx: [page.t("AMD WebGPU 分离模型"), page.t("在 AMD 显卡上加速人声分离"),
            page.t("用 WebGPU 运行 BS-RoFormer 分离主唱与伴奏，适合在 AMD 显卡上使用高精度分离。"),
            page.t("10 秒分段更省显存，20 秒保留更多乐句上下文，长乐句的过渡可能更连贯。"),
            page.t("无需 CUDA。显存紧张时先选 10 秒，仍吃紧时可改用内置分离。")],
        chinese: [page.t("Qwen3-ASR 歌词与对齐模型"), page.t("识别中英文歌词，可按参考歌词对齐"),
            page.t("识别人声里的中英文歌词。提供参考歌词时可按发声位置逐字对齐，便于校对和写入歌姬工程。"),
            page.t("中英文共用这一份模型。要识别日语，请在准备页选独立的日语识别方案。"),
            page.t("按设置中的本机算力运行。短句或咬字含混时，建议先提供参考歌词。")],
        expression: [page.t("参考演唱音色"), page.t("提取张力、气声和发声强弱"),
            page.t("分析干净参考人声里的张力、气声和发声强弱，供歌姬调音时借用原演唱的唱腔细节。"),
            page.t("用于分析唱法。参考人声混有明显伴奏时，先分离可减少伴奏干扰。"),
            page.t("可用 CPU 分析，安装后仍可按每首歌决定是否使用。")]
    })
    color: "transparent"

    function t(text) { return text ? controller.text(text) : "" }
    function name(row) { return (descriptions[row.id] || [])[0] || t(row.title) }
    function summary(row) { return (descriptions[row.id] || [])[1] || t(row.summary) }
    function size(bytes) {
        const value = Number(bytes || 0)
        return value >= 1073741824 ? (value / 1073741824).toFixed(2) + " GB"
            : value >= 1048576 ? (value / 1048576).toFixed(1) + " MB" : Math.ceil(value / 1024) + " KB"
    }
    function stateText(row) { return row.id && row.id === operation.component ? t("处理中") : t(row.status_text) }
    function stateColor(row) {
        return row.id && row.id === operation.component ? theme.accent : row.status === "ready" ? theme.success
            : ["error", "damaged"].includes(row.status) ? theme.error : theme.warning
    }
    function selectCurrent() { controller.selectComponent(current.id) }

    component Action: UiButton { theme: page.theme; explainTruncation: true }
    component Section: UiGroupedSection { theme: page.theme; Layout.fillWidth: true }
    component Caption: Label {
        Layout.fillWidth: true
        color: page.theme.muted
        font.pixelSize: page.theme.fontSm
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 44
            color: page.theme.bgSurface
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 16; anchors.rightMargin: 16
                spacing: 10
                Action {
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
                Caption {
                    Layout.fillWidth: false; Layout.maximumWidth: 180
                    text: page.t("下载源") + " · " + page.controller.sharedDownloadSourceLabel
                    elide: Text.ElideRight; wrapMode: Text.NoWrap
                    HoverHandler { id: sourceHover }
                    ToolTip.visible: sourceHover.hovered; ToolTip.delay: 500; ToolTip.text: text
                }
                Action {
                    quiet: true; trailingGlyph: "external"
                    text: page.t("更改下载源"); helpText: page.t("在设置中选择模型的默认下载源。")
                    onClicked: page.controller.openSettingsTab("storage")
                }
            }
            UiDivider { theme: page.theme; anchors.bottom: parent.bottom; width: parent.width }
        }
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
                    Caption {
                        text: {
                            const gpu = page.hardware.gpu_name || (page.hardware.recommend_onnx ? "AMD" : "")
                            const vram = page.hardware.vram_gib ?? page.hardware.max_dedicated_vram_gib
                            const rec = page.hardware.recommend_onnx
                                ? page.t(page.hardware.recommended_precision === "fp16" ? "推荐 AMD WebGPU 20 秒版" : "推荐 AMD WebGPU 10 秒版")
                                : page.hardware.has_nvidia_discrete ? page.t("推荐 BS-RoFormer CUDA 版")
                                : page.t("推荐先用内置 Karaoke 2，需要高精度时可用 CPU 版")
                            return [gpu, vram > 0 ? vram + " GB " + page.t("独立显存") : "", rec].filter(Boolean).join(" · ")
                        }
                    }
                }
                Action {
                    objectName: "componentBuiltinFallback"
                    visible: page.controller.componentTaskPlan.builtinReady
                        && (page.controller.componentTaskPlan.missingIds || []).some(id => ["roformer", "roformer_onnx"].includes(id))
                    enabled: page.idle
                    text: page.t("改用内置分离"); helpText: page.t("保留现有素材和设置，使用内置引擎继续。")
                    onClicked: page.controller.useBuiltinComponent()
                }
                Action {
                    objectName: "refreshComponents"
                    quiet: true; glyph: "refresh"; enabled: page.idle
                    text: page.t("重新检查"); helpText: page.t("重新检查显卡、已安装模型和可用空间。")
                    onClicked: page.controller.refresh()
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true; Layout.fillHeight: true
            Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.bottomMargin: 16
            spacing: 16
            UiCard {
                objectName: "componentList"
                theme: page.theme
                Layout.preferredWidth: 330; Layout.minimumWidth: 320; Layout.maximumWidth: 330
                Layout.fillHeight: true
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
                            theme: page.theme
                            Layout.preferredWidth: 156
                            fieldLabel: page.t("按用途筛选组件")
                            model: ["全部", "人声分离", "歌词与唱腔", "显卡加速"]
                                .map((label, index) => ({label: page.t(label), value: index}))
                            currentIndex: page.category
                            onActivated: index => page.category = index
                            ToolTip.visible: hovered || visualFocus; ToolTip.delay: 500; ToolTip.text: fieldLabel
                        }
                    }
                    ListView {
                        id: rail
                        Layout.fillWidth: true; Layout.fillHeight: true
                        clip: true; spacing: 3
                        model: page.cards
                        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
                        delegate: Action {
                            id: entry
                            required property var modelData
                            readonly property var row: modelData
                            readonly property bool used: page.inUse.includes(row.id)
                            readonly property var bytes: row.installed_bytes || row.download_bytes || 0
                            objectName: "componentRow_" + row.id
                            width: rail.width - 4
                            quiet: true; navIndicator: true
                            selected: page.current.id === row.id
                            text: page.name(row)
                            helpText: [text, page.summary(row), page.stateText(row)].filter(Boolean).join("\n")
                            onClicked: page.controller.selectComponent(row.id)
                            contentItem: ColumnLayout {
                                spacing: 4
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 7
                                    UiIcon {
                                        Layout.preferredWidth: 16; Layout.preferredHeight: 16
                                        glyph: entry.row.id === "chinese" ? "file" : "waveform"
                                        tint: entry.selected ? page.theme.accent : page.theme.muted
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: entry.text
                                        color: page.theme.text; font.pixelSize: page.theme.fontBody
                                        font.weight: Font.DemiBold; elide: Text.ElideRight
                                    }
                                }
                                Caption { text: page.summary(entry.row); wrapMode: Text.NoWrap; elide: Text.ElideRight }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    UiBadge { theme: page.theme; text: page.stateText(entry.row); ink: page.stateColor(entry.row) }
                                    UiBadge { theme: page.theme; visible: entry.used; text: page.t("使用中"); ink: page.theme.accent }
                                    Item { Layout.fillWidth: true }
                                    Caption {
                                        Layout.fillWidth: false
                                        text: entry.bytes ? page.size(entry.bytes) : entry.row.id === "builtin" ? page.t("无需下载") : ""
                                        font.family: page.theme.monoFont
                                    }
                                }
                            }
                        }
                    }
                }
            }
            Item {
                Layout.fillWidth: true; Layout.fillHeight: true
                UiEmptyState {
                    anchors.centerIn: parent
                    visible: !page.current.id
                    theme: page.theme; glyph: "nav_components"
                    title: page.t(page.controller.loading ? "正在检查组件…" : "没有符合条件的组件")
                }
                ScrollView {
                    id: details
                    objectName: "componentDetail"
                    anchors.fill: parent
                    visible: !!page.current.id
                    clip: true
                    contentWidth: availableWidth
                    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                    ColumnLayout {
                        width: details.availableWidth - 5
                        spacing: 14
                        Section {
                            ColumnLayout {
                                Layout.fillWidth: true; Layout.margins: 13
                                spacing: 8
                                RowLayout {
                                    Layout.fillWidth: true
                                    Label {
                                        Layout.fillWidth: true
                                        text: page.name(page.current)
                                        color: page.theme.text; font.pixelSize: page.theme.fontDisplay
                                        font.bold: true; wrapMode: Text.Wrap
                                    }
                                    UiBadge { theme: page.theme; visible: page.inUse.includes(page.current.id); text: page.t("使用中"); ink: page.theme.accent }
                                    UiBadge { theme: page.theme; text: page.stateText(page.current); ink: page.stateColor(page.current) }
                                }
                                Caption {
                                    text: page.current.installed_bytes ? page.t("占用空间") + " · " + page.size(page.current.installed_bytes)
                                        : page.current.download_bytes ? page.t("下载大小") + " · " + page.size(page.current.download_bytes) : ""
                                    visible: !!text
                                }
                                Flow {
                                    Layout.fillWidth: true; Layout.preferredHeight: implicitHeight
                                    spacing: 6
                                    Action {
                                        visible: !!page.current.can_install && page.current.status !== "ready"
                                        enabled: page.idle; primary: true
                                        text: page.t("下载安装"); helpText: page.t("下载安装当前选择的版本。")
                                        onClicked: { page.selectCurrent(); page.controller.installSelected() }
                                    }
                                    Action {
                                        visible: !!page.current.can_use && !!page.current.model && !page.inUse.includes(page.current.id)
                                        enabled: page.idle; primary: page.current.status === "ready"
                                        text: page.t("设为默认"); helpText: page.t("在准备页默认使用这套分离方案。")
                                        onClicked: { page.selectCurrent(); page.controller.setSelectedDefault() }
                                    }
                                    Action {
                                        visible: !!page.current.can_install
                                        enabled: page.idle; quiet: true; trailingGlyph: "chevron_down"
                                        text: page.t("换源重试"); helpText: page.t("换一个下载源，保留可继续下载的部分。")
                                        onClicked: { page.selectCurrent(); sourceMenu.popup() }
                                    }
                                    Action {
                                        visible: !!page.current.can_verify
                                        enabled: page.idle; quiet: true
                                        text: page.t("校验完整性"); helpText: page.t("逐个检查模型文件是否完整。")
                                        onClicked: { page.selectCurrent(); page.controller.verifySelected() }
                                    }
                                    Action {
                                        visible: !!page.current.can_remove
                                        enabled: page.idle; quiet: true
                                        text: page.t("卸载"); helpText: page.t("释放当前版本占用的空间，保留歌曲工程。")
                                        onClicked: { page.removeId = page.current.id; removeDialog.open() }
                                    }
                                }
                            }
                        }
                        Section {
                            title: page.t("用途、效果与区别")
                            UiSettingRow {
                                theme: page.theme; Layout.fillWidth: true; explainTruncation: true
                                title: page.t("能做什么"); detail: page.facts[2] || ""
                            }
                            UiSettingRow {
                                theme: page.theme; Layout.fillWidth: true; explainTruncation: true
                                title: page.t("什么时候选它"); detail: page.facts[3] || ""
                            }
                        }
                        Section {
                            title: page.t("硬件、版本与安装")
                            ColumnLayout {
                                Layout.fillWidth: true; Layout.margins: 13
                                spacing: 9
                                Caption { text: page.facts[4] || "" }
                                Loader {
                                    Layout.fillWidth: true
                                    active: page.current.id === "roformer" || page.current.id === "roformer_onnx"
                                    visible: active
                                    sourceComponent: page.current.id === "roformer" ? runtimeOptions : webGpuOptions
                                    Component {
                                        id: runtimeOptions
                                        RoformerRuntimeBar {
                                            theme: page.theme; controller: page.controller
                                            health: page.current.health || ({}); idle: page.idle
                                        }
                                    }
                                    Component {
                                        id: webGpuOptions
                                        RoformerOnnxBar {
                                            theme: page.theme; controller: page.controller
                                            health: page.current.health || ({}); idle: page.idle
                                        }
                                    }
                                }
                                Caption {
                                    objectName: "componentDiskWarning_" + (page.current.id || "")
                                    visible: !!page.current.low_space && !!page.current.can_install
                                    color: page.theme.warning
                                    text: page.t("安装空间不足，还剩 {0}，预计需要 {1}。")
                                        .replace("{0}", page.size(page.current.free_space)).replace("{1}", page.size(page.current.reserve_space))
                                }
                                Caption {
                                    readonly property var check: page.current.last_check || ({})
                                    visible: page.current.id !== page.operation.component && !!check.state
                                    color: check.verified ? page.theme.success : page.theme.warning
                                    text: page.t(check.verified ? "文件完整性检查通过"
                                        : check.state === "cancelled" ? "已取消文件检查" : "有文件未通过检查，可重新下载安装")
                                }
                                Caption {
                                    visible: !!page.current.volume_path
                                    text: page.t("安装位置") + " · " + (page.current.volume_path || "")
                                    elide: Text.ElideMiddle; wrapMode: Text.NoWrap
                                    HoverHandler { id: pathHover }
                                    ToolTip.visible: pathHover.hovered && visible; ToolTip.delay: 500
                                    ToolTip.text: page.current.volume_path || ""
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    UiMenu {
        id: sourceMenu
        theme: page.theme
        Repeater {
            model: page.controller.downloadSources
            delegate: MenuItem {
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
        Caption { width: 360; text: page.t("卸载后可重新下载，歌曲工程会保留。") }
        onAccepted: page.controller.uninstallComponent(page.removeId)
    }
}
