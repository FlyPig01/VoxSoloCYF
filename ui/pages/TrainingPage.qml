import QtQuick
import QtQuick.Layouts
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "trainingPage"
    required property var vm
    readonly property bool available: vm.capabilities !== undefined && vm.capabilities.training === true

    ColumnLayout {
        anchors.fill: parent
        spacing: 16
        PageHeader {
            Layout.fillWidth: true
            title: "训练"
            subtitle: "用有授权的录音制作可导入的音色。"
        }
        StatusNotice {
            Layout.fillWidth: true
            text: page.available ? "" : "训练功能尚未开放。当前使用随软件附带的音色，无需先训练。"
            tone: "neutral"
        }
        Panel {
            Layout.fillWidth: true
            implicitHeight: 126
            RowLayout {
                anchors.fill: parent
                anchors.margins: 18
                spacing: 10
                Repeater {
                    model: [
                        {icon:"folder", title:"准备录音", note:"单人、清晰、少噪声"},
                        {icon:"wave", title:"训练音色", note:"选择数据并设置训练"},
                        {icon:"download", title:"导出模型", note:"放入音色库使用"}
                    ]
                    delegate: RowLayout {
                        required property int index
                        required property var modelData
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        spacing: 10
                        Glyph { name: modelData.icon; stroke: T.Theme.accent; width: 22; height: 22 }
                        ColumnLayout {
                            spacing: 4
                            Text { text: modelData.title; color: T.Theme.text; font.pixelSize: 12; font.weight: Font.DemiBold }
                            Text { text: modelData.note; color: T.Theme.secondary; font.pixelSize: 10; wrapMode: Text.Wrap; Layout.fillWidth: true }
                        }
                        Rectangle { visible: index < 2; Layout.preferredWidth: 1; Layout.fillHeight: true; color: T.Theme.border }
                    }
                }
            }
        }
        Panel {
            Layout.fillWidth: true
            implicitHeight: 104
            RowLayout {
                anchors.fill: parent; anchors.margins: 18; spacing: 14
                Glyph { name: "folder"; stroke: T.Theme.accent; width: 28; height: 28 }
                ColumnLayout {
                    spacing: 4
                    Text { text: "训练录音目录"; color: T.Theme.text; font.pixelSize: 13; font.weight: Font.DemiBold }
                    Text { text: "尚未添加训练录音"; color: T.Theme.secondary; font.pixelSize: 11 }
                }
                Item { Layout.fillWidth: true }
                StudioButton {
                    text: "选择目录"; iconName: "folder"
                    enabled: page.available
                    onClicked: { if (page.vm.selectTrainingDataset !== undefined) page.vm.selectTrainingDataset(); }
                }
            }
        }
        Panel {
            Layout.fillWidth: true
            implicitHeight: 174
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 16
                spacing: 4
                RowLayout {
                    Glyph { name: "wave"; stroke: T.Theme.secondary; width: 17; height: 17 }
                    Text { text: "训练任务"; color: T.Theme.text; font.pixelSize: 13; font.weight: Font.DemiBold }
                    Item { Layout.fillWidth: true }
                    StudioButton { text: "导出音色"; iconName: "download"; compact: true; enabled: false }
                }
                EmptyState {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    title: "暂无训练任务"
                    description: page.available ? "添加训练录音后，任务进度和导出结果会显示在这里。" : "准备数据集后，可在这里查看训练进度和导出音色。"
                    symbol: "—"
                }
            }
        }
    }
}
