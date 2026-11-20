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
        anchors.fill: parent; spacing: 22
        PageHeader { Layout.fillWidth: true; title: "训练"; subtitle: "使用目标声音的录音，制作自己的音色。" }
        StatusNotice { Layout.fillWidth: true; text: page.available ? "" : "训练功能尚未开放。当前使用现成音色变声，不需要先训练。" }
        Panel {
            Layout.fillWidth: true; implicitHeight: 167
            ColumnLayout {
                anchors.fill: parent; anchors.margins: 24; spacing: 13
                RowLayout {
                    Text { text: "数据集"; color: T.Theme.text; font.pixelSize: 15; font.weight: Font.DemiBold }
                    Item { Layout.fillWidth: true }
                    StudioButton { text: "选择录音目录"; enabled: page.available; onClicked: { if (page.vm.selectTrainingDataset !== undefined) page.vm.selectTrainingDataset(); } }
                }
                Text { text: "尚未添加训练录音"; color: T.Theme.secondary; font.pixelSize: 12 }
                Text { text: "准备单人、清晰、少噪声的目标声音录音，并保留原始文件。"; color: T.Theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap; Layout.fillWidth: true }
            }
        }
        Panel {
            Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 190
            RowLayout {
                anchors.top: parent.top; anchors.left: parent.left; anchors.right: parent.right; anchors.margins: 23
                Text { text: "训练任务"; color: T.Theme.text; font.pixelSize: 13; font.weight: Font.DemiBold }
                Item { Layout.fillWidth: true }
                StudioButton { text: "导出模型"; compact: true; enabled: false }
            }
            EmptyState { anchors.centerIn: parent; width: parent.width; title: "暂无训练任务"; description: "功能开放后，这里将显示训练进度和可导出的音色。"; symbol: "＋" }
        }
        Text { text: "训练会占用显卡资源，需要与实时变声和游戏分时使用。"; color: T.Theme.muted; font.pixelSize: 11 }
    }
}
