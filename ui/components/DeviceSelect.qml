import QtQuick
import QtQuick.Controls

ComboBox {
    id: control
    property var devices: []
    property int selectedId: -1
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
    font.family: "Microsoft YaHei UI"
    font.pixelSize: 12
    contentItem: Text {
        text: control.currentIndex < 0 ? "选择音频设备" : control.displayText
        font: control.font
        color: control.enabled ? "#DAE7EA" : "#72828E"
        leftPadding: 13
        rightPadding: 34
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
    indicator: Text {
        x: control.width - 28
        y: 13
        text: "⌄"
        color: "#8CA4AE"
        font.pixelSize: 15
    }
    background: Rectangle {
        color: "#111F2B"
        radius: 8
        border.width: 1
        border.color: control.activeFocus ? "#8CD8B8" : "#34434E"
    }
    delegate: ItemDelegate {
        required property var modelData
        required property int index
        width: control.width
        height: 42
        highlighted: control.highlightedIndex === index
        contentItem: Text {
            text: modelData.name
            color: "#DAE7EA"
            font.family: "Microsoft YaHei UI"
            font.pixelSize: 12
            elide: Text.ElideRight
            verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle { color: parent.highlighted ? "#2D454B" : "#1A2B37" }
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
        background: Rectangle { color: "#1A2B37"; radius: 9; border.color: "#425661" }
    }
}
