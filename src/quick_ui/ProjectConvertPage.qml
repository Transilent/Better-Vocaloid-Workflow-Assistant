import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import VwaTheme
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
    readonly property alias sourceFileDialog: sourceFileDialog
    readonly property alias outputFolderDialog: outputFolderDialog

    DropArea {
        id: drop
        anchors.fill: parent
        anchors.topMargin: 46
        enabled: !VwaTheme.hasActiveModal && !page.view.busy
        onDropped: event => {
            if (event.hasUrls && event.urls.length) page.controller.loadSource(event.urls[0])
        }
    }
    WorkflowFormScaffold {
        anchors.fill: parent
        theme: page.theme
        maxContentWidth: 1060
        dockWidth: 1076
        dockVisible: !page.view.busy && !!(page.view.notice
            || (!page.view.runtimeAvailable && !page.view.nativeFormat)
            || page.view.canSaveCopy || page.view.hasSource)
        headerContent: Item {
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 14
                anchors.rightMargin: 14
                spacing: 12
                Label { text: page.t("虚拟歌手工程格式互转"); font.pixelSize: 18; font.bold: true; color: page.theme.text }
                ProjectConvertControls.Caption {
                    Layout.fillWidth: true
                    text: page.t("支持 SVP、USTX、VPR、VPRX、VSQX、ACEP、MIDI 等格式")
                    color: page.theme.muted; font.pixelSize: 12; elide: Text.ElideRight
                }
                ProjectConvertControls.Action {
                    objectName: "convertSendAce"
                    visible: !!page.view.hasSource
                    enabled: !!page.view.aceEligible && !page.view.busy
                    text: page.t("发送到 ACE Studio")
                    onClicked: page.controller.openAce()
                }
                ProjectConvertControls.Action {
                    visible: !!page.view.hasSource && !page.view.busy
                    theme: page.theme; leadingGlyph: "folder"; quiet: true
                    text: page.t("更换工程")
                    onClicked: sourceFileDialog.open()
                }
            }
        }
        formContent: ProjectConvertForm { page: page; dragging: drop.containsDrag }
        dockContent: RowLayout {
            ProjectConvertControls.Caption {
                Layout.fillWidth: true
                visible: !!text
                color: page.view.error ? page.theme.error : page.theme.muted
                font.pixelSize: 12; elide: Text.ElideRight
                textFormat: Text.PlainText
                objectName: "convertFooterNotice"
                text: page.view.busy ? page.t("正在处理工程…")
                    : (page.view.notice ? String(page.view.notice)
                        : (!page.view.runtimeAvailable && !page.view.nativeFormat ? page.t("缺少 LibreSVIP 工程互转运行库。请用 VWA 安装程序修复当前安装。") : ""))
            }
            ProjectConvertControls.Action {
                objectName: "convertRuntimeSupport"
                theme: page.theme; quiet: true; leadingGlyph: "activity"
                visible: !page.view.runtimeAvailable && !page.view.nativeFormat
                text: page.t("打开支持与诊断")
                onClicked: page.controller.openRuntimeSupport()
            }
            ProjectConvertControls.Action { theme: page.theme; visible: page.view.busy; leadingGlyph: "close"; text: page.t("取消"); onClicked: page.controller.cancel() }
            ProjectConvertControls.Action {
                objectName: "convertSaveOriginal"
                theme: page.theme; quiet: true; leadingGlyph: "save"
                visible: !!page.view.canSaveCopy
                helpText: page.t("在源目录按原字节另存，不使用转换设置。")
                text: page.t("原样另存")
                onClicked: page.controller.saveOriginalCopy()
            }
            ProjectConvertControls.Action {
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
    }
    UiInspectorDrawer {
        id: aceDialog
        objectName: "aceBridgeDialog"
        theme: page.theme
        visible: !!(page.view.aceOpen && page.visible)
        title: page.t("发送到 ACE Studio · 实验性")
        preferredWidth: 500
        pageScoped: !page.view.busy
        showCloseButton: !page.view.busy
        closePolicy: Popup.NoAutoClose
        onClosed: if (page.view.aceOpen && !page.view.busy) page.controller.closeAce()
        onOpened: {
            if (!page.view.busy && !page.view.aceReady && !page.view.aceSent) {
                tempo.checked = false
                meter.checked = false
                position.text = page.view.selectedVocalCount > 1 ? '1.1.0' : ''
            }
        }
        contentItem: ColumnLayout {
            spacing: 12
            ScrollView {
                id: aceScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ColumnLayout {
                    width: aceScroll.availableWidth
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
                        color: page.theme.warning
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
                        ProjectConvertControls.Toggle { id: tempo; theme: page.theme; text: page.t("导入速度表") }
                        ProjectConvertControls.Toggle { id: meter; theme: page.theme; text: page.t("导入拍号") }
                    }
                    Label {
                        Layout.fillWidth: true
                        visible: !!page.view.aceReady && (tempo.checked || meter.checked)
                        text: page.t("更改速度或拍号可能影响已有音轨的同步。")
                        color: page.theme.warning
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
                }
            }
            Flow {
                Layout.fillWidth: true
                Layout.preferredHeight: childrenRect.height
                spacing: 8
                ProjectConvertControls.Action {
                    text: page.view.busy ? page.t("取消") : page.t("关闭")
                    onClicked: page.view.busy ? page.controller.cancel() : page.controller.closeAce()
                }
                ProjectConvertControls.Action {
                    visible: !page.view.busy && !page.view.aceReady && !page.view.aceSent
                    text: page.t("启动 ACE Studio")
                    onClicked: page.controller.checkAce(true)
                }
                ProjectConvertControls.Action {
                    objectName: "aceCheck"
                    primary: true
                    visible: !page.view.busy && !page.view.aceReady && !page.view.aceSent
                    text: page.t("检查当前工程")
                    onClicked: page.controller.checkAce(false)
                }
                ProjectConvertControls.Action {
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
                ProjectConvertControls.Action { text: page.t("返回调整"); onClicked: lossReview.reject() }
                ProjectConvertControls.Action {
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
