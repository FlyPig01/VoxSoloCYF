import QtQuick
import "../theme" as T

Item {
    id: link
    property string text: qsTr("来源")
    property string url: ""
    signal activated()
    implicitWidth: content.implicitWidth
    implicitHeight: 20
    activeFocusOnTab: url.length > 0
    Accessible.role: Accessible.Link
    Accessible.name: qsTr("打开来源")
    Accessible.description: url

    Keys.onReturnPressed: link.activated()
    Keys.onEnterPressed: link.activated()
    Keys.onSpacePressed: link.activated()

    HoverHandler {
        id: hover
        cursorShape: link.url.length > 0 ? Qt.PointingHandCursor : Qt.ArrowCursor
    }

    TapHandler {
        enabled: link.url.length > 0
        onTapped: link.activated()
    }

    Row {
        id: content
        anchors.centerIn: parent
        spacing: 3

        Text {
            text: link.text
            color: T.Theme.accent
            font.family: T.Theme.fontFamily
            font.pixelSize: T.Theme.fontMeta
            font.underline: hover.hovered || link.activeFocus
            anchors.verticalCenter: parent.verticalCenter
        }

        Glyph {
            name: "external"
            stroke: T.Theme.accent
            width: 11
            height: 11
            anchors.verticalCenter: parent.verticalCenter
        }
    }

    Rectangle {
        anchors.fill: parent
        anchors.margins: -3
        radius: 4
        color: "transparent"
        border.width: link.activeFocus ? 1 : 0
        border.color: T.Theme.accent
    }
}
