import QtQuick
import QtQuick.Layouts
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "voicesPage"
    required property var vm
    signal navigate(int destination)
    readonly property bool canImport: vm.capabilities !== undefined && vm.capabilities.voice_import === true

    ColumnLayout {
        anchors.fill: parent; spacing: 24
        PageHeader { Layout.fillWidth: true; title: qsTr("音色库"); subtitle: qsTr("管理已安装的音色。") }
        RowLayout {
            Text { text: qsTr("已安装"); color: T.Theme.text; font.pixelSize: T.Theme.fontBody; font.weight: Font.DemiBold }
            Text { text: qsTr("%1 个音色").arg(1); color: T.Theme.muted; font.pixelSize: T.Theme.fontLabel }
            Item { Layout.fillWidth: true }
        }
        Panel {
            Layout.fillWidth: true; implicitHeight: 156
            RowLayout {
                anchors.fill: parent; anchors.margins: 25; spacing: 21
                Rectangle {
                    width: 68; height: 68; radius: 18; color: T.Theme.accentTint
                    Glyph { anchors.centerIn: parent; name: "wave"; stroke: T.Theme.accent; width: 35; height: 35; lineWidth: 2.2 }
                }
                ColumnLayout {
                    spacing: 9
                    RowLayout {
                        Text { text: page.vm.voiceName !== undefined ? page.vm.voiceName : qsTr("p231 · 女声"); color: T.Theme.text; font.pixelSize: 19; font.weight: Font.DemiBold; elide: Text.ElideRight; Layout.fillWidth: true }
                        Glyph { name: "check"; stroke: T.Theme.accent; width: 16; height: 16 }
                        Text { text: qsTr("正在使用"); color: T.Theme.accent; font.pixelSize: T.Theme.fontLabel; font.weight: Font.DemiBold }
                    }
                    Text { text: page.vm.voiceDescription !== undefined ? page.vm.voiceDescription : qsTr("VCTK p231 · 可调整音高"); color: T.Theme.secondary; font.pixelSize: T.Theme.fontLabel; wrapMode: Text.Wrap; Layout.fillWidth: true }
                    Text { text: qsTr("模型：Nekochu p231 · Apache-2.0") + "\n" + qsTr("语料：CSTR VCTK 0.92 · CC BY 4.0"); color: T.Theme.muted; font.pixelSize: 10; wrapMode: Text.Wrap; Layout.fillWidth: true }
                }
                Item { Layout.fillWidth: true }
                StudioButton { text: qsTr("试听"); iconName: "headphones"; tone: "subtle"; onClicked: page.navigate(2) }
            }
        }
        Panel {
            Layout.fillWidth: true; implicitHeight: 175
            ColumnLayout {
                anchors.fill: parent; anchors.margins: 23; spacing: 12
                RowLayout {
                    Text { text: qsTr("导入其他音色"); color: T.Theme.text; font.pixelSize: T.Theme.fontBody; font.weight: Font.DemiBold }
                    Item { Layout.fillWidth: true }
                    StudioButton { text: qsTr("导入音色"); iconName: "download"; enabled: page.canImport; onClicked: { if (page.vm.importVoice !== undefined) page.vm.importVoice(); } }
                }
                Text { text: qsTr("需要受支持的 RVC 音色权重（.pth），以及匹配的检索索引（.index，如该音色提供）。"); color: T.Theme.secondary; font.pixelSize: T.Theme.fontBody; Layout.fillWidth: true; wrapMode: Text.Wrap }
                Text { text: page.canImport ? qsTr("请选择来源明确、你有权使用的音色文件。") : qsTr("音色导入尚未开放。当前可使用随软件附带的音色。"); color: T.Theme.muted; font.pixelSize: T.Theme.fontLabel; Layout.fillWidth: true; wrapMode: Text.Wrap }
            }
        }
        Item { Layout.fillHeight: true }
    }
}
