import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

UiDialog {
    id: library
    objectName: "settingsPresetLibrary"
    required property QtObject controller
    readonly property var view: controller.presetLibrary
    readonly property var types: ["", "preparation", "style_recipe", "mixdown"]
    property int filterIndex: 0
    property bool onlyFavorites: false
    property var target: ({})
    width: Math.min(752, parent.width - 48)
    height: Math.min(660, parent.height - 64)
    property string confirmation: ""
    readonly property var preview: view.import_preview || ({})
    title: confirmation === "remove" ? t("移除这个预设？")
        : confirmation === "restore" ? t("恢复上次预设列表？")
        : confirmation === "import" ? t("导入前核对") : t("全局预设库")
    secondaryText: confirmation ? t("取消") : ""
    primaryText: confirmation === "import" ? t(preview.copy_required ? "另存为新预设" : "确认导入")
        : confirmation === "remove" ? t("移除") : confirmation === "restore" ? t("恢复上次列表") : ""
    primaryEnabled: !view.busy && (confirmation !== "import" || preview.importable !== false)
    function cancelConfirmation() {
        if (confirmation === "import") controller.cancelPresetImport()
        confirmation = ""
    }
    onClosed: cancelConfirmation()
    onSecondaryTriggered: cancelConfirmation()
    onPrimaryTriggered: {
        if (confirmation === "remove") controller.removePreset(target.id, target.version)
        else if (confirmation === "restore") controller.recoverPresetLibrary()
        else if (confirmation === "import" && !controller.importPreset(!!preview.copy_required)) return
        confirmation = ""
    }
    onAboutToShow: controller.refreshPresetLibrary()

    function t(label) { return controller.text(label) }
    function typeName(kind) {
        const labels = {preparation:"准备方案", style_recipe:"唱腔风格", mixdown:"混音预设", tuning:"虚拟歌手调音", voicebank_calibration:"声库设置"}
        return t(labels[kind] || "未分类")
    }
    function formatName(row) { return row.alias || row.name || "" }

    contentItem: ColumnLayout {
        id: body
        spacing: 10
        RowLayout {
            id: filtering
            visible: !library.confirmation
            Layout.fillWidth: true
            UiSegmentedControl {
                theme: library.theme
                Layout.fillWidth: true
                labels: ["全部", "准备方案", "唱腔风格", "混音预设"].map(library.t)
                currentIndex: library.filterIndex
                onActivated: index => library.filterIndex = index
            }
            UiButton {
                theme: library.theme; quiet: true
                selected: library.onlyFavorites
                text: library.t("只看收藏")
                onClicked: library.onlyFavorites = !library.onlyFavorites
            }
        }
        ListView {
            id: entries
            visible: !library.confirmation
            objectName: "settingsPresetEntries"
            readonly property int rowHeight: 50
            readonly property real room: body.height - filtering.implicitHeight - actionBar.implicitHeight
                - (status.visible ? status.implicitHeight + body.spacing : 0) - 3 * body.spacing
            Layout.fillWidth: true
            Layout.preferredHeight: Math.max(rowHeight, Math.floor((room + spacing) / (rowHeight + spacing))
                                             * (rowHeight + spacing) - spacing)
            clip: true
            spacing: 3
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: UiScrollBar { theme: library.theme }
            model: (library.view.entries || []).filter(row =>
                (!library.types[library.filterIndex] || row.type === library.types[library.filterIndex])
                && (!library.onlyFavorites || row.favorite))
            delegate: UiSettingRow {
                id: entry
                required property var modelData
                readonly property bool builtin: modelData.id.startsWith("builtin.")
                width: ListView.view.width - 10
                height: entries.rowHeight
                theme: library.theme
                title: library.formatName(modelData)
                explainTruncation: true
                detail: library.typeName(modelData.type) + " · " + (builtin ? library.t("内置") : modelData.version)
                action: RowLayout {
                    UiButton {
                        theme: library.theme; quiet: true
                        visible: !entry.builtin
                        enabled: !library.view.busy
                        text: library.t(entry.modelData.favorite ? "取消收藏" : "收藏")
                        onClicked: library.controller.setPresetFavorite(entry.modelData.id, entry.modelData.version,
                                                                       !entry.modelData.favorite)
                    }
                    UiButton {
                        theme: library.theme; quiet: true
                        enabled: !library.view.busy
                        text: library.t("导出文件")
                        onClicked: { library.target = entry.modelData; exportPicker.open() }
                    }
                    UiButton {
                        theme: library.theme; quiet: true
                        visible: !entry.builtin
                        enabled: !library.view.busy
                        text: library.t("移除")
                        onClicked: { library.target = entry.modelData; library.confirmation = "remove" }
                    }
                }
            }
            UiEmptyState {
                anchors.centerIn: parent
                visible: !entries.count && !library.view.busy
                width: Math.min(320, parent.width)
                theme: library.theme
                title: library.t("这里还没有预设")
                detail: library.t("可以切换分类，或从本机导入文件。")
            }
        }
        UiText {
            theme: library.theme
            visible: !!library.confirmation
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: library.confirmation === "remove" ? library.formatName(library.target) + "\n" + library.t("可通过恢复上次列表找回。")
                : library.confirmation === "restore" ? library.t("最近一次列表改动将被撤回。")
                : [library.preview.name, library.typeName(library.preview.type), library.preview.version].filter(Boolean).join(" · ")
        }
        UiText {
            theme: library.theme
            visible: library.confirmation === "import"
            Layout.fillWidth: true
            tone: "muted"
            text: library.preview.comparison || ""
            wrapMode: Text.Wrap
        }
        Item { Layout.fillHeight: true }
        Label {
            id: status
            Layout.fillWidth: true
            visible: !!text
            color: library.view.error ? library.theme.warning : library.theme.muted
            text: library.confirmation === "import" && library.view.error ? library.view.error
                : library.view.error ? library.t("没有完成这项操作。请检查预设文件或存储目录后再试。")
                : library.view.busy ? library.t("正在读取或保存预设…") : ""
            wrapMode: Text.Wrap
        }
        RowLayout {
            id: actionBar
            visible: !library.confirmation
            Layout.fillWidth: true
            UiButton {
                theme: library.theme
                text: library.t("恢复上次列表")
                enabled: library.view.loaded && !library.view.busy
                onClicked: library.confirmation = "restore"
            }
            Item { Layout.fillWidth: true }
            UiButton {
                theme: library.theme
                text: library.t("导入预设文件…")
                enabled: !library.view.busy
                onClicked: importPicker.openDeferred()
            }
            UiButton { theme: library.theme; primary: true; text: library.t("完成"); onClicked: library.close() }
        }
    }

    VwaFileDialog {
        id: importPicker
        title: library.t("选择预设文件")
        nameFilters: [library.t("预设文件") + " (*.vwapreset *.vwastyle *.json)"]
        onChosen: f => {
            if (library.controller.previewPresetImport(f)) library.confirmation = "import"
        }
    }
    VwaFileDialog {
        id: exportPicker
        title: library.t("保存预设文件")
        fileMode: FileDialog.SaveFile
        defaultSuffix: library.target.type === "style_recipe" ? "vwastyle" : "vwapreset"
        captureContext: () => ({id: library.target.id, version: library.target.version})
        onChosen: f => library.controller.exportPreset(chosenContext.id, chosenContext.version, f)
    }
}
