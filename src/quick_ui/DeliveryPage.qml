import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

DeliveryWorkspace {
    id: page
    objectName: "deliveryPage"
    readonly property bool handoff: draft.delivery_task === "handoff"
    readonly property bool canProcess: hasVideo && !!draft.mix_audio_path && !busy && !draft.probing && !draft.video_probe_error
    readonly property var pvModes: ["remux", "jizura", "still"]
    readonly property var pvAspects: ["16:9", "9:16"]
    readonly property string pvAspect: draft.pv_aspect || "16:9"
    readonly property var formats: ["MP4", "MKV", "MOV"]
    readonly property var lyricOptions: (draft.pv_lyric_options || []).concat(
        draft.pv_lyrics_path && !(draft.pv_lyric_options || []).some(row => row.value === draft.pv_lyrics_path)
        ? [{value: draft.pv_lyrics_path, label: fileName(draft.pv_lyrics_path)}] : [])
    readonly property bool canStillPv: !busy && (draft.pv_clip_enabled
        ? (!!draft.clip_ready && !!draft.mix_audio_path)
        : (draft.pv_pianoroll_enabled && draft.pv_sprite_enabled
            ? (!!draft.pianoroll_ready && !!draft.sprite_ready)
            : draft.pv_pianoroll_enabled ? !!draft.pianoroll_ready
            : (draft.pv_sprite_enabled ? !!draft.sprite_ready : !!draft.pv_effective_still_image) && !!draft.mix_audio_path))
    readonly property var audio: (draft.audio_options || []).concat(
        draft.mix_audio_path && !(draft.audio_options || []).some(row => row.value === draft.mix_audio_path)
        ? [{value: draft.mix_audio_path, label: fileName(draft.mix_audio_path)}] : [])
    readonly property real offset: draft.offset_ms || 0

    function openPublishing() { controller.openPublishing() }

    MasterDetailScaffold {
        anchors.fill: parent
        theme: page.theme
        equalSplit: true
        paneMargin: 16
        paneSpacing: 16
        headerContent: Item {
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 20; anchors.rightMargin: 20
                spacing: 12
                Label {
                    text: qsTr("PV 制作")
                    font.pixelSize: 18
                    font.bold: true
                    color: page.theme.text
                    HoverHandler { id: deliveryHeaderHover }
                    ToolTip.visible: deliveryHeaderHover.hovered
                    ToolTip.delay: 500
                    ToolTip.text: qsTr("为原视频换音，制作曲绘与歌词 PV、动态文字 PV，或交接给专业剪辑。")
                }
                UiSegmentedControl {
                    objectName: "deliveryTaskSwitch"
                    theme: page.theme
                    labels: [qsTr("快速成片"), qsTr("专业交接")]
                    currentIndex: page.handoff ? 1 : 0
                    onActivated: idx => page.controller.edit("delivery_task", idx ? "handoff" : "render")
                }
                Item { Layout.fillWidth: true }
                DeliveryControls.Action {
                    quiet: true
                    text: qsTr("前往投稿打包")
                    trailingGlyph: "arrow_right"
                    onClicked: page.openPublishing()
                }
            }
        }
        masterContent: DeliveryVideoPanel { page: page }
        detailContent: Item {
            DeliveryStagePanel { page: page; anchors.fill: parent; visible: !page.handoff }
            DeliveryHandoffPanel { page: page; anchors.fill: parent; visible: page.handoff }
        }
        footerContent: DeliveryControls.Caption {
            objectName: "deliveryMessage"
            Layout.fillWidth: true
            Layout.leftMargin: 20; Layout.rightMargin: 20
            Layout.bottomMargin: 10
            visible: !!page.draft.message && !page.busy
            text: page.draft.message || ""
            wrapMode: Text.Wrap
        }
    }
}
