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
        anchors.fill: parent; spacing: 22
        PageHeader { Layout.fillWidth: true; title: "文件转换"; subtitle: "将已有录音转换成其他音色。" }
        StatusNotice { Layout.fillWidth: true; text: page.available ? "" : "文件转换尚未开放。你可以先在“试听”中录制并对比一段声音。" }
        Panel {
            Layout.fillWidth: true; implicitHeight: 231
            ColumnLayout {
                anchors.fill: parent; anchors.margins: 24; spacing: 20
                RowLayout {
                    ColumnLayout { spacing: 7; Text { text: "音频文件"; color: T.Theme.text; font.pixelSize: 13; font.weight: Font.DemiBold } Text { text: "尚未选择文件"; color: T.Theme.muted; font.pixelSize: 11 } }
                    Item { Layout.fillWidth: true }
                    StudioButton { text: "选择文件"; enabled: page.available; onClicked: { if (page.vm.selectConversionFile !== undefined) page.vm.selectConversionFile(); } }
                }
                Rectangle { Layout.fillWidth: true; height: 1; color: T.Theme.border }
                RowLayout {
                    Layout.fillWidth: true
                    ColumnLayout { spacing: 7; Text { text: "使用音色"; color: T.Theme.secondary; font.pixelSize: 11 } Text { text: page.vm.voiceName !== undefined ? page.vm.voiceName : "p231 · 女声"; color: T.Theme.text; font.pixelSize: 13 } }
                    Item { Layout.fillWidth: true }
                    ColumnLayout { spacing: 7; Text { text: "保存位置"; color: T.Theme.secondary; font.pixelSize: 11 } Text { text: "转换时选择"; color: T.Theme.muted; font.pixelSize: 13 } }
                    Item { Layout.fillWidth: true }
                    StudioButton { text: "开始转换"; enabled: false }
                }
            }
        }
        Panel {
            Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 180
            Text { anchors.left: parent.left; anchors.top: parent.top; anchors.margins: 23; text: "转换任务"; color: T.Theme.text; font.pixelSize: 13; font.weight: Font.DemiBold }
            EmptyState { anchors.centerIn: parent; width: parent.width; title: "暂无转换任务"; description: "开始转换后，可在这里查看进度和结果。"; symbol: "↗" }
        }
    }
}
