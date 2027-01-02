import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import QtQuick.Dialogs
import "core"

ColumnLayout {
    id: ranges
    required property var page
    property bool custom: page.draft.pv_range_mode === "custom"
    readonly property var clips: page.draft.pv_recommended_clips || []
    spacing: 6
    readonly property bool scoreOnly: !page.handoff && !!page.draft.pv_pianoroll_enabled
        && !!page.draft.pianoroll_ready && !page.draft.mix_audio_path
    enabled: !page.busy && (!!page.draft.mix_audio_path || scoreOnly)
    DeliveryControls.Heading { text: qsTr("导出范围") }
    UiSegmentedControl {
        Layout.fillWidth: true
        theme: page.theme
        labels: ranges.scoreOnly ? [qsTr("全曲"), qsTr("自定义")] : [qsTr("全曲"), qsTr("推荐片段"), qsTr("自定义")]
        currentIndex: ranges.custom ? (ranges.scoreOnly ? 1 : 2) : page.draft.pv_range_mode === "recommended" ? 1 : 0
        onActivated: idx => {
            ranges.custom = idx === (ranges.scoreOnly ? 1 : 2)
            if (idx === 0) page.controller.applyClipRange(0, 0, "full")
            if (idx === 1 && !ranges.scoreOnly) page.controller.recommendClips()
        }
    }
    Flow {
        Layout.fillWidth: true
        Layout.preferredHeight: implicitHeight
        visible: ranges.clips.length > 0 && !ranges.custom
        spacing: 6
        Repeater {
            model: ranges.clips
            delegate: DeliveryControls.Action {
                required property var modelData
                text: modelData.start_seconds.toFixed(1) + " – " + modelData.end_seconds.toFixed(1) + " s"
                primary: page.draft.pv_range_mode === "recommended" && page.draft.pv_range_start_frame === modelData.start_frame
                    && page.draft.pv_range_end_frame === modelData.end_frame
                onClicked: page.controller.applyClipRange(modelData.start_frame, modelData.end_frame, "recommended")
            }
        }
    }
    RowLayout {
        visible: ranges.custom
        Layout.fillWidth: true
        UiTextField {
            id: fromTime
            theme: page.theme
            Layout.fillWidth: true
            placeholderText: qsTr("开始（秒）")
            validator: DoubleValidator { bottom: 0; locale: "C" }
        }
        UiTextField {
            id: toTime
            theme: page.theme
            Layout.fillWidth: true
            placeholderText: qsTr("结束（秒）")
            validator: DoubleValidator { bottom: 0; locale: "C" }
        }
        DeliveryControls.Action {
            text: qsTr("应用片段")
            enabled: fromTime.acceptableInput && toTime.acceptableInput && Number(toTime.text) > Number(fromTime.text)
            onClicked: page.controller.applyClipSeconds(Number(fromTime.text), Number(toTime.text))
        }
    }
    DeliveryControls.Caption {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        text: page.draft.pv_range_mode === "full" ? qsTr("全曲")
            : qsTr("采样帧 %1 – %2").arg(page.draft.pv_range_start_frame || 0).arg(page.draft.pv_range_end_frame || 0)
    }
}
