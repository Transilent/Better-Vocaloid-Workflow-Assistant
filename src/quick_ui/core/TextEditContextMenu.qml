import QtQuick
import VwaTheme
import QtQuick.Controls

Item {
    id: context
    required property Item editor
    property QtObject theme: VwaTheme
    readonly property real s: theme ? (theme.scale || 1) : 1
    anchors.fill: parent

    TapHandler {
        acceptedButtons: Qt.RightButton
        onTapped: point => {
            context.editor.forceActiveFocus(Qt.MouseFocusReason)
            const pos = context.mapToItem(menu.parent, point.position)
            const margin = 8
            menu.x = Math.max(margin, Math.min(pos.x, menu.parent.width - menu.implicitWidth - margin))
            menu.y = Math.max(margin, Math.min(pos.y, menu.parent.height - menu.implicitHeight - margin))
            menu.open()
        }
    }

    // Self-contained glass Menu inside core/ so core/ never creates a circular
    // directory import back to root UiMenu -> core/UiGlassSurface (PM-056).
    Menu {
        id: menu
        objectName: "textEditContextMenu"
        parent: Overlay.overlay
        focus: false
        topPadding: Math.round(6 * context.s)
        bottomPadding: Math.round(6 * context.s)
        leftPadding: Math.round(6 * context.s)
        rightPadding: Math.round(6 * context.s)

        palette.window: context.theme ? context.theme.menuBg : VwaTheme.menuBg
        palette.windowText: context.theme ? context.theme.text : VwaTheme.text
        palette.base: context.theme ? context.theme.menuBg : VwaTheme.menuBg
        palette.text: context.theme ? context.theme.text : VwaTheme.text
        palette.button: context.theme ? context.theme.menuButtonBg : VwaTheme.menuButtonBg
        palette.buttonText: context.theme ? context.theme.text : VwaTheme.text
        palette.highlight: context.theme ? context.theme.menuHighlight : VwaTheme.menuHighlight
        palette.highlightedText: context.theme ? context.theme.menuHighlightText : VwaTheme.menuHighlightText
        palette.mid: context.theme ? context.theme.menuSeparator : VwaTheme.menuSeparator

        background: UiSurface {
            tier: VwaTheme.matteMenu(context.editor) ? "elevated" : "glass"
            readonly property QtObject t: context.theme || VwaTheme
            theme: t
            elevated: true
            implicitWidth: Math.round(196 * context.s)
            radius: t.radiusLg
            readonly property color menuFill: t.menuSurface !== undefined ? t.menuSurface : VwaTheme.menuSurface
            tintColor: isGlassTier ? menuFill : Qt.rgba(menuFill.r, menuFill.g, menuFill.b, 1)
        }

        delegate: UiMenuItem { theme: context.theme }

        Action {
            objectName: "textEditCut"
            text: qsTr("剪切")
            enabled: !context.editor.readOnly && !!context.editor.selectedText
            onTriggered: context.editor.cut()
        }
        Action {
            objectName: "textEditCopy"
            text: qsTr("复制")
            enabled: !!context.editor.selectedText
            onTriggered: context.editor.copy()
        }
        Action {
            objectName: "textEditPaste"
            text: qsTr("粘贴")
            enabled: menu.visible && !context.editor.readOnly && context.editor.canPaste
            onTriggered: context.editor.paste()
        }
        Action {
            objectName: "textEditSelectAll"
            text: qsTr("全选")
            enabled: context.editor.length > 0
            onTriggered: context.editor.selectAll()
        }
        Action {
            objectName: "textEditClear"
            text: qsTr("清空")
            enabled: !context.editor.readOnly && context.editor.length > 0
            onTriggered: context.editor.remove(0, context.editor.length)
        }
        UiMenuSeparator { theme: context.theme }
        Action {
            objectName: "textEditUndo"
            text: qsTr("撤销")
            enabled: !context.editor.readOnly && !!context.editor.canUndo
            onTriggered: context.editor.undo()
        }
        Action {
            objectName: "textEditRedo"
            text: qsTr("重做")
            enabled: !context.editor.readOnly && !!context.editor.canRedo
            onTriggered: context.editor.redo()
        }
    }
}
