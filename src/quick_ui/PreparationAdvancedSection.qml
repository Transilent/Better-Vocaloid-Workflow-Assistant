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
                            implicitWidth: 114
                            placeholderText: page.t("起点（秒）")
                            Accessible.name: placeholderText
                            validator: RegularExpressionValidator { regularExpression: /[0-9]+([.][0-9]+)?/ }
                            enabled: !page.locked
                        }
                        PreparationControls.Action {
                            objectName: "preparationAuditionRun"
                            leadingGlyph: "headphones"
                            text: page.t("15 秒试听分离")
                            enabled: !page.locked && (!auditionStart.text || auditionStart.acceptableInput)
                            onClicked: page.controller.runSeparationAudition(Number(auditionStart.text), 15)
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
                        implicitWidth: 155
                        Repeater {
                            model: ["wav", "flac"]
                            delegate: PreparationControls.Action {
                                required property string modelData
                                text: modelData.toUpperCase()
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
