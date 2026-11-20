import QtQuick
import QtQuick.Controls

Button {
    id: control
    property string tone: "normal"
    property bool compact: false
    implicitHeight: compact ? 34 : 44
    implicitWidth: Math.max(90, label.implicitWidth + 34)
    hoverEnabled: true
    font.family: "Microsoft YaHei UI"
    font.pixelSize: 13
    font.weight: Font.DemiBold
    contentItem: Text {
        id: label
        text: control.text
        font: control.font
        color: !control.enabled ? "#687582" : control.tone === "primary" ? "#102B24" : control.tone === "danger" ? "#FFA594" : "#E2ECEF"
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }
    background: Rectangle {
        radius: 9
        color: !control.enabled ? "#1B2833" : control.tone === "primary" ? (control.down ? "#72C6A8" : control.hovered ? "#B0F0D5" : "#95DFC0") : control.tone === "danger" ? "#352C31" : control.down ? "#30424C" : control.hovered ? "#293B46" : "#22333F"
        border.width: control.tone === "primary" ? 0 : 1
        border.color: control.tone === "danger" ? "#63433E" : "#344651"
        Behavior on color { ColorAnimation { duration: 100 } }
    }
}
