import QtQuick
import QtQuick.Layouts
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "homePage"
    required property var vm
    signal navigate(int destination)
    readonly property bool running: vm.state === "running"
    readonly property bool preparing: vm.state === "loading"
    readonly property bool canStop: vm.canStop !== undefined ? vm.canStop : running
    readonly property bool needsDevices: vm.needsDevices !== undefined ? vm.needsDevices : vm.inputDevice < 0 || (vm.mode === "headphones" || vm.monitoring) && vm.outputDevice < 0 || vm.mode === "cable" && vm.cableDevice < 0
    readonly property bool canStart: vm.canStart !== undefined ? vm.canStart : vm.connected && !preparing && !needsDevices
    readonly property bool controlsEnabled: !canStop && !preparing && vm.state !== "recording" && vm.state !== "playing"
    readonly property string voice: vm.voiceName !== undefined ? vm.voiceName : "p231 · 女声"

    function deviceName(list, selected, fallback) {
        for (var i = 0; i < list.length; ++i)
            if (list[i].id === selected) return list[i].name;
        return fallback;
    }
    function destinationName() {
        var headphones = deviceName(vm.outputs, vm.outputDevice, "耳机未选择");
        if (vm.mode === "headphones") return headphones;
        var cable = vm.cableDevice >= 0 ? "虚拟麦克风" : "虚拟麦克风未连接";
        return vm.monitoring ? cable + " ＋ " + headphones : cable;
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 24
        PageHeader { Layout.fillWidth: true; title: "首页" }
        StatusNotice {
            Layout.fillWidth: true
            text: page.vm.state === "error" ? page.vm.message : ""
            tone: "error"
            actionText: !page.vm.connected ? "重新连接" : "检查设置"
            onActivated: {
                if (!page.vm.connected && page.vm.retry !== undefined) page.vm.retry();
                else page.navigate(5);
            }
        }
        Item { Layout.fillHeight: true; Layout.minimumHeight: 0; Layout.maximumHeight: 54 }
        ColumnLayout {
            Layout.alignment: Qt.AlignHCenter
            Layout.fillWidth: true
            Layout.maximumWidth: 700
            spacing: 27
            Panel {
                Layout.fillWidth: true
                implicitHeight: 110
                RowLayout {
                    anchors.fill: parent
                    anchors.margins: 24
                    spacing: 18
                    Rectangle {
                        width: 49; height: 49; radius: 14; color: T.Theme.accentTint
                        Row {
                            anchors.centerIn: parent; spacing: 4
                            Repeater {
                                model: [13, 25, 18]
                                Rectangle { width: 4; height: modelData; radius: 2; color: T.Theme.accent; anchors.verticalCenter: parent.verticalCenter }
                            }
                        }
                    }
                    ColumnLayout {
                        spacing: 7
                        Text { text: "当前音色"; color: T.Theme.secondary; font.pixelSize: 11 }
                        Text { text: page.voice; color: T.Theme.text; font.pixelSize: 21; font.weight: Font.DemiBold }
                    }
                    Item { Layout.fillWidth: true }
                    StudioButton { text: "音色库  →"; tone: "subtle"; onClicked: page.navigate(1) }
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 15
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 18
                    SectionLabel { text: "输出"; Layout.preferredWidth: 60 }
                    SegmentedChoice {
                        objectName: "outputChoice"
                        options: [{key:"headphones",label:"仅耳机"},{key:"cable",label:"虚拟麦克风"}]
                        selectedKey: page.vm.mode
                        enabled: page.controlsEnabled
                        onSelected: function(key) { page.vm.setMode(key); }
                    }
                    Item { Layout.fillWidth: true }
                }
                RowLayout {
                    objectName: "monitorChoiceRow"
                    visible: page.vm.mode === "cable"
                    Layout.fillWidth: true
                    spacing: 18
                    SectionLabel { text: "耳机监听"; Layout.preferredWidth: 60 }
                    SegmentedChoice {
                        objectName: "monitorChoice"
                        options: [{key:"off",label:"不监听"},{key:"on",label:"带监听"}]
                        selectedKey: page.vm.monitoring ? "on" : "off"
                        enabled: page.controlsEnabled
                        onSelected: function(key) { page.vm.setMonitoring(key === "on"); }
                    }
                    Item { Layout.fillWidth: true }
                }
                Text {
                    visible: page.vm.mode === "cable"
                    text: "游戏麦克风选 CABLE Output"
                    color: T.Theme.secondary
                    font.pixelSize: 11
                    Layout.leftMargin: 78
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.topMargin: 9
                Item { Layout.fillWidth: true }
                StudioButton {
                    objectName: "mainSessionButton"
                    Layout.preferredWidth: 240
                    implicitHeight: 49
                    font.pixelSize: 15
                    text: page.canStop ? "停止变声" : page.needsDevices && !page.preparing ? "设置设备" : page.preparing ? "正在准备…" : "开始变声"
                    tone: page.canStop ? "danger" : "primary"
                    enabled: page.canStop || (!page.preparing && page.needsDevices) || page.canStart || page.vm.previewMode
                    onClicked: {
                        if (!page.canStop && page.needsDevices) page.navigate(5);
                        else page.vm.toggleSession();
                    }
                }
                Item { Layout.fillWidth: true }
            }
        }
        Item { Layout.fillHeight: true }
        Panel {
            Layout.fillWidth: true
            implicitHeight: 62
            RowLayout {
                anchors.fill: parent; anchors.margins: 17; spacing: 14
                Text {
                    objectName: "homeDeviceRoute"
                    text: page.deviceName(page.vm.inputs, page.vm.inputDevice, "麦克风未选择") + "  →  " + page.destinationName()
                    color: T.Theme.secondary; font.pixelSize: 11; elide: Text.ElideMiddle
                    Layout.fillWidth: true
                }
                StudioButton {
                    text: "设置设备"; compact: true; tone: "subtle"
                    visible: page.needsDevices
                    onClicked: page.navigate(5)
                }
            }
        }
    }
}
