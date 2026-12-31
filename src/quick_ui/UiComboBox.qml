import QtQuick
import QtQuick.Controls
import VwaTheme
import "core"

ComboBox {
    id: combo
    property QtObject theme: VwaTheme
    property string fieldLabel: ""

    textRole: "label"
    valueRole: "value"
    leftPadding: Math.round(11 * theme.scale)
    rightPadding: Math.round(31 * theme.scale)
    font.family: theme.uiFont || "Microsoft YaHei UI"
    font.pixelSize: Math.max(12, Math.round(13 * theme.scale))
    implicitHeight: Math.max(Math.round(34 * theme.scale), implicitContentHeight + Math.round(12 * theme.scale))
    focusPolicy: Qt.StrongFocus
    hoverEnabled: true
    wheelEnabled: false
    HoverHandler {
        enabled: combo.enabled
        cursorShape: Qt.PointingHandCursor
    }
    ToolTip.visible: (hovered || visualFocus) && !!(fieldLabel || currentText)
    ToolTip.delay: 500
    ToolTip.text: [fieldLabel, currentText].filter(Boolean).join(" · ")
    Accessible.name: fieldLabel || currentText
    Accessible.description: fieldLabel ? currentText : ""

    contentItem: Text {
        text: combo.displayText
        font: combo.font
        color: combo.enabled ? combo.theme.text : combo.theme.muted
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        textFormat: Text.PlainText
    }
    indicator: UiIcon {
        x: combo.width - width - Math.round(10 * combo.theme.scale)
        y: Math.round((combo.height - height) / 2)
        width: Math.round(13 * combo.theme.scale)
        height: width
        glyph: "chevron_down"
        rotation: combo.popup.visible ? 180 : 0
        tint: combo.hovered || combo.popup.visible ? combo.theme.text : combo.theme.muted
        Behavior on rotation {
            enabled: !combo.theme.reduceMotion
            NumberAnimation { duration: 110; easing.type: Easing.OutCubic }
        }
    }
    background: UiG2Rect {
        radius: combo.theme.radiusMd
        fillColor: !combo.enabled ? combo.theme.base
            : combo.hovered || combo.popup.visible ? (combo.theme.glassControlHover !== undefined ? combo.theme.glassControlHover : combo.theme.hover)
            : (combo.theme.glassControl !== undefined ? combo.theme.glassControl : combo.theme.raised)
        borderWidth: combo.visualFocus || combo.popup.visible ? 2 : 1
        borderColor: combo.activeFocus || combo.popup.visible ? combo.theme.accent
            : (combo.theme.dark && combo.theme.glassEnabled
                ? Qt.rgba(1, 1, 1, combo.hovered ? 0.18 : 0.11)
                : (combo.theme.glassBorder !== undefined ? combo.theme.glassBorder : combo.theme.line))
        Behavior on fillColor {
            enabled: !combo.theme.reduceMotion
            ColorAnimation { duration: 90 }
        }
        Behavior on borderColor {
            enabled: !combo.theme.reduceMotion
            ColorAnimation { duration: 110 }
        }
    }
    popup: Popup {
        y: combo.height + 5
        width: combo.width
        implicitHeight: Math.min(contentItem.implicitHeight + Math.round(10 * combo.theme.scale), Math.round(256 * combo.theme.scale))
        padding: Math.round(4 * combo.theme.scale)
        transformOrigin: Item.Top
        enter: Transition {
            enabled: !combo.theme.reduceMotion
            ParallelAnimation {
                NumberAnimation { property: "opacity"; from: 0.0; to: 1.0; duration: 110; easing.type: Easing.OutCubic }
                NumberAnimation { property: "scale"; from: 0.97; to: 1.0; duration: 120; easing.type: Easing.OutCubic }
            }
        }
        exit: Transition {
            enabled: !combo.theme.reduceMotion
            NumberAnimation { property: "opacity"; from: 1.0; to: 0.0; duration: 80; easing.type: Easing.InCubic }
        }
        contentItem: ListView {
            clip: true
            implicitHeight: contentHeight
            model: combo.popup.visible ? combo.delegateModel : null
            currentIndex: combo.highlightedIndex
            ScrollIndicator.vertical: ScrollIndicator {}
        }
        background: UiSurface {
            tier: VwaTheme.matteMenu(combo) ? "elevated" : "glass"
            theme: combo.theme
            elevated: true
            radius: combo.theme.radiusLg
            readonly property color menuFill: combo.theme.menuSurface !== undefined ? combo.theme.menuSurface : VwaTheme.menuSurface
            tintColor: isGlassTier ? menuFill : Qt.rgba(menuFill.r, menuFill.g, menuFill.b, 1)
        }
    }
    delegate: ItemDelegate {
        id: option
        required property int index
        width: combo.width - Math.round(8 * combo.theme.scale)
        height: Math.max(Math.round(32 * combo.theme.scale), implicitHeight)
        leftPadding: Math.round(10 * combo.theme.scale)
        rightPadding: leftPadding
        highlighted: combo.highlightedIndex === index
        text: combo.textAt(index)
        contentItem: Text {
            text: option.text
            color: option.highlighted ? combo.theme.accent : combo.theme.text
            font.family: combo.font.family
            font.pixelSize: combo.font.pixelSize
            font.weight: option.highlighted ? Font.DemiBold : Font.Normal
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
        }
        background: UiG2Rect {
            radius: combo.theme.radiusMd
            fillColor: option.highlighted ? combo.theme.selected : option.hovered ? combo.theme.hover : "transparent"
        }
    }
}
