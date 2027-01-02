import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

UiCard {
    required property var page
    theme: page.theme
    objectName: "deliveryPublicationPanel"
    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 16
        spacing: 12
        DeliveryControls.Heading { text: qsTr("发布资料包") }
        UiDivider { theme: page.theme; Layout.fillWidth: true }
        ScrollView {
            Layout.fillWidth: true; Layout.fillHeight: true
            contentWidth: availableWidth
            bottomPadding: page.theme.shellDockOccupiedHeight
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: parent.width
                spacing: 10
                DeliveryControls.Heading { text: qsTr("本家参考") }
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
                        onTextEdited: page.controller.edit("reference_bv", text)
                        onAccepted: readReference.clicked()
                    }
                    DeliveryControls.Action {
                        objectName: "deliveryPasteLink"
                        glyph: "clipboard"; text: qsTr("粘贴")
                        enabled: reference.canPaste
                        onClicked: reference.paste()
                    }
                    DeliveryControls.Action {
                        id: readReference
                        objectName: "deliveryReadReference"
                        leadingGlyph: "refresh"
                        text: quickTranslation.text("读取本家资料")
                        enabled: !!reference.text.trim() && !page.busy
                        onClicked: if (enabled) page.controller.readReference(reference.text)
                    }
                }
                DeliveryControls.Heading { text: qsTr("目标平台") }
                UiSegmentedControl {
                    objectName: "deliveryPlatforms"
                    theme: page.theme
                    labels: [qsTr("B站"), qsTr("小红书"), qsTr("通用")]
                    currentIndex: Math.max(0, page.platforms.indexOf(page.draft.platform))
                    onActivated: index => page.controller.edit("platform", page.platforms[index])
                }
                RowLayout {
                    Layout.fillWidth: true; Layout.topMargin: 5
                    DeliveryControls.Heading { text: qsTr("作品标题") }
                    Item { Layout.fillWidth: true }
                    DeliveryControls.Caption {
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
                    DeliveryControls.Heading { text: qsTr("简介与 Staff") }
                    Item { Layout.fillWidth: true }
                    DeliveryControls.Action {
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
                                onTriggered: insertCredits(qsTr("原唱：\n作词 / 作曲：\n翻唱：\n混音：\n视频："))
                            }
                            UiMenuItem {
                                text: qsTr("虚拟歌手翻唱")
                                onTriggered: insertCredits(qsTr("原曲：\n演唱：\n调校：\n混音：\n视频："))
                            }
                            UiMenuItem {
                                text: qsTr("鬼畜 / 音MAD")
                                onTriggered: insertCredits(qsTr("原曲：\n素材：\n调音 / 剪辑：\n混音：\nPV："))
                            }
                            UiMenuItem {
                                text: qsTr("哈基米 / 音乐二创")
                                onTriggered: insertCredits(qsTr("原曲：\n采样 / 音源：\n编曲 / 调音：\n混音：\n视频："))
                            }
                            UiMenuItem {
                                text: qsTr("纯 MIDI / 器乐展示")
                                onTriggered: insertCredits(qsTr("原曲：\n扒谱 / MIDI：\n音源 / 混音：\n可视化 / PV："))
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
                        background: UiG2Rect {
                            radius: page.theme.radiusMd
                            fillColor: page.theme.glassEnabled ? page.theme.glassControl : page.theme.bgRaised
                            borderWidth: staff.activeFocus ? 2 : 1
                            borderColor: staff.activeFocus ? page.theme.accent : page.theme.glassBorder
                        }
                    }
                }
                DeliveryControls.Heading { text: qsTr("作品标签") }
                UiTextField {
                    id: tagsField
                    objectName: "deliveryTagsField"
                    theme: page.theme
                    Layout.fillWidth: true
                    placeholderText: qsTr("翻唱, 术力口, SynthV（逗号或空格分隔）")
                    text: (page.draft.tags || []).join(" ")
                    onEditingFinished: page.controller.edit("tags", text)
                }
                UiCheckBox {
                    objectName: "deliveryAiDeclaration"
                    theme: page.theme
                    text: qsTr("包含 AI 合成歌声声明")
                    checked: !!page.draft.ai_declaration
                    onToggled: page.controller.edit("ai_declaration", checked)
                }
                DeliveryControls.Caption {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: qsTr("真人翻唱请关闭，虚拟歌手作品建议开启以符合平台规范")
                }
                DeliveryControls.Caption {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: qsTr("生成发布包后会自动整理成品视频、适配封面与发布文案到同一文件夹，方便直接上传。")
                }
            }
        }
        DeliveryControls.Caption {
            objectName: "deliveryPackWarnings"
            Layout.fillWidth: true; wrapMode: Text.Wrap
            visible: !!page.draft.pack_warning_text
            color: page.theme.warning
            text: page.draft.pack_warning_text || ""
        }
        DeliveryControls.Caption {
            objectName: "deliveryPackBlocker"
            Layout.fillWidth: true; wrapMode: Text.Wrap
            visible: !!page.draft.pack_blocker
            text: page.draft.pack_blocker || ""
        }
        DeliveryControls.Caption {
            objectName: "deliveryPublishUnverified"
            Layout.fillWidth: true; wrapMode: Text.Wrap
            visible: page.draft.export_status === "unknown"
            text: qsTr("此视频不是由当前参数刚生成的，发布前建议先播一遍确认音画同步。")
        }
        UiDivider { theme: page.theme; Layout.fillWidth: true }
        Flow {
            Layout.fillWidth: true
            Layout.preferredHeight: implicitHeight
            spacing: 6
            DeliveryControls.Action {
                objectName: "deliveryCopyText"
                leadingGlyph: "copy"; text: qsTr("一键复制全部文案")
                enabled: !!title.text.trim() || !!staff.text.trim() || !!tagsField.text.trim() || (page.draft.tags || []).length > 0
                onClicked: page.controller.copy()
            }
            DeliveryControls.Action {
                objectName: "deliveryOpenAssetsFolder"
                glyph: "folder"
                padding: 0
                implicitWidth: 34; implicitHeight: 34
                text: qsTr("打开资料文件夹")
                enabled: !!page.draft.has_output_folder
                onClicked: page.controller.openFolder("assets")
            }
            DeliveryControls.Action {
                objectName: "deliveryBuildPack"
                leadingGlyph: "export_file"
                text: qsTr("生成并打开发布包")
                primary: !!page.draft.last_mp4_path || !!page.draft.cover_path
                enabled: !page.busy && !page.draft.pack_blocker
                onClicked: page.controller.pack()
            }
        }
    }
    function insertCredits(template) {
        const description = staff.text.trim()
        page.controller.edit("description", description ? description + "\n\n" + template : template)
    }

}
