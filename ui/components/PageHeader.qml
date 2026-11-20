import QtQuick
import QtQuick.Layouts
import "../theme" as T

Item {
    id: header
    property string title: ""
    property string subtitle: ""
    default property alias actions: actionRow.data
    implicitHeight: subtitle.length ? 66 : 42
    RowLayout {
        anchors.fill: parent
        spacing: 16
        ColumnLayout {
            spacing: 8
            Text { text: header.title; color: T.Theme.text; font.family: T.Theme.fontFamily; font.pixelSize: 26; font.weight: Font.DemiBold }
            Text { visible: header.subtitle.length > 0; text: header.subtitle; color: T.Theme.secondary; font.family: T.Theme.fontFamily; font.pixelSize: 12 }
        }
        Item { Layout.fillWidth: true }
        RowLayout { id: actionRow; spacing: 8 }
    }
}
