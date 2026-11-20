import QtQuick
import QtQuick.Controls
import "../theme" as T

Button {
    id: control
    property string tone: "normal"
    property bool compact: false
    implicitHeight: compact ? 34 : 42
    implicitWidth: Math.max(90, label.implicitWidth + 34)
    hoverEnabled: true
    font.family: T.Theme.fontFamily
    font.pixelSize: 13
    font.weight: Font.DemiBold
    contentItem: Text {
        id: label
        text: control.text
        font: control.font
        color: !control.enabled ? T.Theme.muted : control.tone === "primary" ? "#FFFFFF" : control.tone === "danger" ? T.Theme.danger : control.tone === "subtle" ? T.Theme.accent : T.Theme.text
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }
    background: Rectangle {
        radius: 8
        color: !control.enabled ? "#EEF1F0" : control.tone === "primary" ? (control.down || control.hovered ? T.Theme.accentHover : T.Theme.accent) : control.tone === "danger" ? T.Theme.dangerTint : control.tone === "subtle" ? (control.hovered ? T.Theme.accentTint : "transparent") : control.down || control.hovered ? "#F1F5F3" : T.Theme.surface
        border.width: control.tone === "primary" || control.tone === "subtle" ? 0 : 1
        border.color: control.activeFocus ? T.Theme.accent : control.tone === "danger" ? "#EDD3CB" : T.Theme.strongBorder
        Behavior on color { ColorAnimation { duration: 100 } }
    }
}
