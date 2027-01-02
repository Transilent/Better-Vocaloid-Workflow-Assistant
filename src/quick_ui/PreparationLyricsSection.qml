import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import VwaTheme
import "core"

PreparationControls.Group {
    required property var page
    property bool syncing: false
    property string lastLead: ""
    property string lastBacking: ""

    function syncLyrics() {
        const incoming = page.controller.preparation
        const lead = incoming.lyrics || ""
        const backing = incoming.backing_lyrics || ""
        syncing = true
        // Unrelated draft updates must leave uncommitted typing alone.
        if (lead !== lastLead && leadLyrics.text !== lead) leadLyrics.text = lead
        if (backing !== lastBacking && backingLyrics.text !== backing) backingLyrics.text = backing
        lastLead = lead
        lastBacking = backing
        syncing = false
    }
    function flushLead() {
        if (leadLyrics.text !== (page.draft.lyrics || "")) page.set("lyrics", leadLyrics.text)
        return leadLyrics.text === (page.draft.lyrics || "")
    }
    function flushBacking() {
        if (backingLyrics.text !== (page.draft.backing_lyrics || "")) page.set("backing_lyrics", backingLyrics.text)
        return backingLyrics.text === (page.draft.backing_lyrics || "")
    }
    Component.onCompleted: syncLyrics()
    Connections {
        target: page.controller
        function onDraftChanged() { referenceSection.syncLyrics() }
    }
    id: referenceSection
    objectName: "preparationReferenceLyrics"
    visible: page.projectMode
    PreparationControls.Setting {
        objectName: "preparationLyricSettings"
        visible: page.projectMode
        title: page.t("歌词选项")
        helpText: page.t("填写参考歌词时按词对齐，留空则自动识别写入。")
        action: RowLayout {
            implicitWidth: 390
            PreparationControls.Toggle {
                theme: page.theme
                helpText: page.t("根据参考歌词对齐，留空时自动识别。")
                checked: !!page.draft.recognize_lyrics
                enabled: !page.locked
                text: page.t("写入歌词")
                onToggled: page.set("recognize_lyrics", checked)
            }
            PreparationControls.Choice {
                fieldLabel: page.t("歌词语言")
                Layout.fillWidth: true
                Layout.preferredWidth: 122
                enabled: !page.locked && page.draft.recognize_lyrics
                model: page.controller.preparationLanguages
                currentIndex: page.indexOf(model, page.draft.language)
                onActivated: page.set("language", currentValue)
            }
            PreparationControls.Choice {
                objectName: "preparationLyricMode"
                fieldLabel: page.draft.language === "yue" ? page.t("粤语歌词格式")
                    : page.draft.language === "ja" ? page.t("日语歌词格式")
                    : page.t("中文歌词格式")
                Layout.fillWidth: true
                Layout.preferredWidth: 138
                enabled: !page.locked && page.draft.recognize_lyrics
                    && (page.draft.language === "zh" || page.draft.language === "yue" || page.draft.language === "ja")
                model: page.draft.language === "yue"
                    ? page.options(["汉字", "粤拼"], ["hanzi", "jyutping"])
                    : page.draft.language === "ja"
                        ? page.options(["罗马音（默认）", "假名（平假名）"], ["romaji", "kana"])
                        : page.options(["汉字", "拼音"], ["hanzi", "pinyin"])
                currentIndex: page.indexOf(
                    model,
                    page.draft.language === "yue" ? page.draft.yue_lyric_mode
                        : page.draft.language === "ja" ? (page.draft.ja_lyric_mode || "romaji")
                        : page.draft.zh_lyric_mode
                )
                onActivated: page.set(
                    page.draft.language === "yue" ? "yue_lyric_mode"
                        : page.draft.language === "ja" ? "ja_lyric_mode"
                        : "zh_lyric_mode",
                    currentValue
                )
            }
        }
    }
    PreparationControls.Setting {
        objectName: "preparationUstxJaKanaHint"
        visible: page.projectMode && !!page.draft.recognize_lyrics
            && page.draft.language === "ja"
            && (page.draft.ja_lyric_mode || "romaji") === "romaji"
            && (page.draft.project_formats || []).indexOf("ustx") >= 0
        title: page.t("OpenUtau 日语声库建议使用假名（平假名）")
        helpText: page.t("多数 OpenUtau 日语声库需平假名歌词；罗马音配合默认音素器会显示正常但渲染静音。")
        action: PreparationControls.Action {
            objectName: "preparationSwitchJaKanaButton"
            enabled: !page.locked
            text: page.t("切换为假名")
            onClicked: page.set("ja_lyric_mode", "kana")
        }
    }
    PreparationControls.Setting {
        visible: !page.injecting && page.missingChineseAsr
        title: page.t("中文歌词识别模型尚未安装")
        helpText: page.t("可立即安装，或先关闭“写入歌词”用内置模型直接生成纯音高工程。")
        action: RowLayout {
            spacing: 6
            PreparationControls.Action {
                enabled: !page.locked
                quiet: true
                text: page.t("暂不写歌词")
                onClicked: page.set("recognize_lyrics", false)
            }
            PreparationControls.Action {
                enabled: !page.locked
                text: page.t("安装歌词识别模型")
                onClicked: page.controller.installPreparationComponent("chinese")
            }
        }
    }
    DropArea {
        parent: referenceSection.surface
        objectName: "preparationLrcDrop"
        anchors.fill: parent
        enabled: !VwaTheme.hasActiveModal && referenceSection.visible && !page.locked
        onEntered: drag => {
            drag.accepted = drag.hasUrls && drag.urls.length === 1
                && page.sources.isLocalLrc(drag.urls[0])
        }
        onDropped: drop => {
            if (drop.hasUrls && drop.urls.length === 1 && page.offerLrc(drop.urls[0]))
                drop.acceptProposedAction()
        }
    }
    RowLayout {
        Layout.fillWidth: true
        Layout.margins: 6
        PreparationControls.Action {
            Layout.fillWidth: true
            leftAligned: true; quiet: true
            disclosure: page.showReference ? 1 : 0
            text: page.t("提供参考歌词（可选 · 留空自动识别）")
            onClicked: page.showReference = !page.showReference
        }
        PreparationControls.Action {
            quiet: true; leadingGlyph: "search"
            enabled: !page.locked
            objectName: "searchPreparationLyrics"
            text: page.t("搜网易云歌词")
            onClicked: {
                page.showReference = true
                page.sourceDialogLoader.ensure().openPane("lyrics", page.draft.lyrics_lookup || page.preview.title
                    || page.controller.songs.current.title || page.draft.music_name.replace(/\.[^.]+$/, ""))
            }
        }
    }
    ColumnLayout {
        visible: page.showReference
        Layout.fillWidth: true
        Layout.margins: 12
        PreparationControls.Action {
            objectName: "importLeadLyrics"
            text: page.t("导入本地歌词文件…")
            enabled: !page.locked
            onClicked: {
                if (!referenceSection.flushLead()) return
                page.localLyrics.voice = "lead"
                page.localLyrics.open()
            }
        }
        PreparationControls.Caption { text: page.t("在此处拖入一个 .lrc 文件，填入主唱歌词。") }
        PreparationControls.Caption { text: page.t("保留标点和换行，有助于校对和调整唱腔时自动分句。") }
        ScrollView {
            Layout.fillWidth: true
            Layout.preferredHeight: 122
            UiTextArea {
                id: leadLyrics
                objectName: "preparationLeadLyrics"
                theme: page.theme
                color: page.theme.text
                wrapMode: TextEdit.Wrap
                placeholderText: page.t("粘贴主唱参考歌词…")
                enabled: !page.locked
                textFormat: TextEdit.PlainText
                onTextChanged: if (!referenceSection.syncing) page.sources.cancelLocalLrc()
                onActiveFocusChanged: if (!activeFocus) referenceSection.flushLead()
            }
        }
        UiSurface {
            id: lrcPreview
            readonly property var candidate: page.sources.localLrcPreview
            visible: !!candidate.text
            Layout.fillWidth: true
            tier: "recessed"
            highlighted: true
            implicitHeight: previewContents.implicitHeight + 24
            ColumnLayout {
                id: previewContents
                anchors.fill: parent
                anchors.margins: 12
                PreparationControls.Caption {
                    text: page.t("待导入的主唱 LRC 预览") + " · " + (lrcPreview.candidate.name || "")
                    font.bold: true
                }
                PreparationControls.Caption { text: page.t("只略过明确标注的译文。未标注的行会保留，请核对。") }
                ScrollView {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 122
                    UiTextArea {
                        objectName: "preparationLrcPreview"
                        theme: page.theme
                        color: page.theme.text
                        readOnly: true
                        wrapMode: TextEdit.Wrap
                        text: lrcPreview.candidate.text || ""
                    }
                }
                RowLayout {
                    PreparationControls.Action {
                        objectName: "cancelPreparationLrc"
                        text: page.t("取消")
                        onClicked: page.sources.cancelLocalLrc()
                    }
                    PreparationControls.Action {
                        objectName: "replacePreparationLrc"
                        text: page.t("替换主唱歌词")
                        enabled: !page.locked
                        onClicked: page.sources.replaceLocalLrc()
                    }
                }
            }
        }
        PreparationControls.Toggle {
            objectName: "preparationBackingFillFromLead"
            visible: !page.injecting && page.draft.voice_mode !== "single"
            theme: page.theme
            checked: !!page.draft.backing_fill_from_lead
            enabled: !page.locked && !!page.draft.recognize_lyrics && !backingLyrics.text.trim().length
            text: page.t("根据主唱歌词填充和声歌词（实验）")
            helpText: page.t("未单独填写和声歌词时，按时间对齐从主唱参考歌词自动填充和声空白与语气占位。")
            onToggled: page.set("backing_fill_from_lead", checked)
        }
        PreparationControls.Action {
            quiet: true; leadingGlyph: "plus"
            text: page.t("补充和声歌词")
            onClicked: page.showHarmony = !page.showHarmony
        }
        PreparationControls.Action {
            visible: page.showHarmony
            text: page.t("导入本地和声歌词…")
            enabled: !page.locked
            onClicked: {
                if (!referenceSection.flushBacking()) return
                page.localLyrics.voice = "backing"
                page.localLyrics.open()
            }
        }
        ScrollView {
            visible: page.showHarmony
            Layout.fillWidth: true
            Layout.preferredHeight: 100
            UiTextArea {
                theme: page.theme
                color: page.theme.text
                wrapMode: TextEdit.Wrap
                id: backingLyrics
                objectName: "preparationBackingLyrics"
                placeholderText: page.t("粘贴和声参考歌词…")
                enabled: !page.locked
                textFormat: TextEdit.PlainText
                onActiveFocusChanged: if (!activeFocus) referenceSection.flushBacking()
            }
        }
    }
}
