import QtQuick
import VwaTheme
import QtQuick.Controls
import QtQuick.Layouts
import "core"

Item {
    id: launcher
    objectName: "tuningEmptyLauncher"
    required property QtObject controller
    required property QtObject theme
    required property var projectFiles
    required property bool dragging
    signal openProjectRequested()
    signal chooseProjectRequested(url projectUrl)
    signal navigateRequested(string route)
    signal openLibraryRequested()

    function t(value) { return controller.text(value) }
    component Button: UiButton { theme: launcher.theme; font.pixelSize: 12 }

    // Subtle architectural piano-roll wireframe skyline backdrop (dark glass mode only)
    Canvas {
        id: skylineBackdrop
        objectName: "tuningEmptySkyline"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: Math.min(340, parent.height * 0.48)
        visible: launcher.theme.dark && launcher.theme.glassEnabled
        opacity: 0.24
        onVisibleChanged: if (visible) requestPaint()
        onWidthChanged: if (visible) requestPaint()
        onHeightChanged: if (visible) requestPaint()
        Connections {
            target: launcher.theme
            function onAccentPaletteChanged() {
                if (skylineBackdrop.visible) skylineBackdrop.requestPaint()
            }
        }
        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            const w = width
            const h = height
            if (w < 40 || h < 40) return
            const grad = ctx.createLinearGradient(w * 0.06, 0, w * 0.94, 0)
            if (launcher.theme.prismFrost) {
                grad.addColorStop(0.0, String(launcher.theme.skylineStart))
                grad.addColorStop(0.38, String(launcher.theme.skylineMidA))
                grad.addColorStop(0.70, String(launcher.theme.skylineMidB))
                grad.addColorStop(1.0, String(launcher.theme.skylineEnd))
            } else {
                grad.addColorStop(0.0, String(launcher.theme.skylineStart))
                grad.addColorStop(0.50, String(launcher.theme.skylineMidA))
                grad.addColorStop(1.0, String(launcher.theme.skylineEnd))
            }
            ctx.strokeStyle = grad
            ctx.fillStyle = grad
            ctx.lineWidth = 1.0

            const baseY = h - 18
            const rows = [
                [0.06, 0.14, true], [0.22, 0.18, false], [0.43, 0.11, true], [0.58, 0.16, false], [0.77, 0.14, false],
                [0.10, 0.11, false], [0.24, 0.14, true], [0.40, 0.20, false], [0.64, 0.12, true], [0.80, 0.10, false],
                [0.05, 0.09, false], [0.18, 0.16, false], [0.37, 0.15, true], [0.55, 0.14, false], [0.72, 0.16, true],
                [0.14, 0.12, true], [0.30, 0.18, false], [0.51, 0.12, false], [0.66, 0.18, false]
            ]
            for (let i = 0; i < rows.length; i++) {
                const r = rows[i]
                const ry = baseY - (i % 4) * 9
                if (r[2]) {
                    ctx.globalAlpha = 0.26
                    ctx.fillRect(w * r[0], ry, w * r[1], 4.5)
                    ctx.globalAlpha = 1.0
                }
                ctx.strokeRect(w * r[0] + 0.5, ry + 0.5, w * r[1], 4.5)
            }

            const towers = [
                {x: 0.08, bw: 0.065, bh: 0.52, cols: 3, rows: 10},
                {x: 0.17, bw: 0.075, bh: 0.36, cols: 4, rows: 7},
                {x: 0.31, bw: 0.060, bh: 0.58, cols: 3, rows: 12},
                {x: 0.39, bw: 0.070, bh: 0.48, cols: 4, rows: 10},
                {x: 0.48, bw: 0.062, bh: 0.74, cols: 3, rows: 15},
                {x: 0.56, bw: 0.052, bh: 0.44, cols: 3, rows: 9},
                {x: 0.68, bw: 0.072, bh: 0.50, cols: 4, rows: 11},
                {x: 0.78, bw: 0.064, bh: 0.42, cols: 3, rows: 9},
                {x: 0.87, bw: 0.048, bh: 0.28, cols: 2, rows: 6}
            ]
            const floorY = h - 54
            for (let t = 0; t < towers.length; t++) {
                const tw = towers[t]
                const tx = w * tw.x
                const twW = w * tw.bw
                const twH = (h - 72) * tw.bh
                const topY = floorY - twH
                const cw = twW / tw.cols
                const ch = twH / tw.rows
                if (tw.bh > 0.65) {
                    ctx.beginPath()
                    ctx.moveTo(tx + twW * 0.5, topY)
                    ctx.lineTo(tx + twW * 0.5, topY - 22)
                    ctx.moveTo(tx + twW * 0.35, topY - 4)
                    ctx.lineTo(tx + twW * 0.35, topY - 12)
                    ctx.moveTo(tx + twW * 0.65, topY - 4)
                    ctx.lineTo(tx + twW * 0.65, topY - 12)
                    ctx.stroke()
                }
                for (let ry2 = 0; ry2 < tw.rows; ry2++) {
                    for (let cx2 = 0; cx2 < tw.cols; cx2++) {
                        if (((t * 7 + ry2 * 5 + cx2 * 3) % 4) === 0) continue
                        ctx.strokeRect(tx + cx2 * cw + 2.5, topY + ry2 * ch + 2.0,
                                       Math.max(4, cw - 5), Math.max(3, ch - 4.5))
                    }
                }
            }
            ctx.save()
            ctx.globalCompositeOperation = "destination-out"
            const mask = ctx.createLinearGradient(0, 0, 0, h * 0.56)
            mask.addColorStop(0.0, "rgba(0, 0, 0, 1.0)")
            mask.addColorStop(0.38, "rgba(0, 0, 0, 0.52)")
            mask.addColorStop(1.0, "rgba(0, 0, 0, 0.0)")
            ctx.fillStyle = mask
            ctx.fillRect(0, 0, w, h * 0.56)
            ctx.restore()
        }
    }

    Flickable {
        id: emptyScroll
        anchors.fill: parent
        clip: true
        contentWidth: width
        contentHeight: Math.max(height, emptyShell.implicitHeight + 56)
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: UiScrollBar { theme: launcher.theme; policy: ScrollBar.AsNeeded }
        Item {
            width: emptyScroll.width
            height: emptyScroll.contentHeight
            ColumnLayout {
                id: emptyShell
                anchors.centerIn: parent
                width: Math.min(680, parent.width - 48)
                spacing: 16

                UiCard {
                    Layout.fillWidth: true
                    theme: launcher.theme
                    highlighted: launcher.dragging
                    implicitHeight: heroCol.implicitHeight + 40
                    ColumnLayout {
                        id: heroCol
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.margins: 20
                        spacing: 14
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 14
                            UiG2Rect {
                                width: 44; height: 44; radius: VwaTheme.radiusLg
                                fillColor: Qt.alpha(launcher.theme.accent, 0.16)
                                borderWidth: 1
                                borderColor: Qt.alpha(launcher.theme.accent, 0.45)
                                UiIcon {
                                    anchors.centerIn: parent
                                    glyph: "nav_tuning"
                                    tint: launcher.theme.accent
                                    implicitWidth: 22; implicitHeight: 22
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4
                                Label {
                                    Layout.fillWidth: true
                                    text: launcher.t("打开虚拟歌手工程开始校对与调教")
                                    color: launcher.theme.text
                                    font.weight: Font.DemiBold
                                    font.pixelSize: 17
                                    wrapMode: Text.Wrap
                                }
                                Label {
                                    Layout.fillWidth: true
                                    text: launcher.dragging
                                        ? launcher.t("松开即可打开虚拟歌手工程。")
                                        : launcher.t("按乐句核对音符与歌词、挂钩汉字对照、套用白盒风格卡片，并一键交棒外部编辑器。")
                                    color: launcher.dragging ? launcher.theme.accent : launcher.theme.muted
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                        }
                        UiG2Rect {
                            Layout.fillWidth: true
                            implicitHeight: dropRow.implicitHeight + 24
                            radius: VwaTheme.radiusMd
                            fillColor: launcher.dragging
                                ? Qt.alpha(launcher.theme.accent, 0.12)
                                : Qt.alpha(launcher.theme.bgRaised, 0.65)
                            borderWidth: launcher.dragging ? 1.5 : 1
                            borderColor: launcher.dragging ? launcher.theme.accent : launcher.theme.line
                            scale: launcher.dragging && !launcher.theme.reduceMotion ? 1.01 : 1.0
                            Behavior on scale {
                                enabled: !launcher.theme.reduceMotion
                                NumberAnimation {
                                    duration: launcher.dragging ? 130 : 165
                                    easing.type: launcher.dragging ? Easing.OutCubic : Easing.OutBack
                                    easing.overshoot: 1.12
                                }
                            }
                            Behavior on fillColor {
                                enabled: !launcher.theme.reduceMotion
                                ColorAnimation { duration: 120 }
                            }
                            Behavior on borderColor {
                                enabled: !launcher.theme.reduceMotion
                                ColorAnimation { duration: 120 }
                            }
                            RowLayout {
                                id: dropRow
                                anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                                anchors.margins: 14
                                spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 3
                                    Label {
                                        Layout.fillWidth: true
                                        text: launcher.t("将工程文件拖入此窗口，或点击右侧按钮选择")
                                        color: launcher.theme.text
                                        font.pixelSize: 13
                                        font.weight: Font.Medium
                                        wrapMode: Text.Wrap
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: launcher.t("支持 SVP · USTX · VPR · VPRX · VSQX · ACEP · UFData")
                                        color: launcher.theme.muted
                                        font.pixelSize: 11
                                        wrapMode: Text.Wrap
                                    }
                                }
                                Button {
                                    primary: true
                                    leadingGlyph: "file"
                                    text: launcher.t("选择工程文件…")
                                    onClicked: launcher.openProjectRequested()
                                }
                            }
                        }
                        ColumnLayout {
                            visible: launcher.projectFiles.length > 0
                            Layout.fillWidth: true
                            spacing: 6
                            Label {
                                text: launcher.t("当前歌曲已有工程")
                                color: launcher.theme.muted
                                font.pixelSize: 11
                                font.weight: Font.Medium
                            }
                            Flow {
                                Layout.fillWidth: true
                                spacing: 6
                                Repeater {
                                    model: launcher.projectFiles
                                    delegate: Button {
                                        required property var modelData
                                        quiet: true
                                        leadingGlyph: "file"
                                        text: modelData.name
                                        onClicked: launcher.chooseProjectRequested(modelData.url)
                                    }
                                }
                            }
                        }
                    }
                }

                GridLayout {
                    Layout.fillWidth: true
                    columns: emptyShell.width >= 560 ? 3 : 1
                    columnSpacing: 10
                    rowSpacing: 10

                    UiCard {
                        id: prepQuickCard
                        theme: launcher.theme
                        highlighted: prepQuickHover.hovered
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        implicitHeight: prepCardCol.implicitHeight + 24
                        transform: Translate {
                            y: prepQuickHover.hovered && !launcher.theme.reduceMotion ? -2 : 0
                            Behavior on y {
                                enabled: !launcher.theme.reduceMotion
                                NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
                            }
                        }
                        HoverHandler { id: prepQuickHover }
                        ColumnLayout {
                            id: prepCardCol
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 12; spacing: 6
                            RowLayout {
                                spacing: 6
                                UiIcon { glyph: "nav_processing"; tint: launcher.theme.accent; implicitWidth: 15; implicitHeight: 15 }
                                Label {
                                    text: launcher.t("从音频扒谱 / 注入原唱")
                                    color: launcher.theme.text; font.weight: Font.DemiBold; font.pixelSize: 12
                                    Layout.fillWidth: true; elide: Text.ElideRight
                                }
                            }
                            Label {
                                Layout.fillWidth: true
                                text: launcher.t("还没有工程？去准备页自动扒谱，或给已有干工程注入原唱白盒参数。")
                                color: launcher.theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap
                            }
                            Button {
                                quiet: true
                                text: launcher.t("前往分离与扒谱")
                                onClicked: launcher.navigateRequested("processing")
                            }
                        }
                    }

                    UiCard {
                        id: styleQuickCard
                        theme: launcher.theme
                        highlighted: styleQuickHover.hovered
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        implicitHeight: styleCardCol.implicitHeight + 24
                        transform: Translate {
                            y: styleQuickHover.hovered && !launcher.theme.reduceMotion ? -2 : 0
                            Behavior on y {
                                enabled: !launcher.theme.reduceMotion
                                NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
                            }
                        }
                        HoverHandler { id: styleQuickHover }
                        ColumnLayout {
                            id: styleCardCol
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 12; spacing: 6
                            RowLayout {
                                spacing: 6
                                UiIcon { glyph: "palette"; tint: launcher.theme.accent; implicitWidth: 15; implicitHeight: 15 }
                                Label {
                                    text: launcher.t("白盒风格卡片库")
                                    color: launcher.theme.text; font.weight: Font.DemiBold; font.pixelSize: 12
                                    Layout.fillWidth: true; elide: Text.ElideRight
                                }
                            }
                            Label {
                                Layout.fillWidth: true
                                text: launcher.t("提前整理、导入或管理从原唱蒸馏出的风格卡片，方便跨歌复用。")
                                color: launcher.theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap
                            }
                            Button {
                                quiet: true
                                objectName: "launcherStyleLibrary"
                                text: launcher.t("打开风格卡片库")
                                onClicked: launcher.openLibraryRequested()
                            }
                        }
                    }

                    UiCard {
                        id: chorusQuickCard
                        theme: launcher.theme
                        highlighted: chorusQuickHover.hovered
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        implicitHeight: chorusCardCol.implicitHeight + 24
                        transform: Translate {
                            y: chorusQuickHover.hovered && !launcher.theme.reduceMotion ? -2 : 0
                            Behavior on y {
                                enabled: !launcher.theme.reduceMotion
                                NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
                            }
                        }
                        HoverHandler { id: chorusQuickHover }
                        ColumnLayout {
                            id: chorusCardCol
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 12; spacing: 6
                            RowLayout {
                                spacing: 6
                                UiIcon { glyph: "nav_chorus"; tint: launcher.theme.accent; implicitWidth: 15; implicitHeight: 15 }
                                Label {
                                    text: launcher.t("真人人声修音")
                                    color: launcher.theme.text; font.weight: Font.DemiBold; font.pixelSize: 12
                                    Layout.fillWidth: true; elide: Text.ElideRight
                                }
                            }
                            Label {
                                Layout.fillWidth: true
                                text: launcher.t("如果要修真人录音干声 WAV 的音准与节奏，请使用专门的修音台。")
                                color: launcher.theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap
                            }
                            Button {
                                quiet: true
                                text: launcher.t("前往真人人声修音")
                                onClicked: launcher.navigateRequested("chorus")
                            }
                        }
                    }
                }
            }
        }
    }
}
