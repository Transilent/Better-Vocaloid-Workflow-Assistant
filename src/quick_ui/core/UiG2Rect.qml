import QtQuick
import QtQuick.Shapes
import "g2Corner.js" as G2

Item {
    id: rect
    property color fillColor: "transparent"
    property alias fillGradient: outline.fillGradient
    property real radius: 0
    property real inset: 0
    property real borderWidth: 0
    property color borderColor: "transparent"
    property bool dashed: false

    // Center the stroke on the inset path, including half pixels for odd widths.
    readonly property real pathInset: inset + Math.max(0, borderWidth) / 2
    Shape {
        id: body
        x: rect.pathInset
        y: rect.pathInset
        width: rect.width - 2 * x
        height: rect.height - 2 * y
        visible: width > 1 && height > 1
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            id: outline
            fillColor: rect.fillColor
            strokeColor: rect.borderWidth > 0 ? rect.borderColor : "transparent"
            strokeWidth: rect.borderWidth > 0 ? rect.borderWidth : -1
            strokeStyle: rect.dashed ? ShapePath.DashLine : ShapePath.SolidLine
            dashPattern: [4, 3]
            PathSvg {
                path: body.visible ? G2.getSvgPath(body.width, body.height, rect.radius - rect.pathInset) : ""
            }
        }
    }
    Rectangle {
        visible: !body.visible && width > 0 && height > 0
        anchors.fill: parent
        anchors.margins: rect.inset
        color: rect.borderWidth > 0 ? rect.borderColor : rect.fillColor
    }
}
