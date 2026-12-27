import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Item {
    id: stack
    objectName: "uiToastStack"
    property QtObject theme: VwaTheme
    required property QtObject controller
    property Item blurSource: null
    readonly property int maxVisible: 3
    readonly property int defaultDurationMs: 2800
    readonly property int alertDurationMs: 4600

    parent: Overlay.overlay ? Overlay.overlay : null
    anchors.top: parent ? parent.top : undefined
    anchors.right: parent ? parent.right : undefined
    anchors.topMargin: Math.round(52 * theme.scale)
    anchors.rightMargin: Math.round(16 * theme.scale)
    width: Math.min(parent ? parent.width - Math.round(32 * theme.scale) : 340, Math.round(340 * theme.scale))
    height: column.implicitHeight
    z: 10000

    ListModel {
        id: toastModel
        objectName: "uiToastModel"
    }

    property int nextId: 1

    function push(message, kind, actionLabel, actionId) {
        const text = String(message || "").trim()
        if (!text)
            return
        const tone = String(kind || "info")
        while (toastModel.count >= maxVisible)
            toastModel.remove(0)
        const isAlert = tone === "warning" || tone === "error" || !!actionLabel
        toastModel.append({
            toastId: nextId++,
            message: text,
            kind: tone,
            actionLabel: actionLabel || "",
            actionId: actionId || "",
            expiresAt: Date.now() + (isAlert ? alertDurationMs : defaultDurationMs)
        })
        sweepTimer.restart()
    }

    function dismiss(toastId) {
        for (let i = 0; i < toastModel.count; ++i) {
            if (toastModel.get(i).toastId === toastId) {
                toastModel.remove(i)
                return
            }
        }
    }

    function accentFor(kind) {
        if (kind === "success")
            return theme.success
        if (kind === "warning")
            return theme.attention
        if (kind === "error")
            return theme.error
        return theme.accent
    }

    Timer {
        id: sweepTimer
        interval: 250
        repeat: true
        running: toastModel.count > 0
        onTriggered: {
            const now = Date.now()
            for (let i = toastModel.count - 1; i >= 0; --i) {
                if (toastModel.get(i).expiresAt <= now)
                    toastModel.remove(i)
            }
        }
    }

    Connections {
        target: stack.controller
        ignoreUnknownSignals: true
        function onToastActionRequested(message, kind, actionLabel, actionId) {
            for (let i = toastModel.count - 1; i >= 0; --i)
                if (toastModel.get(i).actionId) toastModel.remove(i)
            stack.push(message, kind, actionLabel, actionId)
        }
        function onToastRequested(message, kind) {
            stack.push(message, kind)
        }
    }

    Column {
        id: column
        width: parent.width
        spacing: Math.round(8 * stack.theme.scale)

        Repeater {
            model: toastModel
            delegate: Item {
                id: toastItem
                required property int toastId
                required property string message
                required property string kind
                required property string actionLabel
                required property string actionId
                width: column.width
                height: row.implicitHeight + Math.round(18 * stack.theme.scale)
                opacity: 1
                scale: 1

                NumberAnimation on opacity {
                    from: 0; to: 1
                    duration: stack.theme.reduceMotion ? 0 : 140
                    easing.type: Easing.OutCubic
                    running: !stack.theme.reduceMotion
                }
                NumberAnimation on scale {
                    from: 0.95; to: 1.0
                    duration: stack.theme.reduceMotion ? 0 : 180
                    easing.type: Easing.OutBack
                    running: !stack.theme.reduceMotion
                }

                UiGlassSurface {
                    anchors.fill: parent
                    theme: stack.theme
                    elevated: true
                    highlighted: kind === "error" || kind === "warning"
                    radius: stack.theme.radiusLg
                }

                Rectangle {
                    anchors.left: parent.left
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    anchors.margins: Math.round(5 * stack.theme.scale)
                    width: Math.round(3 * stack.theme.scale)
                    radius: Math.round(2 * stack.theme.scale)
                    color: stack.accentFor(kind)
                }

                RowLayout {
                    id: row
                    anchors.fill: parent
                    anchors.leftMargin: Math.round(14 * stack.theme.scale)
                    anchors.rightMargin: Math.round(10 * stack.theme.scale)
                    spacing: Math.round(8 * stack.theme.scale)

                    Label {
                        Layout.fillWidth: true
                        text: message
                        color: stack.theme.text
                        font.pixelSize: stack.theme.fontSm
                        wrapMode: Text.WordWrap
                        textFormat: Text.PlainText
                    }
                    UiButton {
                        theme: stack.theme
                        visible: !!toastItem.actionId
                        text: toastItem.actionLabel
                        onClicked: {
                            const key = toastItem.actionId
                            stack.dismiss(toastItem.toastId)
                            stack.controller.triggerToastAction(key)
                        }
                    }
                    UiButton {
                        theme: stack.theme
                        quiet: true
                        text: qsTr("关闭提示")
                        glyph: "close"
                        implicitHeight: Math.round(22 * stack.theme.scale)
                        leftPadding: Math.round(6 * stack.theme.scale)
                        rightPadding: Math.round(6 * stack.theme.scale)
                        onClicked: stack.dismiss(toastId)
                    }
                }
            }
        }
    }
}
