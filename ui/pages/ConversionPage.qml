import QtQuick
import QtQuick.Layouts
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "conversionPage"
    required property var vm
    readonly property bool available: vm.capabilities !== undefined && vm.capabilities.file_conversion === true

    ColumnLayout {
        anchors.fill: parent
        spacing: 16
        PageHeader {
            Layout.fillWidth: true
            title: "音频变声"
            subtitle: "把已有音频换成其他音色，再导出新文件。"
        }
        StatusNotice {
            Layout.fillWidth: true
            text: page.available ? "" : "音频变声功能尚未开放。这里处理已录好的音频，不会启用麦克风。"
            tone: "neutral"
        }
        Panel {
            Layout.fillWidth: true
            implicitHeight: page.available ? 158 : 126
            RowLayout {
                anchors.fill: parent
                anchors.margins: 20
                spacing: 13
                Repeater {
                    model: [
                        {icon:"fileAudio", title:"选择音频", note:"导入已有录音"},
                        {icon:"wave", title:"选择音色", note:"当前音色或其他音色"},
                        {icon:"download", title:"导出结果", note:"另存为新音频文件"}
                    ]
                    delegate: RowLayout {
                        required property int index
                        required property var modelData
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        spacing: 11
                        Glyph { name: modelData.icon; stroke: T.Theme.accent; width: 23; height: 23 }
                        ColumnLayout {
                            spacing: 4
                            Text { text: modelData.title; color: T.Theme.text; font.pixelSize: 13; font.weight: Font.DemiBold }
                            Text { text: modelData.note; color: T.Theme.secondary; font.pixelSize: 10; wrapMode: Text.Wrap; Layout.fillWidth: true }
                        }
                        Rectangle { visible: index < 2; Layout.preferredWidth: 1; Layout.fillHeight: true; color: T.Theme.border }
                    }
                }
            }
        }
        Panel {
            visible: page.available
            Layout.fillWidth: true
            implicitHeight: 156
            ColumnLayout {
                anchors.fill: parent; anchors.margins: 20; spacing: 14
                RowLayout {
                    StudioButton { text: "选择音频"; iconName: "fileAudio"; enabled: page.available; onClicked: { if (page.vm.selectConversionFile !== undefined) page.vm.selectConversionFile(); } }
                    Text { text: "尚未选择文件"; color: T.Theme.secondary; font.pixelSize: 11; Layout.fillWidth: true; elide: Text.ElideMiddle }
                }
                RowLayout {
                    Text { text: "音色　" + (page.vm.voiceName !== undefined ? page.vm.voiceName : "p231 · 女声"); color: T.Theme.secondary; font.pixelSize: 11 }
                    Item { Layout.fillWidth: true }
                    StudioButton { text: "开始变声"; iconName: "play"; tone: "primary"; enabled: page.available }
                }
            }
        }
        Panel {
            Layout.fillWidth: true
            implicitHeight: 172
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 16
                spacing: 4
                RowLayout {
                    Glyph { name: "fileAudio"; stroke: T.Theme.secondary; width: 17; height: 17 }
                    Text { text: "变声记录"; color: T.Theme.text; font.pixelSize: 13; font.weight: Font.DemiBold }
                    Item { Layout.fillWidth: true }
                }
                EmptyState {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    title: "暂无音频"
                    description: page.available ? "选择音频后，进度与导出结果会显示在这里。" : "选择音频后，可查看转换进度并导出结果。"
                    symbol: "—"
                }
            }
        }
    }
}
