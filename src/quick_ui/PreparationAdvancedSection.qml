import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

PreparationControls.Group {
    required property var page
    UiInspectorSection {
        id: advancedOptions
        objectName: "preparationAdvancedOptions"
        Layout.fillWidth: true
        theme: page.theme
        title: page.t("高级选项")
        expanded: false
        PreparationControls.Setting {
            visible: page.projectMode
            title: page.t("修正原唱微跑调（保留滑音颤音）")
            action: UiCheckBox {
                objectName: "preparationStabilizePitch"
                theme: page.theme
                Accessible.name: page.t("修正原唱微跑调（保留滑音颤音）")
                enabled: !page.locked && page.draft.expression_tier !== "notes_only"
                checked: page.draft.stabilize_pitch_intonation ?? true
                onToggled: page.set("stabilize_pitch_intonation", checked)
            }
        }
        Loader {
            Layout.fillWidth: true
            active: advancedOptions.expanded
            sourceComponent: ColumnLayout {
                spacing: 8
                PreparationControls.Setting {
                    visible: !page.injecting
                    title: page.t("手动指定 BPM")
                    detail: page.t("留空自动测速。")
                    action: UiTextField {
                        theme: page.theme; implicitWidth: 150; enabled: !page.locked
                        placeholderText: page.t("自动")
                        text: page.draft.bpm || ""
                        onEditingFinished: page.set("bpm", text)
                    }
                }
                PreparationControls.Setting {
                    objectName: "preparationMidiStepsRow"
                    visible: page.projectMode
                    title: page.t("扒谱推理步数")
                    helpText: page.t("步数越高音符细节越精细，但推理耗时相应增加；一般歌曲推荐 8 步或 16 步。")
                    action: PreparationControls.Choice {
                        objectName: "preparationMidiSteps"
                        fieldLabel: page.t("扒谱推理步数")
                        enabled: !page.locked
                        implicitWidth: 260
                        model: [{label: page.t("快速（8 步）"), value: 8},
                                {label: page.t("标准（16 步）"), value: 16},
                                {label: page.t("精细（32 步）"), value: 32}]
                        currentIndex: page.indexOf(model, Number(page.draft.midi_steps || 8))
                        onActivated: page.set("midi_steps", currentValue)
                    }
                }
                PreparationControls.Setting {
                    objectName: "preparationMidiQuantizeModeRow"
                    visible: page.projectMode
                    title: page.t("MIDI 音符量化")
                    helpText: page.t("按 BPM 节拍规整扒谱音符起止时间；默认关闭以保留原唱真实节奏与开头静音。")
                    action: PreparationControls.Choice {
                        objectName: "preparationMidiQuantizeMode"
                        fieldLabel: page.t("MIDI 音符量化")
                        enabled: !page.locked
                        implicitWidth: 290
                        model: [{label: page.t("不量化（默认，保留真实节奏）"), value: "off"},
                                {label: page.t("音乐智能量化（推荐，按拍点自然规整）"), value: "smart"},
                                {label: page.t("严格网格对齐（按指定时值）"), value: "simple"}]
                        currentIndex: {
                            const active = (page.draft.midi_quantize_grid || "off") === "off"
                                ? "off"
                                : ((page.draft.midi_quantize_mode || "smart") === "simple" ? "simple" : "smart")
                            return page.indexOf(model, active)
                        }
                        onActivated: {
                            if (currentValue === "off") {
                                page.set("midi_quantize_grid", "off")
                            } else {
                                page.set("midi_quantize_mode", currentValue)
                                if ((page.draft.midi_quantize_grid || "off") === "off")
                                    page.set("midi_quantize_grid", "1/16")
                            }
                        }
                    }
                }
                PreparationControls.Setting {
                    objectName: "preparationMidiQuantizeSimplicityRow"
                    visible: page.projectMode
                        && (page.draft.midi_quantize_grid || "off") !== "off"
                        && (page.draft.midi_quantize_mode || "smart") !== "simple"
                    title: page.t("规整程度")
                    helpText: page.t("控制音乐智能量化向强拍与规整时值靠拢的力度；轻微更贴近原唱呼吸感，规整更贴近乐谱。")
                    action: PreparationControls.Choice {
                        objectName: "preparationMidiQuantizeSimplicity"
                        fieldLabel: page.t("规整程度")
                        enabled: !page.locked
                        implicitWidth: 290
                        model: [{label: page.t("轻微（保留人声微摆，1.5）"), value: 1.5},
                                {label: page.t("标准（均衡推荐，2.5）"), value: 2.5},
                                {label: page.t("规整（强力靠齐拍点，4.0）"), value: 4.0}]
                        currentIndex: {
                            const s = Number(page.draft.midi_quantize_simplicity ?? 2.5)
                            return s <= 2.0 ? 0 : (s >= 3.25 ? 2 : 1)
                        }
                        onActivated: page.set("midi_quantize_simplicity", currentValue)
                    }
                }
                PreparationControls.Setting {
                    objectName: "preparationMidiQuantizeGridRow"
                    visible: page.projectMode
                        && (page.draft.midi_quantize_grid || "off") !== "off"
                        && (page.draft.midi_quantize_mode || "smart") === "simple"
                    title: page.t("网格时值")
                    helpText: page.t("严格网格对齐将每个音符的起止时间直接吸附到所选时值的最近拍点。")
                    action: PreparationControls.Choice {
                        objectName: "preparationMidiQuantizeGrid"
                        fieldLabel: page.t("网格时值")
                        enabled: !page.locked
                        implicitWidth: 290
                        model: [{label: page.t("1/4 音符（1 拍）"), value: "1/4"},
                                {label: page.t("1/8 音符（半拍）"), value: "1/8"},
                                {label: page.t("1/16 音符（1/4 拍，推荐）"), value: "1/16"},
                                {label: page.t("1/32 音符（1/8 拍）"), value: "1/32"},
                                {label: page.t("1/64 音符（1/16 拍）"), value: "1/64"}]
                        currentIndex: page.indexOf(model, page.draft.midi_quantize_grid || "1/16")
                        onActivated: page.set("midi_quantize_grid", currentValue)
                    }
                }
                PreparationControls.Setting {
                    visible: !page.importing && page.draft.voice_mode !== "single"
                        && ["roformer", "roformer_onnx"].includes(page.draft.separator_model)
                    title: page.t("独立主唱精修")
                    action: UiCheckBox {
                        theme: page.theme; enabled: !page.locked
                        checked: page.draft.separation_flow === "independent"
                        onToggled: page.set("separation_flow", checked ? "independent" : "cascade")
                    }
                }
                PreparationControls.Setting {
                    visible: !page.importing && page.draft.voice_mode !== "single"
                    title: page.t("和声串音处理")
                    helpText: page.t("原始保留分离结果，轻度减少重复人声，强化进一步清理串音。齐唱时可保留叠音。")
                    action: PreparationControls.Choice {
                        objectName: "preparationPartitionPolicy"
                        fieldLabel: page.t("和声串音处理")
                        enabled: !page.locked
                        model: [{label: page.t("保留原始分离"), value: "raw"},
                                {label: page.t("轻度串音修复"), value: "limited"},
                                {label: page.t("强化串音修复（默认）"), value: "repair"},
                                {label: page.t("保留齐唱叠音"), value: "keep_unison"}]
                        currentIndex: page.indexOf(model, page.draft.partition_policy || "repair")
                        onActivated: page.controller.switchSeparationAuditionPolicy(currentValue)
                    }
                }
                PreparationControls.Setting {
                    visible: !page.injecting && !page.importing && page.draft.voice_mode !== "single"
                    title: page.t("扒谱时过滤与和声重叠音符")
                    detail: page.t("只影响 MIDI 扒谱，不改变导出的音频分轨。")
                    action: UiCheckBox {
                        objectName: "preparationSuppressSharedNotes"
                        theme: page.theme
                        Accessible.name: page.t("扒谱时过滤与和声重叠音符")
                        checked: page.draft.suppress_shared_notes ?? true
                        enabled: !page.locked
                        onToggled: page.set("suppress_shared_notes", checked)
                    }
                }
                ColumnLayout {
                    id: audition
                    objectName: "preparationSeparationAudition"
                    Layout.fillWidth: true
                    visible: !page.importing && page.draft.voice_mode !== "single"
                        && page.draft.input_mode === "local" && !!page.draft.music_path
                    readonly property var view: page.controller.separationAudition
                    readonly property var times: view.timings || ({})
                    RowLayout {
                        PreparationControls.Caption { text: page.t("15 秒片段对比试听") }
                        UiTextField {
                            id: auditionStart
                            objectName: "preparationAuditionStart"
                            theme: page.theme
                            implicitWidth: 126
                            placeholderText: page.t("留空自动定位")
                            Accessible.name: page.t("试听起点（秒，留空自动定位人声段）")
                            validator: RegularExpressionValidator { regularExpression: /[0-9]+([.][0-9]+)?/ }
                            enabled: !page.locked
                        }
                        PreparationControls.Action {
                            objectName: "preparationAuditionRun"
                            leadingGlyph: "headphones"
                            text: page.t("15 秒试听分离")
                            enabled: !page.locked && (!auditionStart.text || auditionStart.acceptableInput)
                            onClicked: page.controller.runSeparationAudition(
                                auditionStart.text.trim() === "" ? -1 : Number(auditionStart.text), 15)
                        }
                    }
                    Flow {
                        Layout.fillWidth: true
                        Layout.preferredHeight: implicitHeight
                        spacing: 4
                        visible: audition.view.state === "ready"
                        Repeater {
                            model: [{key: "lead", label: page.t("主唱")}, {key: "backing", label: page.t("和声")},
                                    {key: "vocals", label: page.t("总人声")}, {key: "raw_lead", label: page.t("原始主唱")},
                                    {key: "raw_backing", label: page.t("原始和声")}, {key: "source", label: page.t("原曲")}]
                            delegate: PreparationControls.Action {
                                required property var modelData
                                text: modelData.label
                                enabled: audition.view.playingStem !== modelData.key
                                onClicked: page.controller.playSeparationAuditionStem(modelData.key)
                            }
                        }
                        PreparationControls.Action {
                            text: page.t("停止")
                            enabled: !!audition.view.playingStem
                            onClicked: page.controller.stopSeparationAudition()
                        }
                    }
                    PreparationControls.Caption {
                        visible: !!text
                        text: audition.view.error || (audition.view.state === "ready"
                            ? audition.view.message + " · " + (audition.times.reused_separation
                                ? page.t("已复用分离结果") : page.t("分离耗时") + " " + Number(audition.times.inference_sec).toFixed(2) + " s")
                                + " · " + page.t("处理耗时") + " " + Number(audition.times.postprocess_sec).toFixed(2) + " s"
                            : audition.view.message)
                    }
                }
                PreparationControls.Setting {
                    objectName: "preparationAnalysisDereverbRow"
                    visible: page.projectMode
                    title: page.t("扒谱前自动去混响（不影响导出干声）")
                    helpText: page.t("高混响人声自动生成干声供扒谱与音高提取，不改变导出的干声音频。")
                    action: RowLayout {
                        spacing: 8
                        PreparationControls.Action {
                            objectName: "preparationInstallDereverb"
                            visible: (page.draft.analysis_dereverb ?? true) && page.dereverb.installable
                            enabled: !page.locked
                            quiet: true; leadingGlyph: "plus"
                            text: page.t("安装去混响模型") + (page.dereverb.bytes
                                ? " (" + Math.ceil(page.dereverb.bytes / 1048576) + " MB)" : "")
                            onClicked: page.controller.installPreparationComponent("dereverb_foxjoy")
                        }
                        UiCheckBox {
                            objectName: "preparationAnalysisDereverb"
                            theme: page.theme; enabled: !page.locked
                            Accessible.name: page.t("扒谱前自动去混响（仅分析）")
                            checked: page.draft.analysis_dereverb ?? true
                            onToggled: page.set("analysis_dereverb", checked)
                        }
                    }
                }
                PreparationControls.Setting {
                    visible: !page.injecting
                    title: page.t("分轨导出格式")
                    action: RowLayout {
                        objectName: "preparationAudioFormats"
                        implicitWidth: 230
                        Repeater {
                            model: ["wav", "flac", "mp3"]
                            delegate: PreparationControls.Action {
                                required property string modelData
                                objectName: "preparationAudioFormat_" + modelData
                                text: modelData.toUpperCase()
                                helpText: modelData === "mp3" ? page.t("MP3 为有损压缩格式，适合快速分享。") : ""
                                enabled: !page.locked
                                checkable: true
                                checked: (page.draft.audio_formats || []).includes(modelData)
                                selected: checked
                                onToggled: page.controller.setPreparationExportFormat("audio_formats", modelData, checked)
                            }
                        }
                    }
                }
                PreparationControls.Setting {
                    visible: !page.injecting && (page.draft.audio_formats || []).includes("wav")
                    title: page.t("WAV 位深")
                    action: PreparationControls.Choice {
                        objectName: "preparationWavBitDepth"
                        fieldLabel: page.t("WAV 位深")
                        enabled: !page.locked
                        implicitWidth: 300
                        model: [{label: page.t("32-bit Float（无损默认）"), value: "float32"},
                                {label: "24-bit PCM", value: "pcm24"},
                                {label: page.t("16-bit PCM（兼容 CeVIO / VOCALOID）"), value: "pcm16"}]
                        currentIndex: page.indexOf(model, page.draft.wav_bit_depth || "float32")
                        onActivated: page.set("wav_bit_depth", currentValue)
                    }
                }
                PreparationControls.Setting {
                    objectName: "preparationIncludeInstrumentalRow"
                    visible: page.projectMode
                    title: page.t("工程内附带伴奏轨")
                    helpText: page.t("导出虚拟歌手工程时自动附带伴奏音轨，便于编辑器内直接对照试听。")
                    action: UiCheckBox {
                        objectName: "preparationIncludeInstrumental"
                        theme: page.theme
                        Accessible.name: page.t("工程内附带伴奏轨")
                        enabled: !page.locked
                        checked: page.draft.include_instrumental ?? true
                        onToggled: page.set("include_instrumental", checked)
                    }
                }
                PreparationControls.Setting {
                    title: page.t("本次单独指定输出目录")
                    helpText: page.draft.output_directory || ""
                    detail: page.draft.output_directory || page.t("使用设置中的默认工程目录")
                    action: RowLayout {
                        spacing: 6
                        PreparationControls.Action {
                            objectName: "resetPreparationOutputButton"
                            visible: !!page.draft.output_directory
                            quiet: true; enabled: !page.locked
                            glyph: "refresh"
                            padding: 0
                            implicitWidth: 32; implicitHeight: 32
                            text: page.t("恢复默认")
                            onClicked: page.controller.resetPreparationOutput()
                        }
                        PreparationControls.Action {
                            leadingGlyph: "folder"; enabled: !page.locked
                            text: page.t("更改目录…")
                            onClicked: page.output.open()
                        }
                    }
                }
            }
        }
    }
}
