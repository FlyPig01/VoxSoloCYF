import QtQuick
import QtQuick.Controls
import "../theme" as T

Button {
    id: control
    implicitHeight: 32
    implicitWidth: Math.max(48, label.implicitWidth + 20)
    hoverEnabled: true
    padding: 0
    font.family: T.Theme.fontFamily
    font.pixelSize: T.Theme.fontBody
    font.weight: Font.DemiBold

    contentItem: Text {
        id: label
        text: control.text
        color: !control.enabled ? T.Theme.muted
            : control.hovered || control.visualFocus ? T.Theme.accentHover : T.Theme.accent
        font: control.font
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }

    background: Rectangle {
        radius: 7
        color: control.enabled && (control.hovered || control.visualFocus)
            ? T.Theme.accentTint : "transparent"
        border.width: control.visualFocus ? 2 : 0
        border.color: T.Theme.accent
    }
}
