import QtQuick
import QtQuick.Layouts
import "../theme" as T

Item {
    id: state
    property string title: "暂无内容"
    property string description: ""
    property string symbol: "—"
    implicitHeight: 170
    ColumnLayout {
        anchors.centerIn: parent
        width: Math.min(parent.width - 32, 460)
        spacing: 12
        Rectangle {
            Layout.alignment: Qt.AlignHCenter
            width: 40; height: 40; radius: 11; color: T.Theme.subtle
            Text { anchors.centerIn: parent; text: state.symbol; color: T.Theme.muted; font.pixelSize: 20 }
        }
        Text { text: state.title; color: T.Theme.secondary; font.pixelSize: 13; Layout.alignment: Qt.AlignHCenter }
        Text { text: state.description; color: T.Theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true; visible: text.length > 0 }
    }
}
