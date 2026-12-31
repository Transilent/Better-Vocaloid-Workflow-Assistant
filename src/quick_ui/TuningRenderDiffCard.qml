import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

ScrollView {
    id: card
    objectName: "tuningRenderDiffCard"
    required property QtObject controller
    required property QtObject theme
    signal closeRequested()
    clip: true
    contentWidth: availableWidth
    ScrollBar.vertical: UiScrollBar { theme: card.theme }

    readonly property QtObject diff: controller.phrases.renderDiff
    readonly property var report: diff ? (diff.report || ({})) : ({})
    readonly property var ranked: diff ? (diff.rankedPhrases || []) : []
    readonly property var summary: report.summary || ({})
    readonly property bool hasReport: (report.phrases || []).length > 0
    property int selectedPhraseNumber: -1

    readonly property var activePhrase: {
        const list = ranked
        if (!list.length) return null
        const hit = list.find(p => p.number === selectedPhraseNumber)
        return hit || list[0]
    }

    function t(value) { return controller.text(value) }
    function fileName(path) { return String(path || "").replace(/\\/g, "/").split("/").pop() }

    component Button: UiButton { theme: card.theme; font.pixelSize: 12 }
    component SectionTitle: Label { font.weight: Font.DemiBold; font.pixelSize: 13; color: card.theme.text }
    component Hint: Label { font.pixelSize: 11; color: card.theme.muted; wrapMode: Text.Wrap; textFormat: Text.PlainText }

    VwaFileDialog {
        id: refAudioPicker
        title: card.t("选择原唱干声音频")
        nameFilters: [card.t("音频文件 (*.wav *.flac *.mp3 *.ogg)"), card.t("所有文件 (*)")]
        onChosen: url => card.diff.setReferenceAudio(url)
    }
    VwaFileDialog {
        id: renAudioPicker
        title: card.t("选择外部编辑器渲染干声")
        nameFilters: [card.t("音频文件 (*.wav *.flac *.mp3 *.ogg)"), card.t("所有文件 (*)")]
        onChosen: url => card.diff.setRenderedAudio(url)
    }
    VwaFileDialog {
        id: exportReportDialog
        title: card.t("导出成品质检报告 JSON")
        fileMode: FileDialog.SaveFile
        nameFilters: ["JSON (*.json)"]
        onChosen: url => card.diff.exportReportJson(url)
    }

    ColumnLayout {
        width: card.availableWidth
        spacing: 10

        // 顶部工具条：返回、双干声选择与质检总分
        UiCard {
            theme: card.theme
            Layout.fillWidth: true
            Layout.margins: 12
            Layout.bottomMargin: 0
            implicitHeight: topCol.implicitHeight + 22
            ColumnLayout {
                id: topCol
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                anchors.margins: 11
                spacing: 8

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Button {
                        objectName: "tuningCloseRenderDiff"
                        quiet: true
                        leadingGlyph: "arrow_left"
                        text: card.t("返回风格与导出")
                        onClicked: {
                            card.diff.stopAudition()
                            card.closeRequested()
                        }
                    }
                    SectionTitle {
                        Layout.fillWidth: true
                        text: card.t("原唱 vs 渲染干声 · 成品质检")
                    }
                    UiBadge {
                        visible: card.hasReport
                        theme: card.theme
                        text: card.t("相似度") + " " + Math.round(Number(card.report.overall_similarity_score || 0)) + "/100"
                    }
                    UiBadge {
                        visible: card.hasReport
                        theme: card.theme
                        text: card.t("偏移") + " " + (Number(card.report.global_offset_ms || 0) >= 0 ? "+" : "")
                            + Math.round(Number(card.report.global_offset_ms || 0)) + " ms"
                    }
                    Button {
                        visible: card.hasReport
                        quiet: true
                        leadingGlyph: "export_file"
                        text: card.t("导出报告 JSON")
                        onClicked: exportReportDialog.openDeferred()
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    UiG2Rect {
                        Layout.fillWidth: true
                        implicitHeight: 34
                        radius: VwaTheme.radiusSm
                        fillColor: card.theme.bgRaised
                        borderWidth: 1
                        borderColor: card.theme.line
                        RowLayout {
                            anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 6; spacing: 6
                            Label {
                                Layout.fillWidth: true
                                color: card.diff.referencePath ? card.theme.text : card.theme.muted
                                font.pixelSize: 12
                                elide: Text.ElideMiddle
                                text: card.diff.referencePath
                                    ? card.t("原唱 A：") + card.fileName(card.diff.referencePath)
                                    : card.t("原唱 A：未绑定原唱干声")
                            }
                            Button {
                                quiet: true
                                text: card.diff.referencePath ? card.t("更换") : card.t("选择原唱")
                                enabled: !card.diff.busy
                                onClicked: refAudioPicker.openDeferred()
                            }
                        }
                    }
                    UiG2Rect {
                        Layout.fillWidth: true
                        implicitHeight: 34
                        radius: VwaTheme.radiusSm
                        fillColor: card.theme.bgRaised
                        borderWidth: 1
                        borderColor: card.theme.line
                        RowLayout {
                            anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 6; spacing: 6
                            Label {
                                Layout.fillWidth: true
                                color: card.diff.renderedPath ? card.theme.text : card.theme.muted
                                font.pixelSize: 12
                                elide: card.diff.renderedPath ? Text.ElideMiddle : Text.ElideRight
                                text: card.diff.renderedPath
                                    ? card.t("渲染 B：") + card.fileName(card.diff.renderedPath)
                                    : card.t("渲染 B：未选择")
                            }
                            Button {
                                objectName: "renderDiffPickRendered"
                                quiet: true
                                text: card.diff.renderedPath ? card.t("更换") : card.t("选择渲染干声")
                                enabled: !card.diff.busy
                                onClicked: renAudioPicker.openDeferred()
                            }
                        }
                    }
                    Button {
                        objectName: "renderDiffRun"
                        primary: true
                        leadingGlyph: "search"
                        text: card.diff.busy ? card.t("质检分析中…") : card.t("开始成品质检")
                        enabled: !card.diff.busy && !!card.diff.referencePath && !!card.diff.renderedPath
                        onClicked: card.diff.runDiff()
                    }
                }

                RowLayout {
                    visible: !!card.diff.notice
                    Layout.fillWidth: true
                    spacing: 6
                    UiStatusDot { theme: card.theme; state: card.diff.busy ? "running" : (card.hasReport ? "ready" : "warning") }
                    Hint {
                        Layout.fillWidth: true
                        color: card.theme.text
                        text: String(card.diff.notice || "")
                    }
                }
            }
        }

        // 未分析引导态
        UiCard {
            visible: !card.hasReport
            theme: card.theme
            Layout.fillWidth: true
            Layout.margins: 12
            Layout.topMargin: 0
            implicitHeight: emptyDiffCol.implicitHeight + 36
            ColumnLayout {
                id: emptyDiffCol
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                anchors.margins: 18
                spacing: 6
                SectionTitle { text: card.t("用客观声学指标找准下一轮精修点") }
                Hint {
                    Layout.fillWidth: true
                    text: card.t("在 SynthV / ACE / OpenUtau / TuneLab 渲染出虚拟歌手干声 WAV 后导入上方「渲染 B」，VWA 会自动完成全局时间对齐与响度匹配，逐句诊断音准、颤音、抢拖拍、响度与气声偏差，并支持响度匹配 A/B 对比试听。")
                }
            }
        }

        // 双栏结果区：左 = 差异乐句列表 + A/B 试听；右 = 逐字诊断与宿主修复建议
        RowLayout {
            visible: card.hasReport
            Layout.fillWidth: true
            Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 12
            spacing: 12

            // 左栏：按严重度排序的乐句列表 (~58%)
            UiCard {
                theme: card.theme
                Layout.fillWidth: true
                Layout.preferredWidth: 3
                Layout.alignment: Qt.AlignTop
                implicitHeight: rankedCol.implicitHeight + 22
                ColumnLayout {
                    id: rankedCol
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.margins: 11
                    spacing: 8
                    RowLayout {
                        Layout.fillWidth: true
                        SectionTitle {
                            Layout.fillWidth: true
                            text: card.t("乐句差异排行（响度已匹配，点击试听 A/B）")
                        }
                        Hint {
                            text: card.t("均差") + " " + Math.round(Number(card.summary.pitch_mae_cents || 0)) + "¢ · "
                                + Math.round(Number(card.summary.timing_mae_ms || 0)) + "ms · "
                                + Number(card.summary.loudness_mae_db || 0).toFixed(1) + "dB"
                        }
                    }
                    ListView {
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.min(360, Math.max(140, contentHeight + 4))
                        clip: true
                        spacing: 6
                        model: card.ranked
                        ScrollBar.vertical: UiScrollBar { theme: card.theme }
                        delegate: UiG2Rect {
                            id: pRow
                            required property var modelData
                            readonly property bool picked: card.activePhrase && card.activePhrase.number === modelData.number
                            width: Math.max(0, ListView.view.width - 6)
                            implicitHeight: pCol.implicitHeight + 14
                            height: implicitHeight
                            radius: VwaTheme.radiusMd
                            fillColor: picked ? Qt.alpha(card.theme.accent, 0.14) : card.theme.bgRaised
                            borderWidth: picked ? 1.5 : 1
                            borderColor: picked ? card.theme.accent : card.theme.line
                            MouseArea {
                                anchors.fill: parent
                                onClicked: {
                                    card.selectedPhraseNumber = pRow.modelData.number
                                    card.controller.phrases.select(pRow.modelData.number, false, false)
                                }
                            }
                            ColumnLayout {
                                id: pCol
                                z: 1
                                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                anchors.margins: 8
                                spacing: 4
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    UiStatusDot {
                                        theme: card.theme
                                        state: pRow.modelData.severity === "high" ? "error"
                                            : pRow.modelData.severity === "medium" ? "warning" : "ready"
                                    }
                                    Label {
                                        text: (pRow.modelData.number + 1) + "  " + String(pRow.modelData.time || "")
                                        color: card.theme.muted
                                        font.family: card.theme.monoFont
                                        font.pixelSize: 11
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: String(pRow.modelData.lyric_display || "")
                                        color: card.theme.text
                                        font.weight: Font.Medium
                                        font.pixelSize: 12
                                        elide: Text.ElideRight
                                    }
                                    Button {
                                        quiet: card.diff.playingKey !== (pRow.modelData.number + ":reference")
                                        selected: card.diff.playingKey === (pRow.modelData.number + ":reference")
                                        implicitHeight: 24; topPadding: 3; bottomPadding: 3; leftPadding: 6; rightPadding: 6; font.pixelSize: 11
                                        text: card.diff.playingKey === (pRow.modelData.number + ":reference")
                                            ? card.t("停 A") : card.t("原唱 A")
                                        onClicked: card.diff.auditionAB(pRow.modelData.number, "reference")
                                    }
                                    Button {
                                        quiet: card.diff.playingKey !== (pRow.modelData.number + ":rendered")
                                        selected: card.diff.playingKey === (pRow.modelData.number + ":rendered")
                                        implicitHeight: 24; topPadding: 3; bottomPadding: 3; leftPadding: 6; rightPadding: 6; font.pixelSize: 11
                                        text: card.diff.playingKey === (pRow.modelData.number + ":rendered")
                                            ? card.t("停 B") : card.t("渲染 B")
                                        onClicked: card.diff.auditionAB(pRow.modelData.number, "rendered")
                                    }
                                }
                                Label {
                                    visible: !!pRow.modelData.score_lyrics && pRow.modelData.score_lyrics !== pRow.modelData.lyric_display
                                    Layout.fillWidth: true
                                    text: String(pRow.modelData.score_lyrics || "")
                                    color: card.theme.muted
                                    font.pixelSize: 10
                                    elide: Text.ElideRight
                                }
                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    Repeater {
                                        model: pRow.modelData.issues || []
                                        delegate: UiBadge {
                                            required property var modelData
                                            theme: card.theme
                                            text: String(modelData.summary_zh || "")
                                        }
                                    }
                                    Hint {
                                        visible: (pRow.modelData.issues || []).length === 0
                                        text: card.t("本句音准、节奏与响度贴合良好。")
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // 右栏：选中乐句逐字明细与可执行修复建议 (~42%)
            UiCard {
                theme: card.theme
                Layout.fillWidth: true
                Layout.preferredWidth: 2
                Layout.alignment: Qt.AlignTop
                implicitHeight: detailCol.implicitHeight + 22
                ColumnLayout {
                    id: detailCol
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.margins: 11
                    spacing: 8
                    SectionTitle {
                        text: card.activePhrase
                            ? card.t("逐字诊断与修复建议") + " · #" + (card.activePhrase.number + 1)
                            : card.t("逐字诊断与修复建议")
                    }
                    Hint {
                        visible: !card.activePhrase || (card.activePhrase.suggestions || []).length === 0
                        Layout.fillWidth: true
                        text: card.t("当前乐句未发现明显声学偏差，无需额外精修。")
                    }
                    Repeater {
                        model: card.activePhrase ? (card.activePhrase.suggestions || []) : []
                        delegate: UiG2Rect {
                            id: sugRow
                            required property var modelData
                            Layout.fillWidth: true
                            implicitHeight: sugCol.implicitHeight + 12
                            radius: VwaTheme.radiusSm
                            fillColor: card.theme.bgRaised
                            borderWidth: 1
                            borderColor: card.theme.line
                            RowLayout {
                                id: sugCol
                                anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                                anchors.margins: 8
                                spacing: 6
                                UiStatusDot {
                                    theme: card.theme
                                    state: sugRow.modelData.host_supported ? "ready" : "warning"
                                }
                                Hint {
                                    Layout.fillWidth: true
                                    color: card.theme.text
                                    text: String(sugRow.modelData.action_zh || "")
                                }
                            }
                        }
                    }
                    UiDivider {
                        visible: card.activePhrase && (card.activePhrase.note_diffs || []).length > 0
                        theme: card.theme; Layout.fillWidth: true
                    }
                    Hint {
                        visible: card.activePhrase && (card.activePhrase.note_diffs || []).length > 0
                        text: card.t("逐音符偏差（音准 ¢ / 响度 dB）")
                    }
                    Flow {
                        visible: card.activePhrase && (card.activePhrase.note_diffs || []).length > 0
                        Layout.fillWidth: true
                        spacing: 6
                        Repeater {
                            model: card.activePhrase ? (card.activePhrase.note_diffs || []) : []
                            delegate: UiG2Rect {
                                id: nChip
                                required property var modelData
                                height: 26
                                width: nRow.implicitWidth + 12
                                radius: VwaTheme.radiusSm
                                fillColor: nChip.modelData.flag ? Qt.alpha(card.theme.warning, 0.16) : card.theme.bgRaised
                                borderWidth: 1
                                borderColor: nChip.modelData.flag ? card.theme.warning : card.theme.line
                                RowLayout {
                                    id: nRow
                                    anchors.centerIn: parent
                                    spacing: 4
                                    Label {
                                        text: String(nChip.modelData.lyric || "♪")
                                        color: card.theme.text
                                        font.weight: Font.Medium
                                        font.pixelSize: 11
                                    }
                                    Label {
                                        text: (Number(nChip.modelData.pitch_diff_cents || 0) >= 0 ? "+" : "")
                                            + Math.round(Number(nChip.modelData.pitch_diff_cents || 0)) + "¢"
                                        color: Math.abs(Number(nChip.modelData.pitch_diff_cents || 0)) >= 35
                                            ? card.theme.warning : card.theme.muted
                                        font.family: card.theme.monoFont
                                        font.pixelSize: 10
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
