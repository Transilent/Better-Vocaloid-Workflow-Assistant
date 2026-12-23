import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

ScrollView {
    id: card
    objectName: "tuningInlineDistillCard"
    required property QtObject controller
    required property QtObject theme
    required property int selectedCount
    signal closeRequested()
    signal saveAndPickRequested()
    clip: true
    contentWidth: availableWidth
    ScrollBar.vertical: UiScrollBar { theme: card.theme }

    readonly property QtObject boardCtrl: controller.styleBoard
    readonly property var board: boardCtrl ? boardCtrl.board : ({})
    readonly property var features: board.features || ({})
    readonly property var library: boardCtrl ? boardCtrl.boardLibrary : []
    property string searchQuery: ""
    property string exportId: ""
    property string exportVersion: ""

    function t(value) { return controller.text(value) }
    function filteredLibrary() {
        const q = searchQuery.trim().toLowerCase()
        if (!q) return library || []
        return (library || []).filter(row =>
            String(row.name || "").toLowerCase().includes(q)
            || (row.tags || []).some(tag => String(tag).toLowerCase().includes(q))
        )
    }

    component Button: UiButton { theme: card.theme; font.pixelSize: 12 }
    component SectionTitle: Label { font.weight: Font.DemiBold; font.pixelSize: 13; color: card.theme.text }
    component Hint: Label { font.pixelSize: 11; color: card.theme.muted; wrapMode: Text.Wrap; textFormat: Text.PlainText }
    component FeelSlider: UiSlider {
        theme: card.theme
        Layout.fillWidth: true
        compact: true
        required property string key
        required property string unit
        property int decimals: 0
        value: Number(card.features[key] ?? 0)
        valueText: (decimals > 0 ? value.toFixed(decimals) : String(Math.round(value))) + (unit ? " " + unit : "")
        onMoved: card.boardCtrl.setBoardFeature(key, value)
    }

    VwaFileDialog {
        id: importStyleDialog
        title: card.t("导入唱腔风格卡 (.vwastyle)")
        nameFilters: [card.t("唱腔风格 (*.vwastyle *.json)"), card.t("所有文件 (*)")]
        onChosen: url => card.boardCtrl.importBoardStyle(url)
    }
    VwaFileDialog {
        id: exportJsonDialog
        title: card.t("导出风格卡 JSON")
        fileMode: FileDialog.SaveFile
        nameFilters: ["JSON (*.json)"]
        onChosen: url => {
            if (card.exportId && card.exportVersion)
                card.boardCtrl.exportBoardJson(card.exportId, card.exportVersion, url)
        }
    }
    VwaFileDialog {
        id: refFileDialog
        title: card.t("导入参考干声或工程")
        nameFilters: [card.t("人声或工程 (*.wav *.flac *.mp3 *.svp *.ustx *.vsqx *.vpr *.acep)"), card.t("所有文件 (*)")]
        onChosen: url => {
            const lower = String(url).toLowerCase()
            if (/\.(wav|flac|mp3|ogg|m4a)$/.test(lower))
                card.boardCtrl.addBoardReference("", url)
            else
                card.boardCtrl.addBoardReference(url, "")
        }
    }

    RowLayout {
        width: card.availableWidth
        spacing: 12

        // 左栏：白盒风格蒸馏与微调 (~62%)
        UiCard {
            theme: card.theme
            Layout.fillWidth: true
            Layout.preferredWidth: 3
            Layout.alignment: Qt.AlignTop
            Layout.margins: 12
            Layout.rightMargin: 0
            implicitHeight: leftCol.implicitHeight + 24
            ColumnLayout {
                id: leftCol
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                anchors.margins: 12
                spacing: 10

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Button {
                        objectName: "tuningCloseInlineDistill"
                        quiet: true
                        leadingGlyph: "arrow_left"
                        text: card.t("返回风格编排")
                        onClicked: card.closeRequested()
                    }
                    SectionTitle {
                        Layout.fillWidth: true
                        text: card.selectedCount > 1
                            ? card.t("白盒风格批量蒸馏") + " (" + card.selectedCount + ")"
                            : card.t("白盒风格蒸馏与微调")
                    }
                    Button {
                        quiet: true
                        leadingGlyph: "plus"
                        text: card.selectedCount > 1
                            ? card.t("重提已选") + " (" + card.selectedCount + ")"
                            : card.t("从当前句提取")
                        enabled: !card.board.busy
                        onClicked: card.controller.phrases.distill()
                    }
                }

                // 状态提示条
                Rectangle {
                    visible: !!card.board.notice || !!card.board.busy
                    Layout.fillWidth: true
                    implicitHeight: noticeRow.implicitHeight + 10
                    radius: 6
                    color: card.board.busy ? Qt.alpha(card.theme.accent, 0.14) : card.theme.bgRaised
                    border.color: card.board.busy ? card.theme.accent : card.theme.line
                    RowLayout {
                        id: noticeRow
                        anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                        anchors.margins: 8
                        spacing: 6
                        UiStatusDot { theme: card.theme; state: card.board.busy ? "running" : "ready" }
                        Hint {
                            Layout.fillWidth: true
                            color: card.theme.text
                            text: String(card.board.notice || card.t("正在提取唱腔特征…"))
                        }
                    }
                }

                // 名称与标签
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    UiTextField {
                        objectName: "inlineDistillName"
                        theme: card.theme
                        Layout.fillWidth: true
                        Layout.preferredWidth: 2
                        placeholderText: card.t("输入风格卡片名称（必填）")
                        text: String(card.board.name || "")
                        onTextEdited: card.boardCtrl.editBoardText("name", text)
                    }
                    UiTextField {
                        theme: card.theme
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        placeholderText: card.t("标签（可选，逗号分隔）")
                        text: String(card.board.tags || "")
                        onTextEdited: card.boardCtrl.editBoardText("tags", text)
                    }
                }

                // 已提取素材来源芯片
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    RowLayout {
                        Layout.fillWidth: true
                        Hint {
                            Layout.fillWidth: true
                            text: (card.board.sources || []).length > 0
                                ? card.t("已提取唱段素材（可在左侧勾选更多乐句后重新提取）")
                                : card.t("在左栏勾选 1 个或多个乐句点击提取，也可导入外部干声或工程作为素材。")
                        }
                        Button {
                            quiet: true
                            leadingGlyph: "folder"
                            text: card.t("导入参考素材")
                            enabled: !card.board.busy
                            onClicked: refFileDialog.openDeferred()
                        }
                    }
                    Flow {
                        visible: (card.board.sources || []).length > 0
                        Layout.fillWidth: true
                        spacing: 6
                        Repeater {
                            model: card.board.sources || []
                            delegate: Rectangle {
                                id: srcChip
                                required property var modelData
                                height: 26
                                width: Math.min(leftCol.width - 12, chipRow.implicitWidth + 14)
                                radius: 13
                                color: card.theme.bgRaised
                                border.color: card.theme.line
                                RowLayout {
                                    id: chipRow
                                    anchors.centerIn: parent
                                    spacing: 6
                                    Label {
                                        text: String(srcChip.modelData.title || "")
                                        color: card.theme.text
                                        font.pixelSize: 11
                                        elide: Text.ElideRight
                                        Layout.maximumWidth: 180
                                    }
                                    UiButton {
                                        theme: card.theme; quiet: true
                                        implicitWidth: 18; implicitHeight: 18
                                        glyph: "close"
                                        onClicked: card.boardCtrl.removeBoardSource(srcChip.modelData.id)
                                    }
                                }
                            }
                        }
                    }
                }

                UiDivider { theme: card.theme; Layout.fillWidth: true }

                // 8 项核心白盒唱腔手感微调（紧凑双栏）
                SectionTitle { text: card.t("微调白盒唱腔手感") }
                GridLayout {
                    Layout.fillWidth: true
                    columns: leftCol.width > 420 ? 2 : 1
                    columnSpacing: 14
                    rowSpacing: 6
                    FeelSlider { key: "onset"; fieldLabel: card.t("起音滑音"); from: -240; to: 240; stepSize: 1; unit: "¢" }
                    FeelSlider { key: "loudness"; fieldLabel: card.t("句尾力度"); from: -12; to: 12; stepSize: 0.5; decimals: 1; unit: "dB" }
                    FeelSlider { key: "connection"; fieldLabel: card.t("连音过渡"); from: 0; to: 25; stepSize: 1; unit: "¢" }
                    FeelSlider { key: "tension"; fieldLabel: card.t("发声紧度 (张力)"); from: -1; to: 1; stepSize: 0.05; decimals: 2; unit: "" }
                    FeelSlider { key: "vibrato"; fieldLabel: card.t("长音颤音"); from: 0; to: 60; stepSize: 1; unit: "¢" }
                    FeelSlider { key: "breathiness"; fieldLabel: card.t("气声轻重"); from: -1; to: 1; stepSize: 0.05; decimals: 2; unit: "" }
                    FeelSlider { key: "release"; fieldLabel: card.t("句尾收束"); from: -240; to: 240; stepSize: 1; unit: "¢" }
                    FeelSlider { key: "voicing"; fieldLabel: card.t("实声强度"); from: -1; to: 1; stepSize: 0.05; decimals: 2; unit: "" }
                }

                // 保存操作行
                Flow {
                    Layout.fillWidth: true
                    spacing: 6
                    Button {
                        objectName: "inlineDistillSaveAndPick"
                        primary: true
                        leadingGlyph: "check"
                        text: card.t("保存并选用此卡")
                        enabled: !card.board.busy && !!String(card.board.name || "").trim()
                        onClicked: {
                            card.saveAndPickRequested()
                            card.boardCtrl.saveBoardStyle(false)
                        }
                    }
                    Button {
                        objectName: "inlineDistillSaveOnly"
                        leadingGlyph: "save"
                        text: card.t("仅保存到风格库")
                        enabled: !card.board.busy && !!String(card.board.name || "").trim()
                        onClicked: card.boardCtrl.saveBoardStyle(false)
                    }
                    Button {
                        quiet: true
                        text: card.t("清空重来")
                        enabled: !card.board.busy
                        onClicked: card.boardCtrl.newBoardStyle()
                    }
                }
            }
        }

        // 右栏：我的白盒风格卡片库管理 (~38%)
        UiCard {
            theme: card.theme
            Layout.fillWidth: true
            Layout.preferredWidth: 2
            Layout.alignment: Qt.AlignTop
            Layout.margins: 12
            Layout.leftMargin: 0
            implicitHeight: rightCol.implicitHeight + 24
            ColumnLayout {
                id: rightCol
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                anchors.margins: 12
                spacing: 8
                RowLayout {
                    Layout.fillWidth: true
                    SectionTitle {
                        Layout.fillWidth: true
                        text: card.t("我的风格卡片库") + " (" + (card.library || []).length + ")"
                    }
                    Button {
                        quiet: true
                        leadingGlyph: "folder"
                        text: card.t("导入")
                        onClicked: importStyleDialog.openDeferred()
                    }
                }
                UiTextField {
                    theme: card.theme
                    Layout.fillWidth: true
                    leadingGlyph: "search"
                    placeholderText: card.t("搜索风格名称或标签…")
                    text: card.searchQuery
                    onTextEdited: card.searchQuery = text
                }
                Hint {
                    visible: card.filteredLibrary().length === 0
                    Layout.fillWidth: true
                    text: card.t("还没有保存自定义风格卡。从左侧蒸馏或导入 .vwastyle 后会显示在这里。")
                }
                ListView {
                    visible: card.filteredLibrary().length > 0
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.min(340, Math.max(120, contentHeight + 6))
                    clip: true
                    spacing: 6
                    model: card.filteredLibrary()
                    ScrollBar.vertical: UiScrollBar { theme: card.theme }
                    delegate: Rectangle {
                        id: libRow
                        required property var modelData
                        width: Math.max(0, ListView.view.width - 6)
                        implicitHeight: libCol.implicitHeight + 12
                        height: implicitHeight
                        radius: 6
                        color: card.theme.bgRaised
                        border.color: card.theme.line
                        RowLayout {
                            id: libCol
                            anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                            anchors.margins: 8
                            spacing: 6
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Label {
                                    Layout.fillWidth: true
                                    text: String(libRow.modelData.name || "")
                                    color: card.theme.text
                                    font.weight: Font.Medium
                                    font.pixelSize: 12
                                    elide: Text.ElideRight
                                }
                                Label {
                                    visible: (libRow.modelData.tags || []).length > 0
                                    Layout.fillWidth: true
                                    text: (libRow.modelData.tags || []).join(" · ")
                                    color: card.theme.muted
                                    font.pixelSize: 10
                                    elide: Text.ElideRight
                                }
                            }
                            UiButton {
                                theme: card.theme; quiet: true
                                implicitHeight: 24; leftPadding: 6; rightPadding: 6; font.pixelSize: 11
                                text: card.t("微调")
                                onClicked: card.boardCtrl.editBoardStyle(libRow.modelData.id, libRow.modelData.version)
                            }
                            UiButton {
                                theme: card.theme; quiet: true
                                implicitWidth: 26; implicitHeight: 24
                                glyph: "copy"
                                helpText: card.t("复制风格卡")
                                onClicked: card.boardCtrl.manageBoardStyle("copy", libRow.modelData.id, libRow.modelData.version)
                            }
                            UiButton {
                                theme: card.theme; quiet: true
                                implicitWidth: 26; implicitHeight: 24
                                glyph: "export_file"
                                helpText: card.t("导出风格卡 JSON")
                                onClicked: {
                                    card.exportId = libRow.modelData.id
                                    card.exportVersion = libRow.modelData.version
                                    exportJsonDialog.openDeferred()
                                }
                            }
                            UiButton {
                                theme: card.theme; quiet: true
                                implicitWidth: 26; implicitHeight: 24
                                glyph: "trash"
                                helpText: card.t("删除风格卡")
                                onClicked: card.boardCtrl.manageBoardStyle("delete", libRow.modelData.id, libRow.modelData.version)
                            }
                        }
                    }
                }
            }
        }
    }
}
