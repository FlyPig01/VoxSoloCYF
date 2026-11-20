import QtQuick
import QtQuick.Layouts
import "../theme" as T

ColumnLayout {
    id: metric
    property string label: ""
    property string value: "—"
    property string unit: ""
    spacing: 5
    Text { text: metric.label; color: T.Theme.secondary; font.pixelSize: 11 }
    Row {
        spacing: 5
        Text { text: metric.value; color: T.Theme.text; font.pixelSize: 21; font.family: "Consolas" }
        Text { text: metric.unit; color: T.Theme.secondary; font.pixelSize: 10; anchors.bottom: parent.bottom; anchors.bottomMargin: 3 }
    }
}
