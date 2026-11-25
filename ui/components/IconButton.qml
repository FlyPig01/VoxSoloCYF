import QtQuick
import QtQuick.Controls
import "../theme" as T

Button {
    id: control
    property string glyph: "settings"
    property string tone: "normal"
    property string hint: ""
    implicitWidth: 32
    implicitHeight: 32
    padding: 0
    hoverEnabled: true
    Accessible.name: hint
    ToolTip.visible: hovered && hint.length > 0
    ToolTip.text: hint
    ToolTip.delay: 500

    readonly property color ink: !enabled ? T.Theme.muted
        : tone === "danger" && hovered ? T.Theme.danger
        : hovered || visualFocus ? T.Theme.text : T.Theme.secondary

    contentItem: Glyph {
        name: control.glyph
        stroke: control.ink
        width: 16
        height: 16
        anchors.centerIn: parent
    }

    background: Rectangle {
        radius: 7
        color: !control.enabled ? "transparent"
            : control.tone === "danger" && control.hovered ? T.Theme.dangerTint
            : control.hovered || control.visualFocus ? "#F1F5F3" : "transparent"
        border.width: control.visualFocus ? 2 : 0
        border.color: T.Theme.accent
    }
}
