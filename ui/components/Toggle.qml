import QtQuick
import QtQuick.Controls
import "../theme" as T

Switch {
    id: control
    implicitWidth: 45
    implicitHeight: 26
    padding: 0
    indicator: Rectangle {
        width: 44; height: 24; radius: 12
        anchors.verticalCenter: parent.verticalCenter
        color: control.checked ? T.Theme.accent : "#DEE6E2"
        opacity: control.enabled ? 1 : 0.5
        Rectangle { x: control.checked ? 23 : 3; y: 3; width: 18; height: 18; radius: 9; color: "white"; Behavior on x { NumberAnimation { duration: 100 } } }
    }
}
