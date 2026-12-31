import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

PreparationControls.Group {
    required property var page
    title: page.injecting ? page.t("原唱曲线与分离") : page.t("目标与输出")
    Loader {
        Layout.fillWidth: true
        active: !page.injecting
        visible: active
        sourceComponent: PreparationControls.Setting {
            visible: !page.injecting
            title: page.t("任务目标")
            action: UiSegmentedControl {
                objectName: "preparationTarget"
                theme: page.theme
                implicitWidth: 385
                enabled: !page.locked
                labels: ["分离 + 扒谱生成工程", "仅分离干声与伴奏"].map(page.t)
                tooltips: ["同时生成可编辑的虚拟歌手工程。", "只生成独立的干声与伴奏文件。"].map(page.t)
                currentIndex: page.projectMode ? 0 : 1
                onActivated: index => page.set("target", index === 0 ? "midi" : "separation")
            }
        }
    }
    Loader {
        Layout.fillWidth: true
        Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.topMargin: 8; Layout.bottomMargin: 8
        active: page.projectMode
        visible: active
        sourceComponent: ColumnLayout {
            objectName: "preparationProjectFormats"; visible: page.projectMode
            spacing: 8
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Label { text: page.t("工程格式"); color: page.theme.text; font.pixelSize: 13; font.weight: Font.Medium }
                Label {
                    objectName: "preparationSelectedFormatsSummary"
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                    font.pixelSize: 12
                    color: page.selectedFormats.length > 0 ? page.theme.muted : page.theme.warning
                    text: page.selectedFormats.length > 0
                        ? page.t("已选 {0} 项（可多选）：{1}")
                            .replace("{0}", page.selectedFormats.length)
                            .replace("{1}", page.selectedFormats.map(id => page.formatShortName(id)).join(" · "))
                        : page.t("未选择工程格式")
                }
                PreparationControls.Toggle {
                    theme: page.theme; enabled: !page.locked; text: page.t("附带 LRC/SRT 歌词")
                    helpText: page.t("同时生成可在播放器和剪辑软件中使用的歌词文件。")
                    checked: page.draft.target === "subtitles"
                    onToggled: page.set("target", checked ? "subtitles" : "midi")
                }
            }
            Flow {
                Layout.fillWidth: true; spacing: 6
                Repeater {
                    model: page.coreProjectFormats
                    delegate: PreparationControls.Action {
                        required property var modelData; checkable: true; selected: checked; enabled: !page.locked
                        checked: page.selectedFormats.includes(modelData.id)
                        text: modelData.label; helpText: page.t(modelData.tip)
                        onToggled: page.controller.setPreparationExportFormat("project_formats", modelData.id, checked)
                    }
                }
                PreparationControls.Action {
                    objectName: "preparationMoreFormatsToggle"
                    quiet: true
                    disclosure: page.showMoreFormats ? 1 : 0
                    text: page.extraSelectedCount > 0
                        ? page.t("更多格式（已选 {0}）").replace("{0}", page.extraSelectedCount)
                        : page.t("更多格式")
                    onClicked: page.showMoreFormats = !page.showMoreFormats
                }
            }
            Flow {
                Layout.fillWidth: true; spacing: 6
                visible: page.showMoreFormats
                Repeater {
                    model: page.extraProjectFormats
                    delegate: PreparationControls.Action {
                        required property var modelData; checkable: true; selected: checked; enabled: !page.locked
                        checked: page.selectedFormats.includes(modelData.id)
                        text: modelData.label; helpText: page.t(modelData.tip)
                        onToggled: page.controller.setPreparationExportFormat("project_formats", modelData.id, checked)
                    }
                }
            }
        }
    }
    PreparationControls.Setting {
        visible: (page.projectMode || page.injecting) && page.hasParamFormat
        title: page.t("自动附加和声轨")
        helpText: page.t("为 SVP、USTX、ACEP、VPR/VPRX、VSQX 添加可编辑的白盒和声轨，保留主唱，无需重新分离。")
        action: PreparationControls.Choice {
            objectName: "preparationAutoHarmony"
            fieldLabel: page.t("自动附加和声轨")
            enabled: !page.locked
            model: [{label: page.t("不附加"), value: "none"},
                    {label: page.t("上方三度"), value: "upper_3rd"},
                    {label: page.t("下方三度"), value: "lower_3rd"},
                    {label: page.t("上下三度双和声"), value: "dual_3rd"},
                    {label: page.t("高八度"), value: "octave_up"},
                    {label: page.t("低八度"), value: "octave_down"}]
            currentIndex: page.indexOf(model, page.draft.auto_harmony_mode || "none")
            onActivated: page.set("auto_harmony_mode", currentValue)
        }
    }
    PreparationControls.Setting {
        objectName: "preparationSvpVersionRow"
        visible: page.projectMode && page.selectedFormats.includes("svp")
        title: page.t("SynthV 工程版本")
        helpText: page.t("SV1 通用版在 SV1/SV2 都能开且支持在 VWA 手绘音高；SV2 专用版写入原生绝对音高，在 VWA 里只读。")
        action: UiSegmentedControl {
            objectName: "preparationSvpVersion"
            theme: page.theme; implicitWidth: 424
            enabled: !page.locked
            labels: [page.t("SV1 通用版（推荐）"), page.t("SV2 专用版（原生音高）")]
            tooltips: [
                page.t("兼容 Synthesizer V 1/2，保留 VWA 调教页手绘音高能力。"),
                page.t("直接写入 SynthV 2 原生连续音高；在 VWA 调教页中音高线保持只读。")
            ]
            currentIndex: (page.draft.svp_version || "sv1_compat") === "sv2_native" ? 1 : 0
            onActivated: index => page.set("svp_version", index === 1 ? "sv2_native" : "sv1_compat")
        }
    }
    ColumnLayout {
        visible: page.projectMode || (page.injecting && page.hasParamFormat)
        Layout.fillWidth: true
        spacing: 0
        Label {
            visible: !page.hasPitchFormat
            Layout.fillWidth: true; Layout.margins: 12
            wrapMode: Text.Wrap; color: page.theme.muted; font.pixelSize: 12
            text: page.t("当前所选格式（MIDI / MusicXML）仅包含音符与歌词，不含连续音高与参数。")
        }
        PreparationControls.Setting {
            objectName: "preparationStyleHint"
            visible: !page.injecting && page.hasPitchFormat
            Layout.fillWidth: true
            title: page.t("音高与参数写入")
            helpText: page.t("控制导出的工程是否带原唱音高线，以及是否自动填入响度、气声等参数。")
            action: UiSegmentedControl {
                objectName: "preparationExpressionTier"
                theme: page.theme; implicitWidth: 340
                enabled: !page.locked
                labels: [page.t("不带音高线"), page.t("带音高线"), page.t("带参数")]
                tooltips: [
                    page.t("只导出干净音符和歌词，适合从零手调。"),
                    page.t("写入原唱音高线，不写入响度、气声等其他参数。"),
                    page.t("同时写入原唱音高线，以及下方勾选的响度、气声、张力等参数。")
                ]
                currentIndex: Math.max(0, page.expressionTiers.indexOf(page.draft.expression_tier || "pitch_only"))
                onActivated: index => page.set("expression_tier", page.expressionTiers[index])
            }
        }
        UiG2Rect {
            visible: page.hasPitchFormat && (page.injecting || page.fullReference)
            Layout.fillWidth: true
            Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 10
            implicitHeight: paramCardCol.implicitHeight + 20
            radius: page.theme.radiusMd
            fillColor: page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised
            borderWidth: 1
            borderColor: page.theme.glassBorderSubtle !== undefined ? page.theme.glassBorderSubtle : page.theme.line
            ColumnLayout {
                id: paramCardCol
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                anchors.margins: 10
                spacing: 8
                Label {
                    visible: !page.hasParamFormat
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    color: page.theme.muted; font.pixelSize: 12
                    text: page.t("当前所选格式仅支持音高线，不含响度、气声等额外参数。")
                }
                UiSlider {
                    objectName: "preparationReferenceStrength"
                    visible: page.hasParamFormat
                    Layout.fillWidth: true
                    theme: page.theme; compact: true; enabled: !page.locked
                    fieldLabel: page.t("参数强度")
                    from: page.injecting ? .01 : 0; to: 1; stepSize: .01; resetValue: .6
                    value: (page.injecting ? page.draft.injection_strength : page.draft.dynamics_strength) ?? .6
                    valueText: Math.round(value * 100) + "%"
                    onMoved: page.set(page.injecting ? "injection_strength" : "dynamics_strength", value)
                }
                Flow {
                    visible: page.hasParamFormat
                    Layout.fillWidth: true; spacing: 12
                    PreparationControls.Toggle {
                        objectName: "preparationInjectionPitch"
                        visible: page.injecting
                        theme: page.theme
                        enabled: !page.locked
                        text: page.t("音高线")
                        checked: !!page.draft.injection_pitch
                        onToggled: page.set("injection_pitch", checked)
                    }
                    Repeater {
                        model: [
                            {key: "reference_dynamics", name: "preparationRefDynamics", label: "响度/力度",
                                formats: ["svp", "ustx", "acep", "vpr", "vprx", "vsqx"],
                                tip: "同步原唱强弱起伏"},
                            {key: "reference_breathiness", name: "preparationRefBreathiness", label: "气声",
                                formats: ["svp", "ustx", "acep", "vpr", "vsqx"],
                                tip: "同步原唱气声与换气质感"},
                            {key: "reference_tension", name: "preparationRefTension", label: "张力",
                                formats: ["svp", "ustx", "acep"],
                                tip: "同步原唱发声紧实度"},
                            {key: "reference_voicing", name: "preparationRefVoicing", label: "实声比例",
                                formats: ["svp", "ustx"],
                                tip: "同步原唱实声与清浊音比例"},
                            {key: "reference_falsetto", name: "preparationRefFalsetto", label: "真假声",
                                formats: ["acep"],
                                tip: "同步原唱假声通道（ACE Studio）"}
                        ]
                        delegate: PreparationControls.Toggle {
                            required property var modelData
                            objectName: modelData.name
                            readonly property string field: (page.injecting ? "injection_" : "") + modelData.key
                            visible: page.injecting
                                ? (page.draft.injection_controls || []).includes(modelData.key.slice(10))
                                : page.paramMatches(modelData.formats).length > 0
                            theme: page.theme
                            enabled: !page.locked
                            text: page.t(modelData.label) + page.paramScopeSuffix(modelData.formats)
                            helpText: page.t(modelData.tip)
                            checked: !!page.draft[field]
                            onToggled: page.set(field, checked)
                        }
                    }
                }
                PreparationControls.Toggle {
                    visible: page.injecting
                    theme: page.theme
                    enabled: !page.locked
                    text: page.t("稀疏控制点，便于手动编辑")
                    checked: page.draft.injection_density === "editable"
                    onToggled: page.set("injection_density", checked ? "editable" : "original")
                }
                PreparationControls.Toggle {
                    visible: page.injecting && page.draft.voice_mode !== "single"
                        && (!page.importing || !!(page.draft.imported_stems || {}).backing)
                    theme: page.theme
                    enabled: !page.locked
                    text: page.t("同时注入和声（工程需有第二条演唱轨）")
                    checked: !!page.draft.injection_backing
                    onToggled: page.set("injection_backing", checked)
                }
                Rectangle {
                    visible: !page.injecting && page.hasParamFormat && (page.selectedFormats.includes("svp") || page.selectedFormats.includes("ustx"))
                    Layout.fillWidth: true; implicitHeight: 1
                    color: page.theme.line; opacity: 0.35
                }
                Flow {
                    visible: !page.injecting && page.hasParamFormat && (page.selectedFormats.includes("svp") || page.selectedFormats.includes("ustx"))
                    Layout.fillWidth: true; spacing: 12
                    PreparationControls.Toggle {
                        objectName: "preparationPhonemeTiming"
                        visible: page.paramMatches(["svp", "ustx"]).length > 0
                        theme: page.theme; enabled: !page.locked
                        text: page.t("咬字快慢") + page.paramScopeSuffix(["svp", "ustx"])
                        helpText: page.t("实验：按原唱辅音与元音节奏微调音素时长")
                        checked: !!page.draft.reference_phoneme_timing
                        onToggled: page.set("reference_phoneme_timing", checked)
                    }
                    PreparationControls.Toggle {
                        objectName: "preparationMouthOpening"
                        visible: page.selectedFormats.includes("svp")
                        theme: page.theme
                        enabled: !page.locked && page.sv2Selected
                        text: page.t("开口度") + (page.sv2Selected ? (page.selectedParamFormats.length > 1 ? " · " + page.t("仅 SV2") : "") : " · " + page.t("需 SV2"))
                        helpText: page.sv2Selected
                            ? page.t("实验：还原原唱口型开合（SynthV 2）")
                            : page.t("需将上方 SynthV 工程版本切为「SV2 专用版」后可用")
                        checked: !!page.draft.reference_mouth_opening
                        onToggled: page.set("reference_mouth_opening", checked)
                    }
                    PreparationControls.Toggle {
                        objectName: "preparationAutoBreath"
                        visible: page.selectedFormats.includes("svp")
                        theme: page.theme; enabled: !page.locked
                        text: page.t("自动换气 br") + page.paramScopeSuffix(["svp"])
                        helpText: page.t("实验：自动在句间插入换气音符 br")
                        checked: !!page.draft.reference_auto_breath
                        onToggled: page.set("reference_auto_breath", checked)
                    }
                }
                Label {
                    visible: page.done ? !!page.task.reference_notice : page.nonParamSelectedNames.length > 0
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    color: page.theme.muted; font.pixelSize: 11
                    text: page.done && page.task.reference_notice
                        ? page.t(page.task.reference_notice)
                        : page.t("注：{0} 不支持唱腔参数，将按各自能力导出音符或音高线。").replace("{0}", page.nonParamSelectedNames.join(" / "))
                }
            }
        }
    }
    PreparationControls.Setting {
        visible: (page.projectMode || page.injecting) && page.missingWorld
        title: page.t("唱腔分析组件尚未就绪")
        action: PreparationControls.Action {
            enabled: !page.locked
            text: page.t("一键安装唱腔组件")
            onClicked: page.controller.installPreparationComponent("expression")
        }
    }
    PreparationControls.Setting {
        visible: !page.importing
        title: page.t("人声拆分")
        action: UiSegmentedControl {
            theme: page.theme
            implicitWidth: 385
            enabled: !page.locked
            labels: [page.t("主唱 + 和声（双轨）"), page.t("合并人声（单轨）")]
            currentIndex: page.draft.voice_mode === "single" ? 1 : 0
            onActivated: index => page.set("voice_mode", index === 1 ? "single" : "dual")
        }
    }
    PreparationControls.Setting {
        id: separatorSetting
        objectName: "preparationSeparatorRow"
        visible: !page.importing
        readonly property bool singleVoice: page.draft.voice_mode === "single"
        readonly property var tiers: singleVoice ? ["dual", "duality"] : ["dual", "duality", "duality_karaoke"]
        readonly property bool legacyMode: page.draft.separator_model === "roformer"
            || page.draft.separator_model === "roformer_onnx"
        title: page.t("分离质量")
        helpText: {
            if (legacyMode)
                return page.t("当前使用旧版兼容引擎，建议切换为“高质三轨”获得更干净的效果。")
            if (singleVoice && page.draft.separator_model === "duality")
                return page.t("高质量合并输出完整人声与伴奏，不拆和声，全显卡与 CPU 通用。")
            if (page.draft.separator_model === "duality")
                return page.t("一次干净分出主唱、和声与伴奏，大幅减少串音，全显卡与 CPU 通用。")
            if (page.draft.separator_model === "duality_karaoke")
                return page.t("在高质三轨后再二次清洗重度叠唱和声，耗时稍长但主唱最纯净。")
            return page.t("免下载、速度最快，适合快速试听或轻配器歌曲。")
        }
        action: ColumnLayout {
            spacing: 6
            UiSegmentedControl {
                id: sepTierControl
                objectName: "preparationSeparatorModel"
                theme: page.theme
                implicitWidth: 385
                enabled: !page.locked
                labels: separatorSetting.singleVoice
                    ? [page.t("内置轻量"), page.t("高质分离（推荐）")]
                    : [page.t("内置轻量"), page.t("高质三轨（推荐）"), page.t("和声精修")]
                tooltips: separatorSetting.singleVoice
                    ? [
                        page.t("内置 Karaoke 2：免下载，速度最快。"),
                        page.t("Mel-Band RoFormer 合并人声（约 230 MB）：干净省时，不拆和声。")
                    ]
                    : [
                        page.t("内置 Karaoke 2：免下载，速度最快。"),
                        page.t("Mel-Band RoFormer 三轨（约 230 MB）：全显卡/CPU 通用，干净省时。"),
                        page.t("三轨 + BS-RoFormer 二次清洗：专治极重和声叠唱。")
                    ]
                currentIndex: Math.max(0, separatorSetting.tiers.indexOf(page.draft.separator_model))
                onActivated: index => page.set("separator_model", separatorSetting.tiers[index])
            }
            RowLayout {
                visible: page.engine.installable
                    || page.draft.separator_model === "roformer"
                    || page.draft.separator_model === "roformer_onnx"
                Layout.fillWidth: true
                spacing: 6
                Item { Layout.fillWidth: true }
                PreparationControls.Action {
                    visible: page.draft.separator_model === "roformer"
                        || page.draft.separator_model === "roformer_onnx"
                    enabled: !page.locked
                    quiet: true
                    text: page.t("切回高质三轨")
                    onClicked: page.set("separator_model", "duality")
                }
                PreparationControls.Action {
                    objectName: "preparationInstallSeparator"
                    enabled: !page.locked
                    visible: page.engine.installable
                    leadingGlyph: "plus"
                    text: page.t("一键安装") + (page.engine.bytes
                        ? " (" + Math.ceil(page.engine.bytes / 1048576) + " MB)" : "")
                    onClicked: page.engine.bundle_id
                        ? page.controller.installPreparationBundle(page.engine.bundle_id)
                        : page.controller.installPreparationComponent(page.engine.id)
                }
            }
        }
    }
}
