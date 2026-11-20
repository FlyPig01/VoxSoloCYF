import QtQuick
import QtQuick.Layouts
import "../theme" as T

ColumnLayout {
    id: metric
    property string label: ""
    property string value: "—"
    property string unit: ""
    spacing: T.Theme.spaceTight
    Text { text: metric.label; color: T.Theme.secondary; font.pixelSize: T.Theme.fontLabel; wrapMode: Text.Wrap; Layout.fillWidth: true }
    Row {
        spacing: T.Theme.spaceTight
        Text { text: metric.value; color: T.Theme.text; font.pixelSize: T.Theme.fontPageTitle - 5; font.family: "Consolas" }
        Text { text: metric.unit; color: T.Theme.secondary; font.pixelSize: T.Theme.fontCaption; anchors.bottom: parent.bottom; anchors.bottomMargin: 3 }
    }
}
