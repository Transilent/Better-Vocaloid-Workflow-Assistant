import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import VwaTheme
import "core"

UiCard {
    id: videoPanel
    required property var page
    theme: page.theme
    objectName: "deliveryVideoPanel"
    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 16
        spacing: 12
        DeliveryControls.Heading { text: page.handoff ? qsTr("素材与片段") : qsTr("视频与 PV 制作") }
        UiSegmentedControl {
            objectName: "deliveryPvMode"
            visible: !page.handoff
            theme: page.theme
            Layout.fillWidth: true
            enabled: !page.busy
            labels: [qsTr("替换原视频音频"), qsTr("动态歌词 PV"), qsTr("曲绘静态视频")]
            currentIndex: Math.max(0, page.pvModes.indexOf(page.pvMode))
            onActivated: idx => page.controller.edit("pv_mode", page.pvModes[idx])
        }
        UiDivider { theme: page.theme; Layout.fillWidth: true }
        ScrollView {
            Layout.fillWidth: true; Layout.fillHeight: true
            contentWidth: availableWidth
            bottomPadding: page.theme.shellDockOccupiedHeight
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: parent.width
                spacing: 12
                DeliverySourceStrip { page: videoPanel.page; Layout.fillWidth: true }
                DeliveryRangeControl {
                    page: videoPanel.page
                    Layout.fillWidth: true
                    visible: page.handoff || page.pvMode === "still"
                }
                DeliveryClipOptions {
                    page: videoPanel.page
                    Layout.fillWidth: true
                    visible: page.handoff || page.pvMode === "still"
                }
                DeliveryPianoRollOptions {
                    page: videoPanel.page
                    Layout.fillWidth: true
                    visible: page.handoff || page.pvMode === "still"
                }
                DeliverySpriteOptions {
                    page: videoPanel.page
                    Layout.fillWidth: true
                    visible: page.handoff || page.pvMode === "still"
                }
                DeliveryLyricOptions {
                    page: videoPanel.page
                    Layout.fillWidth: true
                    visible: page.handoff || page.pvMode !== "remux"
                }
                ColumnLayout {
                    id: remuxSection
                    Layout.fillWidth: true
                    spacing: 12
                    visible: !page.handoff && page.pvMode === "remux"
                    DeliveryControls.Heading { text: qsTr("原 PV 视频") }
                UiG2Rect {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 108
                    radius: page.theme.radiusLg
                    fillColor: videoDrop.containsDrag ? page.theme.glassSelected
                        : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
                    borderWidth: videoDrop.containsDrag ? 1.5 : 1
                    borderColor: videoDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
                    Rectangle {
                        visible: page.theme.glassEnabled
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                        height: 1; color: page.theme.glassSpecular
                    }
                    DeliveryControls.MediaDrop {
                        page: videoPanel.page
                        id: videoDrop
                        anchors.fill: parent
                        purpose: "video_path"
                    }
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 10
                        spacing: 3
                        DeliveryControls.Action {
                            Layout.alignment: Qt.AlignHCenter
                            Layout.maximumWidth: parent.width
                            quiet: true; leadingGlyph: "nav_video"
                            text: page.hasVideo ? page.fileName(page.draft.video_path) : qsTr("拖入原视频，或点此选择")
                            helpText: page.draft.video_path || qsTr("可从桌面或产物栏拖入原视频。")
                            enabled: !page.busy
                            onClicked: videoFile.open()
                        }
                        DeliveryControls.Caption {
                            readonly property var info: page.draft.video_info || ({})
                            Layout.alignment: Qt.AlignHCenter
                            font.family: info.duration ? page.theme.monoFont : page.theme.uiFont
                            font.features: ({"tnum": 1})
                            text: info.duration ? (info.width && info.height ? info.width + " x " + info.height + " · " : "")
                                + (info.fps ? info.fps + " fps · " : "") + info.duration.toFixed(1) + " s"
                                : page.formats.join(" / ")
                        }
                        DeliveryControls.Action {
                            Layout.alignment: Qt.AlignHCenter
                            quiet: true; leadingGlyph: "refresh"
                            text: qsTr("复用准备阶段原视频")
                            visible: !!page.draft.prepared_video
                            enabled: !page.busy && page.draft.video_path !== page.draft.prepared_video
                            onClicked: page.controller.pick("video_path", page.fileUrl(page.draft.prepared_video))
                        }
                    }
                }

                DeliveryControls.Heading { text: qsTr("音画偏移对齐") }
                Flow {
                    Layout.fillWidth: true
                    Layout.preferredHeight: implicitHeight
                    spacing: 6
                    DeliveryControls.Action {
                        objectName: "deliverySuggestOffset"
                        leadingGlyph: "sparkles"
                        text: qsTr("自动计算对齐")
                        enabled: page.canProcess
                        onClicked: page.controller.align()
                    }
                    DeliveryControls.Action {
                        text: "-10 ms"
                        helpText: qsTr("让混音提前 10 毫秒。")
                        enabled: !page.busy
                        onClicked: page.controller.edit("offset_ms", page.offset - 10)
                    }
                    UiTextField {
                        theme: page.theme
                        width: 75
                        text: page.offset.toString()
                        enabled: !page.busy
                        Accessible.name: qsTr("音画偏移（毫秒）")
                        hoverEnabled: true
                        ToolTip.visible: hovered || activeFocus
                        ToolTip.delay: 500
                        ToolTip.text: qsTr("正值延后混音，负值提前混音。")
                        horizontalAlignment: TextInput.AlignHCenter
                        font.family: page.theme.monoFont
                        validator: IntValidator { bottom: -3600000; top: 3600000 }
                        onEditingFinished: if (acceptableInput) page.controller.edit("offset_ms", Number(text))
                    }
                    DeliveryControls.Action {
                        text: "+10 ms"
                        helpText: qsTr("让混音延后 10 毫秒。")
                        enabled: !page.busy
                        onClicked: page.controller.edit("offset_ms", page.offset + 10)
                    }
                    DeliveryControls.Action {
                        objectName: "deliveryPreviewOffset"
                        leadingGlyph: "play"
                        text: qsTr("试看对齐片段 5 秒")
                        enabled: page.canProcess
                        onClicked: page.controller.preview()
                    }
                }
                DeliveryControls.Caption {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: qsTr("正值延后混音，负值提前混音。")
                }
                RowLayout {
                    objectName: "deliveryOffsetSummary"
                    Layout.fillWidth: true
                    visible: page.hasVideo && !!page.draft.mix_audio_path
                    DeliveryControls.Caption {
                        Layout.fillWidth: true; wrapMode: Text.Wrap
                        text: typeof page.draft.suggested_offset_ms === "number"
                            ? (page.draft.suggested_offset_low_confidence
                                ? qsTr("参考偏移 %1 ms（置信度较低） · 当前采用 %2 ms").arg(page.draft.suggested_offset_ms).arg(page.offset)
                                : qsTr("建议偏移 %1 ms · 当前采用 %2 ms").arg(page.draft.suggested_offset_ms).arg(page.offset))
                            : qsTr("暂无待采用的偏移建议 · 当前采用 %1 ms").arg(page.offset)
                    }
                    UiBadge {
                        objectName: "deliveryOffsetLowConfidenceBadge"
                        visible: !!page.draft.suggested_offset_low_confidence
                        text: qsTr("低置信度")
                    }
                    DeliveryControls.Action {
                        objectName: "deliveryAdoptOffset"
                        visible: typeof page.draft.suggested_offset_ms === "number"
                        enabled: !page.busy
                        primary: !page.draft.suggested_offset_low_confidence
                        leadingGlyph: "check"
                        text: qsTr("应用建议偏移")
                        onClicked: page.controller.adoptOffset()
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    DeliveryControls.Caption {
                        objectName: "deliveryAlignmentStatus"
                        Layout.fillWidth: true; wrapMode: Text.Wrap
                        text: !page.hasVideo ? qsTr("请选择原视频。")
                            : page.draft.probing ? qsTr("正在读取原视频…")
                            : page.draft.video_probe_error ? page.draft.video_probe_error
                            : !page.draft.mix_audio_path ? qsTr("请选择成品混音音频。")
                            : page.draft.preview_ready ? qsTr("已生成当前偏移 %1 ms 的试看。可封装导出 MP4。").arg(page.offset)
                            : qsTr("当前采用 %1 ms。可先试看，再封装导出。").arg(page.offset)
                    }
                    DeliveryControls.Action {
                        objectName: "deliveryRetryProbe"
                        quiet: true
                        leadingGlyph: "refresh"
                        visible: !!page.draft.video_probe_error && !page.draft.probing
                        enabled: !page.busy && !page.draft.probing
                        text: qsTr("重试读取")
                        onClicked: page.controller.retryInspect()
                    }
                }
                DeliveryControls.Caption {
                    objectName: "deliveryExportInputs"
                    Layout.fillWidth: true
                    visible: page.hasVideo && !!page.draft.mix_audio_path
                    elide: Text.ElideMiddle
                    fullPath: page.draft.video_path + "\n" + page.draft.mix_audio_path
                    text: qsTr("原视频：%1 · 成品混音：%2")
                        .arg(page.fileName(page.draft.video_path)).arg(page.fileName(page.draft.mix_audio_path))
                }
                DeliveryControls.Caption {
                    objectName: "deliveryExportStatus"
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    fullPath: page.draft.last_mp4_path || ""
                    text: page.draft.last_mp4_path
                        ? qsTr("最近导出 %1").arg(page.fileName(page.draft.last_mp4_path))
                        : qsTr("尚未导出 MP4")
                }
                DeliveryControls.Caption {
                    objectName: "deliveryExportStale"
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    visible: !!page.draft.export_stale
                    text: qsTr("音视频或偏移已更改。重新导出可更新最近的成品。")
                }
                DeliveryControls.Caption {
                    objectName: "deliveryExportUnverified"
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    visible: page.draft.export_status === "unknown"
                    text: qsTr("此视频不是由当前参数刚生成的，发布前建议先播一遍确认音画同步。")
                }
                Flow {
                    Layout.fillWidth: true
                    Layout.preferredHeight: implicitHeight
                    spacing: 6
                    DeliveryControls.Action {
                        objectName: "deliveryExportMp4"
                        leadingGlyph: "nav_video"
                        text: qsTr("导出成品 MP4（不损原画质）")
                        enabled: page.canProcess
                        primary: !page.draft.last_mp4_path || page.draft.export_stale
                        onClicked: page.draft.job ? page.controller.export("") : outputFile.open()
                    }
                }
                }
                ColumnLayout {
                    id: jizuraSection
                    objectName: "deliveryJizuraSection"
                    Layout.fillWidth: true
                    spacing: 10
                    visible: !page.handoff && page.pvMode === "jizura"
                    DeliveryControls.Heading { text: qsTr("动态歌词 PV 工作台") }
                    DeliveryControls.Caption {
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        text: qsTr("自动载入混音与工程歌词时间轴（免手打轴），内置 1,700+ 动态排版，按 R 键随机换风格，导出后自动回到本页。")
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        DeliveryControls.Caption { text: qsTr("目标画幅") }
                        UiSegmentedControl {
                            objectName: "deliveryJizuraAspect"
                            theme: page.theme
                            enabled: !page.busy
                            labels: [qsTr("16:9 横屏"), qsTr("9:16 竖屏")]
                            currentIndex: Math.max(0, page.pvAspects.indexOf(page.pvAspect))
                            onActivated: idx => page.controller.edit("pv_aspect", page.pvAspects[idx])
                        }
                        Item { Layout.fillWidth: true }
                    }
                    UiCheckBox {
                        theme: page.theme
                        enabled: !page.busy
                        text: qsTr("启用智能导演标记")
                        checked: !!page.draft.pv_director_enabled
                        onToggled: page.controller.edit("pv_director_enabled", checked)
                    }
                    UiCheckBox {
                        theme: page.theme
                        enabled: !page.busy && !!page.draft.pv_director_enabled
                        text: qsTr("允许强闪光 !")
                        checked: !!page.draft.pv_flash_enabled
                        onToggled: page.controller.edit("pv_flash_enabled", checked)
                    }
                    UiSegmentedControl {
                        readonly property var modes: ["auto", "resume", "fresh"]
                        Layout.fillWidth: true
                        theme: page.theme
                        enabled: !page.busy
                        labels: [qsTr("自动"), qsTr("继续上次工程"), qsTr("用最新歌词新建")]
                        currentIndex: Math.max(0, modes.indexOf(page.draft.pv_jizura_restore_mode))
                        onActivated: idx => page.controller.edit("pv_jizura_restore_mode", modes[idx])
                    }
                    UiCheckBox {
                        theme: page.theme
                        text: qsTr("自动带入当前封面/曲绘作为背景")
                        checked: !!page.draft.pv_jizura_use_cover
                        enabled: !page.busy && !!page.draft.pv_effective_still_image
                        onToggled: page.controller.edit("pv_jizura_use_cover", checked)
                    }
                    DeliveryControls.Caption {
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        text: page.draft.jizura_ready
                            ? (page.draft.pv_jizura_has_project
                                ? qsTr("检测到已保存工程，自动模式将默认恢复；如需重新载入最新歌词可选「用最新歌词新建」。")
                                : qsTr("离线工作台已就绪（JIZURA v%1 · 纯本地离线运行）。").arg(page.draft.jizura_version || "0.14.0"))
                            : qsTr("首次点击将自动从国内魔搭镜像补齐 JIZURA 离线引擎（约 3.2 MB），之后可纯离线秒开。")
                    }
                    Flow {
                        Layout.fillWidth: true
                        Layout.preferredHeight: implicitHeight
                        spacing: 6
                        DeliveryControls.Action {
                            objectName: "deliveryOpenJizura"
                            leadingGlyph: "sparkles"
                            primary: true
                            text: page.draft.jizura_ready ? qsTr("打开动态文字 PV 工作台") : qsTr("安装并打开动态文字 PV 工作台")
                            enabled: !page.busy
                            onClicked: page.controller.openJizuraStudio()
                        }
                    }
                }
                ColumnLayout {
                    id: stillSection
                    objectName: "deliveryStillSection"
                    Layout.fillWidth: true
                    spacing: 10
                    visible: !page.handoff && page.pvMode === "still"
                    DeliveryControls.Heading { visible: !page.draft.pv_clip_enabled; text: qsTr("曲绘图片") }
                    UiG2Rect {
                        Layout.fillWidth: true
                        visible: !page.draft.pv_clip_enabled
                        Layout.preferredHeight: 82
                        radius: page.theme.radiusLg
                        fillColor: stillImgDrop.containsDrag ? page.theme.glassSelected
                            : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
                        borderWidth: stillImgDrop.containsDrag ? 1.5 : 1
                        borderColor: stillImgDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
                        DeliveryControls.MediaDrop {
                        page: videoPanel.page
                            id: stillImgDrop
                            anchors.fill: parent
                            purpose: "pv_still_image"
                        }
                        ColumnLayout {
                            anchors.fill: parent
                            anchors.margins: 10
                            spacing: 3
                            DeliveryControls.Action {
                                Layout.alignment: Qt.AlignHCenter
                                Layout.maximumWidth: parent.width
                                quiet: true; leadingGlyph: "image_frame"
                                text: page.draft.pv_effective_still_image
                                    ? page.fileName(page.draft.pv_effective_still_image)
                                    : qsTr("拖入曲绘图片，或点此选择")
                                enabled: !page.busy
                                onClicked: pvStillImageFile.open()
                            }
                            DeliveryControls.Caption {
                                Layout.alignment: Qt.AlignHCenter
                                text: qsTr("自动生成模糊底图无黑边铺满，支持 PNG / JPG / WebP")
                            }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        DeliveryControls.Caption { text: qsTr("输出画幅") }
                        UiSegmentedControl {
                            objectName: "deliveryStillAspect"
                            theme: page.theme
                            enabled: !page.busy && page.draft.pv_template !== "chorus_vertical"
                            labels: [qsTr("16:9 横屏"), qsTr("9:16 竖屏")]
                            currentIndex: Math.max(0, page.pvAspects.indexOf(page.pvAspect))
                            onActivated: idx => page.controller.edit("pv_aspect", page.pvAspects[idx])
                        }
                        Item { Layout.fillWidth: true }
                    }
                    Flow {
                        Layout.fillWidth: true
                        Layout.preferredHeight: implicitHeight
                        spacing: 12
                        UiCheckBox {
                            theme: page.theme
                            text: qsTr("叠加歌词字幕")
                            checked: !!page.draft.pv_still_subtitles
                            enabled: !page.busy
                            onToggled: page.controller.edit("pv_still_subtitles", checked)
                        }
                        UiCheckBox {
                            theme: page.theme
                            text: qsTr("缓慢推进运镜")
                            checked: !!page.draft.pv_still_zoom
                            enabled: !page.busy
                            onToggled: page.controller.edit("pv_still_zoom", checked)
                        }
                    }
                    Flow {
                        Layout.fillWidth: true
                        Layout.preferredHeight: implicitHeight
                        spacing: 6
                        DeliveryControls.Action {
                            objectName: "deliveryExportStillPv"
                            leadingGlyph: "nav_video"
                            primary: true
                            text: page.draft.pv_pianoroll_enabled ? qsTr("生成音高卷帘 PV")
                                : page.draft.pv_clip_enabled ? qsTr("生成切片 PV") : qsTr("一键生成一图流 PV")
                            enabled: page.canStillPv
                            onClicked: page.draft.job ? page.controller.exportStillPv("") : stillOutputFile.open()
                        }
                    }
                }
                UiDivider { theme: page.theme; Layout.fillWidth: true }
                DeliveryCoverPanel { page: videoPanel.page; Layout.fillWidth: true }
            }
        }

    }
    VwaFileDialog {
        id: videoFile
        title: qsTr("选择原 PV 视频")
        nameFilters: [qsTr("视频文件 (*.mp4 *.mkv *.mov *.webm *.avi)")]
        onChosen: f => page.controller.pick("video_path", f)
    }
    VwaFileDialog {
        id: outputFile
        title: qsTr("封装导出 MP4")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "mp4"
        nameFilters: ["MP4 (*.mp4)"]
        onChosen: f => page.controller.export(f)
    }
    VwaFileDialog {
        id: stillOutputFile
        title: qsTr("导出曲绘一图流 PV")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "mp4"
        nameFilters: ["MP4 (*.mp4)"]
        onChosen: f => page.controller.exportStillPv(f)
    }
    VwaFileDialog {
        id: pvStillImageFile
        title: qsTr("选择曲绘图片")
        nameFilters: [qsTr("图片 (*.png *.jpg *.jpeg *.webp *.bmp)")]
        onChosen: f => page.controller.pick("pv_still_image", f)
    }
}
