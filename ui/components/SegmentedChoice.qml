import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../theme" as T

FocusScope {
    id: control
    property var options: []
    property string selectedKey: ""
    property int optionWidth: 126
    signal selected(string key)
    implicitHeight: 40
    implicitWidth: choices.implicitWidth + 6
    activeFocusOnTab: false

    Rectangle {
        anchors.fill: parent
        color: "#ECF0EE"
        radius: 9
    }
    RowLayout {
        id: choices
        anchors.fill: parent
        anchors.margins: 3
        spacing: 3
        Repeater {
            id: repeater
            model: control.options
            delegate: Button {
                id: option
                required property int index
                required property var modelData
                objectName: "choice-" + modelData.key
                implicitWidth: control.optionWidth
                implicitHeight: 34
                Layout.fillHeight: true
                checkable: true
                checked: control.selectedKey === modelData.key
                activeFocusOnTab: true
                hoverEnabled: true
                Accessible.name: modelData.label
                onClicked: control.selected(modelData.key)
                function selectAdjacent(offset) {
                    var next = (index + offset + control.options.length) % control.options.length;
                    repeater.itemAt(next).forceActiveFocus(Qt.TabFocusReason);
                    control.selected(control.options[next].key);
                }
                Keys.onRightPressed: function(event) { selectAdjacent(1); event.accepted = true; }
                Keys.onLeftPressed: function(event) { selectAdjacent(-1); event.accepted = true; }
                Keys.onReturnPressed: function(event) { control.selected(modelData.key); event.accepted = true; }
                contentItem: Text {
                    text: option.modelData.label
                    font.family: T.Theme.fontFamily
                    font.pixelSize: 12
                    font.weight: option.checked ? Font.DemiBold : Font.Normal
                    color: !option.enabled ? T.Theme.muted : option.checked ? T.Theme.accent : T.Theme.secondary
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
                background: Rectangle {
                    radius: 7
                    color: option.checked ? T.Theme.surface : option.hovered ? "#E4EBE7" : "transparent"
                    border.width: option.activeFocus ? 2 : option.checked ? 1 : 0
                    border.color: option.activeFocus ? T.Theme.accent : "#D8E2DB"
                }
            }
        }
    }
}
