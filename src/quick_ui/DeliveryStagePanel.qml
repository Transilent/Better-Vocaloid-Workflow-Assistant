import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

UiCard {
    id: stage
    objectName: "deliveryStagePanel"
    required property var page
    readonly property var draft: page.draft
    readonly property bool still: page.pvMode === "still"
    readonly property bool studio: page.pvMode === "jizura"
    readonly property var info: draft.video_info || ({})
    theme: page.theme

    ScrollView {
        id: view
        anchors.fill: parent
        anchors.margins: 16
        contentWidth: availableWidth
        bottomPadding: page.theme.shellDockOccupiedHeight
        clip: true
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        ColumnLayout {
            width: view.availableWidth
            spacing: 12
            DeliveryControls.Heading { text: qsTr("PV 预览与输出") }
            UiDivider { theme: page.theme; Layout.fillWidth: true }
            Flow {
                visible: stage.still
                Layout.fillWidth: true
                Layout.preferredHeight: implicitHeight
                spacing: 6
                UiBadge { text: page.pvAspect }
                UiBadge {
                    objectName: "deliveryClipBadge"
                    visible: !!stage.draft.pv_clip_enabled && !!stage.draft.clip_ready
                    text: qsTr("音符切片")
                }
                UiBadge {
                    objectName: "deliveryPianoRollBadge"
                    visible: !!stage.draft.pv_pianoroll_enabled && !!stage.draft.pianoroll_ready
                    text: qsTr("音高卷帘")
                }
                UiBadge {
                    objectName: "deliverySpriteBadge"
                    visible: !!stage.draft.pv_sprite_enabled && !!stage.draft.sprite_ready
                    text: qsTr("动态立绘")
                }
                UiBadge {
                    text: ({classic: qsTr("经典"), karaoke: qsTr("卡拉 OK"), vertical_jp: qsTr("日式竖排"),
                        chorus_vertical: qsTr("竖屏副歌"), kichiku_bold: qsTr("鬼畜大字报")})[stage.draft.pv_template] || ""
                }
                UiBadge {
                    text: stage.draft.pv_range_mode === "full" ? qsTr("全曲")
                        : qsTr("采样帧 %1 – %2").arg(stage.draft.pv_range_start_frame || 0).arg(stage.draft.pv_range_end_frame || 0)
                }
                UiBadge {
                    text: !stage.draft.pv_still_subtitles ? qsTr("无字幕")
                        : ({line: qsTr("行级"), karaoke: qsTr("逐字"), vertical_jp: qsTr("竖排"),
                            kichiku_bold: qsTr("鬼畜大字报")})[stage.draft.pv_lyric_style] || ""
                }
            }
            Loader {
                Layout.fillWidth: true
                active: stage.still
                visible: active
                sourceComponent: DeliveryPreviewCard { page: stage.page }
            }
            UiG2Rect {
                visible: !stage.still && (!stage.studio || !!stage.draft.pv_jizura_use_cover)
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(280, width * 9 / 16)
                radius: page.theme.radiusLg
                fillColor: page.theme.bgRaised
                Image {
                    id: thumbnail
                    anchors.fill: parent
                    anchors.margins: 6
                    source: !parent.visible ? "" : stage.studio ? page.fileUrl(stage.draft.pv_effective_still_image)
                        : stage.draft.cover_preview || page.fileUrl(stage.draft.cover_path)
                    asynchronous: true
                    cache: false
                    fillMode: Image.PreserveAspectFit
                }
                DeliveryControls.Caption {
                    anchors.centerIn: parent
                    visible: !thumbnail.source.toString()
                    text: qsTr("视频封面")
                }
            }
            DeliveryControls.Caption {
                visible: page.pvMode === "remux"
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                fullPath: stage.draft.video_path || ""
                text: (page.fileName(fullPath) || qsTr("选择原 PV 视频"))
                    + (stage.info.width ? " · " + stage.info.width + " × " + stage.info.height : "")
                    + (stage.info.duration ? " · " + stage.info.duration.toFixed(1) + " s" : "")
                    + "\n" + (stage.draft.preview_ready ? qsTr("已生成当前偏移 %1 ms 的试看。可封装导出 MP4。").arg(page.offset)
                        : qsTr("当前偏移 %1 ms · 尚未试看").arg(page.offset))
            }
            DeliveryControls.Caption {
                visible: stage.studio
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: "JIZURA " + stage.draft.jizura_version + " · " + page.pvAspect + " · "
                    + (stage.draft.jizura_ready ? qsTr("已就绪") : qsTr("未安装"))
                    + "\n" + qsTr("已载入 %1 句歌词").arg(stage.draft.pv_jizura_cues || 0) + " · "
                    + (stage.draft.pv_director_enabled ? qsTr("自动导演") : qsTr("手动编排")) + " · "
                    + ({auto: qsTr("自动"), resume: qsTr("继续上次工程"), fresh: qsTr("用最新歌词新建")})[stage.draft.pv_jizura_restore_mode]
                    + "\n" + (stage.draft.pv_jizura_has_project ? qsTr("工程已保存") : qsTr("工程未保存"))
                    + " · AE JSON · " + (stage.draft.pv_jizura_has_ae ? qsTr("已保存") : qsTr("未保存"))
            }
            DeliveryControls.Action {
                visible: stage.studio
                enabled: !page.busy
                leadingGlyph: "sparkles"
                text: stage.draft.jizura_ready ? qsTr("打开动态文字 PV 工作台") : qsTr("安装并打开动态文字 PV 工作台")
                onClicked: page.controller.openJizuraStudio()
            }
            UiDivider { theme: page.theme; Layout.fillWidth: true }
            DeliveryOutput { page: stage.page; Layout.fillWidth: true }
            DeliveryControls.Action {
                text: qsTr("前往投稿打包")
                trailingGlyph: "arrow_right"
                primary: !!stage.draft.last_mp4_path && !stage.draft.export_stale
                onClicked: page.openPublishing()
            }
        }
    }
}
