import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Rectangle {
    id: page
    objectName: "projectConvertPage"
    required property QtObject theme
    required property QtObject controller
    readonly property var view: controller.view
    readonly property var catalog: controller.catalog
    readonly property var source: view.source || ({})
    readonly property var coreFormats: catalog.outputCoreFormats || []
    readonly property var extraFormats: (catalog.outputExtendedFormats || []).concat(catalog.outputLyricsFormats || [])
    readonly property var selectedExtraFormat: extraFormats.find(row => row.id === view.targetFormat) || null
    readonly property var selectedFormatSpec: coreFormats.find(row => row.id === view.targetFormat) || selectedExtraFormat || null
    property bool moreOptions: false
    property bool showMoreFormats: false
    readonly property var softwareSuffix: ({
        svp: "SVP · SynthV", ustx: "USTX · OpenUtau", vpr: "VPR · V5/V6", vprx: "VPRX · V7",
        vsqx: "VSQX · V3/V4", acep: "ACEP · ACE", ufdata: "UFData", mid: "MIDI",
        ust: "UST · UTAU", svip: "SVIP · X Studio", ccs: "CCS · CeVIO",
        ds: "DS · DiffSinger", dspx: "DSPX · OpenVPI", tlpx: "TLPX · TuneLab"
    })
    function formatButtonText(spec) {
        if (!spec) return ""
        return softwareSuffix[spec.id] || spec.shortLabel || String(spec.id || "").toUpperCase()
    }
    onSelectedExtraFormatChanged: if (selectedExtraFormat) showMoreFormats = true
    Component.onCompleted: if (selectedExtraFormat) showMoreFormats = true
    color: theme.pageBackground ?? theme.bgBase
    function t(text) { return quickTranslation.text(text) }

    component Action: UiButton {
        theme: page.theme
        explainTruncation: true
        helpText: leadingGlyph || trailingGlyph || glyph || disclosure >= 0 ? text : ""
    }
    component Setting: UiSettingRow { theme: page.theme; explainTruncation: true }
    component Toggle: UiCheckBox {
        property string helpText: text
        ToolTip.visible: (hovered || visualFocus) && !!helpText
        ToolTip.delay: 500
        ToolTip.text: helpText
    }
    component Caption: Label {
        HoverHandler { id: labelHover; enabled: parent.truncated }
        ToolTip.visible: labelHover.hovered
        ToolTip.delay: 500
        ToolTip.text: text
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
                anchors.leftMargin: 14
                anchors.rightMargin: 14
                spacing: 12
                Label { text: page.t("虚拟歌手工程格式互转"); font.pixelSize: 18; font.bold: true; color: page.theme.text }
                Caption {
                    Layout.fillWidth: true
                    text: page.t("支持 SVP、USTX、VPR、VPRX、VSQX、ACEP、MIDI 等格式")
                    color: page.theme.muted; font.pixelSize: 12; elide: Text.ElideRight
                }
                Action {
                    objectName: "convertSendAce"
                    visible: !!page.view.hasSource
                    enabled: !!page.view.aceEligible && !page.view.busy
                    text: page.t("发送到 ACE Studio")
                    onClicked: page.controller.openAce()
                }
                Action {
                    visible: !!page.view.hasSource && !page.view.busy
                    theme: page.theme; leadingGlyph: "folder"; quiet: true
                    text: page.t("更换工程")
                    onClicked: sourceFileDialog.open()
                }
            }
            UiDivider { theme: page.theme; anchors.bottom: parent.bottom; anchors.left: parent.left; anchors.right: parent.right }
        }
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true
            DropArea {
                id: drop
                anchors.fill: parent
                enabled: !page.view.busy
                onDropped: event => {
                    if (event.hasUrls && event.urls.length) page.controller.loadSource(event.urls[0])
                }
            }
            Flickable {
                id: scroll
                anchors.fill: parent
                contentWidth: width
                contentHeight: form.implicitHeight + 36
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: UiScrollBar { theme: page.theme }
                ColumnLayout {
                    id: form
                    width: Math.min(1060, scroll.width - 40)
                    anchors.horizontalCenter: parent.horizontalCenter
                    y: 18
                    spacing: 16
                    UiGroupedSection {
                        Layout.fillWidth: true
                        theme: page.theme
                        title: page.t(page.view.hasSource ? "源工程体检" : "源工程文件")
                        Rectangle {
                            visible: !page.view.hasSource
                            Layout.fillWidth: true
                            Layout.margins: 10
                            Layout.preferredHeight: 74
                            radius: page.theme.radiusLg
                            color: drop.containsDrag ? page.theme.glassSelected
                                : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
                            border.width: drop.containsDrag ? 1.5 : 1
                            border.color: drop.containsDrag ? page.theme.accent : page.theme.glassBorder
                            Rectangle {
                                visible: page.theme.glassEnabled
                                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                anchors.leftMargin: parent.radius; anchors.rightMargin: parent.radius; anchors.topMargin: 1
                                height: 1; color: page.theme.glassSpecular
                            }
                            RowLayout {
                                anchors.fill: parent
                                anchors.margins: 14
                                spacing: 12
                                Rectangle {
                                    Layout.preferredWidth: 40; Layout.preferredHeight: 40
                                    radius: page.theme.radiusMd
                                    color: Qt.rgba(page.theme.accent.r, page.theme.accent.g, page.theme.accent.b, page.theme.dark ? 0.16 : 0.12)
                                    border.width: 1
                                    border.color: Qt.rgba(page.theme.accent.r, page.theme.accent.g, page.theme.accent.b, 0.28)
                                    UiIcon {
                                        anchors.centerIn: parent; width: 20; height: 20
                                        glyph: "nav_convert"; tint: page.theme.accent
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 2
                                    Label {
                                        text: page.t(page.view.busy ? "正在读取工程…" : "拖入虚拟歌手工程文件")
                                        color: page.theme.text; font.pixelSize: 14; font.bold: true
                                    }
                                    Caption {
                                        Layout.fillWidth: true
                                        text: page.t("选择要转换的轨道，另存为新格式。原文件会保留。")
                                        color: page.theme.muted; font.pixelSize: 12; elide: Text.ElideRight
                                    }
                                }
                                Action {
                                    theme: page.theme; primary: true; leadingGlyph: "folder"
                                    enabled: !page.view.busy
                                    text: page.t("选择工程文件…")
                                    onClicked: sourceFileDialog.open()
                                }
                            }
                        }
                        Setting {
                            visible: !!page.view.hasSource
                            Layout.fillWidth: true
                            theme: page.theme
                            title: String(page.source.fileName || "")
                            helpText: String(page.source.path || "")
                            detail: [page.source.formatLabel,
                                page.source.tempoSummary,
                                page.t("{0} 条轨道").replace("{0}", (page.source.vocalTrackCount || 0) + (page.source.instrumentalTrackCount || 0)),
                                page.t("{0} 个音符").replace("{0}", page.source.totalNotes || 0)
                            ].filter(Boolean).join(" · ")
                            action: RowLayout {
                                Action {
                                    theme: page.theme; quiet: true; leadingGlyph: "folder"
                                    enabled: !page.view.busy
                                    text: page.t("更换工程")
                                    onClicked: sourceFileDialog.open()
                                }
                                Action {
                                    theme: page.theme; quiet: true; glyph: "close"
                                    enabled: !page.view.busy
                                    text: page.t("清除")
                                    onClicked: page.controller.clearSource()
                                }
                            }
                        }
                        Repeater {
                            model: page.view.warnings || []
                            delegate: Label {
                                required property var modelData
                                Layout.fillWidth: true; Layout.margins: 10
                                color: page.theme.warning; wrapMode: Text.Wrap
                                textFormat: Text.PlainText
                                text: page.t(typeof modelData === "string" ? modelData : (modelData.message || modelData.text || ""))
                            }
                        }
                    }
                    GridLayout {
                        Layout.fillWidth: true
                        columns: width >= 780 ? 2 : 1
                        columnSpacing: 16
                        rowSpacing: 16
                        UiGroupedSection {
                            Layout.fillWidth: true
                            Layout.alignment: Qt.AlignTop
                            theme: page.theme
                            title: page.t("转换哪些轨道")
                            Label {
                                visible: !page.view.hasSource
                                Layout.fillWidth: true; Layout.margins: 12
                                color: page.theme.muted; font.pixelSize: 12; wrapMode: Text.Wrap
                                text: page.t("放入或选择源工程后，可在此勾选需要转换的人声轨与伴奏轨。")
                            }
                            Setting {
                                visible: !!page.view.hasSource
                                Layout.fillWidth: true
                                theme: page.theme
                                title: page.t("已选 {0} 条人声轨").replace("{0}", page.view.selectedVocalCount || 0)
                                action: RowLayout {
                                    Action {
                                        objectName: "selectLeadOnly"
                                        theme: page.theme; quiet: true
                                        text: page.t("仅选主唱")
                                        helpText: page.t("只转换主唱，其他人声轨暂时不选。")
                                        enabled: !page.view.busy && (page.view.tracks || []).some(row => row.kind === "vocal")
                                        onClicked: page.controller.selectLeadOnly()
                                    }
                                    Action {
                                        theme: page.theme; quiet: true
                                        text: page.t("全选")
                                        enabled: !page.view.busy
                                        onClicked: page.controller.selectAllVocals()
                                    }
                                }
                            }
                            Repeater {
                                model: page.view.hasSource ? page.view.tracks : []
                                delegate: Setting {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    theme: page.theme
                                    title: String(modelData.name)
                                    detail: page.t("{0} 个音符").replace("{0}", modelData.noteCount || 0)
                                    action: Toggle {
                                        theme: page.theme
                                        enabled: !page.view.busy
                                        checked: modelData.kind === "vocal" ? !!modelData.selected : !!page.view.includeInstrumental
                                        Accessible.name: String(modelData.name)
                                        helpText: String(modelData.name) + " · "
                                            + page.t(modelData.kind === "vocal"
                                                ? (checked ? "已选人声轨" : "未选人声轨")
                                                : (checked ? "保留伴奏轨" : "不保留伴奏轨"))
                                        onToggled: modelData.kind === "vocal" ? page.controller.toggleVocalTrack(modelData.vocalIndex)
                                            : page.controller.setIncludeInstrumental(checked)
                                    }
                                }
                            }
                        }
                        UiGroupedSection {
                            Layout.fillWidth: true
                            Layout.alignment: Qt.AlignTop
                            theme: page.theme
                            title: page.t("转成什么格式")
                            ColumnLayout {
                                Layout.fillWidth: true
                                Layout.margins: 10
                                spacing: 8
                                Flow {
                                    Layout.fillWidth: true; spacing: 6
                                    Repeater {
                                        model: page.coreFormats
                                        delegate: FormatButton {}
                                    }
                                    Action {
                                        objectName: "convertMoreFormatsToggle"
                                        quiet: true
                                        disclosure: page.showMoreFormats ? 1 : 0
                                        text: page.selectedExtraFormat
                                            ? page.t("更多格式（{0}）").replace("{0}", page.selectedExtraFormat.shortLabel || "")
                                            : page.t("更多格式")
                                        onClicked: page.showMoreFormats = !page.showMoreFormats
                                    }
                                }
                                Flow {
                                    Layout.fillWidth: true; spacing: 6
                                    visible: page.showMoreFormats
                                    Repeater {
                                        model: page.extraFormats
                                        delegate: FormatButton {}
                                    }
                                }
                                Label {
                                    visible: !!(page.selectedFormatSpec && page.selectedFormatSpec.note)
                                    Layout.fillWidth: true
                                    wrapMode: Text.Wrap
                                    color: page.theme.muted
                                    font.pixelSize: 12
                                    text: page.selectedFormatSpec && page.selectedFormatSpec.note
                                        ? page.t(page.selectedFormatSpec.note) : ""
                                }
                            }
                            Toggle {
                                Layout.fillWidth: true; Layout.margins: 10
                                theme: page.theme
                                enabled: !page.view.busy
                                checked: !!page.view.exportLyrics
                                text: page.t("同时导出 LRC / SRT 歌词文件")
                                helpText: page.t("为已选人声轨生成带时间的歌词文件。")
                                onToggled: page.controller.setExportLyrics(checked)
                            }
                            UiInspectorSection {
                                Layout.fillWidth: true
                                theme: page.theme
                                title: page.t("音高、歌词与分轨选项")
                                expanded: false
                                Toggle {
                                    theme: page.theme; text: page.t("保留原音高曲线")
                                    helpText: page.t("在目标格式支持时带上原工程的音高变化。")
                                    checked: page.view.pitchMode === "keep"; enabled: !page.view.busy
                                    onToggled: page.controller.setPitchMode(checked ? "keep" : "strip")
                                }
                                Toggle {
                                    theme: page.theme; text: page.t("按目标格式调整歌词")
                                    helpText: page.t("按新工程的规则调整歌词写法。")
                                    checked: page.view.lyricMode === "adapt"; enabled: !page.view.busy
                                    onToggled: page.controller.setLyricMode(checked ? "adapt" : "raw")
                                }
                                Toggle {
                                    theme: page.theme; text: page.t("每条人声轨单独存为一个文件")
                                    helpText: page.t("让每条已选人声轨各保存为一个独立文件。")
                                    checked: !!page.view.splitTracks; enabled: !page.view.busy
                                    onToggled: page.controller.setSplitTracks(checked)
                                }
                            }
                        }
                    }
                    UiGroupedSection {
                        Layout.fillWidth: true
                        theme: page.theme
                        title: page.t("输出与转换")
                        Setting {
                            Layout.fillWidth: true
                            theme: page.theme
                            title: page.t("输出位置")
                            helpText: page.view.outputDir || ""
                            detail: page.view.outputDir || page.t("与原文件同目录，自动另取文件名")
                            action: Action {
                                theme: page.theme; leadingGlyph: "folder"
                                enabled: !page.view.busy
                                text: page.t("更改输出目录…")
                                onClicked: outputFolderDialog.open()
                            }
                        }
                    }
                    ProjectConvertReceiptCard {
                        Layout.fillWidth: true
                        visible: !!page.view.hasReceipt
                        theme: page.theme; controller: page.controller
                        receipt: page.view.receipt || ({}); s: page.theme.scale
                    }
                }
            }
        }
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 52
            color: page.theme.glassChrome
            Rectangle {
                visible: page.theme.glassEnabled
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                height: 1; color: page.theme.glassSpecular
            }
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 18; anchors.rightMargin: 18
                Caption {
                    Layout.fillWidth: true
                    color: page.view.error ? page.theme.error : page.theme.muted
                    font.pixelSize: 12; elide: Text.ElideRight
                    textFormat: Text.PlainText
                    objectName: "convertFooterNotice"
                    text: page.view.busy ? page.t("正在处理工程…")
                        : (page.view.notice ? String(page.view.notice)
                            : (!page.view.runtimeAvailable && !page.view.nativeFormat ? page.t("缺少 LibreSVIP 工程互转运行库。请用 VWA 安装程序修复当前安装。") : ""))
                }
                Action {
                    objectName: "convertRuntimeSupport"
                    theme: page.theme; quiet: true; leadingGlyph: "activity"
                    visible: !page.view.runtimeAvailable && !page.view.nativeFormat
                    text: page.t("打开支持与诊断")
                    onClicked: page.controller.openRuntimeSupport()
                }
                Action { theme: page.theme; visible: page.view.busy; leadingGlyph: "close"; text: page.t("取消"); onClicked: page.controller.cancel() }
                Action {
                    objectName: "convertSaveOriginal"
                    theme: page.theme; quiet: true; leadingGlyph: "save"
                    visible: !!page.view.canSaveCopy
                    helpText: page.t("在源目录按原字节另存，不使用转换设置。")
                    text: page.t("原样另存")
                    onClicked: page.controller.saveOriginalCopy()
                }
                Action {
                    objectName: "convertStart"
                    theme: page.theme; primary: true; leadingGlyph: "nav_convert"
                    visible: !!page.view.hasSource && !page.view.busy
                    enabled: !!page.view.canConvert
                    text: page.t(page.view.nativeFormat === "mid" ? "按 MIDI 事件保存"
                        : page.view.nativeFormat === "ustx" ? "按原生 USTX 保存"
                        : page.view.nativeFormat === "musicxml" ? "按原谱保存 MusicXML"
                        : (page.view.source && page.view.source.format === page.view.targetFormat) ? "重建同格式工程"
                        : page.view.hasReceipt ? "再次转换" : "开始转换")
                    onClicked: {
                        if ((page.view.knownLosses || []).length) lossReview.open()
                        else page.controller.startConvert()
                    }
                }
            }
            UiDivider { theme: page.theme; anchors.top: parent.top; anchors.left: parent.left; anchors.right: parent.right }
        }
    }
    UiDialog {
        id: aceDialog
        objectName: "aceBridgeDialog"
        theme: page.theme
        visible: !!(page.view.aceOpen && page.visible)
        title: page.t("发送到 ACE Studio · 实验性")
        width: Math.min(page.width - 24, 540 * theme.scale)
        closePolicy: Popup.NoAutoClose
        onOpened: {
            if (!page.view.busy && !page.view.aceReady && !page.view.aceSent) {
                tempo.checked = false
                meter.checked = false
                position.text = page.view.selectedVocalCount > 1 ? '1.1.0' : ''
            }
        }
        contentItem: ColumnLayout {
            spacing: 12
            Label {
                Layout.fillWidth: true
                text: (page.source.fileName || "") + "  ·  " + page.t("已选 {0} 轨").replace("{0}", page.view.selectedVocalCount)
                color: page.theme.text
                textFormat: Text.PlainText
                elide: Text.ElideMiddle
            }
            Label {
                Layout.fillWidth: true
                visible: !page.view.aceSent
                text: page.t("请打开并保存目标工程。仅新增人声轨，不带伴奏或音色参数。发送时请勿切换工程或编辑音轨。")
                color: page.theme.muted
                wrapMode: Text.Wrap
            }
            Label {
                Layout.fillWidth: true
                visible: !page.view.aceSent && page.view.pitchMode !== "keep"
                text: page.t("已关闭保留音高。需要音高线时，请返回互转选项开启。")
                color: page.theme.warningInk
                wrapMode: Text.Wrap
            }
            UiTextField {
                id: position
                objectName: "acePosition"
                theme: page.theme
                Layout.fillWidth: true
                visible: !!page.view.aceReady
                placeholderText: page.t("位置如 4.1.0，多轨留空从 1.1.0 开始")
            }
            Flow {
                visible: !!page.view.aceReady
                Layout.fillWidth: true
                Layout.preferredHeight: childrenRect.height
                spacing: 12
                Toggle { id: tempo; theme: page.theme; text: page.t("导入速度表") }
                Toggle { id: meter; theme: page.theme; text: page.t("导入拍号") }
            }
            Label {
                Layout.fillWidth: true
                visible: !!page.view.aceReady && (tempo.checked || meter.checked)
                text: page.t("更改速度或拍号可能影响已有音轨的同步。")
                color: page.theme.warningInk
                wrapMode: Text.Wrap
            }
            Label {
                objectName: "aceStatus"
                Layout.fillWidth: true
                text: String(page.view.notice || "")
                textFormat: Text.PlainText
                color: page.view.error ? page.theme.error : page.theme.text
                wrapMode: Text.WrapAnywhere
                maximumLineCount: 7
                elide: Text.ElideRight
            }
            Flow {
                Layout.fillWidth: true
                Layout.preferredHeight: childrenRect.height
                spacing: 8
                Action {
                    text: page.view.busy ? page.t("取消") : page.t("关闭")
                    onClicked: page.view.busy ? page.controller.cancel() : page.controller.closeAce()
                }
                Action {
                    visible: !page.view.busy && !page.view.aceReady && !page.view.aceSent
                    text: page.t("启动 ACE Studio")
                    onClicked: page.controller.checkAce(true)
                }
                Action {
                    objectName: "aceCheck"
                    primary: true
                    visible: !page.view.busy && !page.view.aceReady && !page.view.aceSent
                    text: page.t("检查当前工程")
                    onClicked: page.controller.checkAce(false)
                }
                Action {
                    objectName: "aceConfirm"
                    primary: true
                    visible: !page.view.busy && !!page.view.aceReady
                    text: page.t("发送到当前工程")
                    onClicked: page.controller.sendAce(tempo.checked, meter.checked, position.text)
                }
            }
        }
    }
    UiDialog {
        id: lossReview
        objectName: "convertLossReview"
        theme: page.theme
        title: page.t("转换前确认不会保留的内容")
        width: parent ? Math.min(parent.width - 40, 560 * theme.scale) : 560
        contentItem: ColumnLayout {
            spacing: 10
            Repeater {
                model: page.view.knownLosses || []
                delegate: Label {
                    required property string modelData
                    objectName: "convertKnownLoss"
                    Layout.fillWidth: true
                    text: page.t(modelData)
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    color: page.theme.text
                }
            }
            Label {
                Layout.fillWidth: true
                text: page.t("这不是完整兼容性保证。实际结果以转换回执和目标编辑器为准。")
                wrapMode: Text.Wrap
                color: page.theme.muted
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                Action { text: page.t("返回调整"); onClicked: lossReview.reject() }
                Action {
                    objectName: "confirmConvertLossReview"
                    primary: true
                    enabled: !!page.view.canConvert
                    text: page.t("继续转换")
                    onClicked: lossReview.accept()
                }
            }
        }
        onAccepted: if (page.view.canConvert) page.controller.startConvert()
    }
    component FormatButton: Action {
        required property var modelData
        theme: page.theme
        selected: page.view.targetFormat === modelData.id
        enabled: !page.view.busy
        text: page.formatButtonText(modelData)
        helpText: modelData.label || modelData.shortLabel
        onClicked: page.controller.setTargetFormat(modelData.id)
    }
    VwaFileDialog {
        id: sourceFileDialog
        title: page.t("选择虚拟歌手工程")
        nameFilters: [page.catalog.openFileFilter, page.t("所有文件 (*)")]
        onChosen: f => page.controller.loadSource(f)
    }
    FolderDialog {
        id: outputFolderDialog
        title: page.t("更改输出目录")
        onAccepted: { const d = selectedFolder; Qt.callLater(() => page.controller.setOutputDir(d)) }
    }
}
