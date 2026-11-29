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
    property var removeCard: ({})
    readonly property bool idle: !controller.workBusy && !controller.loading
    readonly property var download: controller.activeOperations.find(item => item.kind === "component") || ({})
    readonly property var cards: controller.componentCards.filter(row => {
        if (category === 1) return ["builtin", "roformer", "roformer_onnx"].includes(row.id)
        if (category === 2) return ["chinese", "expression"].includes(row.id)
        if (category === 3) return ["roformer", "roformer_onnx"].includes(row.id)
        return true
    })
    color: theme.bgBase
    function t(text) { return controller.text(text) }
    function name(row) {
        if (row.id === "roformer") return t("BS-RoFormer 高精度分离模型")
        if (row.id === "roformer_onnx") return t("AMD WebGPU 分离模型")
        if (row.id === "chinese") return t("Qwen3-ASR 歌词与对齐模型")
        return t(row.title)
    }
    function size(bytes) {
        const value = Number(bytes || 0)
        return value >= 1073741824 ? (value / 1073741824).toFixed(1) + " GB"
             : value >= 1048576 ? Math.ceil(value / 1048576) + " MB" : Math.ceil(value / 1024) + " KB"
    }
    function select(row) { controller.selectComponent(row.id) }
    function subtitle(row) {
        if (row.id === "roformer") return t("主唱与和声分离，可选 NVIDIA 显卡或 CPU。")
        if (row.id === "roformer_onnx") return t("主唱与和声分离，适合 AMD 显卡。")
        return t(row.summary)
    }

    component Action: UiButton { theme: page.theme; explainTruncation: true }
    component TipLabel: Label {
        property string fullText: text
        HoverHandler { id: hover }
        ToolTip.visible: hover.hovered && !!fullText
        ToolTip.delay: 500
        ToolTip.text: fullText
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 44
            color: page.theme.bgSurface
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 14
                anchors.rightMargin: 14
                spacing: 10
                Action {
                    objectName: "shellToolBack"
                    theme: page.theme
                    quiet: true
                    leadingGlyph: "arrow_left"
                    text: page.t("返回当前工作区")
                    helpText: text + " (Esc)"
                    onClicked: page.controller.returnToPreparation()
                }
                Label {
                    text: page.t("模型与组件管理")
                    color: page.theme.text
                    font.pixelSize: 17
                    font.bold: true
                }
                UiSegmentedControl {
                    theme: page.theme
                    Layout.preferredWidth: implicitWidth
                    labels: ["全部", "人声分离", "扒谱与歌词", "加速环境"].map(page.t)
                    currentIndex: page.category
                    onActivated: index => page.category = index
                }
                Item { Layout.fillWidth: true }
                TipLabel {
                    Layout.minimumWidth: 65
                    Layout.maximumWidth: 170
                    elide: Text.ElideRight
                    color: page.theme.muted
                    font.pixelSize: page.theme.fontSm
                    text: page.t("下载源") + " · " + page.controller.sharedDownloadSourceLabel
                }
                Action {
                    theme: page.theme
                    quiet: true
                    text: page.t("去设置更改")
                    trailingGlyph: "external"
                    onClicked: page.controller.openSettingsTab("storage")
                }
            }
            UiDivider { theme: page.theme; anchors.bottom: parent.bottom; anchors.left: parent.left; anchors.right: parent.right }
        }
        ScrollView {
            id: scroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: scroll.availableWidth - 40
                x: 20
                y: 16
                spacing: 16
                RowLayout {
                    Layout.fillWidth: true
                    UiTextField {
                        objectName: "componentSearch"
                        Layout.preferredWidth: 290
                        theme: page.theme
                        leadingGlyph: "search"
                        placeholderText: page.t("查找组件…")
                        hoverEnabled: true
                        ToolTip.visible: hovered && !!text
                        ToolTip.delay: 500
                        ToolTip.text: text
                        text: page.controller.query
                        onTextEdited: page.controller.setQuery(text)
                    }
                    Item { Layout.fillWidth: true }
                    Action {
                        objectName: "componentBuiltinFallback"
                        visible: page.controller.componentTaskPlan.builtinReady
                            && (page.controller.componentTaskPlan.missingIds || []).some(id => ["roformer", "roformer_onnx"].includes(id))
                        enabled: page.idle
                        text: page.t("改用内置分离")
                        helpText: page.t("使用内置引擎继续准备这首歌，保留已有素材和设置。")
                        onClicked: page.controller.useBuiltinComponent()
                    }
                    Action {
                        objectName: "refreshComponents"
                        theme: page.theme
                        quiet: true
                        leadingGlyph: "refresh"
                        enabled: page.idle
                        text: page.t(page.controller.loading ? "正在检查…" : "重新检查")
                        helpText: page.t("重新检查本机的模型和安装空间。")
                        onClicked: page.controller.refresh()
                    }
                }
                UiEmptyState {
                    Layout.fillWidth: true
                    theme: page.theme
                    glyph: "nav_components"
                    visible: !page.cards.length
                    title: page.t(page.controller.loading ? "正在检查组件…" : "没有符合条件的组件")
                }
                GridLayout {
                    objectName: "componentList"
                    Layout.fillWidth: true
                    columns: width < 835 ? 1 : 2
                    columnSpacing: 16
                    rowSpacing: 16
                    Repeater {
                        model: page.cards
                        delegate: UiCard {
                            id: card
                            required property var modelData
                            readonly property var row: modelData
                            readonly property bool running: page.download.component === row.id
                            readonly property bool inUse: (page.controller.componentTaskPlan.components || []).includes(row.id)
                            Layout.fillWidth: true
                            Layout.alignment: Qt.AlignTop
                            theme: page.theme
                            implicitHeight: cardBody.implicitHeight + 32
                            ColumnLayout {
                                id: cardBody
                                anchors.fill: parent
                                anchors.margins: 16
                                spacing: 8
                                RowLayout {
                                    Layout.fillWidth: true
                                    UiIcon { Layout.preferredWidth: 19; Layout.preferredHeight: 19; glyph: "nav_components"; tint: page.theme.accent }
                                    Label { Layout.fillWidth: true; text: page.name(card.row); color: page.theme.text; font.pixelSize: 15; font.bold: true; wrapMode: Text.Wrap }
                                    UiBadge {
                                        theme: page.theme
                                        visible: card.inUse
                                        text: page.t("使用中")
                                        ink: page.theme.accent
                                    }
                                    UiBadge {
                                        theme: page.theme
                                        text: page.t(card.row.status_text)
                                        ink: card.row.status === "ready" ? page.theme.success : page.theme.warning
                                        HoverHandler { id: statusHover }
                                        ToolTip.visible: statusHover.hovered
                                        ToolTip.delay: 500
                                        ToolTip.text: card.row.status === "ready" ? page.t("可以使用此组件。也可手动检查文件。")
                                            : card.row.status === "missing" ? page.t("当前选择的组件尚未安装。")
                                            : page.t("部分文件需要检查或重新下载。")
                                    }
                                }
                                Label {
                                    Layout.fillWidth: true
                                    text: page.subtitle(card.row)
                                    color: page.theme.muted
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                                Label {
                                    Layout.fillWidth: true
                                    visible: (card.row.installed_bytes || card.row.download_bytes) > 0
                                    text: card.row.installed_bytes ? page.t("占用空间") + " · " + page.size(card.row.installed_bytes)
                                        : page.t("下载大小") + " · " + page.size(card.row.download_bytes)
                                    color: page.theme.muted
                                    font.pixelSize: 12
                                }
                                Loader {
                                    Layout.fillWidth: true
                                    active: card.row.id === "roformer" || card.row.id === "roformer_onnx"
                                    visible: active
                                    sourceComponent: card.row.id === "roformer" ? runtimeOptions : webGpuOptions
                                    Component {
                                        id: runtimeOptions
                                        RoformerRuntimeBar {
                                            theme: page.theme; controller: page.controller
                                            health: card.row.health || ({}); idle: page.idle
                                        }
                                    }
                                    Component {
                                        id: webGpuOptions
                                        RoformerOnnxBar {
                                            theme: page.theme; controller: page.controller
                                            health: card.row.health || ({}); idle: page.idle
                                        }
                                    }
                                }
                                TipLabel {
                                    objectName: "componentDiskWarning_" + card.row.id
                                    Layout.fillWidth: true
                                    visible: card.row.low_space && card.row.can_install
                                    color: page.theme.warning
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                    text: page.t("安装空间不足：还剩 {0}，预计需要 {1}。")
                                        .replace("{0}", page.size(card.row.free_space)).replace("{1}", page.size(card.row.reserve_space))
                                    fullText: card.row.volume_path || text
                                }
                                Label {
                                    Layout.fillWidth: true
                                    visible: !card.running && !!card.row.last_check.state
                                    color: card.row.last_check.verified ? page.theme.success : page.theme.warning
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                    text: page.t(card.row.last_check.verified ? "文件完整性检查通过"
                                        : card.row.last_check.state === "cancelled" ? "已取消文件检查" : "有文件未通过检查，可重新下载安装")
                                }
                                UiProgressBar {
                                    Layout.fillWidth: true
                                    theme: page.theme
                                    visible: card.running
                                    indeterminate: !page.download.total
                                    value: page.download.fraction || 0
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    visible: card.running
                                    Label {
                                        Layout.fillWidth: true
                                        text: [page.download.count,
                                            page.download.unit === "bytes" && page.download.elapsed > 1
                                                ? page.size(page.download.done / page.download.elapsed) + "/s" : "",
                                            page.download.remaining].filter(Boolean).join(" · ")
                                        color: page.theme.muted
                                        font.pixelSize: 12
                                        elide: Text.ElideRight
                                    }
                                    Action {
                                        theme: page.theme; quiet: true
                                        text: page.t("取消")
                                        enabled: !page.download.cancelling
                                        onClicked: page.controller.cancelOperation()
                                    }
                                }
                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    visible: !card.running
                                    Action {
                                        theme: page.theme
                                        visible: !!card.row.can_install && card.row.status !== "ready"
                                        enabled: page.idle
                                        primary: card.inUse
                                        text: page.t("下载安装")
                                        helpText: page.t("下载并安装当前选择的版本。")
                                        onClicked: { page.select(card.row); page.controller.installSelected() }
                                    }
                                    Action {
                                        theme: page.theme; quiet: true
                                        visible: !!card.row.can_install
                                        enabled: page.idle
                                        trailingGlyph: "chevron_down"
                                        text: page.t("换源重试")
                                        helpText: page.t("选择另一个下载源，保留可以续传的文件。")
                                        onClicked: { page.select(card.row); sourceMenu.popup() }
                                    }
                                    Action {
                                        theme: page.theme; quiet: true
                                        visible: !!card.row.can_verify
                                        enabled: page.idle
                                        text: page.t("校验完整性")
                                        helpText: page.t("逐个检查模型文件是否完整。")
                                        onClicked: { page.select(card.row); page.controller.verifySelected() }
                                    }
                                    Action {
                                        theme: page.theme; quiet: true
                                        visible: !!card.row.model && !!card.row.can_use && !card.inUse
                                        enabled: page.idle
                                        text: page.t("设为默认")
                                        helpText: page.t("在准备页默认使用这个分离引擎。")
                                        onClicked: { page.select(card.row); page.controller.setSelectedDefault() }
                                    }
                                    Action {
                                        theme: page.theme; quiet: true
                                        visible: !!card.row.can_remove
                                        enabled: page.idle
                                        text: page.t("卸载释放空间")
                                        helpText: page.t("卸载当前选择的版本，保留歌曲工程。")
                                        onClicked: { page.removeCard = card.row; removeDialog.open() }
                                    }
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
        Label { width: 360; wrapMode: Text.Wrap; text: page.t("卸载后可重新下载，歌曲工程会保留。") }
        onAccepted: page.controller.uninstallComponent(page.removeCard.id)
    }
}
