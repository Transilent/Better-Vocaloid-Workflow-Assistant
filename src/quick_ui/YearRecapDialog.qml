import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Shapes
import VwaTheme
import "core"

// Local-only 2026 Creative Recap keepsake card in Prism Frost Liquid Glass aesthetic.
UiPopover {
    id: dialog
    objectName: "yearRecapDialog"
    required property var shell
    required property QtObject controller
    property Item backdropSource: VwaTheme.backdropSource

    readonly property var recap: controller.yearRecap || ({})
    readonly property bool loading: !!recap.loading && !recap.loaded
    readonly property bool hasData: !!recap.has_data
    readonly property color warmGold: theme.dark ? "#f5c982" : "#b8741e"
    readonly property color warmGoldSoft: theme.dark
        ? Qt.rgba(0.96, 0.79, 0.51, 0.16)
        : Qt.rgba(0.84, 0.56, 0.16, 0.11)
    readonly property color warmGoldBorder: theme.dark
        ? Qt.rgba(0.98, 0.84, 0.58, 0.34)
        : Qt.rgba(0.80, 0.52, 0.14, 0.28)
    readonly property color cardSurface: theme.dark
        ? Qt.rgba(1.0, 1.0, 1.0, 0.048)
        : Qt.rgba(0.14, 0.18, 0.30, 0.036)
    readonly property color cardBorder: theme.dark
        ? Qt.rgba(1.0, 1.0, 1.0, 0.11)
        : Qt.rgba(0.16, 0.20, 0.34, 0.10)

    pageScoped: false
    showCloseButton: false
    blurSource: dialog.visible ? dialog.backdropSource : null
    padding: 0
    topPadding: 0
    bottomPadding: 0
    width: Math.min(568, (parent ? parent.width : shell.width) - 40)

    background: UiGlassSurface {
        theme: dialog.theme
        elevated: true
        highlighted: true
        radius: VwaTheme.radiusXl
        blurSource: dialog.visible ? dialog.backdropSource : null
        blurOffsetX: dialog.x
        blurOffsetY: dialog.y
        blurLive: dialog.opened
    }

    component MetricTile: UiG2Rect {
        property string eyebrow: ""
        property string valueText: ""
        property string unitText: ""
        property string detailText: ""
        property bool warmAccent: false
        property bool primaryAccent: false

        Layout.fillWidth: true
        implicitHeight: tileCol.implicitHeight + 24
        radius: VwaTheme.radiusLg
        fillColor: warmAccent
            ? (dialog.theme.dark ? Qt.rgba(0.96, 0.78, 0.50, 0.075) : Qt.rgba(0.88, 0.62, 0.22, 0.065))
            : primaryAccent
                ? (dialog.theme.dark ? Qt.rgba(dialog.theme.accent.r, dialog.theme.accent.g, dialog.theme.accent.b, 0.11)
                                     : Qt.rgba(dialog.theme.accent.r, dialog.theme.accent.g, dialog.theme.accent.b, 0.075))
                : dialog.cardSurface
        borderWidth: 1
        borderColor: warmAccent
            ? dialog.warmGoldBorder
            : primaryAccent
                ? Qt.rgba(dialog.theme.accent.r, dialog.theme.accent.g, dialog.theme.accent.b, dialog.theme.dark ? 0.30 : 0.22)
                : dialog.cardBorder

        Rectangle {
            visible: dialog.theme.glassEnabled
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            anchors.leftMargin: 12; anchors.rightMargin: 12; anchors.topMargin: 1
            height: 1
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0.0; color: "transparent" }
                GradientStop {
                    position: 0.5
                    color: warmAccent
                        ? (dialog.theme.dark ? Qt.rgba(1.0, 0.90, 0.70, 0.34) : Qt.rgba(1.0, 1.0, 1.0, 0.75))
                        : (dialog.theme.dark ? Qt.rgba(1.0, 1.0, 1.0, 0.22) : Qt.rgba(1.0, 1.0, 1.0, 0.78))
                }
                GradientStop { position: 1.0; color: "transparent" }
            }
        }

        ColumnLayout {
            id: tileCol
            anchors.left: parent.left; anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.margins: 13
            spacing: 4

            Label {
                Layout.fillWidth: true
                text: eyebrow
                color: dialog.theme.muted
                font.family: dialog.theme.uiFont
                font.pixelSize: 12
                font.weight: Font.Medium
                elide: Text.ElideRight
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 4
                Label {
                    text: valueText
                    color: warmAccent ? dialog.warmGold : dialog.theme.text
                    font.family: dialog.theme.uiFont
                    font.pixelSize: valueText.length > 7 ? 19 : 23
                    font.weight: Font.Bold
                    elide: Text.ElideRight
                    Layout.maximumWidth: parent.width - (unitLabel.visible ? unitLabel.implicitWidth + 6 : 0)
                }
                Label {
                    id: unitLabel
                    visible: !!unitText
                    Layout.alignment: Qt.AlignBaseline
                    text: unitText
                    color: dialog.theme.muted
                    font.family: dialog.theme.uiFont
                    font.pixelSize: 12
                    font.weight: Font.Medium
                }
                Item { Layout.fillWidth: true }
            }
            Label {
                Layout.fillWidth: true
                visible: !!detailText
                text: detailText
                color: dialog.theme.muted
                font.family: dialog.theme.uiFont
                font.pixelSize: 12
                elide: Text.ElideRight
            }
        }
    }

    contentItem: ColumnLayout {
        spacing: 0

        // --- Hero Aurora Banner with Restrained Hand-Drawn Pitch Contour Motif ---
        Item {
            id: heroBanner
            Layout.fillWidth: true
            implicitHeight: heroContent.implicitHeight + 36
            clip: true

            UiG2Rect {
                anchors.fill: parent
                anchors.margins: 1
                radius: dialog.theme.radiusXl - 1
                fillColor: dialog.theme.dark
                    ? Qt.rgba(0.11, 0.13, 0.21, 0.48)
                    : Qt.rgba(0.95, 0.96, 1.0, 0.62)
                Rectangle {
                    anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                    height: 18
                    color: parent.fillColor
                }
            }

            // Dual atmospheric aurora glow contained inside the rounded top corners
            Shape {
                anchors.fill: parent
                anchors.margins: 2
                ShapePath {
                    strokeColor: "transparent"
                    strokeWidth: 0
                    fillGradient: RadialGradient {
                        centerX: heroBanner.width * 0.24
                        centerY: heroBanner.height * 0.56
                        focalX: centerX; focalY: centerY
                        centerRadius: heroBanner.width * 0.44
                        GradientStop {
                            position: 0.0
                            color: Qt.rgba(dialog.theme.accent.r, dialog.theme.accent.g, dialog.theme.accent.b,
                                           dialog.theme.dark ? 0.24 : 0.14)
                        }
                        GradientStop { position: 0.72; color: Qt.rgba(dialog.theme.accent.r, dialog.theme.accent.g, dialog.theme.accent.b, 0.04) }
                        GradientStop { position: 1.0; color: "transparent" }
                    }
                    startX: 0; startY: 0
                    PathLine { x: heroBanner.width; y: 0 }
                    PathLine { x: heroBanner.width; y: heroBanner.height }
                    PathLine { x: 0; y: heroBanner.height }
                    PathLine { x: 0; y: 0 }
                }
                ShapePath {
                    strokeColor: "transparent"
                    strokeWidth: 0
                    fillGradient: RadialGradient {
                        centerX: heroBanner.width * 0.76
                        centerY: heroBanner.height * 0.54
                        focalX: centerX; focalY: centerY
                        centerRadius: heroBanner.width * 0.36
                        GradientStop {
                            position: 0.0
                            color: dialog.theme.dark
                                ? Qt.rgba(0.96, 0.76, 0.44, 0.20)
                                : Qt.rgba(0.95, 0.68, 0.28, 0.14)
                        }
                        GradientStop { position: 0.75; color: Qt.rgba(0.96, 0.76, 0.44, 0.03) }
                        GradientStop { position: 1.0; color: "transparent" }
                    }
                    startX: 0; startY: 0
                    PathLine { x: heroBanner.width; y: 0 }
                    PathLine { x: heroBanner.width; y: heroBanner.height }
                    PathLine { x: 0; y: heroBanner.height }
                    PathLine { x: 0; y: 0 }
                }
                // Delicate vocal pitch-curve watermark motif (kept clear of top-right close button)
                ShapePath {
                    strokeColor: dialog.theme.dark
                        ? Qt.rgba(0.96, 0.84, 0.62, 0.24)
                        : Qt.rgba(dialog.theme.accent.r, dialog.theme.accent.g, dialog.theme.accent.b, 0.22)
                    strokeWidth: 1.6
                    fillColor: "transparent"
                    capStyle: ShapePath.RoundCap
                    startX: heroBanner.width * 0.46
                    startY: heroBanner.height * 0.78
                    PathCubic {
                        control1X: heroBanner.width * 0.56; control1Y: heroBanner.height * 0.82
                        control2X: heroBanner.width * 0.61; control2Y: heroBanner.height * 0.42
                        x: heroBanner.width * 0.71; y: heroBanner.height * 0.48
                    }
                    PathCubic {
                        control1X: heroBanner.width * 0.79; control1Y: heroBanner.height * 0.52
                        control2X: heroBanner.width * 0.85; control2Y: heroBanner.height * 0.66
                        x: heroBanner.width * 0.94; y: heroBanner.height * 0.58
                    }
                }
            }

            // Subtle luminous pitch anchor dots on the curve (clear of close button)
            Rectangle {
                x: Math.round(heroBanner.width * 0.71) - 3
                y: Math.round(heroBanner.height * 0.48) - 3
                width: 6; height: 6; radius: 3
                color: dialog.warmGold
                opacity: 0.78
            }
            Rectangle {
                x: Math.round(heroBanner.width * 0.94) - 2
                y: Math.round(heroBanner.height * 0.58) - 2
                width: 5; height: 5; radius: 2.5
                color: dialog.theme.accent
                opacity: 0.68
            }

            ColumnLayout {
                id: heroContent
                anchors.left: parent.left; anchors.right: parent.right
                anchors.top: parent.top
                anchors.leftMargin: 22; anchors.rightMargin: 18
                anchors.topMargin: 18
                spacing: 8

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    UiG2Rect {
                        implicitHeight: 22
                        implicitWidth: badgeRow.implicitWidth + 16
                        radius: height / 2
                        fillColor: dialog.warmGoldSoft
                        borderWidth: 1
                        borderColor: dialog.warmGoldBorder
                        RowLayout {
                            id: badgeRow
                            anchors.centerIn: parent
                            spacing: 5
                            UiIcon {
                                glyph: "sparkles"
                                implicitWidth: 11; implicitHeight: 11
                                tint: dialog.warmGold
                            }
                            Label {
                                text: dialog.shell.t("2026 · VWA 年度创作小记")
                                color: dialog.warmGold
                                font.family: dialog.theme.uiFont
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                            }
                        }
                    }
                    Item { Layout.fillWidth: true }
                    UiButton {
                        objectName: "yearRecapCloseIcon"
                        theme: dialog.theme
                        quiet: true
                        glyph: "close"
                        padding: 0
                        implicitWidth: 28; implicitHeight: 28
                        text: dialog.shell.t("关闭")
                        onClicked: dialog.close()
                    }
                }

                Label {
                    Layout.fillWidth: true
                    text: dialog.hasData
                        ? dialog.shell.t("你的 2026 声音手账")
                        : dialog.shell.t("2026 末章 · 新的声音从这里开始")
                    color: dialog.theme.text
                    font.family: dialog.theme.uiFont
                    font.pixelSize: 21
                    font.weight: Font.Bold
                    wrapMode: Text.WordWrap
                }

                Label {
                    Layout.fillWidth: true
                    text: dialog.loading
                        ? dialog.shell.t("正在翻阅本机 2026 的声音记录…")
                        : String(dialog.recap.persona_quote || dialog.shell.t("2026 末章已至，愿 2027 的第一轨声音在这里轻轻落笔。"))
                    color: dialog.theme.muted
                    font.family: dialog.theme.uiFont
                    font.pixelSize: 13
                    wrapMode: Text.WordWrap
                }
            }

            Rectangle {
                anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                height: 1
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0.0; color: "transparent" }
                    GradientStop { position: 0.25; color: dialog.theme.glassBorderSubtle }
                    GradientStop { position: 0.75; color: dialog.warmGoldBorder }
                    GradientStop { position: 1.0; color: "transparent" }
                }
            }
        }

        // --- Body Content ---
        ColumnLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 22; Layout.rightMargin: 22
            Layout.topMargin: 16; Layout.bottomMargin: 18
            spacing: 12

            // Loading state
            Label {
                visible: dialog.loading
                Layout.fillWidth: true
                Layout.topMargin: 18; Layout.bottomMargin: 18
                horizontalAlignment: Text.AlignHCenter
                text: dialog.shell.t("正在轻点本机 2026 创作足迹…")
                color: dialog.theme.muted
                font.pixelSize: 13
            }

            // Data-rich 2x2 glass metric grid + footprint strip
            GridLayout {
                objectName: "yearRecapMetricsGrid"
                visible: !dialog.loading && dialog.hasData
                Layout.fillWidth: true
                columns: 2
                columnSpacing: 10
                rowSpacing: 10

                MetricTile {
                    primaryAccent: true
                    eyebrow: dialog.shell.t("2026 共创作歌曲")
                    valueText: String(dialog.recap.song_count || 0)
                    unitText: dialog.shell.t("首")
                    detailText: dialog.shell.t("已完成 {0} 首 · 相伴 {1} 天")
                        .replace("{0}", String(dialog.recap.completed_count || 0))
                        .replace("{1}", String(dialog.recap.active_days || 0))
                }

                MetricTile {
                    readonly property bool hasNotes: Number(dialog.recap.total_notes || 0) > 0
                    eyebrow: hasNotes ? dialog.shell.t("累计扒谱音符") : dialog.shell.t("累计导出产物")
                    valueText: hasNotes
                        ? String(dialog.recap.total_notes_text || "0")
                        : String(dialog.recap.exported_files || 0)
                    unitText: hasNotes ? dialog.shell.t("个") : dialog.shell.t("份")
                    detailText: hasNotes
                        ? dialog.shell.t("生成工程与分轨 {0} 份").replace("{0}", String(dialog.recap.exported_files || 0))
                        : dialog.shell.t("每一次分离都在为好声音留白")
                }

                MetricTile {
                    eyebrow: dialog.shell.t("最常合作宿主")
                    valueText: String(dialog.recap.top_format_name || dialog.shell.t("分轨音频"))
                    detailText: String(dialog.recap.top_format_detail || "")
                }

                MetricTile {
                    warmAccent: true
                    eyebrow: dialog.shell.t("偏爱创作时段")
                    valueText: String(dialog.recap.persona_title || "")
                    detailText: String(dialog.recap.persona_window || "")
                }
            }

            // Footprint strip (Latest song + Peak month)
            UiG2Rect {
                visible: !dialog.loading && dialog.hasData
                Layout.fillWidth: true
                implicitHeight: footprintRow.implicitHeight + 22
                radius: VwaTheme.radiusLg
                fillColor: dialog.cardSurface
                borderWidth: 1
                borderColor: dialog.cardBorder

                RowLayout {
                    id: footprintRow
                    anchors.left: parent.left; anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.leftMargin: 14; anchors.rightMargin: 14
                    spacing: 14

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 3
                        Label {
                            text: dialog.shell.t("2026 收官之作")
                            color: dialog.theme.muted
                            font.pixelSize: 11
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6
                            Label {
                                Layout.fillWidth: true
                                text: dialog.recap.latest_song_title
                                    ? "《" + String(dialog.recap.latest_song_title) + "》"
                                    : dialog.shell.t("未命名作品")
                                color: dialog.theme.text
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                                elide: Text.ElideRight
                            }
                            Label {
                                text: String(dialog.recap.latest_song_date || "")
                                color: dialog.theme.muted
                                font.pixelSize: 12
                            }
                        }
                    }

                    Rectangle {
                        Layout.preferredWidth: 1
                        Layout.preferredHeight: 28
                        color: dialog.theme.glassBorderSubtle
                    }

                    ColumnLayout {
                        Layout.preferredWidth: 138
                        spacing: 3
                        Label {
                            text: dialog.shell.t("最活跃月份")
                            color: dialog.theme.muted
                            font.pixelSize: 11
                        }
                        Label {
                            Layout.fillWidth: true
                            text: String(dialog.recap.peak_month_label || "")
                            color: dialog.warmGold
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                            elide: Text.ElideRight
                        }
                    }
                }
            }

            // Gentle empty state for new users starting fresh in 2027
            UiG2Rect {
                objectName: "yearRecapEmptyCard"
                visible: !dialog.loading && !dialog.hasData
                Layout.fillWidth: true
                implicitHeight: emptyCol.implicitHeight + 28
                radius: VwaTheme.radiusLg
                fillColor: dialog.cardSurface
                borderWidth: 1
                borderColor: dialog.cardBorder

                ColumnLayout {
                    id: emptyCol
                    anchors.left: parent.left; anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.margins: 16
                    spacing: 10

                    Label {
                        Layout.fillWidth: true
                        text: dialog.shell.t("2027 第一首歌的留白")
                        color: dialog.theme.text
                        font.pixelSize: 15
                        font.weight: Font.DemiBold
                    }
                    Label {
                        Layout.fillWidth: true
                        text: dialog.shell.t("这台电脑里还没有 2026 年的本地工程记录。无论是分离伴奏、自动扒谱，还是细磨每一轨人声，VWA 都已经准备好陪你开启新年第一曲。")
                        color: dialog.theme.muted
                        font.pixelSize: 13
                        lineHeight: 1.45
                        wrapMode: Text.WordWrap
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 6
                        Repeater {
                            model: [
                                dialog.shell.t("分离与扒谱"),
                                dialog.shell.t("校对与快速调教"),
                                dialog.shell.t("混音与导出")
                            ]
                            delegate: UiG2Rect {
                                required property string modelData
                                implicitHeight: 24
                                implicitWidth: chipLabel.implicitWidth + 18
                                radius: height / 2
                                fillColor: dialog.warmGoldSoft
                                borderWidth: 1
                                borderColor: dialog.warmGoldBorder
                                Label {
                                    id: chipLabel
                                    anchors.centerIn: parent
                                    text: modelData
                                    color: dialog.warmGold
                                    font.pixelSize: 12
                                    font.weight: Font.Medium
                                }
                            }
                        }
                    }
                }
            }

            // Warm 2027 New Year Blessing Box
            UiG2Rect {
                Layout.fillWidth: true
                Layout.topMargin: 2
                implicitHeight: blessingRow.implicitHeight + 20
                radius: VwaTheme.radiusLg
                fillColor: dialog.warmGoldSoft
                borderWidth: 1
                borderColor: dialog.warmGoldBorder

                RowLayout {
                    id: blessingRow
                    anchors.left: parent.left; anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.leftMargin: 14; anchors.rightMargin: 14
                    spacing: 10

                    UiIcon {
                        glyph: "sparkles"
                        implicitWidth: 16; implicitHeight: 16
                        tint: dialog.warmGold
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: 2
                    }
                    Label {
                        objectName: "yearRecapGreetingLabel"
                        Layout.fillWidth: true
                        text: dialog.shell.t("2026辛苦啦，愿新的一年我们都能唱出自己的心声，都能被别人看见～")
                        color: dialog.theme.text
                        font.family: dialog.theme.uiFont
                        font.pixelSize: 13
                        font.weight: Font.Medium
                        lineHeight: 1.45
                        wrapMode: Text.WordWrap
                    }
                }
            }

            // Footer actions
            RowLayout {
                Layout.fillWidth: true
                Layout.topMargin: 4
                spacing: 8

                Label {
                    visible: dialog.hasData
                    text: dialog.shell.t("仅基于本机任务统计，不上传任何数据")
                    color: dialog.theme.muted
                    font.pixelSize: 11
                }
                Item { Layout.fillWidth: true }
                UiButton {
                    objectName: "yearRecapCopyButton"
                    visible: !dialog.loading && dialog.hasData
                    theme: dialog.theme
                    quiet: false
                    leadingGlyph: "copy"
                    text: dialog.shell.t("复制文字纪念签")
                    onClicked: dialog.controller.copyYearRecapShare()
                }
                UiButton {
                    objectName: "yearRecapStartSongButton"
                    visible: !dialog.loading && !dialog.hasData
                    theme: dialog.theme
                    primary: true
                    leadingGlyph: "nav_processing"
                    text: dialog.shell.t("去准备第一首歌")
                    onClicked: dialog.openAfterClosed(() => dialog.shell.go("processing"))
                }
                UiButton {
                    objectName: "yearRecapDoneButton"
                    theme: dialog.theme
                    primary: dialog.hasData
                    quiet: !dialog.hasData
                    text: dialog.hasData ? dialog.shell.t("收好，迎 2027") : dialog.shell.t("稍后再看")
                    onClicked: dialog.close()
                }
            }
        }
    }
}
