pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import "../theme" as T

ComboBox {
    id: control
    property var devices: []
    property int selectedId: -1
    property string placeholder: qsTr("选择音频设备")
    signal deviceSelected(int deviceId)
    model: devices
    textRole: "name"
    valueRole: "id"
    implicitHeight: 44
    currentIndex: {
        for (var i = 0; i < devices.length; ++i)
            if (devices[i].id === selectedId) return i;
        return -1;
    }
    onActivated: function(index) { deviceSelected(devices[index].id); }
    font.family: T.Theme.fontFamily
    font.pixelSize: 12
    contentItem: Text {
        text: control.currentIndex < 0 ? control.placeholder : control.displayText
        font: control.font
        color: control.currentIndex < 0 ? T.Theme.muted : control.enabled ? T.Theme.text : T.Theme.secondary
        leftPadding: 13
        rightPadding: 34
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
    indicator: Glyph {
        x: control.width - 35
        y: 12
        width: 20
        height: 20
        name: "chevronDown"
        stroke: T.Theme.secondary
    }
    background: Rectangle {
        color: control.enabled ? T.Theme.surface : "#F5F7F6"
        radius: 8
        border.width: 1
        border.color: control.activeFocus ? T.Theme.accent : T.Theme.strongBorder
    }
    delegate: ItemDelegate {
        id: deviceDelegate
        required property var modelData
        required property int index
        width: control.width
        height: 42
        highlighted: control.highlightedIndex === index
        contentItem: Text {
            text: deviceDelegate.modelData.name
            color: T.Theme.text
            font.family: T.Theme.fontFamily
            font.pixelSize: 12
            elide: Text.ElideRight
            verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle { color: deviceDelegate.highlighted ? T.Theme.accentTint : T.Theme.surface; radius: 5 }
    }
    popup: Popup {
        y: control.height + 5
        width: control.width
        padding: 4
        implicitHeight: Math.min(contentItem.implicitHeight + 8, 260)
        contentItem: ListView {
            clip: true
            implicitHeight: contentHeight
            model: control.popup.visible ? control.delegateModel : null
            currentIndex: control.highlightedIndex
            ScrollIndicator.vertical: ScrollIndicator {}
        }
        background: Rectangle { color: T.Theme.surface; radius: 9; border.color: T.Theme.strongBorder }
    }
}
