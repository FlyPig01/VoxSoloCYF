import QtQuick
import QtQuick.Layouts
import "../theme" as T

Item {
    id: state
    property string title: qsTr("暂无内容")
    property string description: ""
    property string symbol: "—"
    implicitHeight: 170
    ColumnLayout {
        anchors.centerIn: parent
        width: Math.min(parent.width - 32, 460)
        spacing: T.Theme.spaceSmall
        Rectangle {
            Layout.alignment: Qt.AlignHCenter
            width: 40; height: 40; radius: T.Theme.radiusSmall; color: T.Theme.subtle
            Text { anchors.centerIn: parent; text: state.symbol; color: T.Theme.muted; font.pixelSize: 20 }
        }
        Text { text: state.title; color: T.Theme.secondary; font.pixelSize: T.Theme.fontBody; Layout.alignment: Qt.AlignHCenter; wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true }
        Text { text: state.description; color: T.Theme.muted; font.pixelSize: T.Theme.fontLabel; wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true; visible: text.length > 0 }
    }
}
