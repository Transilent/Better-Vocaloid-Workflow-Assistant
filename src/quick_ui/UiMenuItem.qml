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
            color: item.t ? item.t.accent : "#a78bfa"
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
                    return item.t ? item.t.muted : (item.isDark ? "#6b7280" : "#9ca3af")
                if (item.highlighted)
                    return item.isDark ? "#ffffff" : (item.t ? item.t.accentDeep : "#4328a6")
                return item.t ? item.t.text : (item.isDark ? "#f3f4f9" : "#16181f")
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
            return item.isDark ? "#2d3348" : (item.t ? item.t.selected : "#efeafd")
        }
        border.width: item.enabled && item.highlighted ? 1 : 0
        border.color: item.isDark ? Qt.rgba(0.65, 0.55, 1.0, 0.35) : Qt.rgba(0.39, 0.27, 0.83, 0.28)
    }
}
