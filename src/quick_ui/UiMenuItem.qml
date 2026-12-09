import QtQuick
import QtQuick.Controls
import VwaTheme

MenuItem {
    id: item
    property QtObject theme: VwaTheme
    readonly property QtObject t: theme
    readonly property real s: t ? (t.scale || 1) : 1
    readonly property bool isDark: t ? !!t.dark : true

    TextMetrics {
        id: labelMetrics
        font.family: item.t && item.t.uiFont ? item.t.uiFont : ""
        font.pixelSize: Math.round(13 * item.s)
        font.weight: Font.Medium
        text: item.text
    }

    implicitWidth: visible ? Math.max(Math.round(188 * s), Math.ceil(labelMetrics.advanceWidth) + leftPadding + rightPadding + (checkable ? Math.round(22 * s) : 0)) : 0
    implicitHeight: visible ? Math.round(32 * s) : 0
    height: visible ? implicitHeight : 0
    leftPadding: Math.round(12 * s)
    rightPadding: Math.round(12 * s)
    topPadding: 0
    bottomPadding: 0
    hoverEnabled: true

    contentItem: Row {
        spacing: Math.round(8 * item.s)
        Text {
            visible: item.checkable
            width: Math.round(14 * item.s)
            height: item.implicitHeight
            text: item.checked ? "\u2713" : ""
            font.pixelSize: Math.round(13 * item.s)
            font.weight: Font.DemiBold
            color: item.t ? item.t.accent : VwaTheme.accent
            verticalAlignment: Text.AlignVCenter
            horizontalAlignment: Text.AlignHCenter
        }
        Text {
            id: label
            height: item.implicitHeight
            width: Math.max(0, item.availableWidth - (item.checkable ? Math.round(22 * item.s) : 0))
            text: item.text
            font.family: item.t && item.t.uiFont ? item.t.uiFont : ""
            font.pixelSize: Math.round(13 * item.s)
            font.weight: item.highlighted && item.enabled ? Font.Medium : Font.Normal
            color: {
                if (!item.enabled)
                    return item.t ? item.t.muted : VwaTheme.muted
                if (item.highlighted)
                    return item.t && item.t.menuHighlightText !== undefined ? item.t.menuHighlightText : VwaTheme.menuHighlightText
                return item.t ? item.t.text : VwaTheme.text
            }
            opacity: item.enabled ? 1.0 : 0.45
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
        }
    }

    background: Rectangle {
        visible: item.visible
        radius: item.t && item.t.radiusSm !== undefined ? item.t.radiusSm : Math.round(6 * item.s)
        color: {
            if (!item.enabled || !item.highlighted)
                return "transparent"
            return item.t && item.t.menuHighlight !== undefined ? item.t.menuHighlight : VwaTheme.menuHighlight
        }
        border.width: item.enabled && item.highlighted ? 1 : 0
        border.color: item.t && item.t.menuHighlightBorder !== undefined ? item.t.menuHighlightBorder : VwaTheme.menuHighlightBorder
    }
}
