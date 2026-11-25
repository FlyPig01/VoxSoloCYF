pragma ComponentBehavior: Bound

import QtQuick
import "../theme" as T

Item {
    id: root
    property string seed: ""
    implicitWidth: 44
    implicitHeight: 44
    Accessible.ignored: true

    readonly property var pattern: [10, 18, 26, 14, 30, 20, 24, 12, 17]
    readonly property int seedHash: {
        var value = 7;
        for (var index = 0; index < seed.length; index++)
            value = (value * 31 + seed.charCodeAt(index)) >>> 0;
        return value;
    }

    function barHeight(index) {
        return pattern[(index + seedHash) % pattern.length];
    }

    Rectangle {
        anchors.fill: parent
        radius: 11
        color: T.Theme.accentTint
    }

    Row {
        anchors.centerIn: parent
        height: 30
        spacing: 2

        Repeater {
            model: 9
            delegate: Rectangle {
                required property int index
                width: 2
                height: root.barHeight(index)
                y: (30 - height) / 2
                radius: 1
                color: T.Theme.accent
                opacity: 0.85
            }
        }
    }
}
