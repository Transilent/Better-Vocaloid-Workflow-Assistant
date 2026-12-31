import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Item {
    id: page
    objectName: "deliveryPage"
    required property QtObject theme
    required property QtObject controller
    readonly property var draft: controller ? controller.view : ({})
    readonly property bool handoff: draft.delivery_task === "handoff"
    readonly property bool busy: !!draft.busy
    readonly property bool hasVideo: !!draft.video_path
    readonly property bool canProcess: hasVideo && !!draft.mix_audio_path && !busy && !draft.probing && !draft.video_probe_error
    readonly property var platforms: ["bilibili", "xiaohongshu", "general"]
    readonly property var pvModes: ["remux", "jizura", "still"]
    readonly property var pvAspects: ["16:9", "9:16"]
    readonly property string pvMode: draft.pv_mode || "remux"
    readonly property string pvAspect: draft.pv_aspect || "16:9"
    readonly property var formats: ["MP4", "MKV", "MOV"]
    readonly property var lyricOptions: (draft.pv_lyric_options || []).concat(
        draft.pv_lyrics_path && !(draft.pv_lyric_options || []).some(row => row.value === draft.pv_lyrics_path)
        ? [{value: draft.pv_lyrics_path, label: fileName(draft.pv_lyrics_path)}] : [])
    readonly property bool canStillPv: !!draft.pv_effective_still_image && !!draft.mix_audio_path && !busy
    readonly property var audio: (draft.audio_options || []).concat(
        draft.mix_audio_path && !(draft.audio_options || []).some(row => row.value === draft.mix_audio_path)
        ? [{value: draft.mix_audio_path, label: fileName(draft.mix_audio_path)}] : [])
    readonly property real offset: draft.offset_ms || 0

    function fileName(path) { return String(path || "").split(/[\\/]/).pop() }
    function fileUrl(path) {
        let value = String(path || "").replace(/\\/g, "/")
        if (!value) return ""
        if (value.startsWith("//?/UNC/")) value = "//" + value.slice(8)
        else if (value.startsWith("//?/")) value = value.slice(4)
        return (value.startsWith("//") ? "file:" : (value.startsWith("/") ? "file://" : "file:///"))
            + value.split("/").map(encodeURIComponent).join("/").replace(/%3A/i, ":")
    }
    onVisibleChanged: if (visible && controller) controller.inspect()
    Component.onCompleted: if (visible) controller.inspect()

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
                    text: qsTr("交付")
                    font.pixelSize: 18
                    font.bold: true
                    color: page.theme.text
                    HoverHandler { id: deliveryHeaderHover }
                    ToolTip.visible: deliveryHeaderHover.hovered
                    ToolTip.delay: 500
                    ToolTip.text: qsTr("合成成品视频（换音轨 / 做歌词 PV / 一图流），并一键整理投稿封面与文案。")
                }
                UiSegmentedControl {
                    objectName: "deliveryTaskSwitch"
                    theme: page.theme
                    enabled: !page.busy
                    labels: [qsTr("快速成片"), qsTr("专业交接")]
                    currentIndex: page.handoff ? 1 : 0
                    onActivated: idx => page.controller.edit("delivery_task", idx ? "handoff" : "render")
                }
                Item { Layout.fillWidth: true }
            }
        }
        masterContent: DeliveryVideoPanel { page: page; referenceText: publication.referenceText }
        detailContent: Item {
            DeliveryPublicationPanel { id: publication; page: page; anchors.fill: parent; visible: !page.handoff }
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
