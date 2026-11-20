pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../theme" as T

FocusScope {
    id: control
    property var options: []
    property string selectedKey: ""
    property int optionWidth: 126
    readonly property int selectedIndex: options.findIndex(option => option.key === selectedKey)
    signal selected(string key)
    implicitHeight: 40
    implicitWidth: choices.implicitWidth + 6
    activeFocusOnTab: false

    Rectangle {
        anchors.fill: parent
        color: "#ECF0EE"
        radius: 9
    }
    Rectangle {
        id: selection
        readonly property real segmentWidth: (choices.width - Math.max(0, repeater.count - 1) * choices.spacing) / Math.max(1, repeater.count)
        x: choices.x + Math.max(0, control.selectedIndex) * (segmentWidth + choices.spacing)
        y: choices.y
        width: segmentWidth
        height: choices.height
        visible: control.selectedIndex >= 0
        radius: 7
        color: T.Theme.surface
        border.color: "#D8E2DB"
        Behavior on x { NumberAnimation { duration: 205; easing.type: Easing.OutCubic } }
    }
    RowLayout {
        id: choices
        anchors.fill: parent
        anchors.margins: 3
        spacing: 3
        uniformCellSizes: true
        Repeater {
            id: repeater
            model: control.options
            delegate: Button {
                id: option
                required property int index
                required property var modelData
                readonly property bool selected: control.selectedKey === modelData.key
                objectName: "choice-" + modelData.key
                implicitWidth: control.optionWidth
                implicitHeight: 34
                Layout.fillWidth: true
                Layout.minimumWidth: control.optionWidth
                Layout.fillHeight: true
                activeFocusOnTab: true
                hoverEnabled: true
                Accessible.name: modelData.label
                Accessible.checkable: true
                Accessible.checked: selected
                onClicked: control.selected(modelData.key)
                function selectAdjacent(offset) {
                    var next = (index + offset + control.options.length) % control.options.length;
                    repeater.itemAt(next).forceActiveFocus(Qt.TabFocusReason);
                    control.selected(control.options[next].key);
                }
                Keys.onRightPressed: function(event) { selectAdjacent(1); event.accepted = true; }
                Keys.onLeftPressed: function(event) { selectAdjacent(-1); event.accepted = true; }
                Keys.onReturnPressed: function(event) { control.selected(modelData.key); event.accepted = true; }
                contentItem: Item {
                    Row {
                        anchors.centerIn: parent
                        anchors.verticalCenterOffset: option.down ? 1 : option.hovered || option.visualFocus ? -2 : 0
                        spacing: 7
                        Behavior on anchors.verticalCenterOffset { NumberAnimation { duration: 125; easing.type: Easing.OutCubic } }
                        Glyph {
                            visible: option.modelData.icon !== undefined
                            name: visible ? option.modelData.icon : "wave"
                            stroke: !option.enabled ? T.Theme.muted : option.selected ? T.Theme.accent : T.Theme.secondary
                            width: 17; height: 17
                            anchors.verticalCenter: parent.verticalCenter
                            scale: option.down ? 0.94 : option.hovered || option.visualFocus ? 1.13 : 1
                            Behavior on scale { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
                        }
                        Text {
                            text: option.modelData.label
                            font.family: T.Theme.fontFamily
                            font.pixelSize: 12
                            font.weight: option.selected ? Font.DemiBold : Font.Normal
                            color: !option.enabled ? T.Theme.muted : option.selected ? T.Theme.accent : T.Theme.secondary
                            anchors.verticalCenter: parent.verticalCenter
                        }
                    }
                }
                background: Rectangle {
                    radius: 7
                    color: "#E4EBE7"
                    opacity: option.hovered && !option.selected ? 1 : 0
                    scale: opacity > 0 ? 1 : 0.96
                    Behavior on opacity { NumberAnimation { duration: 125 } }
                    Behavior on scale { NumberAnimation { duration: 155; easing.type: Easing.OutCubic } }
                }
                Rectangle {
                    anchors.fill: parent
                    color: "transparent"
                    radius: 7
                    visible: option.visualFocus
                    border.width: 2
                    border.color: T.Theme.accent
                }
            }
        }
    }
}
