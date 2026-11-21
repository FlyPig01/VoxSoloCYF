import QtQuick
import QtQuick.Layouts
import "../theme" as T

Rectangle {
    id: notice
    property string text: ""
    property string tone: "neutral"
    property string actionText: ""
    signal activated()
    visible: text.length > 0
    implicitHeight: visible ? Math.max(52, message.implicitHeight + 28) : 0
    color: tone === "error" ? T.Theme.dangerTint : tone === "warning" ? T.Theme.warningTint : T.Theme.accentTint
    radius: T.Theme.radiusSmall
    RowLayout {
        anchors.fill: parent
        anchors.margins: 14
        spacing: T.Theme.spaceSmall
        Text { id: message; text: notice.text; textFormat: Text.PlainText; color: notice.tone === "error" ? T.Theme.danger : notice.tone === "warning" ? T.Theme.warning : T.Theme.accent; wrapMode: Text.Wrap; font.pixelSize: T.Theme.fontBody; Layout.fillWidth: true }
        StudioButton { visible: notice.actionText.length > 0; text: notice.actionText; compact: true; tone: "subtle"; onClicked: notice.activated() }
    }
}
