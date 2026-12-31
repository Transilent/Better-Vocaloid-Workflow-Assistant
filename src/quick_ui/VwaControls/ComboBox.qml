import QtQuick
import "../core"
import QtQuick.Templates as T
import VwaTheme

T.ComboBox {
    id: control
    implicitWidth: Math.max(implicitBackgroundWidth + leftInset + rightInset,
                            implicitContentWidth + leftPadding + rightPadding)
    implicitHeight: Math.max(implicitBackgroundHeight + topInset + bottomInset,
                             implicitContentHeight + topPadding + bottomPadding,
                             implicitIndicatorHeight + topPadding + bottomPadding)
    leftPadding: (mirrored ? 30 : 10) * VwaTheme.scale
    rightPadding: (mirrored ? 10 : 30) * VwaTheme.scale
    verticalPadding: 6 * VwaTheme.scale
    hoverEnabled: true
    font.family: VwaTheme.uiFont
    font.pixelSize: VwaTheme.fontBody
    contentItem: T.TextField {
        text: control.editable ? control.editText : control.displayText
        font: control.font
        color: control.enabled ? VwaTheme.text : VwaTheme.muted
        selectionColor: VwaTheme.selected
        selectedTextColor: VwaTheme.text
        enabled: control.editable
        readOnly: control.down
        autoScroll: control.editable
        inputMethodHints: control.inputMethodHints
        validator: control.validator
        selectByMouse: control.selectTextByMouse
        verticalAlignment: Text.AlignVCenter
    }
    indicator: Text {
        x: control.mirrored ? 10 * VwaTheme.scale : control.width - width - 10 * VwaTheme.scale
        y: (control.height - height) / 2
        text: "\u2304"
        font: control.font
        color: control.enabled ? VwaTheme.text : VwaTheme.muted
    }
    delegate: MenuItem {
        required property int index
        width: ListView.view ? ListView.view.width : control.width
        text: control.textAt(index)
        highlighted: control.highlightedIndex === index
        font: control.font
    }
    background: UiG2Rect {
        implicitWidth: Math.round(140 * VwaTheme.scale)
        implicitHeight: Math.round(34 * VwaTheme.scale)
        radius: VwaTheme.radiusMd
        fillColor: !control.enabled ? VwaTheme.disabledBg
            : control.down ? VwaTheme.pressed : control.hovered ? VwaTheme.hover : VwaTheme.bgRaised
        borderWidth: control.visualFocus ? 2 : 1
        borderColor: control.visualFocus ? VwaTheme.accent : VwaTheme.line
    }
    popup: T.Popup {
        y: control.height + 4
        width: control.width
        implicitHeight: Math.min(contentItem.implicitHeight + topPadding + bottomPadding, 320 * VwaTheme.scale)
        padding: 4 * VwaTheme.scale
        contentItem: ListView {
            implicitHeight: contentHeight
            model: control.delegateModel
            currentIndex: control.highlightedIndex
            highlightMoveDuration: 0
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            T.ScrollBar.vertical: ScrollBar {}
        }
        background: UiG2Rect {
            radius: VwaTheme.radiusMd
            fillColor: VwaTheme.bgRaised
            borderWidth: 1
            borderColor: VwaTheme.line
        }
    }
}
