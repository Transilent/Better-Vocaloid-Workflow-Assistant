import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Item {
    id: board
    objectName: "styleWorkshop"
    required property QtObject theme
    required property QtObject controller
    readonly property var dataView: controller.board
    property string chosenTag: ""
    property var target: ({})
    property url referenceProject: ""
    readonly property var allStyles: controller.boardLibrary || []
    readonly property var tags: {
        const collected = []
        for (const row of allStyles)
            for (const tag of row.tags || [])
                if (!collected.includes(tag)) collected.push(tag)
        return collected.sort()
    }
    readonly property var visibleStyles: {
        const words = query.text.trim().toLowerCase()
        return allStyles.filter(row => {
            const labels = row.tags || []
            return (!chosenTag || labels.includes(chosenTag))
                && (!words || [row.name, ...labels].some(value => value.toLowerCase().includes(words)))
        })
    }

    function t(value) { return quickTranslation.text(value) }
    function importStyle() { inbound.open() }
    function newStyle() { controller.newBoardStyle(); titleEntry.forceActiveFocus() }
    Component.onCompleted: controller.refreshBoardLibrary()

    component Action: UiButton { theme: board.theme; font.pixelSize: 13 }
    component Field: UiTextField { theme: board.theme }
    component Heading: Label { color: board.theme.text; font.pixelSize: 16; font.weight: Font.DemiBold }
    component Hint: Label {
        color: board.theme.muted; font.pixelSize: 12
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }
    component Box: UiGroupedSection { theme: board.theme; Layout.fillWidth: true }
    component Strength: UiSlider {
        required property string field
        theme: board.theme; Layout.fillWidth: true; compact: true
        value: board.dataView.features[field] || 0
        onMoved: board.controller.setBoardFeature(field, value)
    }
    component Expert: UiSettingRow {
        required property string field
        required property int minimum
        required property int maximum
        required property string unit
        theme: board.theme; Layout.fillWidth: true
        action: Field {
            implicitWidth: 94
            text: String(board.dataView.features[field])
            validator: DoubleValidator { bottom: minimum; top: maximum; decimals: unit === "Hz" ? 1 : 0 }
            onEditingFinished: if (acceptableInput) board.controller.setBoardFeature(field, Number(text))
        }
    }
    component Envelope: Canvas {
        id: graph
        required property var features
        property int kind: 0
        property bool compact: false
        onFeaturesChanged: requestPaint()
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        onKindChanged: requestPaint()
        Connections {
            target: board.theme
            function onDarkChanged() { graph.requestPaint() }
        }
        function pulse(x, center, radius) {
            const u = Math.max(0, 1 - Math.abs(x - center) / radius)
            return u * u * (3 - 2 * u)
        }
        function value(x) {
            const f = features
            if (compact)
                return .52 * (f[0] * pulse(x, .12, .14) - f[1] * pulse(x, .36, .18)
                    + f[2] * Math.sin(35 * x) * pulse(x, .62, .25) + f[3] * pulse(x, .88, .15))
            if (kind === 0) return f.onset / 240 * pulse(x, .065, f.onsetMs / 600 + .08)
            if (kind === 1) return f.connection / 25 * pulse(x, .48, f.connectionMs / 900 + .08)
            if (kind === 2) {
                const since = x - f.vibratoMs / 1200
                return since < 0 ? 0 : f.vibrato / 60 * Math.min(1, since * 7)
                    * Math.sin(2 * Math.PI * f.vibratoRate * since * 1.2)
            }
            return f.release / 240 * pulse(x, .88, f.releaseMs / 1100 + .08)
                + f.loudness / 20 * pulse(x, .75, .38)
        }
        onPaint: {
            const ctx = getContext("2d")
            ctx.clearRect(0, 0, width, height)
            const center = height / 2
            ctx.lineWidth = 1; ctx.strokeStyle = board.theme.lineSubtle
            ctx.beginPath(); ctx.moveTo(0, center); ctx.lineTo(width, center); ctx.stroke()
            ctx.lineWidth = compact ? 1.5 : 2
            ctx.lineCap = "round"; ctx.lineJoin = "round"
            ctx.strokeStyle = board.theme.accent
            ctx.beginPath()
            for (let i = 0; i <= 100; ++i) {
                const x = i / 100
                const y = center - Math.max(-1, Math.min(1, value(x))) * height * .40
                if (!i) ctx.moveTo(x * width, y)
                else ctx.lineTo(x * width, y)
            }
            ctx.stroke()
        }
    }

    RowLayout {
        anchors.fill: parent
        spacing: 0
        ScrollView {
            id: workbench
            objectName: "styleWorkbench"
            Layout.fillWidth: true; Layout.fillHeight: true
            Layout.preferredWidth: 595
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: workbench.availableWidth
                spacing: 14
                Heading { Layout.leftMargin: 16; Layout.topMargin: 17; text: board.t("制作唱腔风格") }
                Box {
                    title: board.t("1. 素材筐")
                    Layout.leftMargin: 16; Layout.rightMargin: 16
                    ColumnLayout {
                        Layout.fillWidth: true; Layout.margins: 10; spacing: 6
                        Flow {
                            Layout.fillWidth: true
                            Layout.preferredHeight: childrenRect.height
                            spacing: 5
                            Action {
                                quiet: true; leadingGlyph: "plus"
                                text: board.t("添加参考音频和工程")
                                enabled: !board.dataView.busy
                                onClicked: referenceScore.open()
                            }
                            Action {
                                quiet: true; leadingGlyph: "plus"
                                text: board.t("提取当前工程唱段")
                                enabled: board.dataView.hasProject && !board.dataView.busy
                                onClicked: board.controller.addBoardSelection()
                            }
                            Action {
                                quiet: true; leadingGlyph: "plus"; trailingGlyph: "chevron_down"
                                text: board.t("选择内置风格底板")
                                enabled: !board.dataView.busy
                                onClicked: templates.open()
                                UiMenu {
                                    id: templates
                                    theme: board.theme; y: parent.height + 3
                                    Repeater {
                                        model: board.controller.boardTemplates
                                        delegate: MenuItem {
                                            required property var modelData
                                            text: board.t(modelData.label)
                                            onTriggered: board.controller.addBoardTemplate(modelData.id)
                                        }
                                    }
                                }
                            }
                        }
                        Hint {
                            Layout.fillWidth: true
                            visible: !board.dataView.sources.length
                            text: board.t("添加一个或多个来源，调整权重后再微调下面的曲线。")
                        }
                        Repeater {
                            model: board.dataView.sources
                            delegate: RowLayout {
                                required property var modelData
                                Layout.fillWidth: true; spacing: 6
                                UiIcon { Layout.preferredWidth: 16; Layout.preferredHeight: 16; glyph: "music_note"; tint: board.theme.muted }
                                Label {
                                    Layout.fillWidth: true
                                    text: modelData.title
                                    color: board.theme.text; font.pixelSize: 13; elide: Text.ElideRight
                                    textFormat: Text.PlainText
                                }
                                UiSlider {
                                    theme: board.theme; Layout.preferredWidth: 150; compact: true
                                    fieldLabel: board.t("权重")
                                    from: 0; to: 1; stepSize: .01; value: modelData.weight; resetValue: 1
                                    valueText: Math.round(value * 100) + "%"
                                    onMoved: board.controller.weightBoardSource(modelData.id, value)
                                }
                                Action {
                                    quiet: true; leadingGlyph: "close"; text: ""
                                    Accessible.name: board.t("移除素材")
                                    onClicked: board.controller.removeBoardSource(modelData.id)
                                }
                            }
                        }
                    }
                }
                Box {
                    title: board.t("2. 调整唱腔特征")
                    Layout.leftMargin: 16; Layout.rightMargin: 16
                    GridLayout {
                        Layout.fillWidth: true; Layout.margins: 10
                        columns: 2; columnSpacing: 8; rowSpacing: 8
                        Repeater {
                            model: [
                                {key:"onset", title:"起音入滑", control:"滑入幅度", min:-240, max:240, unit:" 音分"},
                                {key:"connection", title:"音间衔接", control:"衔接幅度", min:0, max:25, unit:" 音分"},
                                {key:"vibrato", title:"长音颤音", control:"颤音深度", min:0, max:60, unit:" 音分"},
                                {key:"release", title:"句尾收腔与力度", control:"收腔幅度", min:-240, max:240, unit:" 音分"}
                            ]
                            delegate: UiCard {
                                id: feature
                                required property var modelData
                                required property int index
                                objectName: "styleFeature_" + modelData.key
                                Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredWidth: 200
                                implicitHeight: featureBody.implicitHeight + 16
                                theme: board.theme; elevated: true
                                ColumnLayout {
                                    id: featureBody
                                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                    anchors.margins: 8; spacing: 3
                                    Label {
                                        text: board.t(feature.modelData.title)
                                        color: board.theme.text; font.pixelSize: 13; font.weight: Font.DemiBold
                                    }
                                    Envelope {
                                        Layout.fillWidth: true; Layout.preferredHeight: 52
                                        kind: feature.index; features: board.dataView.features
                                    }
                                    Strength {
                                        field: feature.modelData.key
                                        fieldLabel: board.t(feature.modelData.control)
                                        from: feature.modelData.min; to: feature.modelData.max; stepSize: 1
                                        resetValue: 0
                                        valueText: Math.round(value) + board.t(feature.modelData.unit)
                                    }
                                    Strength {
                                        visible: feature.index === 3
                                        field: "loudness"
                                        fieldLabel: board.t("句尾力度")
                                        from: -12; to: 12; stepSize: .1; resetValue: 0
                                        valueText: value.toFixed(1) + " dB"
                                    }
                                }
                            }
                        }
                    }
                    UiInspectorSection {
                        theme: board.theme; Layout.fillWidth: true
                        title: board.t("专家数值（毫秒 / 音分）")
                        expanded: false
                        Expert { field: "onsetMs"; title: board.t("滑音时长（毫秒）"); minimum: 25; maximum: 300; unit: "ms" }
                        Expert { field: "connectionMs"; title: board.t("衔接时长（毫秒）"); minimum: 25; maximum: 240; unit: "ms" }
                        Expert { field: "vibratoMs"; title: board.t("颤音开始时间（毫秒）"); minimum: 100; maximum: 800; unit: "ms" }
                        Expert { field: "vibratoRate"; title: board.t("每秒颤动次数"); minimum: 4; maximum: 8; unit: "Hz" }
                        Expert { field: "releaseMs"; title: board.t("收腔时长（毫秒）"); minimum: 25; maximum: 400; unit: "ms" }
                    }
                }

                Box {
                    title: board.t("3. 保存唱腔风格")
                    Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.bottomMargin: 20
                    ColumnLayout {
                        Layout.fillWidth: true; Layout.margins: 10; spacing: 7
                        Field {
                            id: titleEntry
                            objectName: "styleTitle"
                            Layout.fillWidth: true
                            placeholderText: board.t("风格名称")
                            maximumLength: 80; text: board.dataView.name
                            onTextEdited: board.controller.editBoardText("name", text)
                        }
                        Field {
                            Layout.fillWidth: true
                            placeholderText: board.t("标签，用逗号分隔")
                            maximumLength: 656; text: board.dataView.tags
                            onTextEdited: board.controller.editBoardText("tags", text)
                        }
                        Flow {
                            Layout.fillWidth: true
                            Layout.preferredHeight: childrenRect.height
                            spacing: 5
                            Repeater {
                                model: board.dataView.tags.split(/[,，]/).map(tag => tag.trim()).filter(Boolean)
                                delegate: UiBadge { required property var modelData; theme: board.theme; text: modelData }
                            }
                        }
                        Hint { Layout.fillWidth: true; visible: !!board.dataView.notice; text: board.dataView.notice }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 6
                            Item { Layout.fillWidth: true }
                            Action {
                                enabled: titleEntry.text.trim().length > 0 && !board.dataView.busy
                                text: board.t("仅保存")
                                onClicked: board.controller.saveBoardStyle(false)
                            }
                            Action {
                                objectName: "saveAndApplyStyle"
                                primary: true
                                enabled: titleEntry.text.trim().length > 0 && board.dataView.canApply && !board.dataView.busy
                                text: board.t("保存并应用到当前工程")
                                onClicked: board.controller.saveBoardStyle(true)
                            }
                        }
                    }
                }
            }
        }

        UiDivider { theme: board.theme; vertical: true; Layout.fillHeight: true }
        ColumnLayout {
            Layout.fillWidth: true; Layout.fillHeight: true
            Layout.preferredWidth: 465; Layout.minimumWidth: 285
            Layout.margins: 16
            spacing: 10
            Heading { text: board.t("我的唱腔风格库") }
            RowLayout {
                Layout.fillWidth: true
                Field {
                    id: query
                    objectName: "styleSearch"
                    Layout.fillWidth: true
                    leadingGlyph: "search"
                    placeholderText: board.t("搜索风格名或标签…")
                }
                UiComboBox {
                    theme: board.theme; Layout.preferredWidth: 146
                    model: [board.t("全部标签"), ...board.tags].map(label => ({label: label, value: label}))
                    currentIndex: Math.max(0, board.tags.indexOf(board.chosenTag) + 1)
                    onActivated: index => board.chosenTag = index ? board.tags[index - 1] : ""
                }
            }
            Item {
                Layout.fillWidth: true; Layout.fillHeight: true
                UiEmptyState {
                    visible: !board.visibleStyles.length
                    width: Math.min(270, parent.width - 16); anchors.centerIn: parent
                    theme: board.theme
                    glyph: "nav_workshop"
                    title: board.allStyles.length ? board.t("没有符合的风格") : board.t("还没有唱腔风格")
                    detail: board.allStyles.length ? board.t("试试其他关键词或标签。")
                        : board.t("保存左侧做好的风格，或导入别人分享的 .vwastyle 文件。")
                }
                ListView {
                    objectName: "styleLibrary"
                    anchors.fill: parent; spacing: 8; clip: true
                    model: board.visibleStyles
                    ScrollBar.vertical: ScrollBar {}
                    delegate: UiCard {
                        id: styleCard
                        required property var modelData
                        theme: board.theme; width: ListView.view.width - 4
                        height: cardBody.implicitHeight + 20
                        ColumnLayout {
                            id: cardBody
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 10; spacing: 6
                            Label {
                                Layout.fillWidth: true
                                color: board.theme.text; font.pixelSize: 14; font.weight: Font.DemiBold
                                textFormat: Text.PlainText; elide: Text.ElideRight
                                text: styleCard.modelData.name
                            }
                            Envelope {
                                compact: true
                                Layout.fillWidth: true; Layout.preferredHeight: 28
                                features: styleCard.modelData.envelope || [0, 0, 0, 0]
                            }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 5
                                Label {
                                    Layout.fillWidth: true
                                    text: (styleCard.modelData.tags || []).join(" · ")
                                    textFormat: Text.PlainText; elide: Text.ElideRight
                                    color: board.theme.muted; font.pixelSize: 12
                                }
                                Action {
                                    text: board.t("套用到当前工程")
                                    enabled: board.dataView.canApply && !board.dataView.busy
                                    quiet: true
                                    onClicked: board.controller.applyBoardStyle(styleCard.modelData.id, styleCard.modelData.version)
                                }
                                Action {
                                    text: board.t("编辑"); quiet: true; leadingGlyph: "edit"
                                    enabled: !board.dataView.busy
                                    onClicked: board.controller.editBoardStyle(styleCard.modelData.id, styleCard.modelData.version)
                                }
                                Action {
                                    text: ""; quiet: true; leadingGlyph: "more"
                                    enabled: !board.dataView.busy
                                    Accessible.name: board.t("更多风格操作")
                                    onClicked: rowMenu.open()
                                    UiMenu {
                                        id: rowMenu
                                        theme: board.theme; y: parent.height + 3
                                        MenuItem {
                                            text: board.t("导出 .vwastyle 分享")
                                            onTriggered: {
                                                board.target = styleCard.modelData
                                                outbound.open()
                                            }
                                        }
                                        MenuItem { text: board.t("复制一份"); onTriggered: board.controller.manageBoardStyle("copy", styleCard.modelData.id, styleCard.modelData.version) }
                                        MenuItem {
                                            text: board.t("删除")
                                            onTriggered: { board.target = styleCard.modelData; removeStyle.open() }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    FileDialog {
        id: referenceScore
        title: board.t("选择参考虚拟歌手工程")
        nameFilters: [board.t("虚拟歌手工程") + " (*.svp *.ustx *.vpr *.vsqx *.acep)"]
        onAccepted: { board.referenceProject = selectedFile; referenceAudio.open() }
    }
    FileDialog {
        id: referenceAudio
        title: board.t("选择对应的参考人声 WAV")
        nameFilters: ["WAV (*.wav)"]
        onAccepted: board.controller.addBoardReference(board.referenceProject, selectedFile)
    }
    FileDialog {
        id: inbound
        title: board.t("导入唱腔风格")
        nameFilters: ["VWA (*.vwastyle)"]
        onAccepted: board.controller.importBoardStyle(selectedFile)
    }
    FileDialog {
        id: outbound
        title: board.t("导出唱腔风格")
        fileMode: FileDialog.SaveFile
        nameFilters: ["VWA (*.vwastyle)"]
        defaultSuffix: "vwastyle"
        onAccepted: board.controller.exportBoardStyle(board.target.id, board.target.version, selectedFile)
    }
    UiDialog {
        id: removeStyle
        parent: Overlay.overlay
        anchors.centerIn: parent
        theme: board.theme
        title: board.t("删除唱腔风格？")
        modal: true
        standardButtons: Dialog.Cancel | Dialog.Yes
        contentItem: Hint { text: board.t("将从风格库移除") + " · " + (board.target.name || "") }
        onAccepted: board.controller.manageBoardStyle("delete", board.target.id, board.target.version)
    }
}
