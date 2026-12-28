import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import VwaTheme
import "core"

Item {
    id: board
    objectName: "tuningStyleReferences"
    required property QtObject theme
    required property QtObject controller
    readonly property var dataView: controller.board
    property var pendingScores: []
    property var pendingAudios: []
    property var pendingAudioRanges: ({})
    property var pendingPairAnchors: ({})
    readonly property var pendingPairs: {
        const scores = pendingScores || []
        const audios = pendingAudios || []
        const stemOf = u => {
            const name = String(u || "").replace(/\\/g, "/").split("/").pop() || ""
            return name.replace(/\.[^.]+$/, "").toLowerCase()
        }
        const byStem = {}
        for (const a of audios) byStem[stemOf(a)] = a
        const usedAudios = new Set()
        const rows = scores.map((s, idx) => {
            const st = stemOf(s)
            const matched = byStem[st] || ""
            if (matched) usedAudios.add(matched)
            return { project: s, audio: matched, mode: matched ? "paired" : "score", index: idx }
        })
        const unmatchedAudios = audios.filter(a => !usedAudios.has(a))
        // Pair remaining audios with unpaired scores if both exist; otherwise keep standalone dry vocals!
        let ui = 0
        for (let i = 0; i < rows.length && ui < unmatchedAudios.length; ++i) {
            if (!rows[i].audio) {
                rows[i].audio = unmatchedAudios[ui++]
                rows[i].mode = "paired"
            }
        }
        while (ui < unmatchedAudios.length) {
            rows.push({ project: "", audio: unmatchedAudios[ui++], mode: "audio", index: rows.length })
        }
        return rows
    }
    function fileNameOf(u) {
        const raw = decodeURIComponent(String(u || "").replace(/^file:\/+/, "").replace(/\\/g, "/"))
        return raw.split("/").pop() || ""
    }
    function addPendingFiles(urls) {
        const nextScores = (pendingScores || []).slice()
        const nextAudios = (pendingAudios || []).slice()
        for (const raw of (urls || [])) {
            const s = String(raw || "")
            const low = s.toLowerCase()
            if (/\.(svp|ustx|vpr|vprx|vsqx|acep)$/.test(low)) {
                if (!nextScores.includes(s)) nextScores.push(s)
            } else if (/\.(wav|mp3|flac|m4a|ogg|aac)$/.test(low)) {
                if (!nextAudios.includes(s)) nextAudios.push(s)
            }
        }
        pendingScores = nextScores
        pendingAudios = nextAudios
    }
    function removePendingRow(pair) {
        if (!pair) return
        if (pair.mode === "paired") setPendingAnchor(pairKey(pair), null)
        if (pair.project)
            pendingScores = (pendingScores || []).filter(s => s !== pair.project)
        if (pair.audio) {
            pendingAudios = (pendingAudios || []).filter(a => a !== pair.audio)
            setPendingRange(pair.audio, null)
        }
    }
    function setPendingRange(audio, range) {
        const ranges = Object.assign({}, pendingAudioRanges)
        if (range) ranges[audio] = range
        else delete ranges[audio]
        pendingAudioRanges = ranges
    }
    function pairKey(row) { return row.project + "|" + row.audio }
    function setPendingAnchor(key, anchor) {
        const anchors = Object.assign({}, pendingPairAnchors)
        if (anchor) anchors[key] = anchor
        else delete anchors[key]
        pendingPairAnchors = anchors
    }
    function referenceBatch() {
        return pendingPairs.map(row => {
            const anchor = pendingPairAnchors[pairKey(row)]
            return {project: row.project || "", audio: row.audio || "",
                    audioRange: row.mode === "audio" ? pendingAudioRanges[row.audio] || null : null,
                    audioZero: row.mode === "paired" && anchor ? anchor[0] - anchor[1] : null}
        })
    }
    function clearPendingRefs() {
        pendingScores = []
        pendingAudios = []
        pendingAudioRanges = ({})
        pendingPairAnchors = ({})
    }
    function t(value) { return quickTranslation.text(value) }
    component Action: UiButton { theme: board.theme; font.pixelSize: 13 }
    component Field: UiTextField { theme: board.theme }
    component Hint: Label {
        color: board.theme.muted; font.pixelSize: 12
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }

    function open() { referenceImportDialog.open() }
    function refine(entry) {
        const source = entry.reference
        clipRange.audio = source.audio
        clipRange.anchorKey = ""
        clipRange.sourceId = entry.id
        clipRange.autoSpan = source.autoSpan
        rangeStart.text = source.span[0].toFixed(2)
        rangeEnd.text = source.span[1].toFixed(2)
        clipRange.open()
    }

    UiInspectorDrawer {
        id: referenceImportDialog
        objectName: "styleReferenceImportDialog"
        preferredWidth: 540
        theme: board.theme
        title: clipRange.opened && clipRange.sourceId ? board.t("选段与试听") : board.t("批量添加参考工程与干声")
        onClosed: { clipRange.opened = false; clipRange.sourceId = "" }
        contentItem: ColumnLayout {
            spacing: 10
            ColumnLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                visible: !clipRange.opened
                spacing: 10
                Hint {
                    Layout.fillWidth: true
                    text: board.t("支持单独导入人声干声（WAV / MP3 / FLAC / M4A）、单独导入已调音工程（SVP / USTX / VPR / VSQX / ACEP），或同时导入同名工程与干声进行精确配对。")
                }
                UiDropZone {
                    theme: board.theme
                    Layout.fillWidth: true
                    Layout.preferredHeight: 48
                    dragActive: refDrop.containsDrag
                    DropArea {
                        id: refDrop
                        anchors.fill: parent
                        enabled: !VwaTheme.hasActiveModal
                        onDropped: event => { if (event.hasUrls) board.addPendingFiles(event.urls) }
                    }
                    RowLayout {
                        anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10; spacing: 8
                        Action {
                            objectName: "stylePickAudios"
                            leadingGlyph: "folder"
                            text: board.t("批量选干声音频…")
                            onClicked: referenceAudio.open()
                        }
                        Action {
                            objectName: "stylePickScores"
                            leadingGlyph: "folder"
                            text: board.t("批量选工程…")
                            onClicked: referenceScore.open()
                        }
                        Item { Layout.fillWidth: true }
                        Action {
                            quiet: true; glyph: "trash"
                            visible: board.pendingScores.length > 0 || board.pendingAudios.length > 0
                            text: board.t("清空列表")
                            onClicked: board.clearPendingRefs()
                        }
                    }
                }
                ScrollView {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 76
                    clip: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        width: parent.width
                        spacing: 4
                        Hint {
                            Layout.fillWidth: true; Layout.margins: 8
                            visible: !board.pendingPairs.length
                            text: board.t("尚未选择参考素材。点击上方按钮选择干声音频或虚拟歌手工程，或直接拖入此处。")
                        }
                        Repeater {
                            model: board.pendingPairs.length
                            delegate: RowLayout {
                                required property int index
                                readonly property var pair: board.pendingPairs[index] || ({})
                                Layout.fillWidth: true; spacing: 6
                                Label {
                                    Layout.fillWidth: true
                                    text: pair.project ? board.fileNameOf(pair.project) : board.fileNameOf(pair.audio)
                                    color: board.theme.text; font.pixelSize: 12; elide: Text.ElideRight; textFormat: Text.PlainText
                                }
                                Label {
                                    Layout.preferredWidth: 126
                                    readonly property var span: board.pendingAudioRanges[pair.audio]
                                    text: pair.mode === "paired"
                                        ? (board.pendingPairAnchors[board.pairKey(pair)] ? board.t("手动对齐") : "+ " + board.fileNameOf(pair.audio))
                                        : (pair.mode === "audio" ? (span ? span[0] + "–" + span[1] + " s" : board.t("纯干声自动分析"))
                                                                : board.t("仅提取工程参数"))
                                    color: (pair.mode === "paired" || pair.mode === "audio") ? board.theme.accent : board.theme.muted
                                    font.pixelSize: 12; elide: Text.ElideRight; textFormat: Text.PlainText
                                }
                                Action {
                                    objectName: "styleAudioRange_" + index
                                    visible: pair.mode === "audio" || pair.mode === "paired"
                                    quiet: true
                                    text: board.t(pair.mode === "paired" ? "对齐位置" : "选段与试听")
                                    onClicked: {
                                        clipRange.audio = pair.audio
                                        clipRange.sourceId = ""
                                        clipRange.anchorKey = pair.mode === "paired" ? board.pairKey(pair) : ""
                                        const span = clipRange.anchorKey ? board.pendingPairAnchors[clipRange.anchorKey]
                                                                        : board.pendingAudioRanges[pair.audio]
                                        rangeStart.text = span ? String(span[0]) : "0"
                                        rangeEnd.text = span ? String(span[1]) : ""
                                        clipRange.open()
                                    }
                                }
                                Action {
                                    quiet: true; leadingGlyph: "close"; text: ""
                                    Accessible.name: board.t("移除")
                                    onClicked: board.removePendingRow(pair)
                                }
                            }
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true; spacing: 6
                    Hint {
                        Layout.fillWidth: true
                        text: board.pendingPairs.length
                            ? board.t("待提取：{0} 份参考").replace("{0}", board.pendingPairs.length)
                            : ""
                    }
                    Action {
                        text: board.t("取消")
                        onClicked: referenceImportDialog.close()
                    }
                    Action {
                        objectName: "styleConfirmBatchImport"
                        primary: true
                        enabled: board.pendingPairs.length > 0 && !board.dataView.busy
                        text: board.t("开始批量提取")
                        onClicked: {
                            const batch = board.referenceBatch()
                            board.clearPendingRefs()
                            referenceImportDialog.close()
                            board.controller.addBoardReferences(batch)
                        }
                    }
                }
            }
            ColumnLayout {
                id: clipRange
                objectName: "styleAudioRangeDialog"
                Layout.fillWidth: true
                Layout.fillHeight: true
                property bool opened: false
                visible: opened
                function open() {
                    opened = true
                    if (!referenceImportDialog.visible) referenceImportDialog.open()
                }
                function close() {
                    if (sourceId) referenceImportDialog.close()
                    else opened = false
                }
                property string audio: ""
                property string anchorKey: ""
                property string sourceId: ""
                property var autoSpan: []
                readonly property real startTime: Number(rangeStart.text)
                readonly property real endTime: Number(rangeEnd.text)
                readonly property bool validRange: rangeStart.acceptableInput && rangeEnd.acceptableInput
                                                   && (!!anchorKey || (endTime - startTime >= .24 && endTime - startTime <= 120))
                spacing: 8
                UiText {
                    theme: board.theme
                    visible: !clipRange.sourceId
                    role: "section"
                    text: clipRange.anchorKey ? board.t("手动对齐") : board.t("选段与试听")
                }
                Hint { Layout.fillWidth: true; text: board.fileNameOf(clipRange.audio) }
                RowLayout {
                    Layout.fillWidth: true
                    Field {
                        id: rangeStart
                        objectName: "styleAudioRangeStart"
                        Layout.fillWidth: true
                        placeholderText: clipRange.anchorKey ? board.t("工程位置（秒）") : board.t("起始秒数")
                        validator: DoubleValidator { bottom: 0; decimals: 2; notation: DoubleValidator.StandardNotation; locale: "C" }
                    }
                    Field {
                        id: rangeEnd
                        objectName: "styleAudioRangeEnd"
                        Layout.fillWidth: true
                        placeholderText: clipRange.anchorKey ? board.t("音频位置（秒）") : board.t("结束秒数")
                        validator: DoubleValidator { bottom: 0; decimals: 2; notation: DoubleValidator.StandardNotation; locale: "C" }
                    }
                }
                Hint {
                    Layout.fillWidth: true
                    text: board.dataView.notice || (clipRange.anchorKey
                          ? board.t("填写同一个音节在工程和参考音频里的位置。")
                          : board.t("片段长度需为 0.24 至 120 秒。试听将在系统播放器中打开。"))
                }
                Item { Layout.fillHeight: true }
                RowLayout {
                    Layout.fillWidth: true
                    Action {
                        quiet: true; text: clipRange.anchorKey ? board.t("恢复自动对齐") : board.t("恢复自动选段")
                        enabled: !board.dataView.busy
                        onClicked: {
                            if (clipRange.sourceId)
                                board.controller.refinePreparedSource(clipRange.sourceId, clipRange.autoSpan[0], clipRange.autoSpan[1])
                            else if (clipRange.anchorKey) board.setPendingAnchor(clipRange.anchorKey, null)
                            else board.setPendingRange(clipRange.audio, null)
                            clipRange.close()
                        }
                    }
                    Item { Layout.fillWidth: true }
                    Action { quiet: true; text: board.t("取消"); onClicked: clipRange.close() }
                    Action {
                        objectName: "styleAuditionAudioSpan"
                        text: board.t("试听片段")
                        visible: !clipRange.anchorKey
                        enabled: clipRange.validRange && !board.dataView.busy
                        onClicked: board.controller.auditionReferenceSpan(clipRange.audio, clipRange.startTime, clipRange.endTime)
                    }
                    Action {
                        objectName: "styleConfirmAudioSpan"
                        primary: true; text: clipRange.anchorKey ? board.t("使用此对齐位置") : board.t("使用此区间")
                        enabled: clipRange.validRange && !board.dataView.busy
                        onClicked: {
                            const values = [clipRange.startTime, clipRange.endTime]
                            if (clipRange.sourceId)
                                board.controller.refinePreparedSource(clipRange.sourceId, values[0], values[1])
                            else if (clipRange.anchorKey) board.setPendingAnchor(clipRange.anchorKey, values)
                            else board.setPendingRange(clipRange.audio, values)
                            clipRange.close()
                        }
                    }
                }
            }
        }
    }

    VwaFileDialog {
        id: referenceScore
        title: board.t("批量选择参考虚拟歌手工程")
        fileMode: FileDialog.OpenFiles
        nameFilters: [board.t("虚拟歌手工程") + " (*.svp *.ustx *.vpr *.vprx *.vsqx *.acep)"]
        onChosenFiles: files => board.addPendingFiles(files)
    }
    VwaFileDialog {
        id: referenceAudio
        title: board.t("批量选择参考人声干声音频")
        fileMode: FileDialog.OpenFiles
        nameFilters: [board.t("音频文件") + " (*.wav *.mp3 *.flac *.m4a *.ogg *.aac)"]
        onChosenFiles: files => board.addPendingFiles(files)
    }
}
