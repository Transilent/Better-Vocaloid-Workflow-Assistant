import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts
import "core"

ColumnLayout {
    id: panel
    objectName: "feedbackTicketsPanel"
    required property QtObject theme
    required property QtObject feedback
    readonly property var rows: feedback.tickets || []

    spacing: Math.round(8 * theme.scale)

    function tr(message) { return feedback.text(message) }
    function statusColor(status) {
        if (status === "resolved") return theme.success
        if (status === "in_progress") return theme.accent
        if (status === "need_info") return theme.warning
        return theme.muted
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: Math.round(8 * panel.theme.scale)
        Text {
            Layout.fillWidth: true
            color: panel.theme.muted
            font.pixelSize: Math.round(12 * panel.theme.scale)
            wrapMode: Text.Wrap
            text: panel.feedback.ticketsMessage
                || (panel.rows.length > 0
                    ? panel.tr("此处仅展示本机提交过的工单进度与开发者公开回复；点击刷新可同步最新状态。")
                    : panel.tr("还没有通过本机提交过反馈记录。点击上方「应用内提交反馈」即可自动追踪处理进度。"))
        }
        UiButton {
            objectName: "feedbackRefreshTickets"
            theme: panel.theme
            quiet: true
            leadingGlyph: "refresh"
            enabled: !panel.feedback.ticketsBusy && panel.rows.length > 0
            text: panel.feedback.ticketsBusy ? panel.tr("刷新中…") : panel.tr("刷新进度")
            onClicked: panel.feedback.refreshTickets(false)
        }
    }

    Repeater {
        model: panel.rows
        delegate: UiG2Rect {
            id: card
            required property var modelData
            property bool expanded: false
            Layout.fillWidth: true
            radius: VwaTheme.radiusMd
            fillColor: panel.theme.raised
            borderWidth: 1
            borderColor: modelData.has_unread ? panel.theme.accent : panel.theme.line
            implicitHeight: cardCol.implicitHeight + Math.round(20 * panel.theme.scale)

            ColumnLayout {
                id: cardCol
                anchors.fill: parent
                anchors.margins: Math.round(10 * panel.theme.scale)
                spacing: Math.round(6 * panel.theme.scale)

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Math.round(8 * panel.theme.scale)
                    Rectangle {
                        radius: Math.round(4 * panel.theme.scale)
                        color: Qt.rgba(panel.statusColor(card.modelData.status).r,
                                       panel.statusColor(card.modelData.status).g,
                                       panel.statusColor(card.modelData.status).b, 0.16)
                        border.color: panel.statusColor(card.modelData.status)
                        implicitWidth: statusLabel.implicitWidth + Math.round(12 * panel.theme.scale)
                        implicitHeight: statusLabel.implicitHeight + Math.round(4 * panel.theme.scale)
                        Text {
                            id: statusLabel
                            anchors.centerIn: parent
                            color: panel.statusColor(card.modelData.status)
                            font.pixelSize: Math.round(11 * panel.theme.scale)
                            font.weight: Font.DemiBold
                            text: String(card.modelData.status_label || card.modelData.status || "")
                        }
                    }
                    Text {
                        color: panel.theme.muted
                        font.family: "Consolas"
                        font.pixelSize: Math.round(11 * panel.theme.scale)
                        text: String(card.modelData.ticket_id || "")
                    }
                    Text {
                        Layout.fillWidth: true
                        elide: Text.ElideRight
                        color: panel.theme.text
                        font.pixelSize: Math.round(12 * panel.theme.scale)
                        font.weight: Font.DemiBold
                        text: String(card.modelData.title || "")
                    }
                    Text {
                        visible: (card.modelData.resolved_version || "").length > 0
                        color: panel.theme.success
                        font.family: "Consolas"
                        font.pixelSize: Math.round(11 * panel.theme.scale)
                        text: String(card.modelData.resolved_version || "")
                    }
                }

                // Developer public reply
                UiG2Rect {
                    visible: (card.modelData.public_reply || "").length > 0
                    Layout.fillWidth: true
                    radius: VwaTheme.radiusSm
                    fillColor: panel.theme.base
                    borderWidth: 1
                    borderColor: panel.theme.line
                    implicitHeight: replyText.implicitHeight + Math.round(12 * panel.theme.scale)
                    Text {
                        id: replyText
                        anchors.fill: parent
                        anchors.margins: Math.round(6 * panel.theme.scale)
                        color: panel.theme.text
                        font.pixelSize: Math.round(12 * panel.theme.scale)
                        wrapMode: Text.Wrap
                        text: panel.tr("处理回复：") + String(card.modelData.public_reply || "")
                    }
                }

                // Timeline (expandable)
                ColumnLayout {
                    visible: card.expanded && (card.modelData.timeline || []).length > 0
                    Layout.fillWidth: true
                    spacing: Math.round(3 * panel.theme.scale)
                    Repeater {
                        model: card.modelData.timeline || []
                        delegate: Text {
                            required property var modelData
                            Layout.fillWidth: true
                            color: panel.theme.muted
                            font.pixelSize: Math.round(11 * panel.theme.scale)
                            wrapMode: Text.Wrap
                            text: "• " + String(modelData.at || "").slice(0, 16).replace("T", " ") + "  " + String(modelData.summary || "")
                        }
                    }
                }

                // Action buttons row
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Math.round(6 * panel.theme.scale)
                    UiButton {
                        objectName: "feedbackTicketPrimaryAction"
                        visible: (card.modelData.action_hint || "").length > 0 && (card.modelData.action_label || "").length > 0
                        theme: panel.theme
                        primary: true
                        text: String(card.modelData.action_label || "")
                        onClicked: panel.feedback.runTicketAction(
                            String(card.modelData.action_hint || ""),
                            String(card.modelData.resolved_version || "")
                        )
                    }
                    UiButton {
                        visible: (card.modelData.github_issue_url || "").length > 0
                        theme: panel.theme
                        quiet: true
                        trailingGlyph: "external"
                        text: panel.tr("查看关联 Issue")
                        onClicked: panel.feedback.openGithubIssue(String(card.modelData.github_issue_url || ""))
                    }
                    UiButton {
                        visible: !!card.modelData.has_track_url
                        theme: panel.theme
                        quiet: true
                        leadingGlyph: "copy"
                        text: panel.tr("复制查询链接")
                        onClicked: panel.feedback.copyTrackUrl(String(card.modelData.ticket_id || ""))
                    }
                    UiButton {
                        visible: (card.modelData.timeline || []).length > 0
                        theme: panel.theme
                        quiet: true
                        text: card.expanded ? panel.tr("收起记录") : panel.tr("进度明细")
                        onClicked: card.expanded = !card.expanded
                    }
                    Item { Layout.fillWidth: true }
                    UiButton {
                        theme: panel.theme
                        quiet: true
                        text: panel.tr("移除")
                        helpText: panel.tr("仅从本机列表移除，不影响服务端工单")
                        onClicked: panel.feedback.removeLocalTicket(String(card.modelData.ticket_id || ""))
                    }
                }
            }
        }
    }
}
