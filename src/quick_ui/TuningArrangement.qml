import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "core"

ScrollView {
    id: panel
    required property QtObject controller
    required property QtObject theme
    required property var rows
    readonly property QtObject phrases: controller.phrases
    readonly property var cards: controller.styles.filter(c => c.id !== "none").concat(controller.studioStyles)
    readonly property var sources: [t("紧贴当前原唱"), t("套用风格卡片"), t("原唱 + 风格染色")]
    property int mode: 0
    property var amounts: ({})
    function syncSettings() {
        const settings = phrases.settings
        mode = Math.max(0, ["reference", "style", "blend"].indexOf(settings.source))
        amounts = settings
    }
    Component.onCompleted: syncSettings()
    Connections {
        target: panel.phrases
        function onChanged() { panel.syncSettings() }
    }
    signal exportRequested()
    signal openRequested()
    signal referenceRequested()
    function t(value) { return controller.text(value) }
    function apply(scope, key, cardId) {
        phrases.apply(scope, {source: key, card: cardId, strength: strength.value, pitch: pitch.value,
                              dynamics: dynamics.value, adherence: adherence.value, transition: transition.value})
    }
    clip: true
    contentWidth: availableWidth
    component Button: UiButton { theme: panel.theme }
    component Title: Label { font.weight: Font.DemiBold; font.pixelSize: 15; color: panel.theme.text }
    component Amount: UiSlider {
        theme: panel.theme
        Layout.fillWidth: true
        required property string key
        value: panel.amounts[key] ?? (key === "transition" ? 100 : key === "strength" ? .65 : 1)
        onMoved: panel.amounts = Object.assign({}, panel.amounts, {[key]:value})
        compact: true
        from: 0; to: 1; stepSize: .01
        valueText: Math.round(value * 100) + "%"
    }
    component Base: UiComboBox {
        required property bool backing
        theme: panel.theme
        Layout.fillWidth: true
        fieldLabel: backing ? panel.t("伴唱底色") : panel.t("主唱底色")
        textRole: "label"; valueRole: "id"
        model: [{id: "none", label: panel.sources[0]}, {id: "soft", label: panel.t("轻柔伴唱减参")}].concat(panel.cards)
        readonly property string voice: backing ? "backing" : "lead"
        enabled: !!panel.phrases.defaults[voice]
        currentIndex: Math.max(0, model.findIndex(row => row.id === panel.phrases.defaults[voice]))
        onActivated: i => {
            const id = valueAt(i)
            const scope = backing ? "backing" : "lead"
            if (id === "soft")
                panel.phrases.apply(scope, {source:"blend", card:"gentle", strength:.35, pitch:.3,
                                            dynamics:.5, adherence:.75, transition:100})
            else panel.apply(scope, id === "none" ? "reference" : "style", id)
        }
    }
    ColumnLayout {
        width: panel.availableWidth
        spacing: 10
        ColumnLayout {
            Layout.fillWidth: true
            Layout.margins: 16
            spacing: 10
            RowLayout {
                Layout.fillWidth: true
                Title { text: panel.t("主唱底色"); Layout.fillWidth: true; Layout.preferredWidth: 1 }
                Title { text: panel.t("伴唱底色"); Layout.fillWidth: true; Layout.preferredWidth: 1 }
            }
            RowLayout {
                Layout.fillWidth: true
                Base { backing: false }
                Base { backing: true }
            }
            UiDivider { theme: panel.theme; Layout.fillWidth: true }
            Title { text: panel.t("选中乐句") + " · " + panel.rows.filter(p => p.selected).length }
            UiSegmentedControl {
                objectName: "phraseSource"
                theme: panel.theme
                labels: panel.sources
                currentIndex: panel.mode
                onActivated: i => panel.mode = i
            }
            RowLayout {
                Layout.fillWidth: true
                UiComboBox {
                    id: card
                    theme: panel.theme
                    Layout.fillWidth: true
                    fieldLabel: panel.t("风格卡片")
                    textRole: "label"; valueRole: "id"
                    model: panel.cards
                    currentIndex: Math.max(0, model.findIndex(row => row.id === panel.phrases.settings.card))
                    visible: panel.mode !== 0
                }
                Button {
                    visible: panel.mode !== 1
                    text: panel.controller.studioReference ? panel.t("更换参考原唱") : panel.t("选择参考原唱")
                    onClicked: panel.referenceRequested()
                }
                Button { text: panel.t("管理风格卡片库"); onClicked: panel.controller.studio.setTuningTab(1) }
            }
            Amount { id: adherence; key: "adherence"; visible: panel.mode !== 1; fieldLabel: panel.t("原唱贴合度") }
            Amount { id: strength; key: "strength"; enabled: panel.mode !== 0; fieldLabel: panel.t("风格强度") }
            Amount { id: pitch; key: "pitch"; fieldLabel: panel.t("音高表现力") }
            Amount { id: dynamics; key: "dynamics"; fieldLabel: panel.t("唱腔动态") }
            Amount {
                id: transition; key: "transition"
                fieldLabel: panel.t("句间过渡")
                to: 500; stepSize: 10
                valueText: Math.round(value) + " ms"
            }
            Flow {
                Layout.fillWidth: true
                spacing: 6
                Button {
                    objectName: "applyPhraseStyle"
                    primary: true
                    text: panel.t("应用到选中乐句")
                    enabled: panel.rows.length > 0 && !panel.controller.view.busy
                    onClicked: panel.apply("selected", ["reference", "style", "blend"][panel.mode], card.currentValue || "none")
                }
                Button { text: panel.t("复制配置到其他乐句"); onClicked: panel.phrases.apply("copy", {}) }
                Button { visible: panel.phrases.canPaste; text: panel.t("粘贴配置"); onClicked: panel.phrases.apply("paste", {}) }
                Button { text: panel.t("从选中乐句蒸馏新风格卡"); enabled: !!panel.rows.length; onClicked: panel.phrases.distill() }
            }
            NegotiationReceiptCard { theme: panel.theme; Layout.fillWidth: true; receipt: panel.controller.view.negotiationReceipt || ({}) }
            RowLayout {
                Button { text: panel.t("导出新工程…"); primary: true; onClicked: panel.exportRequested() }
                Button { text: panel.t("在外部编辑器打开"); onClicked: panel.openRequested() }
            }
        }
    }
}
