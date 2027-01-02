import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Rectangle {
    required property Item page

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
        anchors.fill: parent
        anchors.leftMargin: 12; anchors.rightMargin: 12
        spacing: 8
        UiSegmentedControl {
            objectName: "tuningTabs"
            visible: page.hasProject
            theme: page.theme
            labels: [page.t("核对与灌词"), page.t("风格与导出"), page.t("成品质检")]
            currentIndex: page.workspaceTab
            onActivated: index => { if (page.arrangement) page.arrangement.distillOpen = false; page.workspaceTab = index }
        }
        Label {
            visible: !page.hasProject
            text: page.distilling ? page.t("风格与导出") : page.t("校对与快速调教")
            color: page.theme.text
            font.weight: Font.DemiBold
            font.pixelSize: 14
        }
        DawControls.Button {
            objectName: "tuningOpenProject"
            visible: page.hasProject
            Layout.preferredWidth: Math.min(implicitWidth, page.width > 960 ? 180 : 115)
            leadingGlyph: "file"; trailingGlyph: "chevron_down"
            text: page.fileName(page.view.source)
            helpText: page.view.source || page.withKey("打开虚拟歌手工程", "tuning_open", ["Ctrl+O"])
            onClicked: projects.open()
            UiMenu {
                id: projects
                theme: page.theme
                y: parent.height + 4
                Repeater {
                    model: page.projectFiles
                    delegate: UiMenuItem {
                        required property var modelData
                        text: modelData.name
                        onTriggered: page.controller.chooseProject(modelData.url)
                    }
                }
                UiMenuItem { text: page.t("打开本地工程文件…"); onTriggered: page.projectPicker.open() }
            }
        }
        UiComboBox {
            objectName: "tuningTrackSelector"
            visible: page.hasProject
            theme: page.theme; Layout.fillWidth: true; Layout.maximumWidth: 170
            textRole: "name"; valueRole: "id"; model: page.tracks
            currentIndex: model.findIndex(row => row.id === page.view.activeTrack)
            onActivated: i => page.controller.focusTrack(valueAt(i))
        }
        DawControls.Tool { visible: page.hasProject; glyph: "undo"; action: page.undoAction }
        DawControls.Tool { visible: page.hasProject; glyph: "redo"; action: page.redoAction }
        Item { Layout.fillWidth: true }
        DawControls.Tool {
            visible: !page.hasProject && !page.distilling
            leadingGlyph: "palette"
            text: page.t("风格卡片库")
            onClicked: page.openLibrary()
        }
        DawControls.Button {
            visible: !page.hasProject
            primary: true
            leadingGlyph: "file"
            text: page.t("打开虚拟歌手工程…")
            onClicked: page.projectPicker.open()
        }
        DawControls.Tool {
            objectName: "tuningAutoSaveStatus"
            visible: page.hasProject && page.width > 1120
            enabled: !!page.view.canSaveDraftRevision
            leadingGlyph: "save"
            text: page.editStatus.draftDirty
                ? page.t("未保存草稿")
                : (page.editStatus.draftSavedAt
                    ? page.t("已自动保存 · {0}").replace("{0}", page.editStatus.draftSavedAt)
                    : page.t("自动保存已开启"))
            helpText: page.t("修改会自动保存草稿；点击可立即手动保存。")
            onClicked: page.controller.saveDraftRevision()
        }
        DawControls.Tool {
            visible: page.hasProject
            enabled: page.hasProject && !page.view.busy
            leadingGlyph: "external"
            text: page.width > 930 ? page.t("外部编辑器打开") : ""
            helpText: page.t("外部编辑器打开")
            onClicked: hosts.open()
            UiMenu {
                id: hosts
                theme: page.theme; y: parent.height
                UiMenuItem { text: "SynthV"; onTriggered: page.directory.handoff("svp") }
                UiMenuItem { text: "ACE Studio"; onTriggered: page.directory.handoff("acep") }
                UiMenuItem { text: "OpenUtau"; onTriggered: page.directory.handoff("ustx") }
                UiMenuItem { text: "TuneLab"; onTriggered: page.directory.handoff("tlpx") }
                UiMenuItem { text: page.t("打开导出目录"); onTriggered: page.directory.handoff("folder") }
            }
        }
        DawControls.Button {
            objectName: "tuningSave"
            visible: page.hasProject && !page.reviewOpen
            enabled: page.hasProject && !page.view.busy
            leadingGlyph: "save"
            text: page.t("保存")
            helpText: page.withKey("保存当前工程（自动备份原文件）", "tuning_save", ["Ctrl+S"])
            onClicked: page.controller.saveStudioProjectInPlace()
        }
        DawControls.Button {
            objectName: "tuningExport"
            visible: page.hasProject && !page.reviewOpen
            enabled: page.hasProject && !page.view.busy
            primary: true; leadingGlyph: "export_file"
            text: page.t("导出工程")
            helpText: page.withKey("导出虚拟歌手工程", "tuning_export", ["Ctrl+E"])
            onClicked: page.exportProject()
        }
        DawControls.Tool {
            objectName: "tuningInspectorToggle"
            visible: page.hasProject && !page.workspaceTab && !page.lyrics.opened
            glyph: "panel_right"
            selected: page.inspectorOpen
            text: selected ? page.t("折叠侧边栏") : page.t("展开侧边栏")
            onClicked: page.inspectorOpen = !page.inspectorOpen
        }
    }
    UiDivider { theme: page.theme; anchors.bottom: parent.bottom; anchors.left: parent.left; anchors.right: parent.right }
}
