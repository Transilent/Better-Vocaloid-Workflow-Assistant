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
    UiComboBox {
        visible: still
        Layout.fillWidth: true
        theme: page.theme
        model: [{value: "classic", label: qsTr("经典")}, {value: "karaoke", label: qsTr("卡拉 OK")},
                {value: "vertical_jp", label: qsTr("日式竖排")}, {value: "chorus_vertical", label: qsTr("竖屏副歌")},
                {value: "kichiku_bold", label: qsTr("鬼畜大字报")}]
        currentIndex: Math.max(0, model.findIndex(row => row.value === page.draft.pv_template))
        onActivated: page.controller.edit("pv_template", currentValue)
    }
    UiComboBox {
        visible: page.handoff || still
        theme: page.theme
        Layout.fillWidth: true
        fieldLabel: qsTr("字幕样式")
        model: [{value: "line", label: qsTr("行级")}, {value: "karaoke", label: qsTr("逐字")},
                {value: "vertical_jp", label: qsTr("竖排")}, {value: "kichiku_bold", label: qsTr("鬼畜大字报")}]
        currentIndex: Math.max(0, model.findIndex(row => row.value === page.draft.pv_lyric_style))
        onActivated: page.controller.edit("pv_lyric_style", currentValue)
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
        nameFilters: ["LRC / SRT / VTT / ASS / CSV / YRC (*.lrc *.srt *.vtt *.ass *.ssa *.csv *.yrc)"]
        onChosen: f => page.controller.pick("pv_translation_path", f)
    }
}
