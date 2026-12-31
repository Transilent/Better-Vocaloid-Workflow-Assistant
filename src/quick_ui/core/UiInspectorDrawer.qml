import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts

Drawer {
    id: sheet
    property QtObject theme: VwaTheme
    property string title: ""
    property string subtitle: ""
    property bool pageScoped: true
    property bool showCloseButton: true
    property Item blurSource: null
    property real preferredWidth: 460
    property var _afterClosedAction: null
    property bool _settled: false

    signal accepted()
    signal rejected()

    function releaseDrawer() {
        VwaTheme.unregisterDrawer(sheet)
        VwaTheme.unregisterOverlay(sheet)
    }
    onVisibleChanged: {
        if (visible) {
            VwaTheme.registerOverlay(sheet)
            VwaTheme.registerDrawer(sheet)
        } else {
            releaseDrawer()
        }
    }
    Component.onDestruction: releaseDrawer()

    onAboutToShow: _settled = false

    function accept() {
        _settled = true
        accepted()
        close()
    }
    function reject() {
        _settled = true
        rejected()
        close()
    }
    function openAfterClosed(callback) {
        if (visible) {
            _afterClosedAction = callback
            close()
        } else if (callback) {
            Qt.callLater(callback)
        }
    }

    readonly property Connections pageConnections: Connections {
        target: VwaTheme
        enabled: sheet.pageScoped
        function onClosePageModalsRequested() {
            sheet._afterClosedAction = null
            if (sheet.visible) sheet.close()
        }
    }

    // Qt Quick Drawer ignores Popup.CloseOnEscape when interactive is false;
    // handle Escape explicitly while honoring Popup.NoAutoClose and modal ownership.
    readonly property Shortcut escapeShortcut: Shortcut {
        sequence: "Esc"
        enabled: !VwaTheme.hasActiveModal && sheet.visible && (sheet.closePolicy & Popup.CloseOnEscape) !== 0
        onActivated: sheet.reject()
    }

    onClosed: {
        if (!_settled) {
            _settled = true
            rejected()
        }
        if (_afterClosedAction) {
            const action = _afterClosedAction
            _afterClosedAction = null
            Qt.callLater(action)
        }
    }

    parent: Overlay.overlay
    edge: Qt.RightEdge
    modal: false
    dim: false
    interactive: false
    focus: true
    closePolicy: Popup.CloseOnEscape
    readonly property int insetX: Math.round(20 * theme.scale)
    readonly property int insetY: Math.round(16 * theme.scale)
    readonly property int floatInset: Math.round(10 * theme.scale)
    leftPadding: insetX
    rightPadding: insetX + floatInset
    bottomPadding: insetY + floatInset
    readonly property int headerGap: headerBar.visible ? Math.round(12 * theme.scale) : 0
    topPadding: insetY + floatInset + (headerBar.visible ? headerBar.implicitHeight + headerGap : 0)

    readonly property int topOffset: parent && parent.height >= Math.round(480 * theme.scale) ? Math.round(44 * theme.scale) : 0
    y: topOffset
    width: Math.min(
        parent ? Math.max(280, parent.width - Math.round(48 * theme.scale)) : Math.round(preferredWidth * theme.scale),
        Math.round(preferredWidth * theme.scale) + floatInset
    )
    height: parent ? Math.max(0, parent.height - topOffset) : 0

    readonly property ColumnLayout headerBar: ColumnLayout {
        parent: sheet.background
        visible: sheet.title.length > 0 || sheet.subtitle.length > 0
        x: sheet.leftPadding
        y: sheet.insetY + sheet.floatInset
        width: sheet.availableWidth
        spacing: Math.round(4 * sheet.theme.scale)
        RowLayout {
            Layout.fillWidth: true
            spacing: Math.round(8 * sheet.theme.scale)
            UiText {
                Layout.fillWidth: true
                theme: sheet.theme
                role: "title"
                text: sheet.title
                elide: Text.ElideRight
                visible: text.length > 0
            }
            AbstractButton {
                id: closeBtn
                visible: sheet.showCloseButton
                implicitWidth: Math.round(28 * sheet.theme.scale)
                implicitHeight: Math.round(28 * sheet.theme.scale)
                hoverEnabled: true
                background: UiG2Rect {
                    radius: sheet.theme.radiusSm
                    fillColor: closeBtn.down ? sheet.theme.pressed
                        : closeBtn.hovered ? sheet.theme.hover : "transparent"
                }
                contentItem: UiText {
                    theme: sheet.theme
                    text: "×"
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    tone: closeBtn.hovered ? "primary" : "muted"
                }
                onClicked: sheet.close()
            }
        }
        UiText {
            Layout.fillWidth: true
            visible: sheet.subtitle.length > 0
            theme: sheet.theme
            role: "caption"
            tone: "muted"
            text: sheet.subtitle
            wrapMode: Text.Wrap
        }
        Rectangle {
            Layout.fillWidth: true
            Layout.topMargin: Math.round(6 * sheet.theme.scale)
            implicitHeight: 1
            Layout.preferredHeight: 1
            color: sheet.theme.glassEnabled ? "transparent"
                : (sheet.theme.lineSubtle !== undefined ? sheet.theme.lineSubtle : sheet.theme.line)
            Rectangle {
                anchors.fill: parent
                visible: sheet.theme.glassEnabled
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0.00; color: "transparent" }
                    GradientStop { position: 0.12; color: sheet.theme.glassDivider }
                    GradientStop { position: 0.50; color: sheet.theme.glassBorderSubtle }
                    GradientStop { position: 0.88; color: sheet.theme.glassDivider }
                    GradientStop { position: 1.00; color: "transparent" }
                }
            }
        }
    }

    // Floating iPadOS-style rounded inspector glass sheet (inset off top/right/bottom edges)
    background: Item {
        UiSurface {
            anchors.fill: parent
            anchors.topMargin: sheet.floatInset
            anchors.rightMargin: sheet.floatInset
            anchors.bottomMargin: sheet.floatInset
            theme: sheet.theme
            tier: "glass"
            elevated: true
            radius: sheet.theme.radiusXl
            blurSource: sheet.visible ? sheet.blurSource : null
            blurOffsetX: sheet.x
            blurOffsetY: sheet.y + sheet.floatInset
        }
    }
}
