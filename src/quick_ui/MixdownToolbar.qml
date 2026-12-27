import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Rectangle {
    required property Item page

    Layout.fillWidth: true; Layout.preferredHeight: 46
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
        anchors.fill: parent; anchors.leftMargin: 14; anchors.rightMargin: 14; spacing: 10
        Label { text: page.t("混音"); color: page.theme.text; font.pixelSize: 18; font.weight: Font.DemiBold }
        DawControls.Button {
            objectName: "mixdownAddVocal"
            leadingGlyph: "plus"; text: page.t("添加人声轨")
            enabled: !page.view.busy
            onClicked: page.add()
        }
        DawControls.Tool {
            objectName: "mixdownImportSong"
            leadingGlyph: "music_note"; text: page.t("带入当前歌曲分轨")
            enabled: !page.view.busy
            helpText: page.t("从当前歌曲的准备或修音产物带入伴奏与人声分轨。")
            onClicked: page.preparedImportLoader.ensure().showPlan(page.controller.previewPreparedSong())
        }
        DawControls.Button {
            objectName: "mixdownPresetButton"
            leadingGlyph: "layers"
            readonly property string activePreset: String(page.view.presetName || "")
            readonly property bool hasNamedPreset: !!activePreset && activePreset !== "自定义"
            text: hasNamedPreset
                ? page.t("预设：{0}").replace("{0}", page.t(activePreset))
                : page.t("混音预设")
            helpText: hasNamedPreset
                ? page.t("当前预设：{0}（点击切换或保存）").replace("{0}", page.t(activePreset))
                : page.t("一键套用、保存或导入整套混音预设。")
            trailingGlyph: "chevron_down"
            enabled: !page.view.busy
            onClicked: presets.visible ? presets.close() : presets.open()
            UiMenu {
                id: presets
                theme: page.theme; y: parent.height + 4
                closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
                Repeater {
                    model: page.controller.presets.filter(row => row.key !== "custom")
                    delegate: UiMenuItem {
                        required property var modelData
                        text: modelData.name || modelData.label || ""
                        onTriggered: page.controller.applyStudioPreset(modelData.key)
                    }
                }
                UiMenuSeparator {}
                UiMenuItem { text: page.t("保存当前整套混音为新预设…"); onTriggered: page.presetSaveLoader.ensure().open() }
                UiMenuItem { text: page.t("导入混音预设…"); onTriggered: page.presetImport.open() }
                UiMenuItem { text: page.t("打开混音预设目录"); onTriggered: page.controller.openStudioPresetFolder() }
            }
        }
        DawControls.Tool {
            glyph: "undo"
            text: page.t("撤销预设")
            enabled: page.view.canUndoPreset && !page.view.busy
            helpText: page.withKey("恢复到最近一次应用混音预设前的设置。", "mix_undo", ["Ctrl+Z"])
            onClicked: page.controller.undoPreset()
        }
        Item { Layout.fillWidth: true }
        DawControls.Small {
            Layout.maximumWidth: 300
            visible: !!page.view.busy
            text: (page.view.exportProgress || {}).message || page.t(page.view.loading ? "正在准备实时试听…" : "正在处理混音…")
        }
        DawControls.Tool { visible: !!page.view.busy; leadingGlyph: "close"; text: page.t("取消处理"); onClicked: page.controller.cancel() }
        DawControls.Button {
            objectName: "mixdownExportReaperButton"
            text: page.t("导出 REAPER (.rpp)")
            enabled: !!page.view.hasMedia && !page.view.busy
            helpText: page.t("引用原始 WAV 分轨，保留音量、声像和偏移，不包含混音效果。")
            onClicked: page.reaperPicker.open()
        }
        DawControls.Button {
            objectName: "mixdownExport"
            primary: true; leadingGlyph: "export_file"; text: page.t("导出混音 WAV")
            enabled: page.view.canExport
            helpText: page.withKey("导出混音 WAV", "mix_export", ["Ctrl+E"])
            onClicked: page.exportDialog()
        }
    }
}
