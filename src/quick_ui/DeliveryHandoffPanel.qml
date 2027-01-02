import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import QtQuick.Dialogs
import "core"

UiCard {
    id: panel
    required property var page
    readonly property var presets: ["none", "prores_4444", "png_sequence"]
    readonly property bool overlay: presets.indexOf(page.draft.handoff_alpha_preset) > 0
    readonly property bool cuts: !!page.draft.clip_ready && !!page.draft.handoff_include_clip_timeline
    readonly property bool roll: overlay && !!page.draft.pianoroll_ready && !!page.draft.handoff_include_pianoroll_overlay
    readonly property bool sprite: overlay && !!page.draft.sprite_ready && !!page.draft.handoff_include_sprite_overlay
    objectName: "deliveryHandoffPanel"
    theme: page.theme
    Loader {
        anchors.fill: parent
        active: panel.visible
        sourceComponent: Component {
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
                    UiCheckBox {
                        theme: page.theme
                        enabled: !page.busy
                        text: qsTr("AE 可编辑工程 (.jsx)")
                        checked: !!page.draft.handoff_include_ae
                        onToggled: page.controller.edit("handoff_include_ae", checked)
                    }
                    DeliveryControls.Caption {
                        Layout.fillWidth: true
                        visible: !!page.draft.handoff_has_score && !!page.draft.handoff_include_ae
                        wrapMode: Text.Wrap
                        text: qsTr("AE 为每条音轨创建 VWA Notes 控制空对象，提供音高、力度、翻转和时长。")
                    }
                    UiCheckBox {
                        theme: page.theme
                        enabled: !page.busy
                        text: qsTr("OTIO 时间线 (达芬奇 / Premiere)")
                        checked: !!page.draft.handoff_include_otio
                        onToggled: page.controller.edit("handoff_include_otio", checked)
                    }
                    UiCheckBox {
                        theme: page.theme
                        enabled: !page.busy && !!page.draft.handoff_jianying_available
                        text: qsTr("剪映草稿（实验性）")
                        checked: !!page.draft.handoff_jianying_available && !!page.draft.handoff_include_jianying
                        onToggled: page.controller.edit("handoff_include_jianying", checked)
                    }
                    DeliveryControls.Caption {
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        visible: !page.draft.handoff_jianying_available
                        text: page.draft.handoff_jianying_reason || ""
                    }
                    DeliveryControls.Action {
                        objectName: "deliveryInstallJianying"
                        visible: !page.draft.handoff_jianying_available
                        quiet: true
                        enabled: !page.busy
                        text: qsTr("安装剪映草稿组件")
                        onClicked: page.controller.installOptionalComponent("pv_jianying")
                    }
                    UiCheckBox {
                        objectName: "deliveryHandoffClips"
                        theme: page.theme
                        enabled: !page.busy && !!page.draft.clip_ready
                        checked: panel.cuts
                        text: qsTr("包含 MIDI 音符视频切片轨道")
                        onToggled: page.controller.edit("handoff_include_clip_timeline", checked)
                    }
                    DeliveryControls.Heading { text: qsTr("透明叠加层") }
                    UiCheckBox {
                        objectName: "deliveryHandoffPianoRoll"
                        theme: page.theme
                        enabled: !page.busy && panel.overlay && !!page.draft.pianoroll_ready
                        checked: panel.roll
                        text: qsTr("包含透明音高钢琴卷帘叠层")
                        onToggled: page.controller.edit("handoff_include_pianoroll_overlay", checked)
                    }
                    UiCheckBox {
                        objectName: "deliveryHandoffSprite"
                        theme: page.theme
                        enabled: !page.busy && panel.overlay && !!page.draft.sprite_ready
                        checked: panel.sprite
                        text: qsTr("包含透明角色 / 表情包叠层")
                        onToggled: page.controller.edit("handoff_include_sprite_overlay", checked)
                    }
                    UiSegmentedControl {
                        theme: page.theme
                        enabled: !page.busy
                        labels: [qsTr("无"), "ProRes 4444", qsTr("PNG 序列")]
                        currentIndex: Math.max(0, panel.presets.indexOf(page.draft.handoff_alpha_preset))
                        onActivated: idx => page.controller.edit("handoff_alpha_preset", panel.presets[idx])
                    }
                    UiSegmentedControl {
                        readonly property var fpsChoices: [24, 25, 30, 60]
                        theme: page.theme
                        visible: panel.overlay
                        enabled: !page.busy
                        labels: ["24 fps", "25 fps", "30 fps", "60 fps"]
                        currentIndex: Math.max(0, fpsChoices.indexOf(page.draft.handoff_alpha_fps))
                        onActivated: idx => page.controller.edit("handoff_alpha_fps", fpsChoices[idx])
                    }
                    DeliveryControls.Caption {
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        visible: panel.overlay
                        text: page.draft.handoff_alpha_estimate_mb
                            ? qsTr("预计体积约 %1 MB，实际大小取决于画面内容。").arg(page.draft.handoff_alpha_estimate_mb)
                            : qsTr("歌词层需要定时歌词。长曲可能占用大量磁盘空间。")
                    }
                    UiDivider { theme: page.theme; Layout.fillWidth: true }
                    DeliveryControls.Heading { text: qsTr("文件预览") }
                    DeliveryControls.Caption {
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        objectName: "deliveryHandoffFiles"
                        text: "audio/Master.wav\n"
                            + (page.draft.handoff_include_stems ? "audio/Vocals.wav · Instrumental.wav · Backing.wav\n" : "")
                            + (page.draft.handoff_include_cover && page.draft.pv_effective_still_image ? "artwork/Cover.png\n" : "")
                            + (page.draft.pv_effective_lyrics ? "subtitles/Lyrics.ass · .srt · .lrc · .enhanced.lrc · .vtt\n" : "")
                            + (page.draft.pv_translation_path ? "subtitles/Translation.srt\n" : "")
                            + (page.draft.handoff_include_ae ? "after-effects/BuildComposition.jsx · Composition.json\n" : "")
                            + (panel.cuts ? "clips/ · markers/Clips.csv\n" : "")
                            + (page.draft.handoff_has_score ? "markers/Notes.csv\n" : "")
                            + (page.draft.handoff_include_otio ? "timeline/Song.otio\n" : "")
                            + (page.draft.sprite_ready && (page.draft.pv_sprite_enabled || page.draft.handoff_include_sprite_overlay)
                                ? "artwork/sprites/\n" : "")
                            + (panel.roll ? (page.draft.handoff_alpha_preset === "prores_4444"
                                ? (page.draft.midivisualizer_available && page.draft.pv_pianoroll_engine === "midivisualizer"
                                   ? "overlays/MidiVis-4444.mov\n" : "overlays/PianoRoll-4444.mov\n")
                                : (page.draft.midivisualizer_available && page.draft.pv_pianoroll_engine === "midivisualizer"
                                   ? "overlays/png/MidiVis_000000.png …\n" : "overlays/png/PianoRoll_000000.png …\n")) : "")
                            + (panel.roll && page.draft.pianoroll_score ? "markers/Notes.mid\n" : "")
                            + (panel.sprite ? (page.draft.handoff_alpha_preset === "prores_4444"
                                ? "overlays/Sprite-4444.mov\n" : "overlays/png/Sprite_000000.png …\n") : "")
                            + (page.draft.pv_effective_lyrics && page.draft.handoff_alpha_preset === "prores_4444" ? "overlays/Lyrics-4444.mov\n" : "")
                            + (page.draft.pv_effective_lyrics && page.draft.handoff_alpha_preset === "png_sequence" ? "overlays/png/Lyrics_000000.png …\n" : "")
                            + (page.draft.handoff_include_jianying && page.draft.handoff_jianying_available ? "jianying/\n" : "")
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
        }
    }
    FolderDialog {
        id: destination
        onAccepted: page.controller.exportHandoffPack(selectedFolder)
    }
}
