import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

RowLayout {
    required property Item page
    objectName: "chorusTransport"

    spacing: 6
    DawControls.Tool {
        objectName: "chorusPlay"
        glyph: page.view.playing ? "pause" : "play"
        selected: page.view.playing
        action: page.playAction
        helpText: page.withKey("播放 / 暂停", "chorus_play", ["Space"])
        Accessible.name: page.view.playing ? page.t("暂停") : page.t("播放")
    }
    DawControls.Small {
        font.family: page.theme.monoFont
        font.features: ({"tnum": 1})
        text: page.clock(page.controller.position - page.view.first) + " / " + page.clock(page.view.last - page.view.first)
    }
    UiSlider {
        id: seek
        objectName: "chorusSeek"
        hoverFormatter: seconds => page.preciseClock(seconds - page.view.first) + " · " + page.t("回开头") + " (Home)"
        theme: page.theme; Layout.fillWidth: true; Layout.minimumWidth: 45; compact: true
        wheelStepEnabled: false
        from: page.view.first; to: Math.max(from + .01, page.view.last)
        enabled: page.ready
        value: page.controller.position
        Accessible.name: page.t("播放位置")
        onMoved: page.controller.seek(value)
    }
    DawControls.Tool {
        glyph: "loop"
        text: page.t("循环"); helpText: page.withKey("循环选区", "chorus_loop", ["L"])
        selected: page.view.loop; enabled: page.ready
        onClicked: page.controller.setLoop(!page.view.loop)
    }
    DawControls.Tool {
        leadingGlyph: "target"
        text: page.t("跟随"); helpText: page.withKey("视野跟随播放头", "chorus_follow", ["F"])
        selected: page.view.followPlayhead; enabled: page.ready
        onClicked: page.controller.setFollowPlayhead(!page.view.followPlayhead)
    }
    DawControls.Tool {
        objectName: "chorusCompare"
        leadingGlyph: "headphones"
        text: page.view.variant === "original" ? page.t("正在听原声") : page.t("正在听修后")
        helpText: page.t("点击切换试听「原声」或「修后效果」。")
        selected: page.view.variant === "original"
        enabled: page.ready
        onClicked: page.controller.setVariant(selected ? "processed" : "original")
    }
    UiSlider {
        theme: page.theme; compact: true; Layout.preferredWidth: 103
        fieldLabel: page.t("音量")
        from: 0; to: 100; resetValue: 85
        value: page.studio.volume
        helpText: page.t("调节当前试听音量。")
        onMoved: page.controller.setStudioAmount("volume", value)
    }
    DawControls.Tool {
        text: page.t("缩小视野"); glyph: "zoom_out"; enabled: page.ready
        Accessible.name: page.t("缩小视野")
        onClicked: page.controller.zoomViewportAt(1.35, page.controller.position)
    }
    DawControls.Tool {
        text: page.t("放大视野"); glyph: "zoom_in"; enabled: page.ready
        Accessible.name: page.t("放大视野")
        onClicked: page.controller.zoomViewportAt(.74, page.controller.position)
    }
}
