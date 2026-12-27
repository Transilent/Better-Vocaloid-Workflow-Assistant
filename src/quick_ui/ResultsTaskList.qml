import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

ColumnLayout {
    required property var page
    readonly property alias count: library.count
    objectName: "taskListPanel"
    spacing: 0

    UiCard {
        Layout.fillWidth: true
        Layout.margins: 8
        Layout.preferredHeight: bulkContents.implicitHeight + 14
        visible: page.checked.length > 0
        theme: page.theme
        ColumnLayout {
            id: bulkContents
            anchors.fill: parent
            anchors.margins: 7
            spacing: 4
            RowLayout {
                Layout.fillWidth: true
                ResultsControls.Heading { text: qsTr("已选 %1 首").arg(page.checked.length) }
                Item { Layout.fillWidth: true }
                ResultsControls.Action { text: qsTr("取消选择"); quiet: true; onClicked: page.checked = [] }
            }
            ResultsControls.Action {
                Layout.fillWidth: true
                leadingGlyph: "eraser"
                text: qsTr("批量清缓存") + page.saving(page.bulkTotals.cache)
                enabled: !page.busy && !!page.bulkTotals.ready && page.bulkTotals.cache > 0
                onClicked: page.confirmCleanup(page.checked, true)
            }
            ResultsControls.Action {
                Layout.fillWidth: true
                leadingGlyph: "trash"
                text: qsTr("批量删除") + page.saving(page.bulkTotals.bytes)
                destructive: true
                enabled: !page.busy && !!page.bulkTotals.ready
                onClicked: page.confirmCleanup(page.checked, false)
            }
        }
    }

    Item {
        Layout.fillWidth: true; Layout.fillHeight: true
        ListView {
            id: library
            objectName: "taskList"
            anchors.fill: parent
            anchors.margins: 8
            clip: true
            spacing: 4
            boundsBehavior: Flickable.StopAtBounds
            model: page.history ? page.history.model : null
            reuseItems: true
            ScrollBar.vertical: UiScrollBar { theme: page.theme }
            delegate: UiCard {
                id: entry
                objectName: "historyProjectCard"
                required property var rowData
                readonly property var modelData: rowData
                width: library.width - 5
                readonly property bool currentProject: modelData.jobId === page.current.id
                readonly property string locationHint: modelData.sameTitleLocation || ""
                height: locationHint ? 108 : 90
                theme: page.theme
                highlighted: modelData.jobId === page.selected

                RowLayout {
                    anchors.fill: parent
                    anchors.margins: 8
                    spacing: 7
                    UiCheckBox {
                        theme: page.theme
                        Accessible.name: qsTr("选择 %1").arg(entry.modelData.title)
                        checked: page.checked.indexOf(entry.modelData.jobId) >= 0
                        onToggled: page.mark(entry.modelData.jobId, checked)
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; Layout.fillHeight: true
                        spacing: 3
                        RowLayout {
                            Layout.fillWidth: true
                            UiIcon { glyph: "music_note"; tint: page.theme.muted; width: 15; height: 15 }
                            ResultsControls.Heading {
                                Layout.fillWidth: true
                                text: entry.modelData.title
                                elide: Text.ElideRight
                                HoverHandler { id: titleHover }
                                ToolTip.visible: titleHover.hovered && truncated
                                ToolTip.text: text
                            }
                            UiBadge {
                                objectName: "historyCurrentProjectBadge"
                                theme: page.theme
                                visible: entry.currentProject
                                text: qsTr("当前工程")
                                ink: page.theme.accent
                            }
                            ResultsControls.TextNote {
                                text: entry.modelData.sizeText || qsTr("计算中…")
                                font.family: page.theme.monoFont
                                font.features: ({"tnum": 1})
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            UiStatusDot {
                                theme: page.theme
                                state: entry.modelData.state === "running" ? "running"
                                    : entry.modelData.state === "failed" ? "error"
                                    : entry.modelData.state === "done" ? "ready" : "idle"
                            }
                            ResultsControls.TextNote {
                                Layout.fillWidth: true
                                text: entry.modelData.statusText
                                elide: Text.ElideRight
                            }
                            ResultsControls.TextNote { font.features: ({"tnum": 1}); text: entry.modelData.updatedText }
                        }
                        ResultsControls.TextNote {
                            objectName: "historySameTitleLocation"
                            Layout.fillWidth: true
                            visible: !!entry.locationHint
                            text: entry.locationHint
                            elide: Text.ElideMiddle
                            Accessible.name: text
                            HoverHandler { id: locationHover }
                            ToolTip.visible: locationHover.hovered && !!text
                            ToolTip.text: text
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            visible: !!(entry.modelData.stages || []).length
                            Repeater {
                                model: entry.modelData.stages || []
                                delegate: UiBadge {
                                    required property string modelData
                                    theme: page.theme
                                    text: modelData
                                }
                            }
                            Item { Layout.fillWidth: true }
                        }
                        TapHandler {
                            onTapped: page.controller.selectTask(entry.modelData.jobId)
                        }
                    }
                }
            }
        }
        UiEmptyState {
            objectName: "historyEmptyState"
            theme: page.theme
            anchors.centerIn: parent
            width: Math.max(140, parent.width - 34)
            visible: library.count === 0 && !page.controller.taskLoading
            glyph: "nav_results"
            title: page.filtered ? qsTr("没有找到歌曲") : qsTr("暂无历史工程")
            detail: page.filtered ? qsTr("可更换关键词或调整筛选条件。")
                : qsTr("登记已有的歌曲工程目录，即可在这里查看产物。")
            actionText: page.filtered ? "" : qsTr("登记目录…")
            onTriggered: page.openRegisterFolder()
        }
    }
}
