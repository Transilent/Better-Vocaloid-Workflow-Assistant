import QtQuick
import QtQuick.Controls

Slider {
    id: control
    required property QtObject theme
    property bool compact: false
    property string fieldLabel: ""
    property string valueText: ""
    property string helpText: ""
    property var hoverFormatter: null
    readonly property real hoverValue: from + (to - from) * Math.max(0, Math.min(1,
        (hoverPoint.point.position.x - leftPadding - handle.width / 2) / Math.max(1, availableWidth - handle.width)))
    HoverHandler { id: hoverPoint }
    ToolTip.visible: (hoverPoint.hovered || pressed) && !!ToolTip.text
    ToolTip.delay: hoverFormatter ? 0 : 500
    ToolTip.text: hoverFormatter ? hoverFormatter(pressed ? value : mirrored ? from + to - hoverValue : hoverValue)
        : helpText || (fieldLabel && valueText ? fieldLabel + " · " + valueText : "")
    property real resetValue: from
    readonly property real shownPosition: pointer.pressed && !live && isFinite(pointer.pending)
        ? (mirrored ? 1 - pointer.pending : pointer.pending) : visualPosition
    font.family: theme.uiFont || "Microsoft YaHei UI"
    Accessible.name: fieldLabel

    function editValue(next, snap) {
        let target = Math.min(Math.max(from, to), Math.max(Math.min(from, to), next))
        if (snap && stepSize > 0)
            target = from + Math.round((target - from) / stepSize) * stepSize
        if (Math.abs(target - value) > 1e-10) {
            value = target
            moved()
        }
    }

    function reset() { editValue(resetValue, true) }


    implicitHeight: Math.round((compact ? 24 : 28) * theme.scale)
    hoverEnabled: true
    wheelEnabled: false
    focusPolicy: Qt.StrongFocus
    leftPadding: fieldLabel ? labelText.implicitWidth + 12 : 0
    rightPadding: valueText ? readout.implicitWidth + 12 : 0

    Text {
        id: labelText
        visible: !!text
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        text: control.fieldLabel
        font.family: control.font.family
        font.pixelSize: 13
        color: control.theme.text
        MouseArea { anchors.fill: parent; onDoubleClicked: control.reset() }
    }
    Text {
        id: readout
        visible: !!text
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: control.valueText
        font.family: control.theme.monoFont || "Consolas"
        font.pixelSize: 12
        color: control.theme.muted
    }
    MouseArea {
        id: pointer
        x: control.leftPadding
        width: control.availableWidth
        height: control.height
        z: 2
        acceptedButtons: Qt.LeftButton
        preventStealing: true
        property bool precise
        property real startX
        property real startPosition
        property real pending: NaN

        function positionFor(x) {
            const radius = control.handle.width / 2
            const distance = Math.max(1, width - 2 * radius)
            if (precise)
                return Math.max(0, Math.min(1, startPosition
                    + (control.mirrored ? -1 : 1) * (x - startX) / distance * .15))
            const position = Math.max(0, Math.min(1, (x - radius) / distance))
            return control.mirrored ? 1 - position : position
        }

        function setPointerPosition(x) {
            pending = positionFor(x)
            if (control.live)
                control.editValue(control.from + pending * (control.to - control.from),
                    control.snapMode === Slider.SnapAlways)
        }

        onPressed: mouse => {
            precise = !!(mouse.modifiers & (Qt.AltModifier | Qt.ShiftModifier))
            startX = mouse.x
            startPosition = control.position
            pending = startPosition
            control.forceActiveFocus(Qt.MouseFocusReason)
            control.pressed = true
            if (!precise)
                setPointerPosition(mouse.x)
        }
        onPositionChanged: mouse => { if (pressed && control.pressed) setPointerPosition(mouse.x) }
        onReleased: {
            if (control.pressed && (!control.live || control.snapMode === Slider.SnapOnRelease))
                control.editValue(control.from + pending * (control.to - control.from),
                    control.snapMode !== Slider.NoSnap)
            pending = NaN
            control.pressed = false
        }
        onCanceled: { pending = NaN; control.pressed = false }
        onDoubleClicked: {
            pending = NaN
            control.reset()
            control.pressed = false
        }
    }

    background: Rectangle {
        x: control.leftPadding
        y: control.topPadding + (control.availableHeight - height) / 2
        width: control.availableWidth
        height: Math.round((control.hovered || control.pressed ? 5 : 4) * control.theme.scale)
        radius: height / 2
        color: control.theme.dark ? "#282c3d" : "#c7cde0"
        Behavior on height {
            enabled: !control.theme.reduceMotion
            NumberAnimation { duration: 90; easing.type: Easing.OutCubic }
        }
        Rectangle {
            width: parent.width * control.shownPosition
            height: parent.height
            radius: parent.radius
            color: control.enabled ? control.theme.accent : control.theme.muted
            opacity: control.enabled ? 1.0 : 0.35
        }
    }

    handle: Item {
        x: control.leftPadding + control.shownPosition * Math.max(0, control.availableWidth - width)
        y: control.topPadding + (control.availableHeight - height) / 2
        width: Math.round(16 * control.theme.scale)
        height: width

        Rectangle {
            anchors.centerIn: parent
            width: Math.round((control.pressed ? 22 : control.hovered || control.visualFocus ? 20 : 0) * control.theme.scale)
            height: width
            radius: width / 2
            color: control.theme.accent
            opacity: control.enabled ? (control.pressed ? 0.22 : 0.14) : 0
            Behavior on width {
                enabled: !control.theme.reduceMotion
                NumberAnimation { duration: 100; easing.type: Easing.OutCubic }
            }
        }
        Rectangle {
            anchors.centerIn: parent
            width: Math.round((control.pressed ? 14 : control.hovered ? 13 : 12) * control.theme.scale)
            height: width
            radius: width / 2
            color: control.enabled ? (control.theme.dark ? "#f4f2fc" : "#f8f9fc") : control.theme.muted
            border.width: control.visualFocus ? 2 : 1.5
            border.color: control.enabled ? control.theme.accent : control.theme.line
            opacity: control.enabled ? 1.0 : 0.55
            Behavior on width {
                enabled: !control.theme.reduceMotion
                NumberAnimation { duration: 90; easing.type: Easing.OutCubic }
            }
        }
    }
}
