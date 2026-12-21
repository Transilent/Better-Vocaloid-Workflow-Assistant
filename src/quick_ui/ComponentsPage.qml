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
    readonly property var facts: descriptions[current.id] || []
    readonly property var descriptions: ({
        builtin: [page.t("把主唱与伴唱分开，便于单独扒谱、修音或混音。"),
            page.t("在准备页选内置分离方案并需要分出主唱和伴唱时使用。"),
            page.t("无需专用显卡，也可随本机支持的显卡加速。")],
        roformer: [page.t("旧版 PyTorch 分离方案（约 5.8 GB），已由更轻快的 Mel-Band RoFormer 三轨 ONNX 替代。"),
            page.t("仅保留给已安装旧版 CUDA/CPU 运行库的用户继续使用或卸载清理。"),
            page.t("新用户推荐安装 230 MB 的 Mel-Band RoFormer 三轨 ONNX，全品牌显卡与 CPU 均可使用。")],
        roformer_onnx: [page.t("经典两段 BS-RoFormer ONNX（WebGPU 加速），可单独使用或与 Duality 组合成双段精修和声。"),
            page.t("10 秒分段更省显存，20 秒保留更多乐句上下文，长乐句的过渡可能更连贯。"),
            page.t("与 Mel-Band RoFormer 三轨共用一份 WebGPU 运行库。显存紧张时先选 10 秒。")],
        duality_kara2: [page.t("一步分离主唱、和声与伴奏三轨（230 MB FP16 ONNX，Apache-2.0），大幅减少伴奏残留与和声串音。"),
            page.t("推荐作为默认高精度人声分离引擎；遇极重和声叠唱时还可在准备页选双段精修和声。"),
            page.t("与 BS-RoFormer ONNX 共用一份 onnxruntime-webgpu 运行库，支持 NVIDIA / AMD / Intel 显卡与 CPU。")],
        dereverb_foxjoy: [page.t("仅在扒谱与音高提取前生成分析专用去混响干声（64 MB ONNX），不改动导出的原干声音频。"),
            page.t("准备页默认自动检测高混响人声；未安装该组件时会自动跳过，不影响正常出谱。"),
            page.t("通过 DirectML 或 CPU 运行，无需 PyTorch，也无需额外 WebGPU 运行库。")],
        jizura_pv: [page.t("内置开源 JIZURA v0.14.0 离线动态文字 PV 工作台（约 3.2 MB，MIT 协议），安装后纯本地秒开。"),
            page.t("在交付与发布页打开时会自动载入当前歌曲混音、精准歌词轴与可选曲绘背景。"),
            page.t("导出 MP4 与工程文件将自动回流交付页，无需联网也不占用显卡算力。")],
        chinese: [page.t("识别人声里的中文、英文与粤语歌词，供你校对并写入虚拟歌手工程。"),
            page.t("在准备页开启中/英/粤歌词识别时使用。已有歌词时可直接提供参考。"),
            page.t("按设置中的本机算力运行（含原生加速引擎）。模型体积较大，安装前请确认磁盘空间。")],
        expression: [page.t("分析参考人声的张力、气声与强弱，供调音时借用原演唱的唱腔细节。"),
            page.t("在虚拟歌手调音中借用参考唱法时使用。清晰干声更容易分析。"),
            page.t("可用 CPU 分析，安装后仍可按每首歌决定是否使用。")],
        uvr_inst: [page.t("将整首歌拆成人声和伴奏，以便分别编辑，或保留伴奏用于混音。"),
            page.t("在准备页导入整首歌并提取人声或伴奏时使用。"),
            page.t("可用 CPU 运行，无需单独下载。")],
        romaji_asr: [page.t("按音拍听写日语演唱，用于核对歌词与音符的对应关系。"),
            page.t("在准备页选日语并开启歌词识别时使用。"),
            page.t("可用 CPU 运行，不需要另装显卡组件。")],
        kashi_g2p: [page.t("结合前后文判断日语汉字怎么唱，也能把假名切成适合填到音符上的音拍。"),
            page.t("准备页处理日语歌词，或在虚拟歌手调音里用日语音拍整句贴词时使用。"),
            page.t("在本机运行，无需联网或专用显卡。")],
        tifa: [page.t("找出每个字或音节实际唱出的时间，把歌词贴到演唱上。"),
            page.t("准备页写入歌词、人声修音对齐中文、日语、英语或粤语时使用。"),
            page.t("可在 CPU 上运行，清晰的干声和准确的歌词有助于对齐。")],
        game: [page.t("把演唱转换成音符与节奏，作为导出工程前可继续修改的曲谱。"),
            page.t("准备页从录音提取音符并生成虚拟歌手工程时使用。"),
            page.t("无需专用显卡。较长或含多个声部的歌曲会花更多时间。")],
        rmvpe: [page.t("提取连续的演唱音高，保留滑音和颤音等细节。"),
            page.t("准备页导出音高或创作台分析参考人声时使用。"),
            page.t("可以用 CPU，软件会按本机设置选择可用的算力。")],
        ffmpeg: [page.t("读取音乐和视频、转换音频，以及保留原画质封装 MP4。"),
            page.t("导入素材、分析响度或在交付页封装视频时自动使用。"),
            page.t("在 CPU 上运行，保留原画质封装时无需重新编码视频。")],
        export_engine: [page.t("在 SVP、USTX、VPR、VSQX 等虚拟歌手工程格式之间转换。"),
            page.t("使用格式互转，或导出需要由 LibreSVIP 处理的工程格式时使用。"),
            page.t("在本机用 CPU 转换，无需安装原厂编辑器。")]
    })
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
                            const rec = (page.hardware.recommend_onnx || page.hardware.has_nvidia_discrete || vram >= 4)
                                ? page.t("推荐安装「高质分离与去混响套装」（WebGPU · 约 320 MB）")
                                : page.t("推荐先用内置 Karaoke 2，需要高精度时可按需安装高质分离套装")
                            return [gpu, vram > 0 ? vram + " GB " + page.t("独立显存") : "", rec].filter(Boolean).join(" · ")
                        }
                    }
                }
                Action {
                    objectName: "componentBuiltinFallback"
                    visible: page.controller.componentTaskPlan.builtinReady
                        && (page.controller.componentTaskPlan.missingIds || []).some(id => ["roformer", "roformer_onnx", "duality_kara2"].includes(id))
                    enabled: page.idle; leadingGlyph: "refresh"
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
            objectName: "componentViewTabs"
            Layout.fillWidth: true
            Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.bottomMargin: 10
            spacing: 8
            Action {
                objectName: "componentBundlesTab"
                checkable: true
                checked: page.viewMode === "bundles"
                selected: checked
                text: page.t("功能扩展包（推荐）")
                onClicked: page.viewMode = "bundles"
            }
            Action {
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
            Action {
                visible: !!(page.activeBundle.active && page.operation.cancellable)
                quiet: true
                text: page.t("取消安装")
                onClicked: page.controller.cancelOperation()
            }
        }
        Flickable {
            objectName: "componentBundlesSection"
            visible: page.viewMode === "bundles"
            Layout.fillWidth: true; Layout.fillHeight: true
            Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.bottomMargin: 16
            clip: true
            contentWidth: width
            contentHeight: bundleGrid.implicitHeight + 12
            ScrollBar.vertical: UiScrollBar { theme: page.theme }
            GridLayout {
                id: bundleGrid
                width: parent.width - 6
                columns: page.width >= 960 ? 2 : 1
                columnSpacing: 12; rowSpacing: 12
                Repeater {
                    model: page.bundles
                    delegate: UiCard {
                        id: bundleCard
                        required property var modelData
                        readonly property var bundle: modelData
                        readonly property bool runningThis: !!page.activeBundle.active && page.activeBundle.id === bundle.id
                        objectName: "componentBundleCard_" + bundle.id
                        theme: page.theme
                        Layout.fillWidth: true
                        Layout.alignment: Qt.AlignTop
                        implicitHeight: bundleContent.implicitHeight + 28
                        ColumnLayout {
                            id: bundleContent
                            anchors.fill: parent; anchors.margins: 14
                            spacing: 10
                            RowLayout {
                                Layout.fillWidth: true; spacing: 8
                                Rectangle {
                                    radius: 5
                                    color: bundleCard.bundle.group === "language"
                                        ? Qt.alpha(page.theme.accent, 0.14) : Qt.alpha(page.theme.success, 0.14)
                                    implicitWidth: groupTag.implicitWidth + 12
                                    implicitHeight: groupTag.implicitHeight + 6
                                    Label {
                                        id: groupTag
                                        anchors.centerIn: parent
                                        text: page.t(bundleCard.bundle.group_label)
                                        color: bundleCard.bundle.group === "language" ? page.theme.accent : page.theme.success
                                        font.pixelSize: page.theme.fontXs; font.bold: true
                                    }
                                }
                                Label {
                                    Layout.fillWidth: true
                                    text: page.t(bundleCard.bundle.title)
                                    color: page.theme.text; font.pixelSize: page.theme.fontTitle; font.bold: true
                                    elide: Text.ElideRight
                                }
                                Rectangle {
                                    radius: 999
                                    color: Qt.alpha(page.bundleStateColor(bundleCard.bundle), 0.14)
                                    implicitWidth: bundleStatusLbl.implicitWidth + 14
                                    implicitHeight: bundleStatusLbl.implicitHeight + 6
                                    Label {
                                        id: bundleStatusLbl
                                        anchors.centerIn: parent
                                        text: bundleCard.runningThis
                                            ? page.t("安装中") + " " + page.activeBundle.step + "/" + page.activeBundle.total
                                            : page.t(bundleCard.bundle.status_text)
                                        color: page.bundleStateColor(bundleCard.bundle)
                                        font.pixelSize: page.theme.fontXs; font.bold: true
                                    }
                                }
                            }
                            Caption {
                                text: page.t(bundleCard.bundle.summary)
                                maximumLineCount: 3; elide: Text.ElideRight
                            }
                            Flow {
                                Layout.fillWidth: true
                                spacing: 6
                                Repeater {
                                    model: bundleCard.bundle.items || []
                                    delegate: Action {
                                        required property var modelData
                                        quiet: true
                                        text: page.t(modelData.title) + " · " + page.t(modelData.status_text)
                                        helpText: page.t("查看该底层组件的详细信息与校验状态。")
                                        onClicked: page.inspectAtomic(modelData.id)
                                    }
                                }
                            }
                            UiDivider { theme: page.theme; Layout.fillWidth: true }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 8
                                Caption {
                                    Layout.fillWidth: true
                                    color: bundleCard.bundle.low_space ? page.theme.warning : page.theme.muted
                                    text: {
                                        if (bundleCard.bundle.status === "ready")
                                            return page.t("套件内全部组件均已就绪，可直接使用。")
                                        if (bundleCard.bundle.low_space)
                                            return page.t("安装空间不足，预计需预留 {0}。").replace("{0}", page.size(bundleCard.bundle.reserve_bytes))
                                        if (bundleCard.bundle.can_install && bundleCard.bundle.download_bytes > 0)
                                            return page.t("还需下载 {0}（已就绪 {1} / {2} 项）")
                                                .replace("{0}", page.size(bundleCard.bundle.download_bytes))
                                                .replace("{1}", bundleCard.bundle.installed_count)
                                                .replace("{2}", bundleCard.bundle.total_count)
                                        return page.t("已就绪 {0} / {1} 项")
                                            .replace("{0}", bundleCard.bundle.installed_count)
                                            .replace("{1}", bundleCard.bundle.total_count)
                                    }
                                }
                                Action {
                                    objectName: "installBundleButton_" + bundleCard.bundle.id
                                    visible: !!bundleCard.bundle.can_install
                                    primary: bundleCard.bundle.id === "hq_separation"
                                    enabled: page.idle && !bundleCard.bundle.low_space
                                    leadingGlyph: "plus"
                                    text: bundleCard.bundle.status === "damaged" ? page.t("一键修复") : page.t("一键下齐")
                                    onClicked: page.controller.installComponentBundle(bundleCard.bundle.id)
                                }
                                Action {
                                    visible: !bundleCard.bundle.can_install
                                    quiet: true
                                    text: page.t("管理与校验")
                                    onClicked: page.inspectAtomic((bundleCard.bundle.components || [])[0] || "")
                                }
                            }
                        }
                    }
                }
            }
        }
        RowLayout {
            visible: page.viewMode === "atomic"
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
                                Caption {
                                    Layout.fillWidth: false
                                    text: String((page.railView.counts || {})[groupEntry.row.category] || 0)
                                    font.family: page.theme.monoFont
                                    font.features: ({"tnum": 1})
                                }
                            }
                            Action {
                                id: entry
                                readonly property var row: groupEntry.row
                                readonly property bool used: page.inUse.includes(row.id) && row.status === "ready"
                                objectName: "componentRow_" + row.id
                                Layout.fillWidth: true
                                quiet: true; navIndicator: true
                                selected: page.current.id === row.id
                                text: page.name(row)
                                helpText: [text, page.summary(row), page.stateText(row), page.kindText(row)].join("
")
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
                                    Caption { text: page.summary(entry.row) }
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
                                        Caption {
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
                    Caption {
                        objectName: "componentInstalledTotal"
                        Layout.leftMargin: 6
                        font.features: ({"tnum": 1})
                        text: page.category === "all"
                            ? page.t("全部已安装占用 {0}").replace("{0}", page.size(page.controller.componentInstalledBytes.all))
                            : page.t("此类已安装占用 {0}").replace("{0}", page.size(page.controller.componentInstalledBytes[page.category]))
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
                                    UiBadge { theme: page.theme; text: page.kindText(page.current); ink: page.theme.muted }
                                    UiBadge { theme: page.theme; text: page.stateText(page.current); ink: page.stateColor(page.current) }
                                }
                                Caption {
                                    visible: Number(page.current.disk_bytes) > 0 || Number(page.current.download_bytes) > 0
                                    font.features: ({"tnum": 1})
                                    text: page.t("占用空间") + " · " + page.size(page.current.disk_bytes)
                                        + (page.current.download_bytes ? "  /  " + page.t("下载大小") + " · " + page.size(page.current.download_bytes) : "")
                                }
                                Caption {
                                    objectName: "componentHealthReason"
                                    visible: !!page.current.detail && page.current.status !== "ready"
                                    text: page.t(page.current.detail || "")
                                }
                                Caption {
                                    visible: page.current.managed_kind === "builtin_core" && page.current.status !== "ready"
                                        && (!page.current.can_install || page.current.status === "error")
                                    text: page.current.status === "error"
                                        ? page.t("请检查安装目录是否可读取，然后重新检查。")
                                        : page.t("请用 VWA 安装程序修复内置组件，再返回当前工作区。")
                                }
                                Flow {
                                    Layout.fillWidth: true; Layout.preferredHeight: implicitHeight
                                    spacing: 6
                                    Action {
                                        objectName: "componentInstall"
                                        visible: !!page.current.can_install && page.current.status !== "ready"
                                        enabled: page.idle; primary: true; leadingGlyph: "plus"
                                        text: page.current.id === "expression" ? page.t("安装或修复唱腔组件") : page.t("下载安装"); helpText: page.t("下载安装当前选择的版本。")
                                        onClicked: { page.selectCurrent(); page.controller.installSelected() }
                                    }
                                    Action {
                                        visible: page.current.managed_kind === "optional" && !!page.current.can_use
                                            && !!page.current.model && !page.inUse.includes(page.current.id)
                                        enabled: page.idle; primary: page.current.status === "ready"; leadingGlyph: "check"
                                        text: page.t("设为默认"); helpText: page.t("在准备页默认使用这套分离方案。")
                                        onClicked: { page.selectCurrent(); page.controller.setSelectedDefault() }
                                    }
                                    Action {
                                        visible: !!page.current.can_install
                                        enabled: page.idle; quiet: true; leadingGlyph: "refresh"; trailingGlyph: "chevron_down"
                                        text: page.t("换线路重试"); helpText: page.t("当前下载慢或失败时换一个节点继续下，已下载进度会保留。")
                                        onClicked: { page.selectCurrent(); sourceMenu.popup() }
                                    }
                                    Action {
                                        objectName: "componentVerify"
                                        visible: !!page.current.can_verify
                                        enabled: page.idle; quiet: true; leadingGlyph: "check_circle"
                                        text: page.t("检查文件是否损坏"); helpText: page.t("逐份核对组件文件是否完整。")
                                        onClicked: { page.selectCurrent(); page.controller.verifySelected() }
                                    }
                                    Action {
                                        objectName: "componentOpenDirectory"
                                        visible: !!page.current.install_path
                                        enabled: !!page.current.can_open; quiet: true; glyph: "folder"
                                        text: page.t("打开目录"); helpText: page.t("在文件管理器中查看此组件。")
                                        onClicked: page.controller.openComponentDirectory(page.current.id)
                                    }
                                    Action {
                                        objectName: "copyComponentFailure"
                                        visible: !!page.current.has_shared_failure && page.current.id !== page.operation.component
                                        quiet: true; leadingGlyph: "copy"
                                        text: page.t("复制报错信息（不含隐私）")
                                        helpText: page.t("仅复制组件、操作阶段、错误码和所选下载源，不上传信息。")
                                        onClicked: page.controller.copyComponentFailure(page.current.id)
                                    }
                                    Action {
                                        objectName: "componentUninstall"
                                        visible: !!page.current.can_remove
                                        enabled: page.idle && !page.controller.preparationBusy; quiet: true; leadingGlyph: "trash"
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
                                title: page.t("能做什么"); detail: page.facts[0] || ""
                            }
                            UiSettingRow {
                                theme: page.theme; Layout.fillWidth: true; explainTruncation: true
                                title: page.t("什么时候选它"); detail: page.facts[1] || ""
                            }
                        }
                        Section {
                            title: page.t("硬件、版本与安装")
                            ColumnLayout {
                                Layout.fillWidth: true; Layout.margins: 13
                                spacing: 9
                                Caption { text: page.facts[2] || "" }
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
                                    objectName: "componentCheckResult"
                                    readonly property var check: page.current.last_check || ({})
                                    visible: page.current.id !== page.operation.component && !!page.current.can_verify
                                    color: check.verified ? page.theme.success : check.state ? page.theme.warning : page.theme.muted
                                    text: {
                                        if (!check.state)
                                            return page.t("尚未检查文件完整性")
                                        const notice = check.verified ? page.t("文件完整性检查通过")
                                            : check.state === "cancelled" ? page.t("已取消文件检查")
                                            : page.current.managed_kind === "optional" ? page.t("有文件未通过检查，可重新下载安装")
                                            : page.t("有文件未通过检查，请查看下方清单。")
                                        return check.expected > 0
                                            ? notice + " · " + page.t("已核对 {0} / {1} 个文件")
                                                .replace("{0}", check.checked || 0).replace("{1}", check.expected)
                                            : notice
                                    }
                                }
                                Repeater {
                                    model: (page.current.last_check || {}).issue_rows || []
                                    delegate: Caption {
                                        required property var modelData
                                        text: [modelData.path, page.t(modelData.reason)].filter(Boolean).join(" · ")
                                        visible: page.current.id !== page.operation.component
                                    }
                                }
                                Caption {
                                    objectName: "componentInstallPath"
                                    visible: !!page.current.install_path
                                    text: page.t("安装位置") + " · " + (page.current.install_path || "")
                                    elide: Text.ElideMiddle; wrapMode: Text.NoWrap
                                    HoverHandler { id: pathHover }
                                    ToolTip.visible: pathHover.hovered && visible; ToolTip.delay: 500
                                    ToolTip.text: page.current.install_path || ""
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
        Caption { width: 360; text: page.t("卸载后可重新下载，歌曲工程会保留。") }
        onAccepted: page.controller.uninstallComponent(page.removeId)
    }
}
