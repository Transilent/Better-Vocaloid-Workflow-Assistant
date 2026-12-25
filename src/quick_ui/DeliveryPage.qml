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
    function insertCredits(template) {
        const description = staff.text.trim()
        controller.edit("description", description ? description + "\n\n" + template : template)
    }
    onVisibleChanged: if (visible && controller) controller.inspect()
    Component.onCompleted: if (visible) controller.inspect()

    component Caption: Label {
        id: caption
        property string fullPath: ""
        font.pixelSize: 12
        HoverHandler { id: captionHover; enabled: caption.truncated || !!caption.fullPath }
        ToolTip.visible: captionHover.hovered && !!ToolTip.text
        ToolTip.delay: 500
        ToolTip.text: fullPath || text
        color: page.theme.muted
        textFormat: Text.PlainText
    }
    component Heading: Label {
        font.pixelSize: 14
        font.weight: Font.DemiBold
        color: page.theme.text
    }
    component Action: UiButton {
        theme: page.theme
        explainTruncation: true
        helpText: leadingGlyph || trailingGlyph || glyph ? text : ""
    }
    component MediaDrop: DropArea {
        required property string purpose
        keys: ["text/uri-list"]
        enabled: !page.busy
        onEntered: drag => drag.accepted = drag.hasUrls && page.controller.canDropMedia(purpose, drag.urls)
        onDropped: event => {
            if (event.hasUrls && page.controller.canDropMedia(purpose, event.urls)) {
                page.controller.pick(purpose, event.urls[0])
                event.acceptProposedAction()
            }
        }
    }
    component Panel: UiCard {
        theme: page.theme
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.preferredWidth: 1
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 46
            color: page.theme.glassChrome
            Rectangle {
                visible: page.theme.glassEnabled
                anchors.fill: parent
                gradient: Gradient {
                    GradientStop { position: 0.0; color: page.theme.glassSheenTop }
                    GradientStop { position: 1.0; color: "transparent" }
                }
            }
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 20; anchors.rightMargin: 20
                spacing: 12
                Label {
                    text: qsTr("交付")
                    font.pixelSize: 18
                    font.bold: true
                    color: page.theme.text
                }
                Caption {
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                    text: qsTr("合成成品视频（换音轨 / 做歌词 PV / 一图流），并一键整理投稿封面与文案。")
                }
            }
        }
        UiDivider { theme: page.theme; Layout.fillWidth: true }
        RowLayout {
            Layout.fillWidth: true; Layout.fillHeight: true
            Layout.margins: 16
            spacing: 16
            Panel {
                objectName: "deliveryVideoPanel"
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 12
                    Heading { text: qsTr("视频与 PV 制作") }
                    UiSegmentedControl {
                        objectName: "deliveryPvMode"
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
                        clip: true
                        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                        ColumnLayout {
                            width: parent.width
                            spacing: 12
                            Heading { text: qsTr("成品混音音频") }
                            Rectangle {
                                Layout.fillWidth: true
                                Layout.preferredHeight: audioSelector.implicitHeight + 18
                                color: audioDrop.containsDrag ? page.theme.glassSelected
                                    : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
                                border.width: audioDrop.containsDrag ? 1.5 : 1
                                border.color: audioDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
                                radius: page.theme.radiusLg
                                Rectangle {
                                    visible: page.theme.glassEnabled
                                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                    anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                                    height: 1; color: page.theme.glassSpecular
                                }
                                MediaDrop {
                                    id: audioDrop
                                    objectName: "deliveryAudioDrop"
                                    anchors.fill: parent
                                    purpose: "mix_audio_path"
                                }
                                RowLayout {
                                    id: audioSelector
                                    anchors.fill: parent; anchors.margins: 9
                                    UiComboBox {
                                        objectName: "deliveryMixAudio"
                                        theme: page.theme
                                        Layout.fillWidth: true
                                        model: page.audio
                                        currentIndex: page.audio.findIndex(row => row.value === page.draft.mix_audio_path)
                                        displayText: currentIndex < 0 ? qsTr("拖入或选择成品混音") : currentText
                                        ToolTip.visible: (hovered || visualFocus) && !!ToolTip.text
                                        ToolTip.delay: 500
                                        ToolTip.text: page.draft.mix_audio_path || qsTr("可从桌面或产物栏拖入音频。")
                                        enabled: !page.busy && count > 0
                                        onActivated: page.controller.pick("mix_audio_path", page.fileUrl(currentValue))
                                    }
                                    Action {
                                        glyph: "folder"
                                        padding: 0
                                        implicitWidth: 34; implicitHeight: 34
                                        text: qsTr("选择本地音频…")
                                        enabled: !page.busy
                                        onClicked: audioFile.open()
                                    }
                                }
                            }

                            ColumnLayout {
                                id: remuxSection
                                Layout.fillWidth: true
                                spacing: 12
                                visible: page.pvMode === "remux"
                                Heading { text: qsTr("原 PV 视频") }
                            Rectangle {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 108
                                radius: page.theme.radiusLg
                                color: videoDrop.containsDrag ? page.theme.glassSelected
                                    : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
                                border.width: videoDrop.containsDrag ? 1.5 : 1
                                border.color: videoDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
                                Rectangle {
                                    visible: page.theme.glassEnabled
                                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                    anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                                    height: 1; color: page.theme.glassSpecular
                                }
                                MediaDrop {
                                    id: videoDrop
                                    anchors.fill: parent
                                    purpose: "video_path"
                                }
                                ColumnLayout {
                                    anchors.fill: parent
                                    anchors.margins: 10
                                    spacing: 3
                                    Action {
                                        Layout.alignment: Qt.AlignHCenter
                                        Layout.maximumWidth: parent.width
                                        quiet: true; leadingGlyph: "nav_video"
                                        text: page.hasVideo ? page.fileName(page.draft.video_path) : qsTr("拖入原视频，或点此选择")
                                        helpText: page.draft.video_path || qsTr("可从桌面或产物栏拖入原视频。")
                                        enabled: !page.busy
                                        onClicked: videoFile.open()
                                    }
                                    Caption {
                                        readonly property var info: page.draft.video_info || ({})
                                        Layout.alignment: Qt.AlignHCenter
                                        font.family: info.duration ? page.theme.monoFont : page.theme.uiFont
                                        font.features: ({"tnum": 1})
                                        text: info.duration ? (info.width && info.height ? info.width + " x " + info.height + " · " : "")
                                            + (info.fps ? info.fps + " fps · " : "") + info.duration.toFixed(1) + " s"
                                            : page.formats.join(" / ")
                                    }
                                    Action {
                                        Layout.alignment: Qt.AlignHCenter
                                        quiet: true; leadingGlyph: "refresh"
                                        text: qsTr("复用准备阶段原视频")
                                        visible: !!page.draft.prepared_video
                                        enabled: !page.busy && page.draft.video_path !== page.draft.prepared_video
                                        onClicked: page.controller.pick("video_path", page.fileUrl(page.draft.prepared_video))
                                    }
                                }
                            }

                            Heading { text: qsTr("音画偏移对齐") }
                            Flow {
                                Layout.fillWidth: true
                                Layout.preferredHeight: implicitHeight
                                spacing: 6
                                Action {
                                    objectName: "deliverySuggestOffset"
                                    leadingGlyph: "sparkles"
                                    text: qsTr("自动计算对齐")
                                    enabled: page.canProcess
                                    onClicked: page.controller.align()
                                }
                                Action {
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
                                Action {
                                    text: "+10 ms"
                                    helpText: qsTr("让混音延后 10 毫秒。")
                                    enabled: !page.busy
                                    onClicked: page.controller.edit("offset_ms", page.offset + 10)
                                }
                                Action {
                                    objectName: "deliveryPreviewOffset"
                                    leadingGlyph: "play"
                                    text: qsTr("试看对齐片段 5 秒")
                                    enabled: page.canProcess
                                    onClicked: page.controller.preview()
                                }
                            }
                            Caption {
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                text: qsTr("正值延后混音，负值提前混音。")
                            }
                            RowLayout {
                                objectName: "deliveryOffsetSummary"
                                Layout.fillWidth: true
                                visible: page.hasVideo && !!page.draft.mix_audio_path
                                Caption {
                                    Layout.fillWidth: true; wrapMode: Text.Wrap
                                    text: typeof page.draft.suggested_offset_ms === "number"
                                        ? qsTr("建议偏移 %1 ms · 当前采用 %2 ms").arg(page.draft.suggested_offset_ms).arg(page.offset)
                                        : qsTr("暂无待采用的偏移建议 · 当前采用 %1 ms").arg(page.offset)
                                }
                                Action {
                                    objectName: "deliveryAdoptOffset"
                                    visible: typeof page.draft.suggested_offset_ms === "number"
                                    enabled: !page.busy
                                    primary: true
                                    leadingGlyph: "check"
                                    text: qsTr("应用建议偏移")
                                    onClicked: page.controller.adoptOffset()
                                }
                            }
                            Caption {
                                objectName: "deliveryAlignmentStatus"
                                Layout.fillWidth: true; wrapMode: Text.Wrap
                                text: !page.hasVideo ? qsTr("请选择原视频。")
                                    : page.draft.probing ? qsTr("正在读取原视频…")
                                    : page.draft.video_probe_error ? page.draft.video_probe_error
                                    : !page.draft.mix_audio_path ? qsTr("请选择成品混音音频。")
                                    : page.draft.preview_ready ? qsTr("已生成当前偏移 %1 ms 的试看。可封装导出 MP4。").arg(page.offset)
                                    : qsTr("当前采用 %1 ms。可先试看，再封装导出。").arg(page.offset)
                            }
                            Caption {
                                objectName: "deliveryExportInputs"
                                Layout.fillWidth: true
                                visible: page.hasVideo && !!page.draft.mix_audio_path
                                elide: Text.ElideMiddle
                                fullPath: page.draft.video_path + "\n" + page.draft.mix_audio_path
                                text: qsTr("原视频：%1 · 成品混音：%2")
                                    .arg(page.fileName(page.draft.video_path)).arg(page.fileName(page.draft.mix_audio_path))
                            }
                            Caption {
                                objectName: "deliveryExportStatus"
                                Layout.fillWidth: true; wrapMode: Text.Wrap
                                fullPath: page.draft.last_mp4_path || ""
                                text: page.draft.last_mp4_path
                                    ? qsTr("最近导出 %1").arg(page.fileName(page.draft.last_mp4_path))
                                    : qsTr("尚未导出 MP4")
                            }
                            Caption {
                                objectName: "deliveryExportStale"
                                Layout.fillWidth: true; wrapMode: Text.Wrap
                                visible: !!page.draft.export_stale
                                text: qsTr("音视频或偏移已更改。重新导出可更新最近的成品。")
                            }
                            Caption {
                                objectName: "deliveryExportUnverified"
                                Layout.fillWidth: true; wrapMode: Text.Wrap
                                visible: page.draft.export_status === "unknown"
                                text: qsTr("此视频不是由当前参数刚生成的，发布前建议先播一遍确认音画同步。")
                            }
                            Flow {
                                Layout.fillWidth: true
                                Layout.preferredHeight: implicitHeight
                                spacing: 6
                                Action {
                                    objectName: "deliveryExportMp4"
                                    leadingGlyph: "nav_video"
                                    text: qsTr("导出成品 MP4（不损原画质）")
                                    enabled: page.canProcess
                                    primary: !page.draft.last_mp4_path || page.draft.export_stale
                                    onClicked: page.draft.job ? page.controller.export("") : outputFile.open()
                                }
                                Action {
                                    leadingGlyph: "external"
                                    text: qsTr("用外部播放器检查")
                                    enabled: !!page.draft.last_mp4_path
                                    onClicked: page.controller.openResult(false)
                                }
                                Action {
                                    objectName: "deliveryOpenVideoFolder"
                                    glyph: "folder"
                                    padding: 0
                                    implicitWidth: 34; implicitHeight: 34
                                    text: qsTr("打开视频目录")
                                    enabled: !!page.draft.last_mp4_path
                                    onClicked: page.controller.openResult(true)
                                }
                            }
                            }
                            ColumnLayout {
                                id: jizuraSection
                                objectName: "deliveryJizuraSection"
                                Layout.fillWidth: true
                                spacing: 10
                                visible: page.pvMode === "jizura"
                                Heading { text: qsTr("动态歌词 PV 工作台") }
                                Caption {
                                    Layout.fillWidth: true
                                    wrapMode: Text.Wrap
                                    text: qsTr("自动载入混音与工程歌词时间轴（免手打轴），内置 1,700+ 动态排版，按 R 键随机换风格，导出后自动回到本页。")
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    Caption { text: qsTr("目标画幅") }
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
                                Heading { text: qsTr("歌词时间轴来源") }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    UiComboBox {
                                        objectName: "deliveryPvLyricsCombo"
                                        theme: page.theme
                                        Layout.fillWidth: true
                                        model: page.lyricOptions
                                        currentIndex: page.lyricOptions.findIndex(row => row.value === page.draft.pv_effective_lyrics)
                                        displayText: currentIndex < 0 ? qsTr("未检测到工程歌词（可手动选择或进工作台粘贴）") : currentText
                                        enabled: !page.busy && count > 0
                                        onActivated: page.controller.pick("pv_lyrics_path", page.fileUrl(currentValue))
                                    }
                                    Action {
                                        glyph: "folder"
                                        padding: 0
                                        implicitWidth: 34; implicitHeight: 34
                                        text: qsTr("选择本地歌词或工程…")
                                        enabled: !page.busy
                                        onClicked: pvLyricsFile.open()
                                    }
                                }
                                UiCheckBox {
                                    theme: page.theme
                                    text: qsTr("自动带入当前封面/曲绘作为背景")
                                    checked: !!page.draft.pv_jizura_use_cover
                                    enabled: !page.busy && !!page.draft.pv_effective_still_image
                                    onToggled: page.controller.edit("pv_jizura_use_cover", checked)
                                }
                                Caption {
                                    Layout.fillWidth: true
                                    wrapMode: Text.Wrap
                                    text: page.draft.jizura_ready
                                        ? (page.draft.pv_jizura_has_project
                                            ? qsTr("离线工作台已就绪 · 检测到上次保存的 PV 工程，打开将自动继续编辑。")
                                            : qsTr("离线工作台已就绪（JIZURA v%1 · 纯本地离线运行）。").arg(page.draft.jizura_version || "0.14.0"))
                                        : qsTr("首次点击将自动从国内魔搭镜像补齐 JIZURA 离线引擎（约 3.2 MB），之后可纯离线秒开。")
                                }
                                Flow {
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: implicitHeight
                                    spacing: 6
                                    Action {
                                        objectName: "deliveryOpenJizura"
                                        leadingGlyph: "sparkles"
                                        primary: true
                                        text: page.draft.jizura_ready ? qsTr("打开动态文字 PV 工作台") : qsTr("安装并打开动态文字 PV 工作台")
                                        enabled: !page.busy
                                        onClicked: page.controller.openJizuraStudio()
                                    }
                                    Action {
                                        leadingGlyph: "external"
                                        text: qsTr("用外部播放器检查")
                                        enabled: !!page.draft.last_mp4_path
                                        onClicked: page.controller.openResult(false)
                                    }
                                    Action {
                                        glyph: "folder"
                                        padding: 0
                                        implicitWidth: 34; implicitHeight: 34
                                        text: qsTr("打开视频目录")
                                        enabled: !!page.draft.last_mp4_path
                                        onClicked: page.controller.openResult(true)
                                    }
                                }
                            }
                            ColumnLayout {
                                id: stillSection
                                objectName: "deliveryStillSection"
                                Layout.fillWidth: true
                                spacing: 10
                                visible: page.pvMode === "still"
                                Heading { text: qsTr("曲绘图片") }
                                Rectangle {
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 82
                                    radius: page.theme.radiusLg
                                    color: stillImgDrop.containsDrag ? page.theme.glassSelected
                                        : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
                                    border.width: stillImgDrop.containsDrag ? 1.5 : 1
                                    border.color: stillImgDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
                                    MediaDrop {
                                        id: stillImgDrop
                                        anchors.fill: parent
                                        purpose: "pv_still_image"
                                    }
                                    ColumnLayout {
                                        anchors.fill: parent
                                        anchors.margins: 10
                                        spacing: 3
                                        Action {
                                            Layout.alignment: Qt.AlignHCenter
                                            Layout.maximumWidth: parent.width
                                            quiet: true; leadingGlyph: "image_frame"
                                            text: page.draft.pv_effective_still_image
                                                ? page.fileName(page.draft.pv_effective_still_image)
                                                : qsTr("拖入曲绘图片，或点此选择")
                                            enabled: !page.busy
                                            onClicked: pvStillImageFile.open()
                                        }
                                        Caption {
                                            Layout.alignment: Qt.AlignHCenter
                                            text: qsTr("自动生成模糊底图无黑边铺满，支持 PNG / JPG / WebP")
                                        }
                                    }
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    Caption { text: qsTr("输出画幅") }
                                    UiSegmentedControl {
                                        objectName: "deliveryStillAspect"
                                        theme: page.theme
                                        enabled: !page.busy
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
                                        text: qsTr("底部律动波形")
                                        checked: !!page.draft.pv_still_spectrum
                                        enabled: !page.busy
                                        onToggled: page.controller.edit("pv_still_spectrum", checked)
                                    }
                                    UiCheckBox {
                                        theme: page.theme
                                        text: qsTr("缓慢推进运镜")
                                        checked: !!page.draft.pv_still_zoom
                                        enabled: !page.busy
                                        onToggled: page.controller.edit("pv_still_zoom", checked)
                                    }
                                }
                                ColumnLayout {
                                    visible: !!page.draft.pv_still_subtitles
                                    Layout.fillWidth: true
                                    spacing: 6
                                    Heading { text: qsTr("字幕歌词来源") }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 6
                                        UiComboBox {
                                            objectName: "deliveryStillLyricsCombo"
                                            theme: page.theme
                                            Layout.fillWidth: true
                                            model: page.lyricOptions
                                            currentIndex: page.lyricOptions.findIndex(row => row.value === page.draft.pv_effective_lyrics)
                                            displayText: currentIndex < 0 ? qsTr("未检测到歌词文件（点右侧选择 LRC / SRT 或工程）") : currentText
                                            enabled: !page.busy && count > 0
                                            onActivated: page.controller.pick("pv_lyrics_path", page.fileUrl(currentValue))
                                        }
                                        Action {
                                            glyph: "folder"
                                            padding: 0
                                            implicitWidth: 34; implicitHeight: 34
                                            text: qsTr("选择本地歌词或工程…")
                                            enabled: !page.busy
                                            onClicked: pvLyricsFile.open()
                                        }
                                    }
                                }
                                Flow {
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: implicitHeight
                                    spacing: 6
                                    Action {
                                        objectName: "deliveryExportStillPv"
                                        leadingGlyph: "nav_video"
                                        primary: true
                                        text: qsTr("一键生成一图流 PV")
                                        enabled: page.canStillPv
                                        onClicked: page.draft.job ? page.controller.exportStillPv("") : stillOutputFile.open()
                                    }
                                    Action {
                                        leadingGlyph: "external"
                                        text: qsTr("用外部播放器检查")
                                        enabled: !!page.draft.last_mp4_path
                                        onClicked: page.controller.openResult(false)
                                    }
                                    Action {
                                        glyph: "folder"
                                        padding: 0
                                        implicitWidth: 34; implicitHeight: 34
                                        text: qsTr("打开视频目录")
                                        enabled: !!page.draft.last_mp4_path
                                        onClicked: page.controller.openResult(true)
                                    }
                                }
                            }
                            UiDivider { theme: page.theme; Layout.fillWidth: true }
                            Heading { text: qsTr("视频封面") }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 10
                                Rectangle {
                                    Layout.preferredWidth: 146; Layout.preferredHeight: 82
                                    radius: page.theme.radiusLg
                                    color: coverDrop.containsDrag ? page.theme.glassSelected
                                        : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
                                    border.width: coverDrop.containsDrag ? 1.5 : 1
                                    border.color: coverDrop.containsDrag ? page.theme.accent : page.theme.glassBorder
                                    clip: true
                                    HoverHandler { id: coverHover }
                                    ToolTip.visible: coverHover.hovered
                                    ToolTip.delay: 500
                                    ToolTip.text: page.draft.cover_path || qsTr("可从桌面或产物栏拖入封面图片。")
                                    MediaDrop {
                                        id: coverDrop
                                        objectName: "deliveryCoverDrop"
                                        anchors.fill: parent
                                        purpose: "cover_path"
                                    }
                                    UiIcon {
                                        anchors.horizontalCenter: parent.horizontalCenter
                                        anchors.top: parent.top; anchors.topMargin: 15
                                        width: 24; height: 24
                                        glyph: "image_frame"; tint: page.theme.muted
                                        visible: !coverImage.source.toString()
                                    }
                                    Caption {
                                        anchors.horizontalCenter: parent.horizontalCenter
                                        anchors.bottom: parent.bottom; anchors.bottomMargin: 14
                                        text: qsTr("拖入封面图片")
                                        visible: !coverImage.source.toString()
                                    }
                                    Image {
                                        id: coverImage
                                        anchors.fill: parent
                                        source: page.draft.cover_preview || page.fileUrl(page.draft.cover_path)
                                        asynchronous: true
                                        cache: false
                                        fillMode: Image.PreserveAspectFit
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Action {
                                        objectName: "deliveryOriginalCover"
                                        leadingGlyph: "link"
                                        text: qsTr("获取本家原始封面")
                                        enabled: !!reference.text.trim() && !page.busy
                                        onClicked: page.controller.fetchOriginalCover(reference.text)
                                    }
                                    Action {
                                        leadingGlyph: "image_frame"
                                        text: qsTr("从原视频取帧")
                                        enabled: page.hasVideo && !page.busy
                                        onClicked: {
                                            frameTime.value = 0
                                            framePicker.open()
                                            page.controller.frame(0, false)
                                        }
                                    }
                                    RowLayout {
                                        spacing: 6
                                        Action {
                                            leadingGlyph: "folder"
                                            text: qsTr("选择本地图片…")
                                            enabled: !page.busy
                                            onClicked: coverFile.open()
                                        }
                                        Action {
                                            objectName: "deliveryOpenCoverFolder"
                                            quiet: true; glyph: "folder"
                                            padding: 0
                                            implicitWidth: 32; implicitHeight: 32
                                            text: qsTr("打开封面所在目录")
                                            visible: !!page.draft.cover_path
                                            enabled: !!page.draft.cover_path
                                            onClicked: page.controller.openFolder("cover")
                                        }
                                    }
                                }
                            }
                        }
                    }

                }
            }
            Panel {
                objectName: "deliveryPublicationPanel"
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 12
                    Heading { text: qsTr("发布资料包") }
                    UiDivider { theme: page.theme; Layout.fillWidth: true }
                    ScrollView {
                        Layout.fillWidth: true; Layout.fillHeight: true
                        contentWidth: availableWidth
                        clip: true
                        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                        ColumnLayout {
                            width: parent.width
                            spacing: 10
                            Heading { text: qsTr("本家参考") }
                            RowLayout {
                                Layout.fillWidth: true
                                UiTextField {
                                    id: reference
                                    objectName: "deliveryReference"
                                    theme: page.theme
                                    Layout.fillWidth: true
                                    leadingGlyph: "link"
                                    placeholderText: qsTr("粘贴本家 BV 号或链接")
                                    text: page.draft.reference_bv || ""
                                    onAccepted: readReference.clicked()
                                }
                                Action {
                                    objectName: "deliveryPasteLink"
                                    glyph: "clipboard"; text: qsTr("粘贴")
                                    enabled: !page.busy && reference.canPaste
                                    onClicked: reference.paste()
                                }
                                Action {
                                    id: readReference
                                    objectName: "deliveryReadReference"
                                    leadingGlyph: "refresh"
                                    text: quickTranslation.text("读取本家资料")
                                    enabled: !!reference.text.trim() && !page.busy
                                    onClicked: if (enabled) page.controller.readReference(reference.text)
                                }
                            }
                            Heading { text: qsTr("目标平台") }
                            UiSegmentedControl {
                                objectName: "deliveryPlatforms"
                                theme: page.theme
                                labels: [qsTr("B站"), qsTr("小红书"), qsTr("通用")]
                                currentIndex: Math.max(0, page.platforms.indexOf(page.draft.platform))
                                onActivated: index => page.controller.edit("platform", page.platforms[index])
                            }
                            RowLayout {
                                Layout.fillWidth: true; Layout.topMargin: 5
                                Heading { text: qsTr("作品标题") }
                                Item { Layout.fillWidth: true }
                                Caption {
                                    font.family: page.theme.monoFont
                                    readonly property int count: Array.from(title.text.trim()).length
                                    color: count > page.draft.title_limit ? page.theme.error : page.theme.muted
                                    text: count + " / " + (page.draft.title_limit || 80) + qsTr(" 字")
                                }
                            }
                            UiTextField {
                                id: title
                                objectName: "deliveryTitle"
                                theme: page.theme
                                Layout.fillWidth: true
                                placeholderText: qsTr("填写作品标题")
                                text: page.draft.title || ""
                                onTextEdited: page.controller.edit("title", text)
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                Heading { text: qsTr("简介与 Staff") }
                                Item { Layout.fillWidth: true }
                                Action {
                                    leadingGlyph: "lyrics"
                                    text: qsTr("插入常用模板")
                                    trailingGlyph: "chevron_down"
                                    onClicked: templates.open()
                                    UiMenu {
                                        id: templates
                                        theme: page.theme
                                        y: parent.height + 4
                                        UiMenuItem {
                                            text: qsTr("翻唱制作")
                                            onTriggered: page.insertCredits(qsTr("原唱：\n作词 / 作曲：\n翻唱：\n混音：\n视频："))
                                        }
                                        UiMenuItem {
                                            text: qsTr("虚拟歌手翻唱")
                                            onTriggered: page.insertCredits(qsTr("原曲：\n演唱：\n调校：\n混音：\n视频："))
                                        }
                                    }
                                }
                            }
                            ScrollView {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 145
                                clip: true
                                UiTextArea {
                                    theme: page.theme
                                    id: staff
                                    objectName: "deliveryStaff"
                                    text: page.draft.description || ""
                                    placeholderText: qsTr("介绍作品，并写下参与制作的伙伴。")
                                    wrapMode: TextEdit.Wrap
                                    color: page.theme.text
                                    placeholderTextColor: page.theme.muted
                                    font.pixelSize: page.theme.fontBody
                                    padding: 10
                                    onTextChanged: if (activeFocus && text !== page.draft.description)
                                        page.controller.edit("description", text)
                                    background: Rectangle {
                                        radius: page.theme.radiusMd
                                        color: page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised
                                        border.width: staff.activeFocus ? 2 : 1
                                        border.color: staff.activeFocus ? page.theme.accent : page.theme.glassBorder
                                    }
                                }
                            }
                            Caption {
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                text: qsTr("生成发布包后会自动整理成品视频、适配封面与发布文案到同一文件夹，方便直接上传。")
                            }
                        }
                    }
                    Caption {
                        objectName: "deliveryPackBlocker"
                        Layout.fillWidth: true; wrapMode: Text.Wrap
                        visible: !!page.draft.pack_blocker
                        text: page.draft.pack_blocker || ""
                    }
                    Caption {
                        objectName: "deliveryPublishUnverified"
                        Layout.fillWidth: true; wrapMode: Text.Wrap
                        visible: page.draft.export_status === "unknown" && page.pvMode !== "remux"
                        text: qsTr("此视频不是由当前参数刚生成的，发布前建议先播一遍确认音画同步。")
                    }
                    UiDivider { theme: page.theme; Layout.fillWidth: true }
                    Flow {
                        Layout.fillWidth: true
                        Layout.preferredHeight: implicitHeight
                        spacing: 6
                        Action {
                            leadingGlyph: "copy"; text: qsTr("一键复制全部文案")
                            enabled: !!title.text.trim()
                            onClicked: page.controller.copy()
                        }
                        Action {
                            objectName: "deliveryOpenAssetsFolder"
                            glyph: "folder"
                            padding: 0
                            implicitWidth: 34; implicitHeight: 34
                            text: qsTr("打开资料文件夹")
                            enabled: !!page.draft.has_output_folder
                            onClicked: page.controller.openFolder("assets")
                        }
                        Action {
                            objectName: "deliveryBuildPack"
                            leadingGlyph: "export_file"
                            text: qsTr("生成并打开发布包")
                            primary: !!page.draft.last_mp4_path || !!page.draft.cover_path
                            enabled: !page.busy && !page.draft.pack_blocker
                            onClicked: page.controller.pack()
                        }
                    }
                }
            }
        }
        Caption {
            objectName: "deliveryMessage"
            Layout.fillWidth: true
            Layout.leftMargin: 20; Layout.rightMargin: 20
            Layout.bottomMargin: 10
            visible: !!page.draft.message && !page.busy
            text: page.draft.message || ""
            wrapMode: Text.Wrap
        }
    }

    UiDialog {
        id: framePicker
        theme: page.theme
        title: qsTr("从原视频取帧")
        width: 460
        contentItem: ColumnLayout {
            spacing: 12
            Image {
                Layout.fillWidth: true
                Layout.preferredHeight: 218
                fillMode: Image.PreserveAspectFit
                source: page.draft.cover_preview || ""
                cache: false
                asynchronous: true
            }
            UiSlider {
                id: frameTime
                theme: page.theme
                Layout.fillWidth: true
                fieldLabel: qsTr("取帧时间")
                hoverEnabled: true
                ToolTip.visible: hovered || activeFocus
                ToolTip.delay: 500
                ToolTip.text: qsTr("拖动选择要用作封面的视频画面。")
                from: 0
                to: Math.max(0.01, ((page.draft.video_info || {}).duration || 1) - 0.05)
                stepSize: 0.01
                valueText: value.toFixed(2) + " s"
                onMoved: if (!pressed && framePicker.visible && !page.busy)
                    page.controller.frame(value, false)
                onPressedChanged: if (!pressed && framePicker.visible && !page.busy)
                    page.controller.frame(value, false)
            }
            Label {
                Layout.fillWidth: true
                visible: !!page.draft.frame_error && !page.busy
                text: page.draft.frame_error || ""
                color: page.theme.error
                font.pixelSize: 12
                wrapMode: Text.Wrap
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                Action { text: qsTr("取消"); onClicked: framePicker.close() }
                Action {
                    text: qsTr("保存为封面")
                    primary: true; enabled: !page.busy
                    onClicked: { page.controller.frame(frameTime.value, true); framePicker.close() }
                }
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
        id: audioFile
        title: qsTr("选择本地音频")
        nameFilters: [qsTr("音频文件 (*.wav *.flac *.mp3 *.m4a *.aac *.ogg)")]
        onChosen: f => page.controller.pick("mix_audio_path", f)
    }
    VwaFileDialog {
        id: coverFile
        title: qsTr("选择封面图片")
        nameFilters: [qsTr("图片 (*.png *.jpg *.jpeg *.webp)")]
        onChosen: f => page.controller.pick("cover_path", f)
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
    VwaFileDialog {
        id: pvLyricsFile
        title: qsTr("选择歌词或工程文件")
        nameFilters: [qsTr("歌词与工程 (*.lrc *.srt *.vtt *.csv *.mid *.midi *.svp *.ustx *.ust *.vpr *.vprx *.vsqx *.acep *.ufdata *.ccs *.svip *.svip3 *.ds *.dspx *.tlpx *.tlp *.musicxml *.xml *.mxl)")]
        onChosen: f => page.controller.pick("pv_lyrics_path", f)
    }
}
