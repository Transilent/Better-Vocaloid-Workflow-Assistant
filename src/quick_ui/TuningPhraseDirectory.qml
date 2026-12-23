import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Rectangle {
    id: directory
    required property QtObject theme
    required property QtObject controller
    required property var rows
    required property real cursor
    property int workspaceTab: 0
    readonly property QtObject phrases: controller.phrases
    property bool issuesOnly: false
    function hasIssue(p) { return p.issues.length > 0 || (p.different && !phrases.pinyinDominant) }
    readonly property int issuePhraseCount: rows.filter(p => hasIssue(p)).length
    signal editLyrics()
    color: theme.glassChrome
    objectName: "tuningPhraseDirectory"
    function t(value) { return controller.text(value) }
    function reveal() {
        const i = list.model.findIndex(p => p.number === phrases.activeIndex)
        if (i >= 0) list.positionViewAtIndex(i, ListView.Contain)
    }
    Connections {
        target: directory.phrases
        function onChanged() { Qt.callLater(directory.reveal) }
    }
    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 8
        spacing: 6
        UiSegmentedControl {
            theme: directory.theme
            Layout.fillWidth: true
            labels: [
                directory.t("全部") + (directory.rows.length ? " (" + directory.rows.length + ")" : ""),
                directory.t("仅看有问题") + (directory.issuePhraseCount ? " (" + directory.issuePhraseCount + ")" : "")
            ]
            currentIndex: directory.issuesOnly ? 1 : 0
            onActivated: i => directory.issuesOnly = i === 1
        }
        UiButton {
            objectName: "tuningLyricPanelOpen"
            theme: directory.theme
            Layout.fillWidth: true
            leadingGlyph: "lyrics"
            text: directory.phrases.pinyinDominant
                ? directory.t("灌词 / 挂钩汉字对照")
                : directory.t("二次灌词 / 换网易云歌词")
            enabled: !!directory.controller.view.source && !directory.controller.view.busy
            onClicked: directory.editLyrics()
        }
        Label {
            visible: directory.workspaceTab === 1 && directory.rows.length > 0
            Layout.fillWidth: true
            text: directory.t("按住 Shift / Ctrl 可多选乐句，在右侧批量设置风格。")
            color: directory.theme.muted
            font.pixelSize: 11
            wrapMode: Text.Wrap
        }
        ListView {
            id: list
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 5
            keyNavigationEnabled: false
            activeFocusOnTab: true
            model: directory.rows.filter(p => !directory.issuesOnly || directory.hasIssue(p))
            function step(delta, event) {
                const i = model.findIndex(p => p.number === directory.phrases.activeIndex)
                const next = model[Math.max(0, Math.min(model.length - 1, i + delta))]
                if (next) directory.phrases.select(next.number, !!(event.modifiers & Qt.ShiftModifier), false)
            }
            Keys.onUpPressed: event => step(-1, event)
            Keys.onDownPressed: event => step(1, event)
            ScrollBar.vertical: UiScrollBar { theme: directory.theme }
            delegate: Rectangle {
                id: row
                required property var modelData
                width: Math.max(0, list.width - 8)
                implicitHeight: rowCol.implicitHeight + 14
                height: implicitHeight
                radius: 8
                color: modelData.selected ? Qt.alpha(directory.theme.accent, 0.14)
                       : hover.containsMouse ? directory.theme.bgRaised : Qt.alpha(directory.theme.bgRaised, 0.35)
                border.width: modelData.number === directory.phrases.activeIndex ? 1.5 : 1
                border.color: modelData.number === directory.phrases.activeIndex
                    ? directory.theme.accent
                    : (modelData.selected ? Qt.alpha(directory.theme.accent, 0.45) : Qt.alpha(directory.theme.line, 0.6))
                ColumnLayout {
                    id: rowCol
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: 8
                    spacing: 4
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6
                        Label {
                            text: (row.modelData.number + 1) + "  " + row.modelData.time
                            color: directory.theme.muted
                            font.family: directory.theme.monoFont
                            font.pixelSize: 11
                        }
                        Item { Layout.fillWidth: true }
                        Label {
                            visible: row.modelData.issues.length > 0
                            font.pixelSize: 11
                            font.weight: Font.Medium
                            color: "#e09b3d"
                            Layout.maximumWidth: Math.max(36, row.width - 108)
                            elide: Text.ElideRight
                            text: [...new Set(row.modelData.issues.map(issue =>
                                issue.group === "split_ghost" ? directory.t("碎音")
                                : issue.group === "lyric_gap" ? directory.t("错字")
                                : Math.abs(issue.action.delta || 0) === 12 ? directory.t("八度")
                                : Math.abs(issue.action.delta || 0) >= 7 ? directory.t("大跳") : issue.label))].join(" · ")
                        }
                    }
                    Label {
                        text: row.modelData.lyric || row.modelData.score || directory.t("（无歌词音符）")
                        textFormat: Text.PlainText
                        Layout.fillWidth: true
                        color: directory.theme.text
                        font.pixelSize: 13
                        font.weight: row.modelData.selected ? Font.DemiBold : Font.Normal
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                    }
                    Label {
                        visible: !!row.modelData.hasReferenceLyric && !!row.modelData.score
                        text: row.modelData.score
                        textFormat: Text.PlainText
                        Layout.fillWidth: true
                        color: directory.theme.muted
                        font.pixelSize: 11
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                    }
                    RowLayout {
                        visible: directory.workspaceTab === 1 || row.modelData.isCustomStyle
                        Layout.fillWidth: true
                        spacing: 6
                        Rectangle {
                            width: Math.min(row.width - 20, styleLabel.implicitWidth + 14)
                            height: 20
                            radius: 10
                            color: row.modelData.isCustomStyle
                                ? Qt.alpha(row.modelData.styleColor || directory.theme.accent, 0.22)
                                : Qt.alpha(directory.theme.bgSurface, 0.85)
                            border.width: 1
                            border.color: row.modelData.isCustomStyle
                                ? Qt.alpha(row.modelData.styleColor || directory.theme.accent, 0.65)
                                : directory.theme.line
                            Label {
                                id: styleLabel
                                anchors.centerIn: parent
                                width: Math.min(implicitWidth, parent.width - 10)
                                text: row.modelData.style
                                textFormat: Text.PlainText
                                font.pixelSize: 11
                                color: row.modelData.isCustomStyle ? directory.theme.text : directory.theme.muted
                                elide: Text.ElideRight
                            }
                        }
                        Item { Layout.fillWidth: true }
                    }
                }
                MouseArea {
                    id: hover
                    anchors.fill: parent
                    hoverEnabled: true
                    acceptedButtons: Qt.LeftButton | Qt.RightButton
                    onClicked: mouse => {
                        list.forceActiveFocus()
                        const right = mouse.button === Qt.RightButton
                        if (!right || !row.modelData.selected)
                            directory.phrases.select(row.modelData.number, !!(mouse.modifiers & Qt.ShiftModifier),
                                                     !!(mouse.modifiers & Qt.ControlModifier))
                        if (right) menu.popup()
                    }
                }
            }
        }
    }
    UiMenu {
        id: menu
        theme: directory.theme
        UiMenuItem { text: directory.t("在此处拆成两句"); onTriggered: directory.phrases.boundary("split", directory.cursor) }
        UiMenuItem {
            text: directory.t("与下一句合并")
            enabled: directory.phrases.activeIndex + 1 < directory.rows.length
            onTriggered: directory.phrases.boundary("merge", directory.cursor)
        }
        UiMenuItem { text: directory.t("从选中乐句蒸馏风格卡"); onTriggered: directory.phrases.distill() }
        UiMenuItem { text: directory.t("恢复自动分句"); onTriggered: directory.phrases.boundary("reset", -1) }
    }
}
