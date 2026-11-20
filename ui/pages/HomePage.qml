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
    readonly property bool needsDevices: vm.needsDevices !== undefined ? vm.needsDevices : vm.inputDevice < 0 || vm.outputDevice < 0
    readonly property bool canStart: vm.canStart !== undefined ? vm.canStart : vm.connected && !preparing && !needsDevices
    readonly property bool controlsEnabled: !canStop && !preparing && vm.state !== "recording" && vm.state !== "playing"
    readonly property string voice: vm.voiceName !== undefined ? vm.voiceName : "p231 · 女声"

    function deviceName(list, selected, fallback) {
        for (var i = 0; i < list.length; ++i)
            if (list[i].id === selected) return list[i].name;
        return fallback;
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 24
        PageHeader { Layout.fillWidth: true; title: "首页"; subtitle: "选好音色，开始说话。" }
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
        Item { Layout.fillHeight: true; Layout.minimumHeight: 0; Layout.maximumHeight: 38 }
        ColumnLayout {
            Layout.alignment: Qt.AlignHCenter
            Layout.fillWidth: true
            Layout.maximumWidth: 700
            spacing: 25
            Panel {
                Layout.fillWidth: true
                implicitHeight: 139
                RowLayout {
                    anchors.fill: parent
                    anchors.margins: 25
                    spacing: 19
                    Rectangle {
                        width: 60; height: 60; radius: 17; color: T.Theme.accentTint
                        Row {
                            anchors.centerIn: parent; spacing: 5
                            Repeater {
                                model: [15, 29, 21]
                                Rectangle { width: 5; height: modelData; radius: 3; color: T.Theme.accent; anchors.verticalCenter: parent.verticalCenter }
                            }
                        }
                    }
                    ColumnLayout {
                        spacing: 9
                        Text { text: "当前音色"; color: T.Theme.secondary; font.pixelSize: 11 }
                        Text { text: page.voice; color: T.Theme.text; font.pixelSize: 21; font.weight: Font.DemiBold }
                    }
                    Item { Layout.fillWidth: true }
                    StudioButton { text: "音色库  →"; tone: "subtle"; onClicked: page.navigate(1) }
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 12
                Text { text: "输出方式"; color: T.Theme.secondary; font.pixelSize: 12 }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 12
                    Repeater {
                        model: [{key:"headphones",label:"耳机试听",note:"在耳机中听到转换后的声音"},
                                {key:"cable",label:"虚拟麦克风",note:"供 VRChat 等应用使用"}]
                        delegate: Rectangle {
                            required property var modelData
                            Layout.fillWidth: true
                            implicitHeight: 82
                            radius: 10
                            color: page.vm.mode === modelData.key ? T.Theme.accentTint : T.Theme.surface
                            border.color: page.vm.mode === modelData.key ? "#91B5A3" : T.Theme.border
                            RowLayout {
                                anchors.fill: parent; anchors.margins: 17; spacing: 11
                                Rectangle {
                                    width: 15; height: 15; radius: 8
                                    color: "transparent"; border.width: page.vm.mode === modelData.key ? 4 : 1
                                    border.color: page.vm.mode === modelData.key ? T.Theme.accent : T.Theme.strongBorder
                                }
                                ColumnLayout {
                                    spacing: 6
                                    Text { text: modelData.label; color: T.Theme.text; font.pixelSize: 13; font.weight: Font.DemiBold }
                                    Text { text: modelData.note; color: T.Theme.secondary; font.pixelSize: 10 }
                                }
                                Item { Layout.fillWidth: true }
                            }
                            MouseArea {
                                anchors.fill: parent; enabled: page.controlsEnabled
                                cursorShape: Qt.PointingHandCursor
                                onClicked: page.vm.setMode(modelData.key)
                            }
                        }
                    }
                }
                Text {
                    Layout.fillWidth: true
                    text: page.vm.mode === "cable" ? "在 VRChat 麦克风设置中选择 CABLE Output。" : "请佩戴耳机，避免扬声器的声音被麦克风再次收录。"
                    color: T.Theme.secondary; font.pixelSize: 11
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 15
                Layout.topMargin: 7
                RowLayout {
                    Layout.fillWidth: true
                    Item { Layout.fillWidth: true }
                    StudioButton {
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
                Text {
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignHCenter
                    text: page.running ? "麦克风已开启" : page.preparing ? "正在准备声音，可随时停止" : page.needsDevices ? "选好设备后即可开始" : "点击开始后，才会打开麦克风"
                    color: T.Theme.muted; font.pixelSize: 10
                }
            }
        }
        Item { Layout.fillHeight: true }
        Panel {
            Layout.fillWidth: true
            implicitHeight: 62
            RowLayout {
                anchors.fill: parent; anchors.margins: 17; spacing: 14
                Text { text: "设备"; color: T.Theme.muted; font.pixelSize: 11 }
                Text {
                    text: page.deviceName(page.vm.inputs, page.vm.inputDevice, "麦克风未选择")
                    color: T.Theme.secondary; font.pixelSize: 11; elide: Text.ElideRight
                    Layout.fillWidth: true
                }
                Text { text: "→"; color: T.Theme.muted; font.pixelSize: 12 }
                Text {
                    text: page.vm.mode === "cable" ? "虚拟麦克风" : page.deviceName(page.vm.outputs, page.vm.outputDevice, "耳机未选择")
                    color: T.Theme.secondary; font.pixelSize: 11; elide: Text.ElideRight
                    Layout.fillWidth: true
                }
                StudioButton { text: "设置设备"; compact: true; tone: "subtle"; onClicked: page.navigate(5) }
            }
        }
    }
}
