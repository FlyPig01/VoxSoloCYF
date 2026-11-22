pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "voicesPage"
    required property var vm
    readonly property bool canImport: vm.capabilities !== undefined && vm.capabilities.voice_import === true

    ColumnLayout {
        anchors.fill: parent
        spacing: 18
        PageHeader {
            Layout.fillWidth: true
            title: qsTr("音色库")
            subtitle: qsTr("选择实时音色，或导入参考录音供音频变声使用。")
            StudioButton {
                objectName: "importVoice"
                visible: page.canImport
                enabled: page.vm.canSelectVoice
                text: page.vm.busyOperation === "import_voice" ? qsTr("正在导入…") : qsTr("导入参考录音")
                iconName: "download"
                onClicked: page.vm.importVoice()
            }
        }

        Text {
            Layout.fillWidth: true
            visible: page.vm.voices.length > 1 && page.vm.busyOperation === "start"
            text: qsTr("停止变声后可以切换音色。")
            color: T.Theme.muted
            font.pixelSize: T.Theme.fontBody
            wrapMode: Text.Wrap
        }

        ScrollView {
            id: voiceScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: voiceScroll.availableWidth
                spacing: 12
                Repeater {
                    model: page.vm.voices
                    delegate: Panel {
                        id: voiceCard
                        required property var modelData
                        readonly property bool selected: page.vm.voiceId === modelData.id
                        Layout.fillWidth: true
                        implicitHeight: voiceRow.implicitHeight + 36
                        border.color: selected ? T.Theme.accent : T.Theme.border
                        RowLayout {
                            id: voiceRow
                            anchors.fill: parent
                            anchors.margins: 18
                            spacing: 14
                            Rectangle {
                                Layout.preferredWidth: 48
                                Layout.preferredHeight: 48
                                radius: T.Theme.radiusSmall
                                color: T.Theme.accentTint
                                Glyph { anchors.centerIn: parent; name: "wave"; stroke: T.Theme.accent; width: 25; height: 25 }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4
                                Text {
                                    Layout.fillWidth: true
                                    text: voiceCard.modelData.name
                                    textFormat: Text.PlainText
                                    color: T.Theme.text
                                    font.pixelSize: T.Theme.fontSection
                                    font.weight: Font.DemiBold
                                    wrapMode: Text.Wrap
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: voiceCard.modelData.description || ""
                                    visible: text !== ""
                                    textFormat: Text.PlainText
                                    color: T.Theme.secondary
                                    font.pixelSize: T.Theme.fontLabel
                                    wrapMode: Text.Wrap
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: [voiceCard.modelData.source, voiceCard.modelData.license].filter(Boolean).join(" · ")
                                    visible: text !== ""
                                    textFormat: Text.PlainText
                                    color: T.Theme.muted
                                    font.pixelSize: T.Theme.fontCaption
                                    wrapMode: Text.Wrap
                                }
                            }
                            Text {
                                visible: !voiceCard.modelData.live && voiceCard.modelData.file
                                text: qsTr("适用于音频变声")
                                color: T.Theme.secondary
                                font.pixelSize: T.Theme.fontLabel
                            }
                            Text {
                                visible: voiceCard.selected
                                text: qsTr("当前音色")
                                color: T.Theme.accent
                                font.pixelSize: T.Theme.fontLabel
                                font.weight: Font.DemiBold
                            }
                            StudioButton {
                                objectName: "voiceSelect-" + voiceCard.modelData.id
                                visible: voiceCard.modelData.live && !voiceCard.selected
                                enabled: page.vm.canSelectVoice
                                compact: true
                                text: qsTr("使用")
                                Accessible.name: qsTr("使用 %1").arg(voiceCard.modelData.name)
                                onClicked: page.vm.setVoice(voiceCard.modelData.id)
                            }
                        }
                    }
                }
                EmptyState {
                    visible: page.vm.voices.length === 0
                    Layout.fillWidth: true
                    title: qsTr("暂无可用音色")
                }
            }
        }
    }
}
