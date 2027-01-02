import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

RowLayout {
    required property Item page
    objectName: "mixdownFooter"

    spacing: 6
    DawControls.Tool {
        objectName: "mixdownPlayPause"
        glyph: page.view.playing ? "pause" : "play"; text: page.t("播放 / 暂停")
        selected: page.view.playing
        helpText: page.withKey("播放 / 暂停", "mix_play", ["Space"])
        Accessible.name: page.view.playing ? page.t("暂停") : page.t("播放")
        enabled: page.view.canPlay
        onClicked: page.controller.togglePlay()
    }
    DawControls.Small {
        font.family: page.theme.monoFont
        font.features: ({"tnum": 1})
        text: page.clock(page.controller.position) + " / " + page.clock(page.view.duration)
    }
    UiSlider {
        id: progress
        objectName: "mixSeek"
        hoverFormatter: ms => page.playTime(ms) + " · " + page.t("回开头") + " (Home)"
        theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 40; compact: true
        wheelStepEnabled: false
        from: 0; to: Math.max(1, page.view.duration)
        value: page.controller.position
        enabled: page.view.canPlay
        Accessible.name: page.t("播放位置")
        onPressedChanged: pressed ? page.controller.beginSeek() : page.controller.commitSeek(value)
        onMoved: if (!pressed) page.controller.commitSeek(value)
    }
    DawControls.Tool {
        objectName: "mixdownLoop"
        glyph: "loop"
        text: page.t("循环选区"); selected: page.view.loop
        enabled: page.view.canPlay
        helpText: page.t("在试听范围内反复播放。")
        onClicked: page.controller.setLoop(!page.view.loop)
    }
    DawControls.Tool {
        glyph: "sliders"; text: page.t("试听范围、总音量与目标响度")
        onClicked: page.monitorControlsLoader.ensure().open()
    }
    DawControls.Tool {
        objectName: "mixdownGlobalCompare"
        leadingGlyph: "headphones"
        text: page.view.selection === "A" ? page.t("对比：正在听原声") : page.t("对比：混音后")
        helpText: page.t("一键切换原声与混音效果，方便对比听感。")
        selected: page.view.selection === "A"
        onClicked: page.controller.toggleStudioBypass()
    }
    DawControls.Tool {
        objectName: "mixdownLoudnessMatch"
        readonly property string matchState: (page.view.loudnessMatch || {}).status || ""
        leadingGlyph: "activity"
        text: matchState === "measuring" ? page.t("正在匹配响度…") : page.t("等音量对比")
        helpText: page.t("对比原声与混音时自动拉齐音量，避免因声音变大产生好听错觉。")
        selected: matchState === "ready" || matchState === "measuring"
        enabled: selected || page.view.canMatchLoudness
        onClicked: page.controller.toggleLoudnessMatch()
    }
    DawControls.Tool {
        objectName: "mixdownAcousticQaBtn"
        visible: !!(page.view.exportMetrics && page.view.exportMetrics.integrated_lufs !== undefined)
        leadingGlyph: "activity"
        text: page.t("声学体检")
        helpText: page.t("查看导出混音的响度、峰值、立体声宽度、四频段能量与较上次导出对比。")
        onClicked: page.acousticQaLoader.ensure().open()
    }
    DawControls.Tool {
        visible: !!page.view.result
        glyph: "folder"; text: page.t("打开混音目录")
        onClicked: page.controller.openOutputFolder()
    }
    DawControls.Tool {
        visible: !!page.view.result
        selected: !!page.view.resultStale
        selectedTint: page.theme.warning
        text: page.t("送入 PV 制作"); trailingGlyph: "arrow_right"
        helpText: page.view.resultStale
            ? page.t("混音参数已改动，将交付上次导出的 WAV（可重新导出更新）。")
            : page.t("送入 PV 制作")
        onClicked: page.controller.openStudioDelivery()
    }
    DawControls.Tool {
        objectName: "mixdownLoudness"
        font.features: ({"tnum": 1})
        text: page.t("音量") + " " + page.valueText(page.reading.integrated_lufs, 1)
            + " LUFS · " + page.t("防爆音峰值") + " " + page.valueText(page.reading.true_peak_dbtp, 1) + " dB"
        selected: page.hot
        selectedTint: page.theme.error
        leadingGlyph: page.hot ? "issues" : ""
        enabled: page.hot && typeof page.reading.true_peak_time_ms === "number"
        helpText: page.t("目标响度") + " " + page.view.targetLufs + " LUFS"
            + (page.hot ? " · " + page.t("点击跳到最高峰值") : "")
        onClicked: page.controller.commitSeek(Math.round(page.reading.true_peak_time_ms))
    }
}
