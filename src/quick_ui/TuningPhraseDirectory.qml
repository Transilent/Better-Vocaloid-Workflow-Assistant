import QtQuick
import VwaTheme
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
    property bool _skipNextReveal: false
    property int _lastActiveIndex: -1
    function hasIssue(p) { return p.issues.length > 0 || (p.different && !phrases.pinyinDominant) }
    readonly property int issuePhraseCount: rows.filter(p => hasIssue(p)).length
    readonly property var visibleRows: rows.filter(p => !issuesOnly || hasIssue(p))
    signal editLyrics()
    color: theme.glassChrome
    objectName: "tuningPhraseDirectory"
    function t(value) { return controller.text(value) }
    function reveal() {
        const active = phrases.activeIndex
        const changedActive = active !== _lastActiveIndex
        _lastActiveIndex = active
        if (_skipNextReveal) {
            _skipNextReveal = false
            return
        }
        if (!changedActive) return
        const i = visibleRows.findIndex(p => p.number === active)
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
        RowLayout {
            visible: directory.workspaceTab === 1 && directory.rows.length > 0
            Layout.fillWidth: true
            spacing: 4
            Label {
                Layout.fillWidth: true
                text: directory.t("已选") + " " + directory.rows.filter(p => p.selected).length
                color: directory.theme.accent
                font.weight: Font.DemiBold
                font.pixelSize: 11
            }
            UiButton {
                objectName: "tuningPhraseSelectAll"
                theme: directory.theme; quiet: true
                implicitHeight: 24; topPadding: 3; bottomPadding: 3; leftPadding: 6; rightPadding: 6; font.pixelSize: 11
                text: directory.t("全选")
                onClicked: { directory._skipNextReveal = true; directory.phrases.selectBatch("all") }
            }
            UiButton {
                objectName: "tuningPhraseSelectInvert"
                theme: directory.theme; quiet: true
                implicitHeight: 24; topPadding: 3; bottomPadding: 3; leftPadding: 6; rightPadding: 6; font.pixelSize: 11
                text: directory.t("反选")
                onClicked: { directory._skipNextReveal = true; directory.phrases.selectBatch("invert") }
            }
            UiButton {
                objectName: "tuningPhraseSelectOnly"
                theme: directory.theme; quiet: true
                implicitHeight: 24; topPadding: 3; bottomPadding: 3; leftPadding: 6; rightPadding: 6; font.pixelSize: 11
                text: directory.t("仅当前")
                enabled: directory.rows.filter(p => p.selected).length > 1
                onClicked: { directory._skipNextReveal = true; directory.phrases.selectBatch("only_active") }
            }
        }
        ListView {
            id: list
            objectName: "tuningPhraseList"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 5
            keyNavigationEnabled: false
            activeFocusOnTab: true
            model: directory.visibleRows.length
            function step(delta, event) {
                const items = directory.visibleRows
                const i = items.findIndex(p => p.number === directory.phrases.activeIndex)
                const next = items[Math.max(0, Math.min(items.length - 1, i + delta))]
                if (next) directory.phrases.select(next.number, !!(event.modifiers & Qt.ShiftModifier), false)
            }
            Keys.onUpPressed: event => step(-1, event)
            Keys.onDownPressed: event => step(1, event)
            ScrollBar.vertical: UiScrollBar { theme: directory.theme }
            delegate: UiG2Rect {
                id: row
                required property int index
                readonly property var modelData: (index >= 0 && index < directory.visibleRows.length)
                    ? directory.visibleRows[index] : null
                visible: !!modelData
                width: Math.max(0, list.width - 8)
                implicitHeight: modelData ? (rowCol.implicitHeight + 14) : 0
                height: implicitHeight
                radius: VwaTheme.radiusMd
                fillColor: !modelData ? "transparent"
                       : modelData.selected ? Qt.alpha(directory.theme.accent, 0.14)
                       : hover.containsMouse ? directory.theme.bgRaised : Qt.alpha(directory.theme.bgRaised, 0.35)
                borderWidth: modelData && modelData.number === directory.phrases.activeIndex ? 1.5 : 1
                borderColor: !modelData ? "transparent"
                    : modelData.number === directory.phrases.activeIndex
                        ? directory.theme.accent
                        : (modelData.selected ? Qt.alpha(directory.theme.accent, 0.45) : Qt.alpha(directory.theme.line, 0.6))
                ColumnLayout {
                    id: rowCol
                    z: 1
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: 8
                    spacing: 4
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6
                        Rectangle {
                            visible: directory.workspaceTab === 1
                            width: 16; height: 16; radius: directory.theme.radiusXs
                            color: row.modelData && row.modelData.selected ? directory.theme.accent : "transparent"
                            border.width: 1.5
                            border.color: row.modelData && row.modelData.selected ? directory.theme.accent : directory.theme.muted
                            UiIcon {
                                anchors.centerIn: parent
                                visible: !!row.modelData && !!row.modelData.selected
                                glyph: "check"
                                tint: directory.theme.accentInk
                                implicitWidth: 10; implicitHeight: 10
                            }
                            MouseArea {
                                anchors.fill: parent
                                anchors.margins: -5
                                cursorShape: Qt.PointingHandCursor
                                onClicked: mouse => {
                                    if (!row.modelData) return
                                    mouse.accepted = true
                                    directory._skipNextReveal = true
                                    directory.phrases.toggleSelect(row.modelData.number)
                                }
                            }
                        }
                        Label {
                            text: row.modelData ? ((row.modelData.number + 1) + "  " + row.modelData.time) : ""
                            color: directory.theme.muted
                            font.family: directory.theme.monoFont
                            font.pixelSize: 11
                        }
                        Item { Layout.fillWidth: true }
                        Label {
                            visible: !!row.modelData && row.modelData.issues.length > 0
                            font.pixelSize: 11
                            font.weight: Font.Medium
                            color: directory.theme.warning
                            Layout.maximumWidth: Math.max(36, row.width - 108)
                            elide: Text.ElideRight
                            text: row.modelData ? [...new Set(row.modelData.issues.map(issue =>
                                issue.group === "split_ghost" ? directory.t("碎音")
                                : issue.group === "lyric_gap" ? directory.t("错字")
                                : Math.abs(issue.action.delta || 0) === 12 ? directory.t("八度")
                                : Math.abs(issue.action.delta || 0) >= 7 ? directory.t("大跳") : issue.label))].join(" · ") : ""
                        }
                    }
                    Label {
                        text: row.modelData ? (row.modelData.lyric || row.modelData.score || directory.t("（无歌词音符）")) : ""
                        textFormat: Text.PlainText
                        Layout.fillWidth: true
                        color: directory.theme.text
                        font.pixelSize: 13
                        font.weight: row.modelData && row.modelData.selected ? Font.DemiBold : Font.Normal
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                    }
                    Label {
                        visible: !!row.modelData && !!row.modelData.hasReferenceLyric && !!row.modelData.score
                        text: row.modelData ? row.modelData.score : ""
                        textFormat: Text.PlainText
                        Layout.fillWidth: true
                        color: directory.theme.muted
                        font.pixelSize: 11
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                    }
                    RowLayout {
                        visible: !!row.modelData && (directory.workspaceTab === 1 || row.modelData.isCustomStyle)
                        Layout.fillWidth: true
                        spacing: 6
                        UiG2Rect {
                            width: Math.min(row.width - 20, styleLabel.implicitWidth + 14)
                            height: 20
                            radius: height / 2
                            fillColor: row.modelData && row.modelData.isCustomStyle
                                ? Qt.alpha(row.modelData.styleColor || directory.theme.accent, 0.22)
                                : Qt.alpha(directory.theme.bgSurface, 0.85)
                            borderWidth: 1
                            borderColor: row.modelData && row.modelData.isCustomStyle
                                ? Qt.alpha(row.modelData.styleColor || directory.theme.accent, 0.65)
                                : directory.theme.line
                            Label {
                                id: styleLabel
                                anchors.centerIn: parent
                                width: Math.min(implicitWidth, parent.width - 10)
                                text: row.modelData ? row.modelData.style : ""
                                textFormat: Text.PlainText
                                font.pixelSize: 11
                                color: row.modelData && row.modelData.isCustomStyle ? directory.theme.text : directory.theme.muted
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
                        if (!row.modelData) return
                        list.forceActiveFocus()
                        const right = mouse.button === Qt.RightButton
                        if (!right || !row.modelData.selected) {
                            directory._skipNextReveal = true
                            directory.phrases.select(row.modelData.number, !!(mouse.modifiers & Qt.ShiftModifier),
                                                     !!(mouse.modifiers & Qt.ControlModifier))
                        }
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
        UiMenuItem {
            readonly property int picked: directory.rows.filter(p => p.selected).length
            text: picked > 1
                ? directory.t("从已选乐句批量蒸馏风格卡") + " (" + picked + ")"
                : directory.t("从选中乐句蒸馏风格卡")
            onTriggered: directory.phrases.distill()
        }
        UiMenuItem { text: directory.t("恢复自动分句"); onTriggered: directory.phrases.boundary("reset", -1) }
    }
}
