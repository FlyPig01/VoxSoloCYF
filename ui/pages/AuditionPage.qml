import QtQuick
import QtQuick.Layouts
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "auditionPage"
    required property var vm
    readonly property bool idle: ["idle", "error"].indexOf(vm.state) >= 0
    readonly property bool recording: vm.state === "recording"
    readonly property bool canRecord: vm.canRecord !== undefined ? vm.canRecord : (vm.connected && idle && vm.inputDevice >= 0)
    readonly property bool canPlay: vm.hasPreview && idle && (vm.connected || vm.previewMode) && vm.outputDevice >= 0

    ColumnLayout {
        anchors.fill: parent; spacing: 24
        PageHeader {
            Layout.fillWidth: true; title: "试听"; subtitle: "用同一句话，对比原声与变声。"
            StudioButton {
                text: "保存录音"
                enabled: page.vm.hasPreview && page.idle && page.vm.connected
                onClicked: page.vm.savePreview()
            }
        }
        Panel {
            Layout.fillWidth: true; implicitHeight: 216
            ColumnLayout {
                anchors.fill: parent; anchors.margins: 26; spacing: 17
                Text { text: "录一句话"; color: T.Theme.text; font.pixelSize: 17; font.weight: Font.DemiBold }
                Text { text: "准备就绪后录制最多 5 秒。请像平时聊天一样自然说话。"; color: T.Theme.secondary; font.pixelSize: 12; wrapMode: Text.Wrap; Layout.fillWidth: true }
                Item { Layout.fillHeight: true }
                RowLayout {
                    StudioButton {
                        text: page.recording ? "正在录音…" : page.vm.hasPreview ? "重新录制" : "开始录音"
                        tone: "primary"
                        enabled: page.canRecord || page.vm.previewMode
                        onClicked: page.vm.recordPreview()
                    }
                    Text { text: page.vm.state === "loading" ? "正在准备声音…" : page.recording ? "请开始说话" : ""; color: T.Theme.accent; font.pixelSize: 12; Layout.leftMargin: 5 }
                    Item { Layout.fillWidth: true }
                    Text { text: "音高 " + (page.vm.pitch > 0 ? "+" : "") + page.vm.pitch + " 半音"; color: T.Theme.muted; font.pixelSize: 11 }
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true; spacing: 18
            Repeater {
                model: [{name:"原始声音",letter:"A",kind:"original",note:"麦克风录下的声音"},
                        {name:"变声结果",letter:"B",kind:"converted",note:"使用当前音色转换"}]
                delegate: Panel {
                    required property var modelData
                    Layout.fillWidth: true; implicitHeight: 190
                    ColumnLayout {
                        anchors.fill: parent; anchors.margins: 24; spacing: 11
                        RowLayout {
                            Text { text: modelData.letter; color: T.Theme.muted; font.family: "Consolas"; font.pixelSize: 14 }
                            Text { text: modelData.name; color: T.Theme.text; font.pixelSize: 15; font.weight: Font.DemiBold }
                            Item { Layout.fillWidth: true }
                        }
                        Text { text: page.vm.hasPreview ? modelData.note : "录制后即可播放"; color: T.Theme.secondary; font.pixelSize: 11 }
                        Item { Layout.fillHeight: true }
                        StudioButton { text: "播放"; implicitWidth: 95; enabled: page.canPlay; onClicked: page.vm.playPreview(modelData.kind) }
                    }
                }
            }
        }
        Text { text: "录音默认保留在内存中，重新录制或退出后清空；主动点击“保存录音”才会写入文件。"; color: T.Theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap; Layout.fillWidth: true }
        Item { Layout.fillHeight: true }
    }
}
