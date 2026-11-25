import QtQuick
import "../theme" as T

Rectangle {
    id: control
    property string text: ""
    property string tone: "accent"
    property bool dot: true
    readonly property color ink: tone === "warning" ? T.Theme.warning
        : tone === "neutral" ? T.Theme.badgeNeutralText : T.Theme.accent
    readonly property color fill: tone === "warning" ? T.Theme.warningTint
        : tone === "neutral" ? T.Theme.badgeNeutralBg : T.Theme.accentTint
    implicitHeight: 19
    implicitWidth: content.implicitWidth + 14
    radius: 9
    color: fill
    Accessible.ignored: true

    Row {
        id: content
        anchors.centerIn: parent
        spacing: 5

        Rectangle {
            visible: control.dot
            width: 5
            height: 5
            radius: 2.5
            anchors.verticalCenter: parent.verticalCenter
            color: control.tone === "warning" ? "#B19558"
                : control.tone === "neutral" ? T.Theme.muted : "#5AA087"
        }

        Text {
            text: control.text
            color: control.ink
            font.family: T.Theme.fontFamily
            font.pixelSize: T.Theme.fontLabel
            anchors.verticalCenter: parent.verticalCenter
        }
    }
}
