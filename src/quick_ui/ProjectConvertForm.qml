import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

ColumnLayout {
    required property var page
    spacing: 16
    required property bool dragging
    component FormatButton: ProjectConvertControls.Action {
        required property var modelData
        theme: page.theme
        selected: page.view.targetFormat === modelData.id
        enabled: !page.view.busy
        text: page.formatButtonText(modelData)
        helpText: modelData.label || modelData.shortLabel
        onClicked: page.controller.setTargetFormat(modelData.id)
    }
    UiGroupedSection {
        Layout.fillWidth: true
        theme: page.theme
        title: page.t(page.view.hasSource ? "源工程体检" : "源工程文件")
        UiG2Rect {
            visible: !page.view.hasSource
            Layout.fillWidth: true
            Layout.margins: 10
            Layout.preferredHeight: 74
            radius: page.theme.radiusLg
            fillColor: dragging ? page.theme.glassSelected
                : (page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised)
            borderWidth: dragging ? 1.5 : 1
            borderColor: dragging ? page.theme.accent : page.theme.glassBorder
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
                UiG2Rect {
                    Layout.preferredWidth: 40; Layout.preferredHeight: 40
                    radius: page.theme.radiusMd
                    fillColor: Qt.rgba(page.theme.accent.r, page.theme.accent.g, page.theme.accent.b, page.theme.dark ? 0.16 : 0.12)
                    borderWidth: 1
                    borderColor: Qt.rgba(page.theme.accent.r, page.theme.accent.g, page.theme.accent.b, 0.28)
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
                    ProjectConvertControls.Caption {
                        Layout.fillWidth: true
                        text: page.t("选择要转换的轨道，另存为新格式。原文件会保留。")
                        color: page.theme.muted; font.pixelSize: 12; elide: Text.ElideRight
                    }
                }
                ProjectConvertControls.Action {
                    theme: page.theme; primary: true; leadingGlyph: "folder"
                    enabled: !page.view.busy
                    text: page.t("选择工程文件…")
                    onClicked: page.sourceFileDialog.open()
                }
            }
        }
        ProjectConvertControls.Setting {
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
                ProjectConvertControls.Action {
                    theme: page.theme; quiet: true; leadingGlyph: "folder"
                    enabled: !page.view.busy
                    text: page.t("更换工程")
                    onClicked: page.sourceFileDialog.open()
                }
                ProjectConvertControls.Action {
                    theme: page.theme; quiet: true; glyph: "close"
                    enabled: !page.view.busy
                    text: page.t("清除")
                    onClicked: page.controller.clearSource()
                }
            }
        }
        Repeater {
            model: page.view.knownLosses || []
            delegate: Label {
                required property string modelData
                objectName: "convertKnownLoss"
                Layout.fillWidth: true; Layout.leftMargin: 10; Layout.rightMargin: 10
                color: page.theme.warning; wrapMode: Text.Wrap; font.pixelSize: 12
                textFormat: Text.PlainText
                text: "• " + page.t(modelData)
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
            ProjectConvertControls.Setting {
                visible: !!page.view.hasSource
                Layout.fillWidth: true
                theme: page.theme
                title: page.t("已选 {0} 条人声轨").replace("{0}", page.view.selectedVocalCount || 0)
                action: RowLayout {
                    ProjectConvertControls.Action {
                        objectName: "selectLeadOnly"
                        theme: page.theme; quiet: true
                        text: page.t("仅选主唱")
                        helpText: page.t("只转换主唱，其他人声轨暂时不选。")
                        enabled: !page.view.busy && (page.view.tracks || []).some(row => row.kind === "vocal")
                        onClicked: page.controller.selectLeadOnly()
                    }
                    ProjectConvertControls.Action {
                        theme: page.theme; quiet: true
                        text: page.t("全选")
                        enabled: !page.view.busy
                        onClicked: page.controller.selectAllVocals()
                    }
                }
            }
            Repeater {
                model: page.view.hasSource ? page.view.tracks : []
                delegate: ProjectConvertControls.Setting {
                    required property var modelData
                    Layout.fillWidth: true
                    theme: page.theme
                    title: String(modelData.name)
                    detail: page.t("{0} 个音符").replace("{0}", modelData.noteCount || 0)
                    action: ProjectConvertControls.Toggle {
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
                    ProjectConvertControls.Action {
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
            ProjectConvertControls.Toggle {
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
                ProjectConvertControls.Toggle {
                    theme: page.theme; text: page.t("保留原音高曲线")
                    helpText: page.t("在目标格式支持时带上原工程的音高变化。")
                    checked: page.view.pitchMode === "keep"; enabled: !page.view.busy
                    onToggled: page.controller.setPitchMode(checked ? "keep" : "strip")
                }
                ProjectConvertControls.Toggle {
                    theme: page.theme; text: page.t("按目标格式调整歌词")
                    helpText: page.t("按新工程的规则调整歌词写法。")
                    checked: page.view.lyricMode === "adapt"; enabled: !page.view.busy
                    onToggled: page.controller.setLyricMode(checked ? "adapt" : "raw")
                }
                ProjectConvertControls.Toggle {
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
        ProjectConvertControls.Setting {
            Layout.fillWidth: true
            theme: page.theme
            title: page.t("输出位置")
            helpText: page.view.outputDir || ""
            detail: page.view.outputDir || page.t("与原文件同目录，自动另取文件名")
            action: ProjectConvertControls.Action {
                theme: page.theme; leadingGlyph: "folder"
                enabled: !page.view.busy
                text: page.t("更改输出目录…")
                onClicked: page.outputFolderDialog.open()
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
