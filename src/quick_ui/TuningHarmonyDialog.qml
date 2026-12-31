import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts
import "core"

UiInspectorDrawer {
    id: dialog
    objectName: "tuningHarmonyDialog"
    required property QtObject controller
    required property int selectedCount
    preferredWidth: 480
    title: t("生成和声轨")
    function t(value) { return controller.text(value) }
    readonly property var modes: ["upper_3rd", "lower_3rd", "upper_6th", "lower_6th",
                                  "octave_up", "octave_down", "chorus_double"]
    readonly property var keys: {
        let result = ["auto"]
        for (const quality of ["major", "minor"])
            for (const root of "C C# D D# E F F# G G# A A# B".split(" "))
                result.push(root + " " + quality)
        return result
    }
    readonly property var options: ({
        scope: scope.currentIndex === 1 ? "phrases" : "all",
        mode: modes[mode.currentIndex], key: keys[keyBox.currentIndex],
        min_note_ms: ornament.value,
        min_pitch: Math.round(low.value), max_pitch: Math.round(high.value),
        pitch_damp: damping.value, loudness_db: loudness.value,
        soften_backing: soften.checked, onset_shift_ms: delay.value, release_trim_ms: trim.value
    })
    readonly property var stats: opened ? controller.phrases.previewHarmony(options) : ({})
    onAboutToShow: scope.currentIndex = selectedCount > 0 ? 1 : 0
    component Picker: UiComboBox {
        theme: dialog.theme
        Layout.fillWidth: true
        textRole: ""
        valueRole: ""
    }
    component Amount: UiSlider {
        theme: dialog.theme
        Layout.fillWidth: true
        stepSize: 1
        compact: true
    }
    contentItem: ColumnLayout {
        spacing: 12
        ScrollView {
            id: harmonyScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: harmonyScroll.availableWidth
                spacing: 12
                Picker {
                    id: scope
                    model: dialog.selectedCount ? [dialog.t("全曲"), dialog.t("仅左侧已选乐句")] : [dialog.t("全曲")]
                }
                RowLayout {
                    Picker {
                        id: mode
                        objectName: "tuningHarmonyMode"
                        model: [dialog.t("上方三度"), dialog.t("下方三度"), dialog.t("上方六度"), dialog.t("下方六度"),
                                dialog.t("高八度"), dialog.t("低八度"), dialog.t("同度叠唱")]
                    }
                    Picker {
                        id: keyBox
                        model: [dialog.t("自动估计")].concat(dialog.keys.slice(1))
                    }
                }
                GridLayout {
                    Layout.fillWidth: true
                    columns: 2
                    columnSpacing: 16
                    rowSpacing: 8
                    Amount {
                        id: low
                        fieldLabel: dialog.t("最低音")
                        from: 0; to: 127; value: 48
                        valueText: String(Math.round(value))
                    }
                    Amount {
                        id: high
                        fieldLabel: dialog.t("最高音")
                        from: 0; to: 127; value: 79
                        valueText: String(Math.round(value))
                    }
                    Amount {
                        id: damping
                        fieldLabel: dialog.t("颤音保留")
                        from: 0; to: 1; value: 0.65; stepSize: 0.01
                        valueText: Math.round(value * 100) + "%"
                    }
                    Amount {
                        id: loudness
                        fieldLabel: dialog.t("响度")
                        from: -24; to: 0; value: -4
                        valueText: Math.round(value) + " dB"
                    }
                    Amount {
                        id: delay
                        fieldLabel: dialog.t("起音延迟")
                        from: 0; to: 80; value: 12
                        valueText: Math.round(value) + " ms"
                    }
                    Amount {
                        id: trim
                        fieldLabel: dialog.t("尾音缩短")
                        from: 0; to: 120; value: 20
                        valueText: Math.round(value) + " ms"
                    }
                }
                Amount {
                    id: ornament
                    fieldLabel: dialog.t("跳过短于此时长的音符")
                    from: 0; to: 250; value: 90
                    valueText: Math.round(value) + " ms"
                }
                UiCheckBox {
                    theme: dialog.theme
                    id: soften
                    checked: true
                    text: dialog.t("降低张力并增加气声")
                }
            }
        }
        Label {
            objectName: "tuningHarmonyPreview"
            Layout.fillWidth: true
            padding: 10
            color: dialog.stats.note_count ? dialog.theme.text : dialog.theme.error
            background: UiG2Rect { fillColor: dialog.theme.bgRaised; radius: VwaTheme.radiusSm }
            text: dialog.stats.note_count
                ? dialog.stats.estimated_key + "    ·    " + dialog.stats.note_count + " " + dialog.t("音符")
                  + "    ·    " + dialog.stats.lowest_pitch + " – " + dialog.stats.highest_pitch
                : dialog.t("请检查音域与乐句选择")
        }
        RowLayout {
            Layout.fillWidth: true
            Item { Layout.fillWidth: true }
            UiButton { theme: dialog.theme; text: dialog.t("取消"); onClicked: dialog.reject() }
            UiButton {
                objectName: "tuningGenerateHarmonyButton"
                theme: dialog.theme
                primary: true
                text: dialog.title
                enabled: !!dialog.stats.note_count
                onClicked: if (dialog.controller.phrases.generateHarmony(dialog.options)) dialog.accept()
            }
        }
    }
}
