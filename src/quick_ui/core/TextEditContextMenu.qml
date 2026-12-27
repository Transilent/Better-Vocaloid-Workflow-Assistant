import QtQuick
import VwaTheme
import QtQuick.Controls
import ".."

Item {
    id: context
    required property Item editor
    property QtObject theme: VwaTheme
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

    UiMenu {
        id: menu
        objectName: "textEditContextMenu"
        parent: Overlay.overlay
        theme: context.theme
        focus: false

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
        UiMenuSeparator {}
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
