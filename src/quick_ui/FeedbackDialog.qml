import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Dialog {
    id: dialog
    objectName: "feedbackDialog"
    required property QtObject theme
    required property QtObject support
    required property QtObject feedback
    readonly property var state: feedback.dialog
    readonly property bool submitted: (state.submittedTicketId || "").length > 0
    property bool showPreview: false
    readonly property var categoryValues: ["bug", "compat", "perf", "feature", "help"]

    parent: Overlay.overlay
    modal: true
    focus: true
    closePolicy: state.submitting ? Popup.NoAutoClose : Popup.CloseOnEscape
    padding: Math.round(18 * theme.scale)
    anchors.centerIn: parent
    width: Math.min(parent ? parent.width - 36 : 680, Math.round(680 * theme.scale))
    height: Math.min(parent ? parent.height - 36 : 640, Math.round(640 * theme.scale))

    function tr(message) { return feedback.text(message) }
    function sync() {
        if (state.open && !visible) {
            showPreview = false
            titleInput.text = state.title || ""
            descInput.text = state.description || ""
            contactInput.text = state.contact || ""
            open()
        } else if (!state.open && visible) {
            close()
        }
    }

    Component.onCompleted: sync()
    onStateChanged: sync()
    onClosed: if (state.open) feedback.closeDialog()

    Overlay.modal: Rectangle { color: Qt.rgba(dialog.theme.base.r, dialog.theme.base.g, dialog.theme.base.b, 0.82) }
    background: Rectangle {
        color: dialog.theme.surface
        radius: Math.round(12 * theme.scale)
        border.color: dialog.theme.line
    }

    contentItem: ColumnLayout {
        spacing: Math.round(10 * dialog.theme.scale)

        RowLayout {
            Layout.fillWidth: true
            spacing: Math.round(8 * dialog.theme.scale)
            Text {
                Layout.fillWidth: true
                text: dialog.submitted ? dialog.tr("反馈已收到") : dialog.tr("应用内反馈与问题上报")
                color: dialog.theme.text
                font.pixelSize: Math.round(18 * dialog.theme.scale)
                font.weight: Font.DemiBold
            }
            UiButton {
                objectName: "feedbackOpenWebDirect"
                visible: !dialog.submitted
                theme: dialog.theme
                quiet: true
                trailingGlyph: "external"
                text: dialog.tr("改用浏览器提交")
                enabled: !dialog.state.submitting
                onClicked: dialog.feedback.openWebFallback()
            }
        }

        // Success receipt view
        ColumnLayout {
            objectName: "feedbackSuccessView"
            visible: dialog.submitted
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: Math.round(12 * dialog.theme.scale)

            Rectangle {
                Layout.fillWidth: true
                radius: Math.round(10 * dialog.theme.scale)
                color: dialog.theme.raised
                border.color: dialog.theme.success
                implicitHeight: successCol.implicitHeight + Math.round(24 * dialog.theme.scale)
                ColumnLayout {
                    id: successCol
                    anchors.fill: parent
                    anchors.margins: Math.round(12 * dialog.theme.scale)
                    spacing: Math.round(8 * dialog.theme.scale)
                    Text {
                        Layout.fillWidth: true
                        text: dialog.tr("感谢反馈！工单已安全提交并记入本机「我的反馈」。")
                        color: dialog.theme.text
                        font.pixelSize: Math.round(14 * dialog.theme.scale)
                        font.weight: Font.DemiBold
                        wrapMode: Text.Wrap
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Math.round(8 * dialog.theme.scale)
                        Text {
                            objectName: "feedbackSubmittedTicketId"
                            text: dialog.tr("工单号：") + String(dialog.state.submittedTicketId || "")
                            color: dialog.theme.accent
                            font.family: "Consolas"
                            font.pixelSize: Math.round(14 * dialog.theme.scale)
                            font.weight: Font.DemiBold
                        }
                        UiButton {
                            objectName: "feedbackCopyTicketId"
                            theme: dialog.theme
                            quiet: true
                            leadingGlyph: "copy"
                            text: dialog.tr("复制工单号")
                            onClicked: dialog.feedback.copyTicketId(dialog.state.submittedTicketId || "")
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        text: dialog.tr("你可随时在「设置 → 关于与反馈 → 我的反馈」中查看处理进度、开发者回复与修复版本；附件与联系方式仅作者私密可见，不会公开。")
                        color: dialog.theme.muted
                        font.pixelSize: Math.round(12 * dialog.theme.scale)
                        wrapMode: Text.Wrap
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: Math.round(8 * dialog.theme.scale)
                UiButton {
                    objectName: "feedbackCopyTrackUrl"
                    theme: dialog.theme
                    leadingGlyph: "copy"
                    text: dialog.tr("复制网页进度查询链接")
                    onClicked: dialog.feedback.copyTrackUrl(dialog.state.submittedTicketId || "")
                }
                UiButton {
                    objectName: "feedbackViewMyTickets"
                    theme: dialog.theme
                    primary: true
                    text: dialog.tr("前往「我的反馈」查看进度")
                    onClicked: dialog.feedback.openMyFeedbackSection()
                }
                Item { Layout.fillWidth: true }
                UiButton {
                    theme: dialog.theme
                    quiet: true
                    text: dialog.tr("关闭")
                    onClicked: dialog.feedback.closeDialog()
                }
            }
            Item { Layout.fillHeight: true }
        }

        // Main composition view
        ScrollView {
            id: formScroll
            visible: !dialog.submitted
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

            ColumnLayout {
                width: formScroll.availableWidth
                spacing: Math.round(10 * dialog.theme.scale)

                // Environment summary bar
                Rectangle {
                    Layout.fillWidth: true
                    radius: Math.round(8 * dialog.theme.scale)
                    color: dialog.theme.raised
                    border.color: dialog.theme.line
                    implicitHeight: envText.implicitHeight + Math.round(14 * dialog.theme.scale)
                    Text {
                        id: envText
                        objectName: "feedbackEnvSummary"
                        anchors.fill: parent
                        anchors.margins: Math.round(7 * dialog.theme.scale)
                        color: dialog.theme.muted
                        font.pixelSize: Math.round(11 * dialog.theme.scale)
                        wrapMode: Text.Wrap
                        text: {
                            const parts = []
                            if (dialog.state.version) parts.push("VWA " + dialog.state.version)
                            if (dialog.state.install) parts.push(dialog.state.install)
                            if (dialog.state.backend) parts.push(dialog.state.backend.toUpperCase())
                            if (dialog.state.host) parts.push(dialog.state.host)
                            if (dialog.state.area) parts.push(dialog.state.area)
                            if (dialog.state.code) parts.push("code=" + dialog.state.code)
                            return dialog.tr("自动附带环境：") + (parts.length ? parts.join(" · ") : "-")
                        }
                    }
                }

                // Category selector
                UiSegmentedControl {
                    objectName: "feedbackCategorySegment"
                    theme: dialog.theme
                    Layout.fillWidth: true
                    enabled: !dialog.state.submitting
                    labels: [
                        dialog.tr("故障报错"),
                        dialog.tr("宿主兼容"),
                        dialog.tr("性能算力"),
                        dialog.tr("功能建议"),
                        dialog.tr("使用咨询")
                    ]
                    currentIndex: Math.max(0, dialog.categoryValues.indexOf(dialog.state.category || "bug"))
                    onActivated: idx => dialog.feedback.setField("category", dialog.categoryValues[idx] || "bug")
                }

                // Title
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Math.round(4 * dialog.theme.scale)
                    Text {
                        text: dialog.tr("问题摘要（可选）")
                        color: dialog.theme.muted
                        font.pixelSize: Math.round(12 * dialog.theme.scale)
                    }
                    UiTextField {
                        id: titleInput
                        objectName: "feedbackTitleInput"
                        theme: dialog.theme
                        Layout.fillWidth: true
                        enabled: !dialog.state.submitting
                        maximumLength: 140
                        placeholderText: dialog.tr("例如：Core 版点击开始准备提示失败")
                        onTextEdited: dialog.feedback.setField("title", text)
                    }
                }

                // Description
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Math.round(4 * dialog.theme.scale)
                    Text {
                        text: dialog.tr("详细说明（必填）")
                        color: dialog.theme.text
                        font.pixelSize: Math.round(12 * dialog.theme.scale)
                        font.weight: Font.DemiBold
                    }
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: Math.round(112 * dialog.theme.scale)
                        radius: Math.round(8 * dialog.theme.scale)
                        color: dialog.theme.base
                        border.color: descInput.activeFocus ? dialog.theme.accent : dialog.theme.line
                        ScrollView {
                            anchors.fill: parent
                            anchors.margins: 2
                            clip: true
                            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                            UiTextArea {
                                id: descInput
                                objectName: "feedbackDescriptionInput"
                                theme: dialog.theme
                                enabled: !dialog.state.submitting
                                wrapMode: TextEdit.Wrap
                                placeholderText: dialog.tr("请描述触发步骤、预期效果或报错现象；不要填写密码或账号 Cookie。")
                                background: null
                                onTextChanged: {
                                    if (text !== (dialog.state.description || ""))
                                        dialog.feedback.setField("description", text)
                                }
                            }
                        }
                    }
                }

                // Contact (optional, private)
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Math.round(4 * dialog.theme.scale)
                    Text {
                        text: dialog.tr("联系方式（可选，仅作者私密可见，绝不公开）")
                        color: dialog.theme.muted
                        font.pixelSize: Math.round(11 * dialog.theme.scale)
                    }
                    UiTextField {
                        id: contactInput
                        objectName: "feedbackContactInput"
                        theme: dialog.theme
                        Layout.fillWidth: true
                        enabled: !dialog.state.submitting
                        maximumLength: 160
                        placeholderText: dialog.tr("邮箱 / QQ / B站昵称（留空也可在应用内查看进度与回复）")
                        onTextEdited: dialog.feedback.setField("contact", text)
                    }
                }

                // Diagnostic bundle + transparent preview + optional screenshot
                Rectangle {
                    Layout.fillWidth: true
                    radius: Math.round(8 * dialog.theme.scale)
                    color: dialog.theme.raised
                    border.color: dialog.theme.line
                    implicitHeight: attachCol.implicitHeight + Math.round(16 * dialog.theme.scale)
                    ColumnLayout {
                        id: attachCol
                        anchors.fill: parent
                        anchors.margins: Math.round(8 * dialog.theme.scale)
                        spacing: Math.round(6 * dialog.theme.scale)
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Math.round(8 * dialog.theme.scale)
                            UiCheckBox {
                                objectName: "feedbackAttachBundleCheck"
                                theme: dialog.theme
                                enabled: !dialog.state.submitting
                                checked: !!dialog.state.attachBundle
                                text: dialog.state.bundleBusy
                                    ? dialog.tr("附带脱敏诊断包（正在打包…）")
                                    : (dialog.state.bundleReady
                                        ? dialog.tr("附带脱敏诊断包") + " (" + dialog.state.bundleSizeLabel + ")"
                                        : dialog.tr("附带脱敏诊断包（已隐藏用户名、路径与歌名）"))
                                onToggled: dialog.feedback.setField("attachBundle", checked)
                            }
                            Item { Layout.fillWidth: true }
                            UiButton {
                                objectName: "feedbackTogglePreview"
                                theme: dialog.theme
                                quiet: true
                                enabled: !!dialog.state.bundleReady
                                text: dialog.showPreview ? dialog.tr("收起预览") : dialog.tr("预览发送内容")
                                onClicked: dialog.showPreview = !dialog.showPreview
                            }
                        }

                        // Expandable transparent preview of what will be uploaded
                        Rectangle {
                            objectName: "feedbackBundlePreviewBox"
                            visible: dialog.showPreview && !!dialog.state.bundleReady
                            Layout.fillWidth: true
                            radius: Math.round(6 * dialog.theme.scale)
                            color: dialog.theme.base
                            border.color: dialog.theme.line
                            implicitHeight: Math.min(Math.round(150 * dialog.theme.scale), previewCol.implicitHeight + Math.round(14 * dialog.theme.scale))
                            ScrollView {
                                anchors.fill: parent
                                anchors.margins: Math.round(7 * dialog.theme.scale)
                                clip: true
                                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                                ColumnLayout {
                                    id: previewCol
                                    width: parent.width
                                    spacing: Math.round(4 * dialog.theme.scale)
                                    Text {
                                        Layout.fillWidth: true
                                        color: dialog.theme.text
                                        font.pixelSize: Math.round(11 * dialog.theme.scale)
                                        font.weight: Font.DemiBold
                                        wrapMode: Text.Wrap
                                        text: dialog.tr("压缩包内文件（共 {0} 项，已剥离本机绝对路径与隐私词）：").replace("{0}", String(dialog.state.bundleFileCount || 0))
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        color: dialog.theme.muted
                                        font.family: "Consolas"
                                        font.pixelSize: Math.round(11 * dialog.theme.scale)
                                        wrapMode: Text.Wrap
                                        text: (dialog.state.bundleFiles || []).map(f => f.name + " (" + f.size + " B)").join("  ·  ")
                                    }
                                    Text {
                                        visible: (dialog.state.bundleSummary || "").length > 0
                                        Layout.fillWidth: true
                                        color: dialog.theme.muted
                                        font.family: "Consolas"
                                        font.pixelSize: Math.round(10 * dialog.theme.scale)
                                        wrapMode: Text.WrapAnywhere
                                        text: dialog.state.bundleSummary || ""
                                    }
                                }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Math.round(8 * dialog.theme.scale)
                            UiButton {
                                objectName: "feedbackChooseScreenshot"
                                theme: dialog.theme
                                quiet: true
                                enabled: !dialog.state.submitting
                                text: (dialog.state.screenshotName || "").length > 0
                                    ? dialog.tr("更换截图")
                                    : dialog.tr("附加截图（可选，≤ 5 MB）")
                                onClicked: screenshotPicker.open()
                            }
                            Text {
                                Layout.fillWidth: true
                                elide: Text.ElideMiddle
                                color: dialog.theme.muted
                                font.pixelSize: Math.round(11 * dialog.theme.scale)
                                text: dialog.state.screenshotName || ""
                            }
                            UiButton {
                                visible: (dialog.state.screenshotName || "").length > 0
                                theme: dialog.theme
                                quiet: true
                                enabled: !dialog.state.submitting
                                text: dialog.tr("移除截图")
                                onClicked: dialog.feedback.clearScreenshot()
                            }
                        }
                    }
                }

                // Error & graceful Turnstile fallback banner
                Rectangle {
                    objectName: "feedbackErrorBanner"
                    visible: (dialog.state.error || "").length > 0
                    Layout.fillWidth: true
                    radius: Math.round(8 * dialog.theme.scale)
                    color: dialog.theme.raised
                    border.color: dialog.theme.error
                    implicitHeight: errRow.implicitHeight + Math.round(16 * dialog.theme.scale)
                    RowLayout {
                        id: errRow
                        anchors.fill: parent
                        anchors.margins: Math.round(8 * dialog.theme.scale)
                        spacing: Math.round(8 * dialog.theme.scale)
                        Text {
                            Layout.fillWidth: true
                            color: dialog.theme.error
                            font.pixelSize: Math.round(12 * dialog.theme.scale)
                            wrapMode: Text.Wrap
                            text: dialog.state.error || ""
                        }
                        UiButton {
                            objectName: "feedbackFallbackWebButton"
                            visible: (dialog.state.fallbackUrl || "").length > 0
                            theme: dialog.theme
                            primary: true
                            trailingGlyph: "external"
                            text: dialog.tr("在浏览器提交")
                            onClicked: dialog.feedback.openWebFallback()
                        }
                    }
                }
            }
        }

        // Bottom submit bar
        RowLayout {
            visible: !dialog.submitted
            Layout.fillWidth: true
            spacing: Math.round(8 * dialog.theme.scale)
            Text {
                Layout.fillWidth: true
                color: dialog.theme.accent
                font.pixelSize: Math.round(12 * dialog.theme.scale)
                elide: Text.ElideRight
                text: dialog.state.submitting ? (dialog.state.progressMessage || dialog.tr("正在提交…")) : ""
            }
            UiButton {
                objectName: "feedbackCancelButton"
                theme: dialog.theme
                quiet: true
                text: dialog.state.submitting ? dialog.tr("取消提交") : dialog.tr("取消")
                onClicked: {
                    if (dialog.state.submitting) dialog.feedback.cancelSubmit()
                    else dialog.feedback.closeDialog()
                }
            }
            UiButton {
                objectName: "feedbackSubmitButton"
                theme: dialog.theme
                primary: true
                leadingGlyph: "feedback"
                enabled: !dialog.state.submitting && !dialog.state.bundleBusy && (descInput.text || "").trim().length > 0
                text: dialog.state.submitting ? dialog.tr("提交中…") : dialog.tr("提交反馈")
                onClicked: dialog.feedback.submit()
            }
        }
    }

    VwaFileDialog {
        id: screenshotPicker
        title: dialog.tr("选择问题截图")
        fileMode: FileDialog.OpenFile
        nameFilters: [dialog.tr("图片文件 (*.png *.jpg *.jpeg *.webp)")]
        onChosen: f => dialog.feedback.chooseScreenshot(f)
    }
}
