pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts
import "../theme" as T

Item {
    id: meter
    property real level: 0
    property string label: "输入"
    property color activeColor: T.Theme.accent
    implicitHeight: 38
    RowLayout {
        anchors.fill: parent
        spacing: 12
        Text { text: meter.label; color: T.Theme.secondary; font.pixelSize: 11; Layout.preferredWidth: 32 }
        Row {
            Layout.fillWidth: true
            spacing: 3
            Repeater {
                model: 32
                Rectangle {
                    required property int index
                    width: Math.max(2, (parent.width - 31 * 3) / 32)
                    height: 8
                    radius: 2
                    color: index / 32 < meter.level ? (index > 28 ? "#C29C59" : meter.activeColor) : "#E6ECE9"
                    Behavior on color { ColorAnimation { duration: 65 } }
                }
            }
        }
        Text {
            text: meter.level > 0.001 ? Math.round(20 * Math.log(meter.level) / Math.LN10) + " dB" : "−∞ dB"
            color: T.Theme.secondary
            font.family: "Consolas"
            font.pixelSize: 10
            Layout.preferredWidth: 43
            horizontalAlignment: Text.AlignRight
        }
    }
}
