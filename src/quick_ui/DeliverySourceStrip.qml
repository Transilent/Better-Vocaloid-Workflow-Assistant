import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import VwaTheme
import "core"

ColumnLayout {
    id: sourceStrip
    required property var page
    spacing: 8
    DeliveryControls.Heading { text: qsTr("成品混音音频") }
    UiG2Rect {
        Layout.fillWidth: true
        Layout.preferredHeight: audioSelector.implicitHeight + 18
        fillColor: audioDrop.containsDrag ? page.theme.glassSelected
            : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
        borderWidth: audioDrop.containsDrag ? 1.5 : 1
        borderColor: audioDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
        radius: page.theme.radiusLg
        Rectangle {
            visible: page.theme.glassEnabled
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
            height: 1; color: page.theme.glassSpecular
        }
        DeliveryControls.MediaDrop {
            page: sourceStrip.page
            id: audioDrop
            objectName: "deliveryAudioDrop"
            anchors.fill: parent
            purpose: "mix_audio_path"
        }
        RowLayout {
            id: audioSelector
            anchors.fill: parent; anchors.margins: 9
            UiComboBox {
                objectName: "deliveryMixAudio"
                theme: page.theme
                Layout.fillWidth: true
                model: page.audio
                currentIndex: page.audio.findIndex(row => row.value === page.draft.mix_audio_path)
                displayText: currentIndex < 0 ? qsTr("拖入或选择成品混音") : currentText
                ToolTip.visible: (hovered || visualFocus) && !!ToolTip.text
                ToolTip.delay: 500
                ToolTip.text: page.draft.mix_audio_path || qsTr("可从桌面或产物栏拖入音频。")
                enabled: !page.busy && count > 0
                onActivated: page.controller.pick("mix_audio_path", page.fileUrl(currentValue))
            }
            DeliveryControls.Action {
                glyph: "folder"
                padding: 0
                implicitWidth: 34; implicitHeight: 34
                text: qsTr("选择本地音频…")
                enabled: !page.busy
                onClicked: audioFile.open()
            }
        }
    }

    ColumnLayout {
        Layout.fillWidth: true
        visible: page.handoff || page.pvMode === "jizura" || (page.pvMode === "still" && (!!page.draft.pv_still_subtitles || !!page.draft.pv_clip_enabled))
        spacing: 6
        DeliveryControls.Heading { text: (page.handoff || page.pvMode === "still") && page.draft.pv_clip_enabled
            ? qsTr("MIDI / 歌词来源") : page.pvMode === "jizura" ? qsTr("歌词时间轴来源") : qsTr("字幕歌词来源") }
        RowLayout {
            Layout.fillWidth: true
            spacing: 6
            UiComboBox {
                objectName: page.pvMode === "jizura" ? "deliveryPvLyricsCombo" : "deliveryStillLyricsCombo"
                theme: page.theme
                Layout.fillWidth: true
                model: page.lyricOptions
                currentIndex: page.lyricOptions.findIndex(row => row.value === page.draft.pv_effective_lyrics)
                displayText: currentIndex < 0 ? (page.pvMode === "jizura" ? qsTr("未检测到工程歌词（可手动选择或进工作台粘贴）")
                        : qsTr("未检测到歌词文件（点右侧选择 LRC / SRT 或工程）")) : currentText
                enabled: !page.busy && count > 0
                onActivated: page.controller.pick("pv_lyrics_path", page.fileUrl(currentValue))
            }
            DeliveryControls.Action {
                glyph: "folder"
                padding: 0
                implicitWidth: 34; implicitHeight: 34
                text: qsTr("选择本地歌词或工程…")
                enabled: !page.busy
                onClicked: pvLyricsFile.open()
            }
        }
        UiG2Rect {
            implicitWidth: badge.implicitWidth + 18
            implicitHeight: badge.implicitHeight + 8
            radius: page.theme.radiusSm
            fillColor: page.theme.glassControl
            DeliveryControls.Caption {
                id: badge
                anchors.centerIn: parent
                text: page.draft.pv_timing_level === "word" ? qsTr("逐字")
                    : page.draft.pv_timing_level === "line" ? qsTr("行级")
                    : page.draft.pv_effective_lyrics ? qsTr("自动识别时间轴") : qsTr("未选择歌词")
            }
        }
    }
    VwaFileDialog {
        id: audioFile
        title: qsTr("选择本地音频")
        nameFilters: [qsTr("音频文件 (*.wav *.flac *.mp3 *.m4a *.aac *.ogg)")]
        onChosen: f => page.controller.pick("mix_audio_path", f)
    }
    VwaFileDialog {
        id: pvLyricsFile
        title: qsTr("选择歌词或工程文件")
        nameFilters: [qsTr("歌词与工程 (*.lrc *.srt *.vtt *.ass *.ssa *.csv *.mid *.midi *.svp *.ustx *.ust *.vpr *.vprx *.vsqx *.acep *.ufdata *.ccs *.svip *.svip3 *.ds *.dspx *.tlpx *.tlp *.musicxml *.xml *.mxl)")]
        onChosen: f => page.controller.pick("pv_lyrics_path", f)
    }
}
