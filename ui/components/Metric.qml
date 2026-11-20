import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: metric
    property string label: ""
    property string value: "—"
    property string unit: ""
    spacing: 5
    Text { text: metric.label; color: "#8AA0AD"; font.pixelSize: 11 }
    Row {
        spacing: 5
        Text { text: metric.value; color: "#DDE9EC"; font.pixelSize: 21; font.family: "Consolas" }
        Text { text: metric.unit; color: "#708A98"; font.pixelSize: 10; anchors.bottom: parent.bottom; anchors.bottomMargin: 3 }
    }
}
