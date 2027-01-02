import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

ColumnLayout {
    required property QtObject theme
    spacing: 10
    id: library
    objectName: "settingsPresetLibrary"
    required property QtObject controller
    readonly property var view: controller.presetLibrary
    readonly property var types: ["", "preparation", "style_recipe", "mixdown"]
    property int filterIndex: 0
    property bool onlyFavorites: false
    property var target: ({})
    property string confirmation: ""
    property bool renaming: false
    property var renameTarget: ({})
    property bool inspectOpen: false
    property string inspectKey: ""
    property string inspectTitle: ""
    property var cachedEntries: []
    property string cachedEntriesKey: ""
    function syncEntries() {
        const rows = library.view.entries || []
        const key = rows.map(r => (r.id || "") + "|" + (r.version || "") + "|" + (r.alias || "") + "|" + (r.favorite ? "1" : "0")).join("\n")
        if (key !== cachedEntriesKey) {
            cachedEntriesKey = key
            cachedEntries = rows
        }
    }
    onViewChanged: syncEntries()
    readonly property var preview: view.import_preview || ({})
    readonly property string primaryText: confirmation === "import" ? t(preview.copy_required ? "另存为新预设" : "确认导入")
        : confirmation === "remove" ? t("移除") : confirmation === "restore" ? t("恢复上次列表") : ""
    readonly property bool primaryEnabled: !view.busy && (confirmation !== "import" || preview.importable !== false)
    function cancelConfirmation() {
        if (confirmation === "import") controller.cancelPresetImport()
        confirmation = ""
    }
    function confirm() {
        if (confirmation === "remove") controller.removePreset(target.id, target.version)
        else if (confirmation === "restore") controller.recoverPresetLibrary()
        else if (confirmation === "import" && !controller.importPreset(!!preview.copy_required)) return
        confirmation = ""
    }
    function startRename(row) {
        renameTarget = row
        renaming = true
        renameField.text = formatName(row)
        Qt.callLater(() => { renameField.forceActiveFocus(); renameField.selectAll() })
    }
    function cancelRename() {
        renaming = false
        renameTarget = ({})
    }
    function submitRename() {
        if (!renaming || !renameTarget.id) return
        if (controller.renamePreset(renameTarget.id, renameTarget.version, renameField.text)) {
            renaming = false
            renameTarget = ({})
        }
    }
    function openInspect(row) {
        const key = row.id + "|" + row.version
        if (inspectOpen && inspectKey === key) {
            inspectOpen = false
            return
        }
        inspectKey = key
        inspectTitle = formatName(row) + " · " + (row.id.startsWith("builtin.") ? t("内置") : row.version)
        inspectOpen = true
        controller.inspectPreset(row.id, row.version)
    }
    function copyNameFor(row) {
        const base = formatName(row) || row.id || ""
        return base ? (base + " " + t("副本")) : t("副本")
    }
    Component.onCompleted: {
        syncEntries()
        if (visible && !view.loaded && !view.busy) controller.refreshPresetLibrary()
    }
    onVisibleChanged: {
        if (visible) {
            syncEntries()
            if (!view.busy) controller.refreshPresetLibrary()
        } else {
            cancelConfirmation()
            cancelRename()
            inspectOpen = false
        }
    }
    function t(label) { return controller.text(label) }
    function typeName(kind) {
        const labels = {preparation:"准备方案", style_recipe:"唱腔风格", mixdown:"混音预设", tuning:"虚拟歌手调音", voicebank_calibration:"声库设置"}
        return t(labels[kind] || "未分类")
    }
    function formatName(row) { return row.alias || row.name || "" }

    UiText {
        theme: library.theme
        Layout.fillWidth: true
        font.bold: true
        text: confirmation === "remove" ? t("移除这个预设？")
            : confirmation === "restore" ? t("恢复上次预设列表？")
            : confirmation === "import" ? t("导入前核对") : t("全局预设库")
    }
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
    UiG2Rect {
        id: renamePanel
        objectName: "presetRenamePanel"
        visible: library.renaming && !library.confirmation
        Layout.fillWidth: true
        implicitHeight: renameLayout.implicitHeight + 20
        radius: library.theme.radiusLg
        fillColor: library.theme.glassEnabled ? library.theme.glassControl : library.theme.bgRaised
        borderWidth: 1
        borderColor: library.theme.accent
        ColumnLayout {
            id: renameLayout
            anchors.fill: parent
            anchors.margins: 10
            spacing: 6
            UiText {
                theme: library.theme
                Layout.fillWidth: true
                role: "caption"
                font.weight: Font.DemiBold
                text: library.t("重命名预设") + (library.renameTarget.id ? (" · " + library.formatName(library.renameTarget)) : "")
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 6
                UiTextField {
                    id: renameField
                    objectName: "presetRenameField"
                    theme: library.theme
                    Layout.fillWidth: true
                    placeholderText: library.t("输入新名称（留空恢复默认名）")
                    enabled: !library.view.busy
                    onAccepted: library.submitRename()
                    Keys.onEscapePressed: library.cancelRename()
                }
                UiButton {
                    objectName: "presetRenameConfirmBtn"
                    theme: library.theme
                    primary: true
                    enabled: !library.view.busy
                    text: library.t("保存")
                    onClicked: library.submitRename()
                }
                UiButton {
                    objectName: "presetRenameCancelBtn"
                    theme: library.theme
                    quiet: true
                    text: library.t("取消")
                    onClicked: library.cancelRename()
                }
            }
        }
    }
    ListView {
        id: entries
        visible: !library.confirmation
        objectName: "settingsPresetEntries"
        readonly property int rowHeight: 54
        Layout.fillWidth: true
        Layout.preferredHeight: Math.max(4, Math.min(count, 8)) * (rowHeight + spacing) - spacing
        clip: true
        spacing: 4
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: UiScrollBar { theme: library.theme }
        model: library.cachedEntries.filter(row =>
            (!library.types[library.filterIndex] || row.type === library.types[library.filterIndex])
            && (!library.onlyFavorites || row.favorite))
        delegate: Item {
            id: entry
            required property var modelData
            readonly property bool builtin: modelData.id.startsWith("builtin.")
            readonly property string entryKey: modelData.id + "|" + modelData.version
            readonly property bool inspected: library.inspectOpen && library.inspectKey === entry.entryKey
            width: ListView.view.width - 10
            height: entries.rowHeight
            Rectangle {
                anchors.fill: parent
                radius: library.theme.radiusMd
                color: entry.inspected
                    ? (library.theme.glassEnabled ? library.theme.glassSelected : library.theme.selected)
                    : "transparent"
                border.width: entry.inspected ? 1 : 0
                border.color: library.theme.accent
            }
            UiDivider {
                theme: library.theme
                anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
            }
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 12
                anchors.rightMargin: 8
                spacing: 6
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 100
                    spacing: 2
                    Text {
                        Layout.fillWidth: true
                        text: library.formatName(entry.modelData)
                        textFormat: Text.PlainText
                        font.family: library.theme.uiFont
                        font.pixelSize: library.theme.fontBody
                        font.weight: Font.Medium
                        color: library.theme.text
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        text: library.typeName(entry.modelData.type) + " · " + (entry.builtin ? library.t("内置") : entry.modelData.version)
                        textFormat: Text.PlainText
                        font.family: library.theme.uiFont
                        font.pixelSize: library.theme.fontSm
                        color: library.theme.muted
                        elide: Text.ElideRight
                    }
                }
                RowLayout {
                    spacing: 4
                    UiButton {
                        objectName: "presetInspectBtn"
                        theme: library.theme; quiet: true
                        selected: entry.inspected
                        enabled: !library.view.inspect_busy
                        text: library.t("查看")
                        onClicked: library.openInspect(entry.modelData)
                    }
                    UiButton {
                        objectName: "presetCopyBtn"
                        theme: library.theme; quiet: true
                        enabled: !library.view.busy
                        text: library.t("复制")
                        onClicked: library.controller.copyPreset(entry.modelData.id, entry.modelData.version,
                                                                 library.copyNameFor(entry.modelData))
                    }
                    UiButton {
                        objectName: "presetRenameBtn"
                        theme: library.theme; quiet: true
                        visible: !entry.builtin
                        enabled: !library.view.busy
                        text: library.t("重命名")
                        onClicked: library.startRename(entry.modelData)
                    }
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
                        text: library.t("导出")
                        helpText: library.t("导出文件")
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
        }
        UiEmptyState {
            anchors.centerIn: parent
            visible: !entries.count && !library.view.busy
            width: Math.min(320, parent.width)
            theme: library.theme
            glyph: "palette"
            title: library.t("这里还没有预设")
            detail: library.t("可以切换分类，或从本机导入文件。")
        }
    }
    UiG2Rect {
        id: inspectPanel
        objectName: "presetInspectPanel"
        visible: library.inspectOpen && !library.confirmation
        Layout.fillWidth: true
        implicitHeight: inspectLayout.implicitHeight + 20
        radius: library.theme.radiusLg
        fillColor: library.theme.glassEnabled ? library.theme.glassControl : library.theme.bgRaised
        borderWidth: 1
        borderColor: library.theme.glassBorder
        ColumnLayout {
            id: inspectLayout
            anchors.fill: parent
            anchors.margins: 10
            spacing: 6
            RowLayout {
                Layout.fillWidth: true
                UiText {
                    theme: library.theme
                    Layout.fillWidth: true
                    font.weight: Font.DemiBold
                    text: library.t("预设详情") + (library.inspectTitle ? (" · " + library.inspectTitle) : "")
                    elide: Text.ElideRight
                }
                UiButton {
                    objectName: "presetInspectCloseBtn"
                    theme: library.theme
                    quiet: true
                    text: library.t("收起")
                    onClicked: library.inspectOpen = false
                }
            }
            UiText {
                theme: library.theme
                visible: !!library.view.inspect_busy || !!library.view.inspect_error
                Layout.fillWidth: true
                role: "caption"
                tone: library.view.inspect_error ? "warning" : "muted"
                wrapMode: Text.Wrap
                text: library.view.inspect_busy ? library.t("正在读取预设内容…") : (library.view.inspect_error || "")
            }
            ScrollView {
                Layout.fillWidth: true
                Layout.preferredHeight: 160
                clip: true
                visible: !library.view.inspect_busy && !!library.view.inspect_text
                UiTextArea {
                    objectName: "presetInspectText"
                    theme: library.theme
                    readOnly: true
                    selectByMouse: true
                    wrapMode: TextEdit.WrapAnywhere
                    font.family: library.theme.monoFont
                    font.pixelSize: library.theme.fontSm
                    color: library.theme.text
                    text: library.view.inspect_text || ""
                }
            }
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
    Label {
        id: status
        Layout.fillWidth: true
        visible: !!text
        color: library.view.error ? library.theme.warning : library.theme.muted
        text: library.confirmation === "import" && library.view.error ? library.view.error
            : library.view.error ? library.t("没有完成这项操作。请检查预设文件或存储目录后再试。")
            : library.view.busy ? library.t("正在读取或保存预设…") : (library.view.message || "")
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
    }
    RowLayout {
        visible: !!library.confirmation
        Layout.alignment: Qt.AlignRight
        UiButton { theme: library.theme; text: library.t("取消"); onClicked: library.cancelConfirmation() }
        UiButton {
            theme: library.theme
            primary: true
            text: library.primaryText
            enabled: library.primaryEnabled
            onClicked: library.confirm()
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
