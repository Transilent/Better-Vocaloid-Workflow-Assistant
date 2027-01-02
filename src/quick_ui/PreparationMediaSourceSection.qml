import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import VwaTheme
import "core"

ColumnLayout {
    required property var page
    Layout.fillWidth: true
    spacing: 14
    Item {
        Layout.fillWidth: true
        visible: !page.done && !page.busy && (page.coreStarter.needed || page.isInstallingStarter)
            && !page.starterDismissed
        implicitHeight: visible ? starterContent.implicitHeight + 24 : 0
        UiCard {
            objectName: "coreStarterCard"
            theme: page.theme
            width: parent.width
            height: parent.implicitHeight
            ColumnLayout {
                id: starterContent
                x: 12
                y: 12
                width: parent.width - 24
                spacing: 8
                RowLayout {
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        PreparationControls.Caption {
                            text: page.t("选择起步方案")
                            color: page.theme.text
                            font.bold: true
                            font.pixelSize: 15
                        }
                        PreparationControls.Caption { text: page.t("只下载缺少的组件，稍后也可以单独安装。") }
                    }
                    PreparationControls.Action {
                        quiet: true
                        text: page.t("查看全部组件")
                        onClicked: page.reviewComponents()
                    }
                    PreparationControls.Action {
                        objectName: "coreStarterDismiss"
                        quiet: true
                        text: page.t("暂不提醒")
                        onClicked: page.starterDismissed = true
                    }
                }
                RowLayout {
                    visible: page.isInstallingStarter
                    PreparationControls.Caption {
                        color: page.theme.accent
                        text: page.isInstallingStarter
                            ? page.activeBundle.title + " (" + page.activeBundle.step + "/" + page.activeBundle.total
                                + ") · " + (page.starterOperation.detail || page.t("正在安装…")) : ""
                    }
                    PreparationControls.Action {
                        objectName: "coreStarterCancel"
                        text: page.t("取消安装")
                        enabled: !!page.starterOperation.canCancel && !page.starterOperation.cancelling
                        onClicked: page.controller.cancelOperation()
                    }
                }
                GridLayout {
                    Layout.fillWidth: true
                    columns: page.width >= 960 ? 3 : 1
                    columnSpacing: 8
                    Repeater {
                        model: page.coreStarter.needed && !page.starterDismissed ? page.coreStarter.bundles : []
                        delegate: UiSurface {
                            id: scenario
                            required property var modelData
                            readonly property var bundle: modelData
                            objectName: "coreStarterScenario_" + bundle.id
                            theme: page.theme
                            tier: "recessed"
                            radius: page.theme.radiusMd
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.preferredWidth: 1
                            implicitHeight: scenarioContent.implicitHeight + 20
                            borderColor: page.activeBundle.id === bundle.id
                                ? page.theme.accent
                                : (page.theme.glassBorderSubtle !== undefined ? page.theme.glassBorderSubtle : page.theme.line)
                            ColumnLayout {
                                id: scenarioContent
                                anchors.fill: parent
                                anchors.margins: 10
                                RowLayout {
                                    PreparationControls.Caption {
                                        color: page.theme.text
                                        font.bold: true
                                        wrapMode: Text.Wrap
                                        text: page.t(scenario.bundle.title)
                                    }
                                    UiBadge { theme: page.theme; text: page.t(scenario.bundle.badge) }
                                }
                                PreparationControls.Caption {
                                    Layout.fillHeight: true
                                    wrapMode: Text.Wrap
                                    text: page.t(scenario.bundle.summary)
                                }
                                RowLayout {
                                    PreparationControls.Caption {
                                        color: scenario.bundle.low_space ? page.theme.error : page.theme.muted
                                        text: {
                                            const b = scenario.bundle
                                            if (b.status === "ready") return page.t("已就绪")
                                            if (b.low_space) return page.t("空间不足")
                                            if (!b.can_install || !b.download_bytes) return page.t(b.status_text)
                                            return page.t("下载 {0}").replace("{0}", Qt.locale().formattedDataSize(b.download_bytes, 1))
                                        }
                                    }
                                    PreparationControls.Action {
                                        objectName: "coreStarterInstall_" + scenario.bundle.id
                                        primary: scenario.bundle.id === "starter_zh"
                                        text: page.t("一键安装")
                                        enabled: scenario.bundle.can_install && !scenario.bundle.low_space
                                            && !page.controller.componentBusy && !page.controller.loading && !page.activeBundle.active
                                        onClicked: page.controller.installComponentBundle(scenario.bundle.id)
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    UiSegmentedControl {
        objectName: "preparationMode"
        theme: page.theme
        Layout.fillWidth: true
        enabled: !page.locked
        labels: [page.t("从音频扒谱"), page.t("已有工程注入原唱")]
        currentIndex: page.injecting ? 1 : 0
        onActivated: index => {
            if (currentIndex !== index)
                page.set("preparation_mode", index ? "inject" : "transcribe")
        }
    }
    ColumnLayout {
        visible: page.injected
        Layout.fillWidth: true
        UiBadge { theme: page.theme; text: page.t("100% 原音符完整保留") }
        Label {
            Layout.fillWidth: true
            color: page.theme.text
            wrapMode: Text.Wrap
            text: page.t("全局偏移 {0} ms · 移调 {1} 半音 · 八度偏移 {2} · 对齐 {3} 句")
                .replace("{0}", page.receipt.offset_ms ?? 0).replace("{1}", page.receipt.transpose ?? 0)
                .replace("{2}", page.receipt.octaves ?? 0).replace("{3}", page.receipt.phrases ?? 0)
        }
        NegotiationReceiptCard {
            objectName: "preparationInjectionReceipt"
            theme: page.theme
            Layout.fillWidth: true
            showCounts: true
            receipt: {
                const result = page.receipt
                const names = {pitch: page.t("音高线"), loudness: page.t("响度/力度"),
                    tension: page.t("张力"), breathiness: page.t("气声"),
                    voicing: page.t("实声比例"), falsetto: page.t("真假声")}
                const label = key => names[key] || key
                const direct = result.pitch_written ? ["pitch"] : []
                return {available: !!result.available, direct: direct.concat(result.direct || []).map(label),
                    approximated: (result.approximated || []).map(label),
                    unsupported: (result.unsupported || []).map(label),
                    skipped: (result.skipped || []).map(label)}
            }
        }
    }
    Loader {
        Layout.fillWidth: true
        active: page.injecting
        visible: active
        sourceComponent: PreparationControls.Group {
            visible: page.injecting
            title: page.t("已有工程")
            PreparationControls.Setting {
                objectName: "preparationScoreSlot"
                title: page.name(page.draft.score_path) || page.t("拖入工程或选择文件")
                detail: "SVP · USTX · ACEP · VPR · VPRX · VSQX"
                helpText: page.draft.score_path || ""
                action: PreparationControls.Action {
                    text: page.t("选择工程…")
                    leadingGlyph: "folder"
                    enabled: !page.locked && !page.controller.handoffBusy
                    onClicked: page.scoreDialog.open()
                }
                DropArea {
                    anchors.fill: parent
                    enabled: !VwaTheme.hasActiveModal && !page.locked && !page.controller.handoffBusy
                    onDropped: drop => {
                        if (drop.hasUrls && drop.urls.length === 1) {
                            page.controller.chooseInjectionScore(drop.urls[0])
                            drop.acceptProposedAction()
                        }
                    }
                }
            }
            Label {
                Layout.fillWidth: true
                Layout.margins: 12
                wrapMode: Text.Wrap
                color: page.theme.muted
                text: page.t("100% 保留你的原音符与歌词，仅自动对齐偏移与移调并写入原唱白盒参数")
            }
        }
    }
    PreparationControls.Group {
        title: page.t("放入歌曲")
        ColumnLayout {
            Layout.fillWidth: true
            Layout.margins: 12
            spacing: 9
            UiG2Rect {
                id: mediaDropWell
                Layout.fillWidth: true
                Layout.preferredHeight: 74
                radius: page.theme.radiusLg
                fillColor: mediaDrop.containsDrag ? page.theme.glassSelected
                    : mediaDropHover.hovered && page.theme.glassEnabled ? page.theme.glassControlHover
                    : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
                borderWidth: mediaDrop.containsDrag ? 1.5 : 1
                borderColor: mediaDrop.containsDrag ? page.theme.accent
                    : (mediaDropHover.hovered && page.theme.dark && page.theme.glassEnabled
                        ? Qt.rgba(1, 1, 1, 0.17) : page.theme.glassBorder)
                scale: mediaDrop.containsDrag && !page.theme.reduceMotion ? 1.012 : 1.0
                Behavior on scale {
                    enabled: !page.theme.reduceMotion
                    NumberAnimation {
                        duration: mediaDrop.containsDrag ? 130 : 165
                        easing.type: mediaDrop.containsDrag ? Easing.OutCubic : Easing.OutBack
                        easing.overshoot: 1.12
                    }
                }
                Behavior on fillColor {
                    enabled: !page.theme.reduceMotion
                    ColorAnimation { duration: 120 }
                }
                Behavior on borderColor {
                    enabled: !page.theme.reduceMotion
                    ColorAnimation { duration: 120 }
                }
                HoverHandler { id: mediaDropHover }
                Rectangle {
                    visible: page.theme.glassEnabled
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                    height: 1; color: page.theme.glassSpecular
                }
                RowLayout {
                    anchors.fill: parent
                    anchors.margins: 12
                    spacing: 12
                    UiG2Rect {
                        Layout.preferredWidth: 42; Layout.preferredHeight: 42
                        radius: VwaTheme.radiusMd
                        fillColor: page.theme.glassSelected
                        borderWidth: 1
                        borderColor: page.theme.dark ? Qt.rgba(0.68, 0.56, 1.0, 0.25) : Qt.rgba(0.39, 0.27, 0.83, 0.18)
                        UiIcon {
                            anchors.centerIn: parent
                            anchors.verticalCenterOffset: (mediaDrop.containsDrag || mediaDropHover.hovered) && !page.theme.reduceMotion ? -1.5 : 0
                            Behavior on anchors.verticalCenterOffset {
                                enabled: !page.theme.reduceMotion
                                NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
                            }
                            width: 20; height: 20
                            glyph: "music_note"; tint: page.theme.accent
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        PreparationControls.Caption {
                            fullText: page.draft.input_mode === "local" ? page.draft.music_path || "" : ""
                            font.bold: true; font.pixelSize: 14; color: page.theme.text
                            elide: Text.ElideRight; textFormat: Text.PlainText
                            text: page.importing ? page.t("使用已有分轨")
                                : page.draft.input_mode === "local" && page.draft.music_name
                                    ? page.draft.music_name : page.t("拖入音频或视频")
                        }
                        PreparationControls.Caption {
                            text: page.injecting ? page.t("选择与工程对应的一首歌曲，或粘贴 B 站链接。")
                                                 : page.t("可一次放入多首歌曲，也可粘贴 B 站链接。")
                        }
                    }
                    PreparationControls.Action {
                        visible: page.draft.input_mode === "local" && !!page.draft.music_name
                        enabled: !page.locked
                        quiet: true
                        glyph: "close"
                        padding: 0
                        implicitWidth: 32; implicitHeight: 32
                        text: page.t("清除")
                        onClicked: page.controller.clearMusic()
                    }
                    PreparationControls.Action {
                        objectName: "choosePreparationMusic"
                        enabled: !page.locked
                        leadingGlyph: "folder"
                        text: page.t("选择本地文件…")
                        onClicked: page.mediaDialog.open()
                    }
                }
                DropArea {
                    id: mediaDrop
                    anchors.fill: parent
                    enabled: !VwaTheme.hasActiveModal && !page.locked
                    onDropped: event => { if (event.hasUrls) page.controller.acceptPreparationFiles(event.urls) }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                UiTextField {
                    id: videoInput
                    objectName: "preparationBilibiliInput"
                    Layout.fillWidth: true
                    theme: page.theme
                    leadingGlyph: "link"
                    enabled: !page.locked
                    placeholderText: page.t("粘贴 B 站 BV 号或视频链接…")
                    hoverEnabled: true
                    ToolTip.visible: hovered && !!text
                    ToolTip.delay: 500
                    ToolTip.text: text
                    text: page.draft.input_mode === "bilibili" ? page.draft.source || "" : ""
                    onTextEdited: previewTimer.restart()
                    onAccepted: { previewTimer.stop(); page.submitVideo(text) }
                    Timer {
                        id: previewTimer
                        interval: 460
                        onTriggered: if (!videoInput.text || page.isVideo(videoInput.text)) page.submitVideo(videoInput.text)
                    }
                }
                PreparationControls.Action {
                    objectName: "preparationPasteLink"
                    glyph: "clipboard"; text: page.t("粘贴")
                    enabled: videoInput.enabled && videoInput.canPaste
                    onClicked: videoInput.paste()
                }
                PreparationControls.Action {
                    objectName: "preparationDownloadSettings"
                    quiet: true
                    enabled: !page.locked
                    text: page.t("下载设置…")
                    helpText: page.t("配置 B 站登录状态、连接超时、重试次数，或查找并复用同 BV 已下载原视频。")
                    onClicked: page.sourceDialogLoader.ensure().openPane("download")
                }
            }
            RowLayout {
                Layout.fillWidth: true
                visible: page.draft.input_mode === "bilibili" && page.isVideo(page.draft.source)
                Image {
                    Layout.preferredWidth: 65; Layout.preferredHeight: 38
                    visible: status === Image.Ready
                    source: page.preview.cover || ""
                    asynchronous: true
                    fillMode: Image.PreserveAspectCrop
                }
                PreparationControls.Caption {
                    text: (page.preview.title || (page.source.busy ? page.t("正在读取视频资料…") : page.draft.source))
                        + (page.preview.seconds ? " · " + Math.floor(page.preview.seconds / 60)
                            + ":" + String(page.preview.seconds % 60).padStart(2, "0") : "")
                }
                PreparationControls.Action {
                    visible: (page.source.downloads || []).length > 0
                    enabled: !page.locked
                    leadingGlyph: "refresh"
                    selected: !!page.source.selectedDownload
                    text: page.t("用之前下过的原视频")
                    onClicked: page.sources.selectDownload(page.source.downloads[0].job)
                }
                PreparationControls.Action {
                    quiet: true
                    enabled: !page.locked
                    glyph: "lock"
                    padding: 0
                    implicitWidth: 32; implicitHeight: 32
                    text: page.t("导入 B 站登录文件…")
                    onClicked: page.cookies.open()
                }
            }
            PreparationControls.Action {
                quiet: true
                disclosure: page.showStems ? 1 : 0
                text: page.t("已有干声？跳过分离直接导入（WAV）")
                onClicked: page.showStems = !page.showStems
            }
            ColumnLayout {
                Layout.fillWidth: true
                visible: page.showStems
                readonly property var extraVocalKeys: {
                    var stemsMap = page.draft.imported_stems || ({})
                    return Object.keys(stemsMap)
                        .filter(k => /^vocal_[1-9][0-9]*$/.test(k) && !!stemsMap[k])
                        .sort((a, b) => Number(a.split("_")[1]) - Number(b.split("_")[1]))
                }
                function nextExtraVocalKey() {
                    var stemsMap = page.draft.imported_stems || ({})
                    for (var idx = 1; idx <= 16; ++idx) {
                        var candidate = "vocal_" + idx
                        if (!stemsMap[candidate]) return candidate
                    }
                    return ""
                }
                Repeater {
                    model: [{key: "lead", label: "人声干声 WAV"}, {key: "instrumental", label: "伴奏 WAV（可选）"},
                            {key: "backing", label: "和声 WAV（可选）"}]
                    delegate: PreparationControls.Setting {
                        required property var modelData
                        title: page.t(modelData.label)
                        detail: page.name((page.draft.imported_stems || {})[modelData.key])
                        helpText: (page.draft.imported_stems || {})[modelData.key] || ""
                        action: PreparationControls.Action {
                            enabled: !page.locked
                            leadingGlyph: "folder"
                            text: page.t("选择 WAV…")
                            onClicked: { page.stemKey = modelData.key; page.stems.open() }
                        }
                    }
                }
                Repeater {
                    model: parent.extraVocalKeys
                    delegate: PreparationControls.Setting {
                        required property string modelData
                        title: page.t("额外干声") + " " + modelData.split("_")[1]
                        detail: page.name((page.draft.imported_stems || {})[modelData])
                        helpText: (page.draft.imported_stems || {})[modelData] || ""
                        action: RowLayout {
                            spacing: 6
                            PreparationControls.Action {
                                enabled: !page.locked
                                quiet: true
                                text: page.t("更换…")
                                onClicked: { page.stemKey = modelData; page.stems.open() }
                            }
                            PreparationControls.Action {
                                enabled: !page.locked
                                quiet: true
                                text: page.t("移除")
                                onClicked: page.controller.chooseStem(modelData, "")
                            }
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    PreparationControls.Action {
                        objectName: "addExtraVocalStem"
                        visible: !page.injecting
                        enabled: !page.locked && !!parent.parent.nextExtraVocalKey()
                        quiet: true
                        leadingGlyph: "plus"
                        text: page.t("添加更多干声轨…")
                        helpText: page.t("支持导入任意多条人声干声，自动按与主唱音程归类为上/下和声或八度轨。")
                        onClicked: {
                            var nextKey = parent.parent.nextExtraVocalKey()
                            if (nextKey) { page.stemKey = nextKey; page.stems.open() }
                        }
                    }
                    PreparationControls.Action {
                        visible: page.importing
                        quiet: true
                        text: page.t("改用歌曲文件")
                        onClicked: page.set("voice_mode", "dual")
                    }
                }
            }
        }
    }
    Loader {
        Layout.fillWidth: true
        active: page.queue.length > 0
        visible: active
        sourceComponent: PreparationControls.Group {
            objectName: "preparationQueue"
            visible: page.queue.length > 0
            title: page.t("等待处理")
            RowLayout {
                Layout.fillWidth: true
                Layout.leftMargin: 12; Layout.rightMargin: 12
                PreparationControls.Caption { text: page.t("{0} 首待处理").replace("{0}", page.queue.length) }
                PreparationControls.Action {
                    objectName: "clearPreparationQueue"
                    quiet: true
                    text: page.t("清空队列")
                    helpText: page.t("移除所有等待歌曲，保留正在处理的歌曲。")
                    onClicked: page.controller.ux.clearPrepQueue()
                }
            }
            Repeater {
                model: page.queue.length
                delegate: RowLayout {
                    id: queued
                    required property int index
                    readonly property var entry: page.queue[index] || ({})
                    Layout.fillWidth: true
                    Layout.leftMargin: 12; Layout.rightMargin: 12
                    Layout.preferredHeight: 39
                    spacing: 5
                    PreparationControls.Caption {
                        fullText: queued.entry.music_path
                        text: queued.entry.fileName || queued.entry.title
                        color: page.theme.text
                    }
                    PreparationControls.Action {
                        objectName: "preparationQueueUp_" + queued.index
                        quiet: true; glyph: "chevron_up"; text: page.t("上移")
                        enabled: queued.index > 0
                        onClicked: page.controller.ux.moveQueuedPreparation(queued.entry.id, -1)
                    }
                    PreparationControls.Action {
                        objectName: "preparationQueueDown_" + queued.index
                        quiet: true; glyph: "chevron_down"; text: page.t("下移")
                        enabled: queued.index + 1 < page.queue.length
                        onClicked: page.controller.ux.moveQueuedPreparation(queued.entry.id, 1)
                    }
                    PreparationControls.Action {
                        objectName: "preparationQueueRemove_" + queued.index
                        quiet: true; glyph: "close"; text: page.t("移出队列")
                        onClicked: page.controller.ux.removeQueuedPreparation(queued.entry.id)
                    }
                }
            }
        }
    }
    Loader {
        Layout.fillWidth: true
        active: page.stages.length > 0 && (page.busy || page.task.can_retry)
        visible: active
        sourceComponent: PreparationControls.Group {
            objectName: "preparationStages"
            visible: page.stages.length > 0 && (page.busy || page.task.can_retry)
            title: page.t("准备进度")
            Repeater {
                model: page.stages
                delegate: RowLayout {
                    required property var modelData
                    readonly property string tone: page.stepState(modelData)
                    objectName: "preparationStage_" + modelData.key
                    Layout.fillWidth: true
                    Layout.leftMargin: 12; Layout.rightMargin: 12
                    Layout.preferredHeight: 31
                    spacing: 8
                    UiStatusDot { theme: page.theme; state: parent.tone }
                    PreparationControls.Caption { text: parent.modelData.label; color: page.theme.text }
                    UiBadge {
                        theme: page.theme
                        text: page.stepStatus(parent.modelData)
                        ink: parent.tone === "error" ? page.theme.error : parent.tone === "ready" ? page.theme.success : parent.tone === "warning" ? page.theme.warning : page.theme.muted
                    }
                }
            }
            RowLayout {
                visible: page.busy
                Layout.fillWidth: true
                Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 8; Layout.topMargin: 2
                spacing: 7
                PreparationControls.Caption {
                    text: page.task.state === "pausing" ? page.t("正在等待当前安全断点并暂停，已完成步骤将保留…")
                        : page.task.state === "cancelling" ? page.t("正在取消，已完成步骤将保留…")
                        : page.t("可随时安全暂停并保留中间结果，稍后从断点继续。")
                }
                PreparationControls.Action {
                    objectName: "pausePreparation"
                    enabled: page.task.state === "running"
                    text: page.task.state === "pausing" ? page.t("正在暂停…") : page.t("安全暂停")
                    helpText: page.t("在当前安全断点暂停并保留已完成步骤，后续可直接继续处理。")
                    onClicked: page.controller.pausePreparation()
                }
                PreparationControls.Action {
                    objectName: "cancelPreparation"
                    quiet: true
                    enabled: page.task.state === "running" || page.task.state === "pausing"
                    text: page.t("取消")
                    onClicked: page.controller.cancelPreparation()
                }
            }
        }
    }
}
