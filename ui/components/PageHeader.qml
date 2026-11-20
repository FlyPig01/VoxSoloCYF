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
        spacing: T.Theme.spaceMedium
        ColumnLayout {
            spacing: T.Theme.spaceTight
            Text { text: header.title; color: T.Theme.text; font.family: T.Theme.fontFamily; font.pixelSize: T.Theme.fontPageTitle; font.weight: Font.DemiBold; wrapMode: Text.Wrap; Layout.fillWidth: true }
            Text { visible: header.subtitle.length > 0; text: header.subtitle; color: T.Theme.secondary; font.family: T.Theme.fontFamily; font.pixelSize: T.Theme.fontBody; wrapMode: Text.Wrap; Layout.fillWidth: true }
        }
        Item { Layout.fillWidth: true }
        RowLayout { id: actionRow; spacing: T.Theme.spaceTight }
    }
}
