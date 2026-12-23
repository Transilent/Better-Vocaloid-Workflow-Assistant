import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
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
    property var versions: []
    Connections {
        target: panel.controller.phrases
        function onSongsFound(rows) { if (panel.opened) panel.versions = rows }
        function onLyricsFound(text) {
            if (!panel.opened) return
            panel.controller.clearSelection()
            words.text = text
            autoPreviewTimer.restart()
        }
    }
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
    property bool previewRepeat: false
    property bool previewSplitByChar: true
    property string previewKind: "replace"
    property string previewOverflow: "truncate"
    property string previewTail: "keep"
    property bool awaitingRows: false
    readonly property bool isCompare: batchKind.currentValue === "compare"
    readonly property bool effectiveSplitByChar: splitMode.currentValue !== "space"
    readonly property bool current: reviewed && !awaitingRows && !!review.scopeCurrent
                                    && previewText === words.text
                                    && previewMode === splitMode.currentValue
                                    && previewRepeat === repeatBox.checked
                                    && previewSplitByChar === effectiveSplitByChar
                                    && previewKind === batchKind.currentValue
                                    && previewOverflow === overflowMode.currentValue
                                    && previewTail === tailMode.currentValue

    function label(text) { return controller.text(text) }
    function needsAsyncJapanese(text, mode, splitByChar) {
        if (mode === "ja-kana" || mode === "ja-romaji") return true
        if (!splitByChar || mode !== "auto") return false
        return /[\u3041-\u30ff\uff66-\uff9f]/.test(text)
    }
    function scopeSummary() {
        if (!review.scopeCurrent || !review.noteCount)
            return label("当前轨道没有可填词的音符。")
        var mode = String(review.scopeMode || "selected")
        var prefix = mode === "track" ? label("整轨")
            : mode === "from_note" ? label("从当前音符起")
            : label("当前选区")
        return prefix + " · " + label("可填 %1 处 · 延音或换气等保留 %2 处")
            .replace("%1", review.fillableCount).replace("%2", review.preservedCount)
    }
    function open() {
        if (!opened) {
            words.text = ""
            versions = []
            slots = []
            reviewed = false
            awaitingRows = false
            showOriginal = false
            previewText = ""
            previewMode = "auto"
            previewRepeat = false
            previewSplitByChar = true
            previewKind = "replace"
            previewOverflow = "truncate"
            previewTail = "keep"
            repeatBox.checked = false
            splitMode.currentIndex = 0
            batchKind.currentIndex = 0
            overflowMode.currentIndex = 0
            tailMode.currentIndex = 0
            opened = true
            controller.previewLyricBatch("", "auto", false, true, "replace", "truncate", "keep")
        }
        words.forceActiveFocus()
    }
    function close() {
        if (!opened) return
        autoPreviewTimer.stop()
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
    function syncPreview(forceAsync) {
        autoPreviewTimer.stop()
        if (!opened) return
        previewText = words.text
        previewMode = splitMode.currentValue
        previewRepeat = repeatBox.checked
        previewSplitByChar = effectiveSplitByChar
        previewKind = batchKind.currentValue
        previewOverflow = overflowMode.currentValue
        previewTail = tailMode.currentValue
        if (previewText.trim().length === 0) {
            reviewed = false
            awaitingRows = false
            slots = []
            controller.previewLyricBatch("", previewMode, previewRepeat, previewSplitByChar, previewKind, previewOverflow, previewTail)
            return
        }
        if (forceAsync || (!isCompare && needsAsyncJapanese(previewText, previewMode, previewSplitByChar))) {
            if (!controller.requestLyricBatch(previewText, previewMode, previewRepeat, previewSplitByChar, previewKind, previewOverflow, previewTail)) return
            reviewed = true
            awaitingRows = true
            finishReview()
        } else {
            var res = controller.previewLyricBatch(previewText, previewMode, previewRepeat, previewSplitByChar, previewKind, previewOverflow, previewTail)
            slots = (res && res.rows) ? res.rows : []
            reviewed = true
            awaitingRows = false
        }
    }
    function refresh() { syncPreview(false) }
    function applyNow() {
        if (!panel.current && words.text.trim().length > 0 && !needsAsyncJapanese(words.text, splitMode.currentValue, effectiveSplitByChar)) {
            syncPreview(false)
        }
        if (panel.current && panel.review.canApply && panel.controller.applyLyricBatch()) {
            panel.close()
        }
    }

    Timer {
        id: autoPreviewTimer
        interval: 140
        repeat: false
        onTriggered: panel.syncPreview(false)
    }

    onReviewChanged: finishReview()
    onSourceKeyChanged: close()

    VwaFileDialog {
        id: exportCsvDialog
        title: panel.label("导出歌词对照表 CSV")
        fileMode: FileDialog.SaveFile
        nameFilters: ["CSV (*.csv)"]
        onChosen: f => panel.controller.exportLyricBatchCsv(f)
    }

    contentItem: ColumnLayout {
        spacing: Math.round(6 * panel.uiScale)
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true
                text: panel.label("填入歌词")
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
                text: panel.scopeSummary()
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
        RowLayout {
            Layout.fillWidth: true
            UiTextField {
                id: songQuery
                theme: panel.theme
                Layout.fillWidth: true
                placeholderText: panel.label("网易云歌名、ID 或链接")
                onAccepted: panel.controller.phrases.lookupLyrics(text)
            }
            UiButton {
                theme: panel.theme
                enabled: !!songQuery.text.trim() && !panel.controller.view.busy
                text: panel.label("查歌词")
                onClicked: panel.controller.phrases.lookupLyrics(songQuery.text)
            }
        }
        UiComboBox {
            Layout.fillWidth: true
            visible: panel.versions.length > 0
            theme: panel.theme
            model: panel.versions.map(r => ({id:r.id, label:r.title + " · " + r.artists + " · " + r.album}))
            textRole: "label"; valueRole: "id"
            currentIndex: -1
            displayText: currentText || panel.label("选择版本并替换整轨歌词")
            onActivated: i => panel.controller.phrases.lookupLyrics(valueAt(i))
        }
        ScrollView {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.round(88 * panel.uiScale)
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
                placeholderText: panel.label("直接粘贴整段歌词（默认自动切分；也可在下方改为按空格、转拼音或日语假名）")
                wrapMode: TextEdit.Wrap
                textFormat: TextEdit.PlainText
                selectByMouse: true
                padding: Math.round(7 * panel.uiScale)
                color: panel.theme.text
                background: null
                onTextChanged: if (panel.opened) autoPreviewTimer.restart()
                Keys.onPressed: function(event) {
                    if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter)
                            && (event.modifiers & Qt.ControlModifier)) {
                        panel.applyNow()
                        event.accepted = true
                    }
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Math.round(8 * panel.uiScale)
            UiComboBox {
                id: batchKind
                objectName: "tuningLyricBatchKind"
                theme: panel.theme
                fieldLabel: panel.label("用途")
                Layout.fillWidth: true
                enabled: !panel.awaitingRows
                onActivated: if (panel.opened) autoPreviewTimer.restart()
                model: [
                    { label: panel.label("原位填词（灌词 / 翻填）"), value: "replace" },
                    { label: panel.label("对照原词（逐字查错）"), value: "compare" }
                ]
            }
            UiButton {
                objectName: "tuningLyricBatchExportCsv"
                theme: panel.theme
                quiet: true
                text: panel.label("导出 CSV…")
                enabled: panel.current && panel.slots.length > 0
                onClicked: exportCsvDialog.openDeferred()
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Math.round(8 * panel.uiScale)
            UiComboBox {
                id: splitMode
                objectName: "tuningLyricBatchMode"
                theme: panel.theme
                fieldLabel: panel.label("歌词切分方式")
                Layout.fillWidth: true
                Layout.minimumWidth: 110
                enabled: !panel.awaitingRows
                onActivated: if (panel.opened) autoPreviewTimer.restart()
                model: [
                    { label: panel.label("自动切分（推荐）"), value: "auto" },
                    { label: panel.label("按空格隔开"), value: "space" },
                    { label: panel.label("中文逐字"), value: "zh" },
                    { label: panel.label("中文转拼音（V家适用）"), value: "zh-pinyin" },
                    { label: panel.label("英文单词"), value: "en-words" },
                    { label: panel.label("日语假名（按音拍）"), value: "ja-kana" },
                    { label: panel.label("日语罗马音（按音拍）"), value: "ja-romaji" }
                ]
            }
            UiCheckBox {
                id: repeatBox
                objectName: "tuningLyricBatchRepeat"
                theme: panel.theme
                visible: !panel.isCompare
                text: panel.label("循环填充")
                checked: false
                enabled: !panel.awaitingRows
                onToggled: if (panel.opened) autoPreviewTimer.restart()
            }
            UiButton {
                objectName: "tuningLyricBatchPreview"
                theme: panel.theme
                quiet: true
                text: panel.label(panel.isCompare ? "开始对照" : "核对配对")
                enabled: !panel.awaitingRows && words.text.trim().length > 0
                onClicked: panel.refresh()
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Math.round(8 * panel.uiScale)
            visible: !panel.isCompare && !repeatBox.checked
            UiComboBox {
                id: overflowMode
                objectName: "tuningLyricBatchOverflow"
                theme: panel.theme
                fieldLabel: panel.label("多出字处理")
                Layout.fillWidth: true
                enabled: !panel.awaitingRows
                onActivated: if (panel.opened) autoPreviewTimer.restart()
                model: [
                    { label: panel.label("超出忽略"), value: "truncate" },
                    { label: panel.label("落到后续延音位"), value: "extend" }
                ]
            }
            UiComboBox {
                id: tailMode
                objectName: "tuningLyricBatchTail"
                theme: panel.theme
                fieldLabel: panel.label("剩余槽处理")
                Layout.fillWidth: true
                enabled: !panel.awaitingRows
                onActivated: if (panel.opened) autoPreviewTimer.restart()
                model: [
                    { label: panel.label("保留原歌词"), value: "keep" },
                    { label: panel.label("清空为 -"), value: "blank" }
                ]
            }
        }
        Text {
            objectName: "tuningLyricReviewStatus"
            Layout.fillWidth: true
            color: (panel.review.reason || (panel.current && panel.review.blocked)) ? panel.theme.error : panel.theme.muted
            font.pixelSize: Math.round(12 * panel.uiScale)
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            text: panel.awaitingRows ? panel.label("正在配对歌词…") : panel.review.reason || (
                panel.reviewed && !panel.current ? panel.label("输入已修改，正在更新预览…")
                : panel.current && panel.review.blocked
                    ? panel.label("有音符存在手工发音保护，请修改或点击保留。")
                : panel.current && panel.isCompare && panel.review.compareStats && panel.review.compareStats.reference_chars > 0
                    ? panel.label("一致率 %1% · 一致 %2 · 错字 %3 · 丢字 %4 · 多字 %5")
                        .replace("%1", (Number(panel.review.compareStats.match_rate || 0) * 100).toFixed(1))
                        .replace("%2", String(panel.review.compareStats.matched || 0))
                        .replace("%3", String(panel.review.compareStats.wrong || 0))
                        .replace("%4", String(panel.review.compareStats.missing || 0))
                        .replace("%5", String(panel.review.compareStats.extra || 0))
                : panel.current && (panel.review.extraCount || 0) > 0
                    ? panel.label("拟修改 %1 处 · 末尾 %2 词超出范围将自动忽略")
                        .replace("%1", String(panel.review.changes || 0))
                        .replace("%2", String(panel.review.extraCount || 0))
                : panel.current
                    ? panel.label("拟修改音符") + " · " + String(panel.review.changes || 0)
                      + (panel.review.rowsTruncated ? " · " + panel.label("仅预览前 200 处") : "")
                : panel.label("只改歌词与必要发音，不改旋律和参数；Ctrl+Enter 一键填入。"))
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
                        Text {
                            visible: !!slot.currentRow.statusLabel
                            text: panel.label(String(slot.currentRow.statusLabel || ""))
                            font.pixelSize: Math.round(11 * panel.uiScale)
                            color: slot.currentRow.status === "wrong" ? panel.theme.error
                                 : slot.currentRow.status === "missing" || slot.currentRow.status === "extra" ? panel.theme.warning
                                 : panel.theme.muted
                            textFormat: Text.PlainText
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
            text: panel.label(panel.isCompare ? "只修正错字" : "确定填入")
            enabled: panel.current && !!panel.review.canApply
            onClicked: panel.applyNow()
        }
    }
}
