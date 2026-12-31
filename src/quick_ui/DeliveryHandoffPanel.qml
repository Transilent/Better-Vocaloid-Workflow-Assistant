import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import QtQuick.Dialogs
import "core"

UiCard {
    required property var page
    objectName: "deliveryHandoffPanel"
    theme: page.theme
    ScrollView {
        anchors.fill: parent
        anchors.margins: 16
        clip: true
        contentWidth: availableWidth
        bottomPadding: page.theme.shellDockOccupiedHeight
        ColumnLayout {
            width: parent.width
            spacing: 12
            DeliveryControls.Heading { text: qsTr("通用剪辑交接包") }
            DeliveryControls.Caption {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: qsTr("AE / 剪映 / 达芬奇 / Premiere · 将主音频和字幕放在同一起点。")
            }
            UiCheckBox {
                theme: page.theme
                enabled: !page.busy
                text: qsTr("包含已对齐的分轨")
                checked: !!page.draft.handoff_include_stems
                onToggled: page.controller.edit("handoff_include_stems", checked)
            }
            UiCheckBox {
                theme: page.theme
                enabled: !page.busy
                text: qsTr("包含封面")
                checked: !!page.draft.handoff_include_cover
                onToggled: page.controller.edit("handoff_include_cover", checked)
            }
            UiDivider { theme: page.theme; Layout.fillWidth: true }
            DeliveryControls.Heading { text: qsTr("文件预览") }
            DeliveryControls.Caption {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: "audio/Master.wav\n"
                    + (page.draft.handoff_include_stems ? "audio/Vocals.wav · Instrumental.wav · Backing.wav\n" : "")
                    + (page.draft.handoff_include_cover && page.draft.pv_effective_still_image ? "artwork/Cover.png\n" : "")
                    + (page.draft.pv_effective_lyrics ? "subtitles/Lyrics.ass · .srt · .lrc · .enhanced.lrc · .vtt\n" : "")
                    + (page.draft.pv_translation_path ? "subtitles/Translation.srt\n" : "")
                    + "markers/Sections.csv · Beats.csv · Lyrics.csv\nREADME.txt · manifest.json · choreography.json"
            }
            Flow {
                Layout.fillWidth: true
                Layout.preferredHeight: implicitHeight
                spacing: 6
                DeliveryControls.Action {
                    objectName: "deliveryExportHandoff"
                    primary: true
                    enabled: !page.busy && !!page.draft.mix_audio_path
                    text: qsTr("生成交接包")
                    onClicked: page.draft.job ? page.controller.exportHandoffPack("") : destination.open()
                }
                DeliveryControls.Action {
                    enabled: !page.busy && !!page.draft.mix_audio_path
                    text: qsTr("另存到…")
                    onClicked: destination.open()
                }
                DeliveryControls.Action {
                    leadingGlyph: "folder"
                    enabled: !!page.draft.last_handoff_path
                    text: qsTr("打开文件夹")
                    onClicked: page.controller.openHandoffFolder()
                }
            }
            DeliveryControls.Caption {
                Layout.fillWidth: true
                text: page.draft.last_handoff_path || ""
                elide: Text.ElideMiddle
                fullPath: text
            }
        }
    }
    FolderDialog {
        id: destination
        onAccepted: page.controller.exportHandoffPack(selectedFolder)
    }
}
