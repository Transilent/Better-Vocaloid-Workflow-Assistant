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
    readonly property QtObject phrases: controller.phrases
    property bool issuesOnly: false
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
            labels: [directory.t("全部"), directory.t("仅看有问题")]
            currentIndex: directory.issuesOnly ? 1 : 0
            onActivated: i => directory.issuesOnly = i === 1
        }
        UiButton {
            objectName: "tuningLyricPanelOpen"
            theme: directory.theme
            Layout.fillWidth: true
            text: directory.t("二次灌词 / 换网易云歌词")
            enabled: !!directory.controller.view.source && !directory.controller.view.busy
            onClicked: directory.editLyrics()
        }
        ListView {
            id: list
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 4
            keyNavigationEnabled: false
            activeFocusOnTab: true
            model: directory.rows.filter(p => !directory.issuesOnly || p.issues.length || p.different)
            function step(delta, event) {
                const i = model.findIndex(p => p.number === directory.phrases.activeIndex)
                const next = model[Math.max(0, i + delta)]
                if (next) directory.phrases.select(next.number, !!(event.modifiers & Qt.ShiftModifier), false)
            }
            Keys.onUpPressed: event => step(-1, event)
            Keys.onDownPressed: event => step(1, event)
            ScrollBar.vertical: UiScrollBar { theme: directory.theme }
            delegate: Rectangle {
                id: row
                required property var modelData
                width: list.width - 6
                height: 78 * directory.theme.scale
                radius: 7
                color: modelData.selected ? Qt.alpha(directory.theme.accent, .13)
                       : hover.containsMouse ? directory.theme.bgRaised : "transparent"
                border.color: modelData.number === directory.phrases.activeIndex ? directory.theme.accent : "transparent"
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 8
                    spacing: 2
                    RowLayout {
                        Layout.fillWidth: true
                        Label {
                            text: (row.modelData.number + 1) + "   " + row.modelData.time
                            color: directory.theme.muted
                            font.pixelSize: 11
                        }
                        Item { Layout.fillWidth: true }
                        Label {
                            font.pixelSize: 11
                            color: "#d88b34"
                            Layout.maximumWidth: Math.max(30, row.width - 99)
                            elide: Text.ElideRight
                            text: [...new Set(row.modelData.issues.map(issue =>
                                issue.group === "split_ghost" ? directory.t("碎音")
                                : issue.group === "lyric_gap" ? directory.t("错字")
                                : Math.abs(issue.action.delta || 0) === 12 ? directory.t("八度")
                                : Math.abs(issue.action.delta || 0) >= 7 ? directory.t("大跳") : issue.label))].join(" · ")
                        }
                    }
                    Label {
                        text: (row.modelData.different ? "≠  " : "") + (row.modelData.lyric || row.modelData.score)
                        textFormat: Text.PlainText
                        Layout.fillWidth: true
                        color: directory.theme.text
                        elide: Text.ElideRight
                        font.weight: row.modelData.selected ? Font.DemiBold : Font.Normal
                    }
                    UiBadge { theme: directory.theme; text: row.modelData.style; Layout.maximumWidth: row.width - 18 }
                }
                MouseArea {
                    id: hover
                    anchors.fill: parent
                    hoverEnabled: true
                    acceptedButtons: Qt.LeftButton | Qt.RightButton
                    ToolTip.visible: containsMouse && row.modelData.different
                    ToolTip.text: row.modelData.score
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
