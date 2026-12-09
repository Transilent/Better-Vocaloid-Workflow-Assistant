import QtQuick
import QtQuick.Controls
import VwaTheme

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
    background: Rectangle {
        radius: combo.theme.radiusMd !== undefined ? combo.theme.radiusMd : Math.round(9 * combo.theme.scale)
        color: !combo.enabled ? combo.theme.base
            : combo.hovered || combo.popup.visible ? (combo.theme.glassControlHover !== undefined ? combo.theme.glassControlHover : combo.theme.hover)
            : (combo.theme.glassControl !== undefined ? combo.theme.glassControl : combo.theme.raised)
        border.width: combo.visualFocus || combo.popup.visible ? 2 : 1
        border.color: combo.activeFocus || combo.popup.visible ? combo.theme.accent
            : (combo.theme.glassBorder !== undefined ? combo.theme.glassBorder : combo.theme.line)
        Behavior on color {
            enabled: !combo.theme.reduceMotion
            ColorAnimation { duration: 90 }
        }
        Rectangle {
            visible: combo.enabled
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: parent.radius
            anchors.rightMargin: parent.radius
            anchors.topMargin: 1
            height: 1
            color: combo.theme.glassSpecular !== undefined ? combo.theme.glassSpecular : (combo.theme.highlightTop || "transparent")
        }
    }
    popup: Popup {
        y: combo.height + 5
        width: combo.width
        implicitHeight: Math.min(contentItem.implicitHeight + Math.round(10 * combo.theme.scale), Math.round(256 * combo.theme.scale))
        padding: Math.round(4 * combo.theme.scale)
        contentItem: ListView {
            clip: true
            implicitHeight: contentHeight
            model: combo.popup.visible ? combo.delegateModel : null
            currentIndex: combo.highlightedIndex
            ScrollIndicator.vertical: ScrollIndicator {}
        }
        background: Rectangle {
            color: combo.theme.menuSurface !== undefined ? combo.theme.menuSurface : VwaTheme.menuSurface
            border.width: 1
            border.color: combo.theme.menuBorder !== undefined ? combo.theme.menuBorder : VwaTheme.menuBorder
            radius: combo.theme.radiusLg !== undefined ? combo.theme.radiusLg : Math.round(11 * combo.theme.scale)
            Rectangle {
                z: -1
                anchors.fill: parent
                anchors.leftMargin: -1
                anchors.rightMargin: -1
                anchors.topMargin: 1
                anchors.bottomMargin: -4
                radius: parent.radius + 1
                color: combo.theme.glassShadow !== undefined ? combo.theme.glassShadow : "transparent"
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.leftMargin: parent.radius
                anchors.rightMargin: parent.radius
                anchors.topMargin: 1
                height: 1
                color: combo.theme.glassSpecular !== undefined ? combo.theme.glassSpecular : (combo.theme.highlightTop || "transparent")
            }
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
        background: Rectangle {
            radius: combo.theme.radiusSm !== undefined ? combo.theme.radiusSm : Math.round(6 * combo.theme.scale)
            color: option.highlighted ? combo.theme.selected : option.hovered ? combo.theme.hover : "transparent"
        }
    }
}
