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
        anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10
        spacing: 7
        UiSegmentedControl {
            objectName: "chorusLayerTabs"
            theme: page.theme
            labels: [page.t("音高"), page.t("节奏"), page.t("力度")]
            currentIndex: page.currentLayer
            onActivated: index => page.setLayer(index)
        }
        DawControls.Button {
            leadingGlyph: "plus"; trailingGlyph: "chevron_down"
            text: page.t("导入")
            enabled: !page.view.busy
            onClicked: imports.open()
            UiMenu {
                id: imports
                theme: page.theme; y: parent.height + 4
                UiMenuItem { text: page.t("导入人声干声 WAV…"); onTriggered: page.pick("vocal") }
                UiMenuItem { text: page.t("导入备选录音…"); onTriggered: page.pick("take") }
                UiMenuItem { text: page.t("导入伴奏参考…"); onTriggered: page.pick("backing") }
                UiMenuItem { text: page.t("导入参考 MIDI / 虚拟歌手工程…"); onTriggered: page.scorePicker.open() }
                UiMenuItem { text: page.t("从当前歌曲准备产物带入"); onTriggered: page.preparedImportLoader.ensure().showPlan(page.controller.previewPreparedSong()) }
                UiMenuSeparator {}
                UiMenuItem { text: page.t("打开修音工程…"); onTriggered: page.projectOpen.open() }
                UiMenuItem { text: page.t("保存修音工程…"); enabled: page.ready; onTriggered: page.projectSave.open() }
            }
        }
        RowLayout {
            spacing: 2
            DawControls.Button {
                leadingGlyph: "sparkles"
                text: page.t("一键全套处理")
                enabled: page.canProcess && (page.applyTiming || page.applyPitch || page.applyGain)
                onClicked: page.runSuite()
            }
            DawControls.Tool {
                glyph: "chevron_down"; text: page.t("选择处理项目和范围")
                enabled: page.canProcess
                onClicked: scope.visible ? scope.close() : scope.open()
                Popup {
                    id: scope
                    y: parent.height + 4; width: 264; padding: 12
                    focus: true
                    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
                    background: UiCard { theme: page.theme }
                    contentItem: ColumnLayout {
                        spacing: 6
                        UiCheckBox { theme: page.theme; text: page.actions[1]; checked: page.applyTiming; onToggled: page.applyTiming = checked }
                        UiCheckBox { theme: page.theme; text: page.actions[0]; checked: page.applyPitch; onToggled: page.applyPitch = checked }
                        UiCheckBox { theme: page.theme; text: page.actions[2]; checked: page.applyGain; onToggled: page.applyGain = checked }
                        UiDivider { theme: page.theme; Layout.fillWidth: true }
                        UiSegmentedControl {
                            theme: page.theme; Layout.fillWidth: true
                            labels: [page.t("仅当前轨"), page.t("全部人声轨")]
                            currentIndex: page.applyAll ? 1 : 0
                            onActivated: index => page.applyAll = index === 1
                        }
                    }
                }
            }
        }
        Item { Layout.fillWidth: true }
        DawControls.Tool {
            objectName: "chorusOpenExport"
            visible: !!page.view.export
            glyph: "folder"
            text: page.t("打开导出目录")
            onClicked: page.controller.openExport()
        }
        DawControls.Button {
            objectName: "chorusSendMixdown"
            text: page.t("送入混音"); trailingGlyph: "arrow_right"
            enabled: page.studio.enabledVocals > 0 && !page.view.busy
            onClicked: page.controller.sendStudioMix()
        }
        DawControls.Button {
            objectName: "chorusExport"
            leadingGlyph: "export_file"
            text: page.t("导出修后分轨 WAV"); primary: true
            enabled: page.canProcess
            helpText: page.withKey("导出修后分轨 WAV", "chorus_export", ["Ctrl+E"])
            onClicked: page.exportOptions.open()
        }
        DawControls.Tool {
            objectName: "chorusInspectorToggle"
            visible: page.ready
            glyph: "panel_right"
            selected: page.inspectorOpen
            text: selected ? page.t("折叠侧边栏") : page.t("展开侧边栏")
            onClicked: page.inspectorOpen = !page.inspectorOpen
        }
    }
}
