import QtQuick
import "core"
import QtQuick.Layouts

UiG2Rect {
    id: card
    objectName: "convertReceiptCard"
    required property QtObject theme
    required property QtObject controller
    required property var receipt
    required property real s

    readonly property var outputs: receipt.outputs || []
    readonly property var warnings: receipt.warnings || []
    readonly property bool originalCopy: receipt.operation === "native_copy"
    readonly property bool allVerified: outputs.length > 0 && outputs.every(o => !!o.verified)

    function vwaTr(text) {
        return quickTranslation ? quickTranslation.text(text) : text
    }

    function formatBytes(n) {
        const val = Number(n || 0)
        if (val < 1024) return val + " B"
        if (val < 1024 * 1024) return (val / 1024).toFixed(1) + " KB"
        return (val / (1024 * 1024)).toFixed(2) + " MB"
    }

    implicitHeight: receiptCol.implicitHeight + Math.round(22 * card.s)
    radius: card.theme.radiusLg
    fillColor: card.theme.raised
    borderWidth: 1
    borderColor: card.allVerified ? card.theme.selectedLine : card.theme.attention

    ColumnLayout {
        id: receiptCol
        anchors.fill: parent
        anchors.margins: Math.round(12 * card.s)
        spacing: Math.round(8 * card.s)

        RowLayout {
            Layout.fillWidth: true
            spacing: Math.round(6 * card.s)
            UiIcon {
                width: Math.round(15 * card.s)
                height: width
                glyph: card.allVerified ? "check" : "info_circle"
                tint: card.allVerified ? card.theme.success : card.theme.attention
            }
            Text {
                objectName: "convertReceiptStatus"
                Layout.fillWidth: true
                text: card.allVerified
                    ? (card.originalCopy ? card.vwaTr("备份完成（与原文件完全一致）") : card.vwaTr("转换完成"))
                    : card.vwaTr("转换完成，请检查生成的文件")
                color: card.theme.text
                font.pixelSize: card.theme.fontBody
                font.weight: Font.DemiBold
                textFormat: Text.PlainText
            }
            UiButton {
                objectName: "convertOpenOutputFolder"
                theme: card.theme
                quiet: true
                leadingGlyph: "folder"
                leadingIconSize: 13
                implicitHeight: Math.round(28 * card.s)
                text: card.vwaTr("打开文件夹")
                onClicked: card.controller.openFolder(card.receipt.outputDir || "")
            }
        }

        // Receipt warnings (verification diffs, DS fallback, optional dict notices)
        UiG2Rect {
            objectName: "convertReceiptWarnings"
            visible: card.warnings.length > 0
            Layout.fillWidth: true
            implicitHeight: receiptWarnCol.implicitHeight + Math.round(14 * card.s)
            radius: card.theme.radiusMd
            fillColor: card.theme.surface
            borderWidth: 1
            borderColor: card.theme.attention

            ColumnLayout {
                id: receiptWarnCol
                anchors.fill: parent
                anchors.margins: Math.round(8 * card.s)
                spacing: Math.round(4 * card.s)
                Repeater {
                    model: card.warnings
                    delegate: Text {
                        required property string modelData
                        Layout.fillWidth: true
                        text: modelData
                        color: card.theme.attention
                        font.pixelSize: card.theme.fontXs
                        wrapMode: Text.Wrap
                        lineHeight: 1.3
                        textFormat: Text.PlainText
                    }
                }
            }
        }

        // Output file rows with one-click handoff
        Repeater {
            model: card.outputs
            delegate: UiG2Rect {
                required property var modelData
                required property int index
                Layout.fillWidth: true
                implicitHeight: outRow.implicitHeight + Math.round(12 * card.s)
                radius: card.theme.radiusMd
                fillColor: card.theme.surface
                borderWidth: 1
                borderColor: card.theme.lineSubtle

                RowLayout {
                    id: outRow
                    anchors.fill: parent
                    anchors.margins: Math.round(8 * card.s)
                    spacing: Math.round(8 * card.s)

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        Text {
                            Layout.fillWidth: true
                            text: modelData.fileName || ""
                            color: card.theme.text
                            font.pixelSize: card.theme.fontSm
                            font.weight: Font.DemiBold
                            elide: Text.ElideMiddle
                            textFormat: Text.PlainText
                        }
                        Text {
                            Layout.fillWidth: true
                            text: modelData.validationLevel === "byte_identity" ? card.formatBytes(modelData.sizeBytes)
                                : modelData.validationLevel === "musicxml_score"
                                ? (card.vwaTr(modelData.unpacked ? "已解包原谱" : "原谱字节一致")
                                   + " · " + card.formatBytes(modelData.sizeBytes))
                                : card.receipt.targetGroup === "lyrics" ? ((modelData.lineCount || 0) + " " + card.vwaTr("行歌词") + " · " + card.formatBytes(modelData.sizeBytes))
                                : (qsTr("源 %1 个音符 · 输出 %2 个音符").arg(modelData.sourceNotes || 0).arg(modelData.outputNotes || 0)
                                    + (modelData.verified ? (" · " + card.vwaTr(modelData.validationLevel === "midi_events"
                                        ? "音符与控制器已完整保留"
                                        : modelData.validationLevel === "ustx_native" ? "工程结构核对无误"
                                        : modelData.validationLevel === "note_count_and_timing" ? "音符与节奏核对无误"
                                        : "音符数量一致")) : (" · " + card.vwaTr("请复核")))
                                    + (modelData.removedPitchWheelEvents > 0
                                        ? (" · " + card.vwaTr("已清除原音高线") + " " + modelData.removedPitchWheelEvents) : "")
                                    + " · " + card.formatBytes(modelData.sizeBytes))
                            color: modelData.verified ? card.theme.success : card.theme.attention
                            font.pixelSize: card.theme.fontXs
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                        }
                    }

                    UiButton {
                        theme: card.theme
                        quiet: true
                        leadingGlyph: "folder"
                        text: card.vwaTr("定位文件")
                        onClicked: card.controller.revealFile(modelData.path || "")
                    }
                    UiButton {
                        objectName: "convertLinkSong_" + index
                        theme: card.theme
                        quiet: true
                        leadingGlyph: "link"
                        implicitHeight: Math.round(28 * card.s)
                        text: card.vwaTr("关联当前歌曲")
                        onClicked: card.controller.linkToCurrentSong(modelData.path || "")
                    }
                    UiButton {
                        objectName: "convertSendToTuning_" + index
                        visible: !!card.receipt.canSendToTuning
                        theme: card.theme
                        quiet: true
                        implicitHeight: Math.round(28 * card.s)
                        text: card.vwaTr("前往校对与快速调教")
                        onClicked: card.controller.sendToTuning(modelData.path || "")
                    }
                    UiButton {
                        objectName: "convertSendToChorus_" + index
                        visible: !!card.receipt.canSendToChorus
                        theme: card.theme
                        quiet: true
                        implicitHeight: Math.round(28 * card.s)
                        text: card.vwaTr("作修音参考谱")
                        onClicked: card.controller.sendToChorusScore(modelData.path || "")
                    }
                }
            }
        }

        // Preserved vs omitted transparent notes
        Text {
            Layout.fillWidth: true
            visible: (card.receipt.preserved || []).length > 0
            text: card.vwaTr("已保留：") + (card.receipt.preserved || []).join("；")
            color: card.theme.text
            font.pixelSize: card.theme.fontXs
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
        }
        Text {
            Layout.fillWidth: true
            visible: (card.receipt.omitted || []).length > 0
            text: card.vwaTr("目标格式不支持（未保留）：") + (card.receipt.omitted || []).join("；")
            color: card.theme.muted
            font.pixelSize: card.theme.fontXs
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
        }
    }
}
