import QtQuick
import QtQuick.Shapes
import "core/IconPaths.js" as Icons

Item {
    id: icon
    required property string glyph
    required property color tint
    implicitWidth: 18
    implicitHeight: 18

    Shape {
        width: 24
        height: 24
        antialiasing: true
        preferredRendererType: Shape.CurveRenderer
        transform: Scale { xScale: icon.width / 24; yScale: icon.height / 24 }
        ShapePath {
            strokeColor: icon.tint
            strokeWidth: 1.75
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            fillColor: icon.glyph === "play" || icon.glyph === "pause" ? icon.tint : "transparent"
            PathSvg { path: Icons.paths[icon.glyph] || "" }
        }
    }
}
