import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Pane {
    id: panel
    objectName: "tuningLyricBatchDialog"
    required property QtObject controller
    required property QtObject theme
    required property string sourceKey
    signal noteRequested(var note)
    property bool opened: false
    visible: opened
    padding: Math.round(10 * uiScale)
    background: Rectangle { color: panel.theme.bgSurface }
    readonly property real uiScale: theme.scale || 1
    readonly property var review: controller.lyricBatch || ({})
    property var slots: []
    property bool reviewed: false
    property bool showOriginal: false
    property string previewText: ""
    property string previewMode: ""
    property bool awaitingRows: false
    readonly property bool current: reviewed && !awaitingRows && !!review.scopeCurrent
                                    && previewText === words.text && previewMode === splitMode.currentValue

    function label(text) { return controller.text(text) }
    function open() {
        if (!opened) {
            words.text = ""
            slots = []
            reviewed = false
            awaitingRows = false
            showOriginal = false
            previewText = ""
            previewMode = ""
            splitMode.currentIndex = 0
            opened = true
            controller.previewLyricBatch("")
        }
        words.forceActiveFocus()
    }
    function close() {
        if (!opened) return
        opened = false
        awaitingRows = false
        slots = []
        controller.dismissLyricBatch()
    }
    function finishReview() {
        if (awaitingRows && !review.pending) {
            slots = review.rows || []
            awaitingRows = false
        }
    }
    function refresh() {
        previewText = words.text
        previewMode = splitMode.currentValue
        if (!controller.requestLyricBatch(previewText, previewMode)) return
        reviewed = true
        awaitingRows = true
        finishReview()
    }
    onReviewChanged: finishReview()
    onSourceKeyChanged: close()

    contentItem: ColumnLayout {
        spacing: Math.round(6 * panel.uiScale)
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true
                text: panel.label("填词")
                color: panel.theme.text
                font.weight: Font.DemiBold
                font.pixelSize: Math.round(17 * panel.uiScale)
            }
            UiButton {
                objectName: "tuningLyricPanelClose"
                theme: panel.theme
                quiet: true
                text: panel.label("关闭")
                onClicked: panel.close()
            }
        }
        Text {
            Layout.fillWidth: true
            color: panel.theme.muted
            text: String(panel.review.track || "")
            elide: Text.ElideRight
            textFormat: Text.PlainText
        }
        RowLayout {
            Layout.fillWidth: true
            Text {
                objectName: "tuningLyricSlotCount"
                Layout.fillWidth: true
                color: panel.theme.text
                wrapMode: Text.Wrap
                text: panel.review.scopeCurrent && panel.review.noteCount
                    ? panel.label("可填 %1 处 · 延音或换气等保留 %2 处")
                        .replace("%1", panel.review.fillableCount).replace("%2", panel.review.preservedCount)
                    : panel.label("在卷帘框选一句完整音符。")
            }
            UiButton {
                theme: panel.theme
                quiet: true
                visible: !!panel.review.original
                objectName: "tuningLyricOriginalToggle"
                text: panel.label(panel.showOriginal ? "收起原词" : "查看原词")
                onClicked: panel.showOriginal = !panel.showOriginal
            }
        }
        Text {
            Layout.fillWidth: true
            visible: panel.showOriginal && !!panel.review.original && !!panel.review.scopeCurrent
            objectName: "tuningLyricOriginal"
            color: panel.theme.muted
            text: String(panel.review.original || "")
            wrapMode: Text.Wrap
            maximumLineCount: 4
            elide: Text.ElideRight
            textFormat: Text.PlainText
        }
        ScrollView {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.round(68 * panel.uiScale)
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            background: Rectangle {
                color: panel.theme.surface
                border.color: words.activeFocus ? panel.theme.accent : panel.theme.line
                radius: Math.round(5 * panel.uiScale)
            }
            UiTextArea {
                id: words
                theme: panel.theme
                objectName: "tuningLyricBatchText"
                placeholderText: panel.label("粘贴或输入新词，再核对配对。")
                wrapMode: TextEdit.Wrap
                textFormat: TextEdit.PlainText
                selectByMouse: true
                padding: Math.round(7 * panel.uiScale)
                color: panel.theme.text
                background: null
            }
        }
        RowLayout {
            Layout.fillWidth: true
            UiComboBox {
                id: splitMode
                objectName: "tuningLyricBatchMode"
                theme: panel.theme
                fieldLabel: panel.label("歌词切分方式")
                Layout.fillWidth: true
                Layout.minimumWidth: 90
                enabled: !panel.awaitingRows
                model: [
                    { label: panel.label("自动"), value: "auto" },
                    { label: panel.label("中文逐字"), value: "zh" },
                    { label: panel.label("英文字词"), value: "en-words" },
                    { label: panel.label("日语假名（按音拍）"), value: "ja-kana" },
                    { label: panel.label("日语罗马音（按音拍）"), value: "ja-romaji" }
                ]
            }
            UiButton {
                objectName: "tuningLyricBatchPreview"
                theme: panel.theme
                text: panel.label("核对配对")
                enabled: !panel.awaitingRows && words.text.trim().length > 0
                onClicked: panel.refresh()
            }
        }
        Text {
            objectName: "tuningLyricReviewStatus"
            Layout.fillWidth: true
            color: panel.review.reason || (panel.review.extra || []).length ? panel.theme.error : panel.theme.muted
            font.pixelSize: Math.round(12 * panel.uiScale)
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            text: panel.awaitingRows ? panel.label("正在配对歌词…") : panel.review.reason || (
                panel.reviewed && !panel.current ? panel.label("输入已修改，请重新核对配对。")
                : panel.current && (panel.review.extra || []).length
                    ? panel.label("多出的歌词") + " · " + panel.review.extra.join(" ")
                : panel.current && panel.review.blocked
                    ? panel.label("请处理标出的问题，或保留对应音符的原词。")
                : panel.current ? panel.label("拟修改音符") + " · " + String(panel.review.changes || 0)
                : panel.label("只改歌词与必要发音，不改旋律和参数。"))
        }
        ListView {
            id: list
            objectName: "tuningLyricBatchRows"
            Layout.fillWidth: true
            Layout.fillHeight: true
            model: panel.slots
            clip: true
            spacing: Math.round(4 * panel.uiScale)
            enabled: panel.current
            opacity: enabled ? 1 : 0.55
            ScrollBar.vertical: UiScrollBar { theme: panel.theme }
            delegate: Rectangle {
                id: slot
                required property var modelData
                required property int index
                readonly property var currentRow: (panel.review.rows || [])[index] || modelData
                width: Math.max(0, ListView.view.width - Math.round(12 * panel.uiScale))
                height: rowLayout.implicitHeight + Math.round(8 * panel.uiScale)
                radius: Math.round(4 * panel.uiScale)
                color: panel.theme.base
                border.width: 1
                border.color: currentRow.blocked ? panel.theme.error : panel.theme.line
                ColumnLayout {
                    id: rowLayout
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: Math.round(4 * panel.uiScale)
                    spacing: 2
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Math.round(4 * panel.uiScale)
                        UiButton {
                            objectName: "tuningLyricBatchLocate_" + slot.index
                            theme: panel.theme
                            text: Number(slot.modelData.start).toFixed(2) + " s"
                            quiet: true
                            onClicked: panel.noteRequested(slot.modelData)
                        }
                        Text {
                            Layout.maximumWidth: Math.round(67 * panel.uiScale)
                            text: String(slot.modelData.before || "—")
                            color: panel.theme.text
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                        }
                        UiTextField {
                            theme: panel.theme
                            objectName: "tuningLyricBatchSlot_" + slot.index
                            Layout.minimumWidth: 35
                            Layout.fillWidth: true
                            text: String(slot.currentRow.after || "")
                            readOnly: !!slot.currentRow.preserved
                            selectByMouse: true
                            maximumLength: 300
                            Accessible.name: panel.label("替换歌词")
                            onTextEdited: panel.controller.reviseLyricBatch(slot.modelData.id, text)
                        }
                        UiButton {
                            theme: panel.theme
                            text: panel.label("保留")
                            quiet: true
                            visible: !slot.currentRow.preserved
                            enabled: String(slot.currentRow.after) !== String(slot.currentRow.before)
                            onClicked: panel.controller.reviseLyricBatch(slot.modelData.id, slot.modelData.before)
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: text.length > 0
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        color: slot.currentRow.blocked ? panel.theme.error : panel.theme.muted
                        text: [
                            slot.currentRow.reason || "",
                            slot.currentRow.overlap ? panel.label("同轨音符重叠") : "",
                            (slot.currentRow.readings || []).length > 1
                                ? panel.label("多音字") + " · " + slot.currentRow.readings.join(" / ") : ""
                        ].filter(Boolean).join(" · ")
                    }
                }
            }
        }
        UiButton {
            Layout.fillWidth: true
            objectName: "tuningLyricBatchApply"
            theme: panel.theme
            primary: true
            text: panel.label("应用整句")
            enabled: panel.current && !!panel.review.canApply
            onClicked: if (panel.controller.applyLyricBatch()) panel.close()
        }
    }
}
