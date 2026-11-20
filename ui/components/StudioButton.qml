import QtQuick
import QtQuick.Controls
import "../theme" as T

Button {
    id: control
    property string tone: "normal"
    property bool compact: false
    property string iconName: ""
    readonly property bool lifted: enabled && (hovered || visualFocus)
    readonly property color foreground: !enabled ? T.Theme.muted : tone === "primary" ? "#FFFFFF" : tone === "danger" ? T.Theme.danger : tone === "subtle" ? T.Theme.accent : T.Theme.text
    implicitHeight: compact ? 34 : 42
    implicitWidth: Math.max(90, label.implicitWidth + 34 + (iconName.length ? 22 : 0))
    hoverEnabled: true
    font.family: T.Theme.fontFamily
    font.pixelSize: T.Theme.fontBody
    font.weight: Font.DemiBold
    contentItem: Item {
        Row {
            anchors.centerIn: parent
            anchors.verticalCenterOffset: control.down ? 1 : control.lifted ? -2 : 0
            spacing: 7
            Behavior on anchors.verticalCenterOffset { NumberAnimation { duration: 125; easing.type: Easing.OutCubic } }

            Glyph {
                visible: control.iconName.length > 0
                name: control.iconName
                stroke: !control.enabled || control.tone === "primary" || control.tone === "danger" ? control.foreground : T.Theme.accent
                width: 17; height: 17
                anchors.verticalCenter: parent.verticalCenter
                scale: control.down ? 0.94 : control.lifted ? 1.12 : 1
                Behavior on scale { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
            }
            Text {
                id: label
                anchors.verticalCenter: parent.verticalCenter
                text: control.text
                font: control.font
                color: control.foreground
            }
        }
    }
    background: Item {
        Rectangle {
            anchors.fill: face
            anchors.topMargin: 2
            anchors.bottomMargin: -2
            radius: face.radius
            color: T.Theme.accent
            opacity: control.lifted && !control.down ? 0.13 : 0
            Behavior on opacity { NumberAnimation { duration: 130 } }
        }
        Rectangle {
            id: face
            anchors.fill: parent
            radius: T.Theme.radiusSmall
            color: !control.enabled ? "#EEF1F0" : control.tone === "primary" ? T.Theme.accent : control.tone === "danger" ? T.Theme.dangerTint : control.tone === "subtle" ? T.Theme.accentTint : T.Theme.surface
            opacity: control.tone === "subtle" && control.enabled && !control.lifted && !control.down ? 0 : 1
            border.width: control.visualFocus ? 2 : control.tone === "primary" || control.tone === "subtle" ? 0 : 1
            border.color: control.visualFocus ? (control.tone === "primary" ? T.Theme.accentBright : T.Theme.accent) : control.tone === "danger" ? "#EDD3CB" : T.Theme.strongBorder
            scale: control.down ? 0.97 : 1
            transform: Translate {
                y: control.down ? 1 : control.lifted ? -2 : 0
                Behavior on y { NumberAnimation { duration: 125; easing.type: Easing.OutCubic } }
            }
            Behavior on scale { NumberAnimation { duration: 125; easing.type: Easing.OutCubic } }
            Behavior on opacity { NumberAnimation { duration: 130 } }
        }
    }
}
