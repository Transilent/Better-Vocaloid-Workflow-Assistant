import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import QtQuick.Dialogs
import "core"

ColumnLayout {
    required property var page
    readonly property bool still: !page.handoff && page.pvMode === "still"
    enabled: !page.busy
    spacing: 6
    DeliveryControls.Heading { visible: still; text: qsTr("视频模板") }
    UiSegmentedControl {
        visible: still
        Layout.fillWidth: true
        theme: page.theme
        readonly property var choices: ["classic", "karaoke", "vertical_jp", "chorus_vertical"]
        labels: [qsTr("经典"), qsTr("卡拉 OK"), qsTr("日式竖排"), qsTr("竖屏副歌")]
        currentIndex: Math.max(0, choices.indexOf(page.draft.pv_template))
        onActivated: idx => page.controller.edit("pv_template", choices[idx])
    }
    UiSegmentedControl {
        visible: page.handoff || still
        theme: page.theme
        Layout.fillWidth: true
        readonly property var choices: ["line", "karaoke", "vertical_jp"]
        labels: [qsTr("行级"), qsTr("逐字"), qsTr("竖排")]
        currentIndex: Math.max(0, choices.indexOf(page.draft.pv_lyric_style))
        onActivated: idx => page.controller.edit("pv_lyric_style", choices[idx])
    }
    UiSegmentedControl {
        visible: still
        Layout.fillWidth: true
        theme: page.theme
        readonly property var choices: ["none", "waveform", "spectrum"]
        labels: [qsTr("无"), qsTr("波形"), qsTr("频谱")]
        currentIndex: Math.max(0, choices.indexOf(page.draft.pv_audio_visual))
        onActivated: idx => page.controller.edit("pv_audio_visual", choices[idx])
    }
    RowLayout {
        Layout.fillWidth: true
        DeliveryControls.Action {
            leadingGlyph: "folder"
            text: qsTr("选择译文字幕")
            onClicked: translation.open()
        }
        DeliveryControls.Caption {
            Layout.fillWidth: true
            text: page.fileName(page.draft.pv_translation_path)
            fullPath: page.draft.pv_translation_path || ""
            elide: Text.ElideMiddle
        }
        DeliveryControls.Action {
            visible: !!page.draft.pv_translation_path
            text: qsTr("清除")
            onClicked: page.controller.edit("pv_translation_path", "")
        }
    }
    VwaFileDialog {
        id: translation
        title: qsTr("选择译文字幕")
        nameFilters: ["LRC / SRT / VTT / CSV / YRC (*.lrc *.srt *.vtt *.csv *.yrc)"]
        onChosen: f => page.controller.pick("pv_translation_path", f)
    }
}
