import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "core"

Item {
    id: page
    objectName: "resultsPage"
    required property QtObject theme
    required property QtObject controller
    readonly property QtObject history: controller ? controller.history : null
    readonly property var detail: controller ? controller.taskDetail : ({})
    readonly property var diagnostics: detail.preparationDiagnostics || ({})
    readonly property var preparedStyle: controller ? controller.taskStyleProfile : ({})
    readonly property string selected: controller ? controller.selectedTaskId : ""
    readonly property var current: controller ? controller.songs.current : ({})
    readonly property var selectedRow: history ? history.selectedRow : ({})
    readonly property var measured: history ? history.selectedSize : ({})
    readonly property var bulkTotals: {
        const observed = history ? history.sizeRevision : 0
        return history && checked.length ? history.totals(checked) : ({})
    }
    readonly property var detailGroups: history ? history.groups : []
    readonly property var preparation: controller ? controller.preparationTask : ({})
    readonly property var active: controller
        ? controller.activeOperations.find(item => item.job === selected
            || (item.kind === "preparation" && preparation.job === selected)) || ({})
        : ({})
    readonly property bool busy: controller && (controller.handoffBusy || controller.taskMutationBusy || controller.workBusy)
    readonly property bool isRunning: !!active.id || detail.state === "running"
    readonly property bool isFailed: ["failed", "interrupted"].indexOf(detail.state) >= 0
    readonly property bool isResumableStopped: ["paused", "cancelled", "partial"].indexOf(detail.state) >= 0
    readonly property var statusKeys: ["all", "running", "done", "failed"]
    readonly property bool filtered: !!controller.taskQuery || !["", "all"].includes(controller.taskStateFilter)
    property var checked: []
    property string order: "recent"
    onVisibleChanged: if (!visible) checked = []
    readonly property int railWidth: Math.min(350, Math.max(225, Math.round(width * .29)))

    function sizeText(bytes) {
        if (bytes === undefined) return qsTr("正在计算")
        if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(2) + " GB"
        if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + " MB"
        const kb = Math.round(bytes / 1024)
        return bytes > 0 && kb === 0 ? "< 1 KB" : kb + " KB"
    }
    function saving(bytes) { return bytes > 0 ? " (-" + sizeText(bytes) + ")" : "" }
    function mark(job, enabled) {
        checked = enabled ? checked.concat([job]) : checked.filter(id => id !== job)
    }
    function openRename() {
        if (!page.selected) return
        renameLoader.job = page.selected
        renameLoader.initialTitle = page.detail.title || ""
        if (renameLoader.item)
            renameLoader.item.openFor(renameLoader.job, renameLoader.initialTitle)
        else
            renameLoader.active = true
    }
    function openDetailsLog() {
        detailsLogLoader.body = page.history ? page.history.log() : ""
        if (detailsLogLoader.item)
            detailsLogLoader.item.openWith(detailsLogLoader.body)
        else
            detailsLogLoader.active = true
    }
    function openLinkFile() {
        if (!page.selected) return
        linkFileLoader.job = page.selected
        if (linkFileLoader.item) {
            linkFileLoader.item.job = linkFileLoader.job
            linkFileLoader.item.open()
        } else {
            linkFileLoader.active = true
        }
    }
    function confirmCleanup(ids, cacheOnly) {
        const paths = ids.slice()
        const total = history.totals(ids)
        cleanupLoader.paths = paths
        cleanupLoader.cacheOnly = cacheOnly
        cleanupLoader.total = total
        if (cleanupLoader.item)
            cleanupLoader.item.openCleanup(paths, cacheOnly, total)
        else
            cleanupLoader.active = true
    }
    function openPreparedStyle() {
        if (!page.preparedStyle.available) return
        preparedStyleLoader.profile = page.preparedStyle
        if (preparedStyleLoader.item)
            preparedStyleLoader.item.showProfile(preparedStyleLoader.profile)
        else
            preparedStyleLoader.active = true
    }
    function openRegisterFolder() {
        if (registerFolderLoader.item)
            registerFolderLoader.item.open()
        else
            registerFolderLoader.active = true
    }
    component Action: UiButton {
        theme: page.theme
        explainTruncation: true
        helpText: leadingGlyph || trailingGlyph || glyph ? text : ""
    }
    component TextNote: Label {
        font.pixelSize: 12
        color: page.theme.muted
        textFormat: Text.PlainText
    }
    component Heading: Label {
        font.pixelSize: 14
        font.weight: Font.DemiBold
        color: page.theme.text
        textFormat: Text.PlainText
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 46
            color: page.theme.glassChrome
            Rectangle {
                visible: page.theme.glassEnabled
                anchors.fill: parent
                gradient: Gradient {
                    GradientStop { position: 0.0; color: page.theme.glassSheenTop }
                    GradientStop { position: 1.0; color: "transparent" }
                }
            }
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 16; anchors.rightMargin: 16
                spacing: 10
                Heading { text: qsTr("历史工程"); font.pixelSize: 18 }
                UiTextField {
                    objectName: "taskSearch"
                    theme: page.theme
                    leadingGlyph: "search"
                    Layout.fillWidth: true
                    Layout.preferredWidth: 240
                    Layout.minimumWidth: 115
                    placeholderText: qsTr("搜歌名或 BV 号…")
                    text: page.controller ? page.controller.taskQuery : ""
                    onTextEdited: { page.checked = []; page.controller.setTaskQuery(text) }
                }
                UiSegmentedControl {
                    objectName: "taskStateFilter"
                    theme: page.theme
                    labels: [qsTr("全部"), qsTr("运行中"), qsTr("已完成"), qsTr("报错")]
                    currentIndex: page.controller ? Math.max(0, page.statusKeys.indexOf(page.controller.taskStateFilter)) : 0
                    onActivated: index => { page.checked = []; page.controller.setTaskStateFilter(page.statusKeys[index]) }
                }
                UiComboBox {
                    objectName: "taskSort"
                    theme: page.theme
                    ToolTip.visible: (hovered || visualFocus) && !!currentText
                    ToolTip.delay: 500
                    ToolTip.text: currentText
                    Layout.preferredWidth: 170
                    fieldLabel: qsTr("排序")
                    model: [
                        {value: "recent", label: qsTr("按最近修改")},
                        {value: "size", label: qsTr("按占用空间从大到小")},
                        {value: "title", label: qsTr("按歌名排序")}
                    ]
                    currentIndex: ["recent", "size", "title"].indexOf(page.order)
                    onActivated: { page.order = currentValue; page.history.sort(currentValue) }
                }
                Action {
                    objectName: "registerExternalJobFolder"
                    leadingGlyph: "folder"
                    text: qsTr("导入已有目录…")
                    quiet: true
                    onClicked: page.openRegisterFolder()
                }
                Action {
                    glyph: "refresh"
                    text: qsTr("刷新历史工程")
                    quiet: true
                    onClicked: page.history.refresh()
                }
            }
        }
        UiDivider { theme: page.theme; Layout.fillWidth: true }

        RowLayout {
            Layout.fillWidth: true; Layout.fillHeight: true
            spacing: 0
            ColumnLayout {
                objectName: "taskListPanel"
                Layout.fillHeight: true
                Layout.fillWidth: false
                Layout.preferredWidth: page.railWidth
                Layout.minimumWidth: page.railWidth
                Layout.maximumWidth: page.railWidth
                spacing: 0

                UiCard {
                    Layout.fillWidth: true
                    Layout.margins: 8
                    Layout.preferredHeight: bulkContents.implicitHeight + 14
                    visible: page.checked.length > 0
                    theme: page.theme
                    ColumnLayout {
                        id: bulkContents
                        anchors.fill: parent
                        anchors.margins: 7
                        spacing: 4
                        RowLayout {
                            Layout.fillWidth: true
                            Heading { text: qsTr("已选 %1 首").arg(page.checked.length) }
                            Item { Layout.fillWidth: true }
                            Action { text: qsTr("取消选择"); quiet: true; onClicked: page.checked = [] }
                        }
                        Action {
                            Layout.fillWidth: true
                            leadingGlyph: "eraser"
                            text: qsTr("批量清缓存") + page.saving(page.bulkTotals.cache)
                            enabled: !page.busy && !!page.bulkTotals.ready && page.bulkTotals.cache > 0
                            onClicked: page.confirmCleanup(page.checked, true)
                        }
                        Action {
                            Layout.fillWidth: true
                            leadingGlyph: "trash"
                            text: qsTr("批量删除") + page.saving(page.bulkTotals.bytes)
                            destructive: true
                            enabled: !page.busy && !!page.bulkTotals.ready
                            onClicked: page.confirmCleanup(page.checked, false)
                        }
                    }
                }

                Item {
                    Layout.fillWidth: true; Layout.fillHeight: true
                    ListView {
                        id: library
                        objectName: "taskList"
                        anchors.fill: parent
                        anchors.margins: 8
                        clip: true
                        spacing: 4
                        boundsBehavior: Flickable.StopAtBounds
                        model: page.history ? page.history.model : null
                        reuseItems: true
                        ScrollBar.vertical: UiScrollBar { theme: page.theme }
                        delegate: UiCard {
                            id: entry
                            objectName: "historyProjectCard"
                            required property var rowData
                            readonly property var modelData: rowData
                            width: library.width - 5
                            readonly property bool currentProject: modelData.jobId === page.current.id
                            readonly property string locationHint: modelData.sameTitleLocation || ""
                            height: locationHint ? 108 : 90
                            theme: page.theme
                            highlighted: modelData.jobId === page.selected

                            RowLayout {
                                anchors.fill: parent
                                anchors.margins: 8
                                spacing: 7
                                UiCheckBox {
                                    theme: page.theme
                                    Accessible.name: qsTr("选择 %1").arg(entry.modelData.title)
                                    checked: page.checked.indexOf(entry.modelData.jobId) >= 0
                                    onToggled: page.mark(entry.modelData.jobId, checked)
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true; Layout.fillHeight: true
                                    spacing: 3
                                    RowLayout {
                                        Layout.fillWidth: true
                                        UiIcon { glyph: "music_note"; tint: page.theme.muted; width: 15; height: 15 }
                                        Heading {
                                            Layout.fillWidth: true
                                            text: entry.modelData.title
                                            elide: Text.ElideRight
                                            HoverHandler { id: titleHover }
                                            ToolTip.visible: titleHover.hovered && truncated
                                            ToolTip.text: text
                                        }
                                        UiBadge {
                                            objectName: "historyCurrentProjectBadge"
                                            theme: page.theme
                                            visible: entry.currentProject
                                            text: qsTr("当前工程")
                                            ink: page.theme.accent
                                        }
                                        TextNote {
                                            text: entry.modelData.sizeText || qsTr("计算中…")
                                            font.family: page.theme.monoFont
                                            font.features: ({"tnum": 1})
                                        }
                                    }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        UiStatusDot {
                                            theme: page.theme
                                            state: entry.modelData.state === "running" ? "running"
                                                : entry.modelData.state === "failed" ? "error"
                                                : entry.modelData.state === "done" ? "ready" : "idle"
                                        }
                                        TextNote {
                                            Layout.fillWidth: true
                                            text: entry.modelData.statusText
                                            elide: Text.ElideRight
                                        }
                                        TextNote { font.features: ({"tnum": 1}); text: entry.modelData.updatedText }
                                    }
                                    TextNote {
                                        objectName: "historySameTitleLocation"
                                        Layout.fillWidth: true
                                        visible: !!entry.locationHint
                                        text: entry.locationHint
                                        elide: Text.ElideMiddle
                                        Accessible.name: text
                                        HoverHandler { id: locationHover }
                                        ToolTip.visible: locationHover.hovered && !!text
                                        ToolTip.text: text
                                    }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        visible: !!(entry.modelData.stages || []).length
                                        Repeater {
                                            model: entry.modelData.stages || []
                                            delegate: UiBadge {
                                                required property string modelData
                                                theme: page.theme
                                                text: modelData
                                            }
                                        }
                                        Item { Layout.fillWidth: true }
                                    }
                                    TapHandler {
                                        onTapped: page.controller.selectTask(entry.modelData.jobId)
                                    }
                                }
                            }
                        }
                    }
                    UiEmptyState {
                        objectName: "historyEmptyState"
                        theme: page.theme
                        anchors.centerIn: parent
                        width: Math.max(140, parent.width - 34)
                        visible: library.count === 0 && !page.controller.taskLoading
                        glyph: "nav_results"
                        title: page.filtered ? qsTr("没有找到歌曲") : qsTr("暂无历史工程")
                        detail: page.filtered ? qsTr("可更换关键词或调整筛选条件。")
                            : qsTr("登记已有的歌曲工程目录，即可在这里查看产物。")
                        actionText: page.filtered ? "" : qsTr("登记目录…")
                        onTriggered: page.openRegisterFolder()
                    }
                }
            }

            UiDivider { vertical: true; theme: page.theme; Layout.fillHeight: true }

            Item {
                objectName: "taskDetailPanel"
                Layout.fillWidth: true; Layout.fillHeight: true
                UiEmptyState {
                    anchors.centerIn: parent
                    width: Math.min(360, parent.width - 20)
                    visible: !page.selected && library.count > 0
                    theme: page.theme
                    glyph: "nav_results"
                    title: qsTr("选择一首歌查看文件")
                    detail: qsTr("在这里打开创作文件，或清理不再使用的工程。")
                }
                Loader {
                    id: taskDetailLoader
                    objectName: "resultsTaskDetailLoader"
                    anchors.fill: parent
                    active: !!page.selected
                    sourceComponent: taskDetailComponent
                }
                Component {
                    id: taskDetailComponent
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 16
                        spacing: 12

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            UiIcon { glyph: "music_note"; tint: page.theme.accent; width: 24; height: 24 }
                            Heading {
                                Layout.fillWidth: true
                                font.pixelSize: 20
                                text: page.detail.jobId === page.selected && page.detail.title
                                    ? page.detail.title : page.selectedRow.title || ""
                                elide: Text.ElideRight
                            }
                            Action {
                                objectName: "setCurrentProject"
                                text: page.current.id === page.selected ? qsTr("当前工程") : qsTr("设为当前工程")
                                leadingGlyph: "check_circle"
                                enabled: page.current.id !== page.selected && !page.busy
                                onClicked: page.history.use(page.selected)
                            }
                            Action {
                                glyph: "folder"; quiet: true
                                text: qsTr("打开目录")
                                enabled: page.detail.jobId === page.selected
                                onClicked: page.controller.openSelectedTaskFolder()
                            }
                            Action {
                                glyph: "edit"; quiet: true
                                text: qsTr("重命名")
                                enabled: !page.busy && page.detail.jobId === page.selected && !page.isRunning
                                onClicked: page.openRename()
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 10
                            TextNote {
                                font.features: ({"tnum": 1})
                                text: [page.selectedRow.updatedText, page.measured.sizeText,
                                    qsTr("%1 项文件").arg(page.history ? page.history.fileCount : 0)].filter(Boolean).join(" · ")
                            }
                            TextNote {
                                Layout.fillWidth: true
                                elide: Text.ElideMiddle
                                text: page.selected
                                HoverHandler { id: detailPathHover }
                                ToolTip.visible: detailPathHover.hovered && truncated
                                ToolTip.text: text
                            }
                        }
                        Flow {
                            Layout.fillWidth: true
                            visible: !!page.diagnostics.bpmLabel || !!page.diagnostics.vocalHealthLabel
                                || page.diagnostics.reviewTotalCount > 0
                            spacing: 6
                            UiBadge {
                                theme: page.theme; visible: !!page.diagnostics.bpmLabel
                                text: page.diagnostics.bpmLabel || ""
                            }
                            UiBadge {
                                theme: page.theme; visible: !!page.diagnostics.vocalHealthLabel
                                text: page.diagnostics.vocalHealthLabel || ""
                            }
                            UiBadge {
                                theme: page.theme; visible: page.diagnostics.reviewTotalCount > 0
                                fill: (page.diagnostics.reviewHighCount || 0) > 0
                                    ? page.theme.warningFill
                                    : (page.theme.glassEnabled ? page.theme.glassPill : page.theme.bgRaised)
                                ink: (page.diagnostics.reviewHighCount || 0) > 0
                                    ? page.theme.warningInk : page.theme.muted
                                text: (page.diagnostics.reviewHighCount || 0) > 0
                                    ? qsTr("待核对 %1 项").arg(page.diagnostics.reviewHighCount || 0)
                                    : qsTr("次要提示 %1 项").arg(page.diagnostics.reviewSecondaryCount || 0)
                            }
                        }
                        Flow {
                            Layout.fillWidth: true
                            spacing: 8
                            visible: page.diagnostics.hasReviewTarget === true
                                || page.preparedStyle.available === true
                                || (page.current.id === page.selected && suggestions.count > 0)
                            Action {
                                objectName: "resultsReviewNotesButton"
                                visible: page.diagnostics.hasReviewTarget === true
                                enabled: !page.busy && !page.isRunning
                                warning: (page.diagnostics.reviewHighCount || 0) > 0
                                leadingGlyph: "issues"
                                text: (page.diagnostics.reviewHighCount || 0) > 0
                                    ? qsTr("前往校对与快速调教（%1）").arg(page.diagnostics.reviewHighCount || 0)
                                    : qsTr("查看次要核对提示（%1）").arg(page.diagnostics.reviewSecondaryCount || 0)
                                onClicked: page.controller.reviewTaskNotes(page.selected)
                            }
                            Repeater {
                                id: suggestions
                                model: page.current.id === page.selected ? (page.controller.songs.nextSteps || []) : []
                                delegate: Action {
                                    required property var modelData
                                    text: modelData.title
                                    helpText: modelData.reason
                                    onClicked: page.controller.songs.runNextStep(modelData.action_id)
                                }
                            }
                            Action {
                                objectName: "resultsPreparedStyle"
                                visible: page.preparedStyle.available === true
                                leadingGlyph: "sparkles"
                                text: qsTr("收藏原唱风格…")
                                enabled: !page.busy && !page.isRunning
                                onClicked: page.openPreparedStyle()
                            }
                        }
                        UiCard {
                            Layout.fillWidth: true
                            Layout.preferredHeight: activityContents.implicitHeight + 20
                            visible: page.isRunning || page.isFailed || page.isResumableStopped
                            theme: page.theme
                            ColumnLayout {
                                id: activityContents
                                anchors.fill: parent
                                anchors.margins: 10
                                spacing: 8
                                RowLayout {
                                    Layout.fillWidth: true
                                    UiStatusDot {
                                        theme: page.theme
                                        state: page.isRunning ? "running" : page.isFailed ? "error" : "warning"
                                    }
                                    TextNote {
                                        Layout.fillWidth: true
                                        wrapMode: Text.Wrap
                                        text: page.isRunning ? qsTr("这首歌正在处理。") : page.detail.creatorError || ""
                                    }
                                }
                                UiProgressBar {
                                    Layout.fillWidth: true
                                    theme: page.theme
                                    visible: page.isRunning
                                    indeterminate: !page.active.total
                                    value: page.active.fraction || 0
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    Action {
                                        leadingGlyph: "pause"
                                        text: page.active.pausing ? qsTr("正在暂停…") : qsTr("安全暂停")
                                        visible: page.isRunning && !!page.active.canPause
                                        enabled: !page.active.pausing && !page.active.cancelling
                                        onClicked: page.controller.pauseActiveOperation(page.active.id)
                                    }
                                    Action {
                                        leadingGlyph: "close"
                                        text: qsTr("取消任务")
                                        visible: page.isRunning && !!page.active.canCancel
                                        enabled: !page.active.cancelling
                                        onClicked: page.controller.cancelActiveOperation(page.active.id)
                                    }
                                    Action {
                                        leadingGlyph: page.isResumableStopped ? "play" : "refresh"
                                        text: page.isResumableStopped ? qsTr("继续处理") : qsTr("一键重试")
                                        visible: (page.isFailed || page.isResumableStopped) && !!page.detail.canResume
                                        enabled: !page.busy
                                        onClicked: page.controller.resumeSelectedTask()
                                    }
                                    Action {
                                        leadingGlyph: "file"
                                        text: qsTr("查看详细日志")
                                        visible: !!page.detail.hasLog
                                        onClicked: page.openDetailsLog()
                                    }
                                }
                            }
                        }

                        ScrollView {
                            id: detailScroll
                            Layout.fillWidth: true; Layout.fillHeight: true
                            clip: true
                            contentWidth: availableWidth
                            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                            ColumnLayout {
                                width: detailScroll.availableWidth
                                spacing: 10
                                Repeater {
                                    model: page.detailGroups
                                    delegate: UiInspectorSection {
                                        required property var modelData
                                        Layout.fillWidth: true
                                        theme: page.theme
                                        title: modelData.title
                                        expanded: true
                                        Repeater {
                                            model: modelData.files
                                            delegate: RowLayout {
                                                id: fileLine
                                                required property var modelData
                                                Layout.fillWidth: true
                                                spacing: 3
                                                HoverHandler { id: fileHover; blocking: false }
                                                UiFileRow {
                                                    id: file
                                                    theme: page.theme
                                                    Layout.fillWidth: true
                                                    objectName: "historyFileRow"
                                                    text: fileLine.modelData.name
                                                    fullPath: fileLine.modelData.path
                                                    playExternally: /\.(mp4|wav)$/i.test(fileLine.modelData.name)
                                                    url: fileLine.modelData.url
                                                    onPlayRequested: page.history.fileAction("play", fileLine.modelData.path)
                                                    fileIcon: fileLine.modelData.glyph
                                                    sizeText: fileLine.modelData.sizeText
                                                    onOpenRequested: page.history.fileAction("open", fileLine.modelData.path)
                                                    onRevealRequested: page.history.fileAction("reveal", fileLine.modelData.path)
                                                    onContextRequested: fileOptions.popup()
                                                }
                                                Repeater {
                                                    model: fileLine.modelData.actions || []
                                                    delegate: Action {
                                                        required property var modelData
                                                        text: modelData.text
                                                        quiet: true
                                                        visible: fileHover.hovered || file.showActions || activeFocus
                                                        enabled: !page.busy
                                                        onClicked: page.history.fileAction(modelData.id, fileLine.modelData.path)
                                                    }
                                                }
                                                Action {
                                                    glyph: "close"; quiet: true
                                                    text: qsTr("移出列表（不删本地文件）")
                                                    visible: !!fileLine.modelData.removable && (fileHover.hovered || file.showActions || activeFocus)
                                                    onClicked: page.history.fileAction("unlink", fileLine.modelData.path)
                                                }
                                                UiMenu {
                                                    id: fileOptions
                                                    theme: page.theme
                                                    UiMenuItem {
                                                        text: qsTr("定位文件")
                                                        onTriggered: page.history.fileAction("reveal", fileLine.modelData.path)
                                                    }
                                                    UiMenuItem {
                                                        text: file.playExternally ? qsTr("用外部播放器播放") : qsTr("打开文件")
                                                        onTriggered: page.history.fileAction(file.playExternally ? "play" : "open",
                                                                                             fileLine.modelData.path)
                                                    }
                                                    UiMenuItem {
                                                        text: qsTr("移出列表（不删本地文件）")
                                                        visible: !!fileLine.modelData.removable
                                                        height: visible ? implicitHeight : 0
                                                        onTriggered: page.history.fileAction("unlink", fileLine.modelData.path)
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                                UiEmptyState {
                                    Layout.fillWidth: true
                                    Layout.topMargin: 24
                                    visible: !page.detailGroups.length
                                    theme: page.theme
                                    glyph: "folder"
                                    title: qsTr("这首歌还没有文件")
                                    detail: qsTr("处理后的文件会自动出现在这里，也可关联本机已有文件。")
                                }
                                NegotiationReceiptCard {
                                    objectName: "resultsNegotiationReceipt"
                                    Layout.fillWidth: true
                                    theme: page.theme
                                    receipt: page.detail.negotiationReceipt || ({})
                                }
                            }
                        }
                        UiDivider { theme: page.theme; Layout.fillWidth: true }
                        Flow {
                            Layout.fillWidth: true
                            Layout.preferredHeight: implicitHeight
                            spacing: 6
                            Action {
                                text: qsTr("添加外部文件到此歌…")
                                leadingGlyph: "link"
                                enabled: !page.busy
                                onClicked: page.openLinkFile()
                            }
                            Action {
                                objectName: "clearProjectCache"
                                leadingGlyph: "eraser"
                                text: qsTr("仅清中间缓存") + page.saving(page.measured.cache)
                                enabled: !page.busy && page.measured.cache > 0 && !page.isRunning
                                onClicked: page.confirmCleanup([page.selected], true)
                            }
                            Action {
                                objectName: "deleteProjectFolder"
                                text: qsTr("删除整个目录")
                                leadingGlyph: "trash"
                                destructive: true
                                enabled: !page.busy && !!page.detail.canDelete && page.measured.bytes !== undefined
                                helpText: page.detail.taskBlockReason || qsTr("永久删除此工程目录")
                                onClicked: page.confirmCleanup([page.selected], false)
                            }
                        }
                    }
                }
            }
        }
    }

    Loader {
        id: preparedStyleLoader
        objectName: "resultsPreparedStyleLoader"
        active: false
        property var profile: ({})
        sourceComponent: preparedStyleComponent
        onLoaded: if (item) item.showProfile(profile)
    }
    Component {
        id: preparedStyleComponent
        PreparedStyleDialog {
            id: preparedStyleDialog
            theme: page.theme
            actions: page.controller
        }
    }

    Loader {
        id: linkFileLoader
        objectName: "resultsLinkFileLoader"
        active: false
        property string job: ""
        sourceComponent: linkFileComponent
        onLoaded: if (item) {
            item.job = job
            item.open()
        }
    }
    Component {
        id: linkFileComponent
        VwaFileDialog {
            id: linkFile
            objectName: "resultsLinkFileDialog"
            property string job: ""
            title: qsTr("关联外部文件")
            captureContext: () => job
            onChosen: f => page.history.link(f, chosenContext)
        }
    }

    Loader {
        id: renameLoader
        objectName: "resultsRenameLoader"
        active: false
        property string job: ""
        property string initialTitle: ""
        sourceComponent: renameComponent
        onLoaded: if (item) item.openFor(job, initialTitle)
    }
    Component {
        id: renameComponent
        UiDialog {
            id: rename
            objectName: "resultsRenameDialog"
            property string job: ""
            property string inlineError: ""
            theme: page.theme
            width: 390
            title: qsTr("重命名工程")
            function openFor(targetJob, initialTitle) {
                job = targetJob
                inlineError = ""
                renameField.text = initialTitle
                open()
                renameField.forceActiveFocus()
                renameField.selectAll()
            }
            function save() {
                const nextName = renameField.text.trim()
                if (!nextName) {
                    inlineError = qsTr("请输入新的歌名。")
                    return
                }
                if (page.busy) {
                    inlineError = qsTr("当前有后台处理正在进行，请等待完成后再重命名。")
                    return
                }
                if (page.selected !== job) {
                    inlineError = qsTr("当前选中的工程已变更，请重新打开重命名。")
                    return
                }
                if (page.history.rename(job, nextName)) {
                    inlineError = ""
                    close()
                } else {
                    inlineError = qsTr("当前有后台处理正在进行，请等待完成后再重命名。")
                }
            }
            contentItem: ColumnLayout {
                spacing: 8
                UiTextField {
                    id: renameField
                    Layout.fillWidth: true
                    theme: page.theme
                    maximumLength: 120
                    placeholderText: qsTr("歌名")
                    onAccepted: rename.save()
                }
                Label {
                    Layout.fillWidth: true
                    visible: !!rename.inlineError
                    text: rename.inlineError
                    color: page.theme.error
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                }
            }
            footer: RowLayout {
                Item { Layout.fillWidth: true }
                Action { text: qsTr("取消"); onClicked: rename.close() }
                Action {
                    text: qsTr("保存歌名")
                    primary: true
                    enabled: !page.busy && !!renameField.text.trim() && page.selected === rename.job
                    onClicked: rename.save()
                }
                Item { width: 12 }
            }
        }
    }

    Loader {
        id: detailsLogLoader
        objectName: "resultsDetailsLogLoader"
        active: false
        property string body: ""
        sourceComponent: detailsLogComponent
        onLoaded: if (item) item.openWith(body)
    }
    Component {
        id: detailsLogComponent
        UiDialog {
            id: detailsLog
            objectName: "resultsDetailsLogDialog"
            theme: page.theme
            title: qsTr("处理日志")
            width: Math.min(670, page.width - 40)
            property string body: ""
            function openWith(text) {
                body = text
                open()
            }
            contentItem: ColumnLayout {
                ScrollView {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 280
                    contentWidth: availableWidth
                    clip: true
                    UiTextArea {
                        id: detailsLogArea
                        theme: page.theme
                        text: detailsLog.body
                        readOnly: true
                        wrapMode: TextEdit.WrapAnywhere
                        color: page.theme.text
                        font.family: page.theme.monoFont
                        font.pixelSize: 12
                    }
                }
                RowLayout {
                    Layout.alignment: Qt.AlignRight
                    spacing: 8
                    Action {
                        objectName: "copyDetailsLog"
                        quiet: true; leadingGlyph: "copy"
                        text: qsTr("复制日志")
                        enabled: detailsLogArea.length > 0
                        onClicked: {
                            detailsLogArea.selectAll()
                            detailsLogArea.copy()
                            detailsLogArea.deselect()
                        }
                    }
                    Action {
                        text: qsTr("关闭")
                        onClicked: detailsLog.close()
                    }
                }
            }
        }
    }

    Loader {
        id: cleanupLoader
        objectName: "resultsCleanupLoader"
        active: false
        property var paths: []
        property var total: ({})
        property bool cacheOnly: true
        sourceComponent: cleanupComponent
        onLoaded: if (item) item.openCleanup(paths, cacheOnly, total)
    }
    Component {
        id: cleanupComponent
        UiDialog {
            id: cleanup
            objectName: "resultsCleanupDialog"
            theme: page.theme
            width: Math.min(620, page.width - 30)
            property var paths: []
            property var clearablePaths: []
            property var total: ({})
            property bool cacheOnly: true
            property string inlineError: ""
            title: cacheOnly ? qsTr("清除中间缓存") : qsTr("确认删除工程目录")
            function openCleanup(pathList, onlyCache, totals) {
                paths = pathList.slice()
                cacheOnly = onlyCache
                total = totals
                acknowledge.checked = false
                const check = page.history ? page.history.preflightClear(paths, cacheOnly) : ({ok: true, error: "", clearable: paths})
                inlineError = check.ok ? "" : (check.error || "")
                clearablePaths = check.clearable || []
                open()
            }
            onClosed: { acknowledge.checked = false; inlineError = "" }
            contentItem: ColumnLayout {
                spacing: 10
                TextNote {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: cleanup.cacheOnly
                        ? qsTr("将清除可重新生成的缓存。虚拟歌手工程、混音成品、交付成品和工程设置都会保留。")
                        : qsTr("下列目录中的素材、成品和工程设置都将永久删除。")
                }
                Heading {
                    text: qsTr("可释放 %1").arg(page.sizeText(cleanup.cacheOnly ? cleanup.total.cache : cleanup.total.bytes))
                    color: cleanup.cacheOnly ? page.theme.text : page.theme.error
                }
                ScrollView {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.min(110, folderList.implicitHeight + 8)
                    clip: true
                    contentWidth: availableWidth
                    Text {
                        id: folderList
                        width: parent.width
                        text: cleanup.paths.join("\n")
                        textFormat: Text.PlainText
                        color: page.theme.text
                        font.pixelSize: 12
                        wrapMode: Text.WrapAnywhere
                    }
                }
                Rectangle {
                    objectName: "resultsCleanupInlineError"
                    Layout.fillWidth: true
                    visible: !!cleanup.inlineError
                    implicitHeight: cleanupErrLabel.implicitHeight + 14
                    radius: page.theme.radiusMd
                    color: page.theme.warningFill
                    Label {
                        id: cleanupErrLabel
                        anchors.fill: parent
                        anchors.margins: 7
                        text: cleanup.inlineError
                        color: page.theme.warningInk
                        font.pixelSize: 12
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                    }
                }
                UiCheckBox {
                    id: acknowledge
                    theme: page.theme
                    text: qsTr("我确认永久删除上述目录")
                    visible: !cleanup.cacheOnly && (!cleanup.inlineError || cleanup.clearablePaths.length > 0)
                }
                RowLayout {
                    Layout.fillWidth: true
                    Item { Layout.fillWidth: true }
                    Action { text: qsTr("取消"); onClicked: cleanup.close() }
                    Action {
                        objectName: "resultsCleanupSkipBlocked"
                        visible: !!cleanup.inlineError && cleanup.clearablePaths.length > 0
                        destructive: !cleanup.cacheOnly
                        primary: cleanup.cacheOnly
                        enabled: !page.busy && (cleanup.cacheOnly || acknowledge.checked)
                        text: cleanup.cacheOnly
                            ? qsTr("仅清理其余 %1 项").arg(cleanup.clearablePaths.length)
                            : qsTr("跳过占用项，删除其余 %1 项").arg(cleanup.clearablePaths.length)
                        onClicked: {
                            const targets = cleanup.clearablePaths.slice()
                            if (page.history.clear(targets, cleanup.cacheOnly)) {
                                page.checked = page.checked.filter(id => targets.indexOf(id) < 0)
                                cleanup.close()
                            } else {
                                const recheck = page.history.preflightClear(targets, cleanup.cacheOnly)
                                cleanup.inlineError = recheck.error || qsTr("无法开始清理，请稍后重试。")
                            }
                        }
                    }
                    Action {
                        objectName: "resultsCleanupConfirm"
                        visible: !cleanup.inlineError || cleanup.clearablePaths.length === 0
                        text: cleanup.cacheOnly ? qsTr("清除缓存") : qsTr("永久删除")
                        primary: cleanup.cacheOnly
                        destructive: !cleanup.cacheOnly
                        enabled: !page.busy && !cleanup.inlineError && (cleanup.cacheOnly || acknowledge.checked)
                        onClicked: {
                            const targets = cleanup.paths.slice()
                            if (page.history.clear(targets, cleanup.cacheOnly)) {
                                page.checked = page.checked.filter(id => targets.indexOf(id) < 0)
                                cleanup.close()
                            } else {
                                const recheck = page.history.preflightClear(targets, cleanup.cacheOnly)
                                cleanup.inlineError = recheck.error || qsTr("无法开始清理，请稍后重试。")
                                cleanup.clearablePaths = recheck.clearable || []
                            }
                        }
                    }
                }
            }
        }
    }

    Loader {
        id: registerFolderLoader
        objectName: "resultsRegisterFolderLoader"
        active: false
        sourceComponent: registerFolderComponent
        onLoaded: if (item) item.open()
    }
    Component {
        id: registerFolderComponent
        FolderDialog {
            id: registerFolderDialog
            objectName: "resultsRegisterFolderDialog"
            currentFolder: page.controller.jobFolderUrl
            title: qsTr("登记已有工程目录")
            onAccepted: { const d = selectedFolder; Qt.callLater(() => page.controller.registerJobFolder(d)) }
        }
    }
}
