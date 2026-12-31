import QtQuick

Item {
    id: icon
    required property string glyph
    required property color tint
    property bool active: false
    implicitWidth: 18
    implicitHeight: 18

    function hexTint(c) {
        const a = Math.max(0, Math.min(255, Math.round(c.a * 255))).toString(16).padStart(2, "0")
        const r = Math.max(0, Math.min(255, Math.round(c.r * 255))).toString(16).padStart(2, "0")
        const g = Math.max(0, Math.min(255, Math.round(c.g * 255))).toString(16).padStart(2, "0")
        const b = Math.max(0, Math.min(255, Math.round(c.b * 255))).toString(16).padStart(2, "0")
        return a + r + g + b
    }

    Image {
        id: img
        anchors.fill: parent
        visible: icon.glyph.length > 0 && status !== Image.Error
        source: icon.glyph.length > 0
            ? ("image://vwa-icon/" + icon.glyph + "/" + icon.hexTint(icon.tint) + (icon.active ? "/active" : ""))
            : ""
        sourceSize.width: Math.max(24, Math.ceil(Math.max(icon.width, icon.implicitWidth) * 2))
        sourceSize.height: Math.max(24, Math.ceil(Math.max(icon.height, icon.implicitHeight) * 2))
        fillMode: Image.PreserveAspectFit
        smooth: true
        mipmap: true
        asynchronous: false
        cache: true
    }
}
