import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import QtQuick.Window
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "homePage"
    required property var vm
    signal navigate(int destination)

    readonly property bool running: vm.state === "running"
    readonly property bool preparing: vm.state === "preparing"
    readonly property bool needsDevices: vm.needsDevices !== undefined ? vm.needsDevices :
        vm.inputDevice < 0 || (vm.mode === "headphones" || vm.monitoring) && vm.outputDevice < 0 ||
        vm.mode === "cable" && vm.cableDevice < 0
    readonly property bool transitioning: vm.state === "cancelling" || vm.state === "stopping"
    readonly property bool routeLocked: ["idle", "error"].indexOf(vm.state) < 0
    readonly property string voice: vm.voiceName !== undefined ? vm.voiceName : "p231 · 女声"

    function routeLockMessage() {
        if (vm.state === "running") return qsTr("实时变声中，输出方式和耳机监听暂不可切换。停止后可修改。");
        if (vm.state === "preparing" || vm.state === "loading") return qsTr("正在准备音色，完成或取消后可修改输出方式。");
        return qsTr("正在结束当前操作，稍后可修改输出方式。");
    }

    function actionName() {
        if (running) return qsTr("停止变声");
        if (preparing) return qsTr("取消启动");
        if (transitioning) return vm.state === "cancelling" ? qsTr("正在取消启动") : qsTr("正在停止");
        if (needsDevices) return qsTr("设置设备");
        if (vm.state === "loading") return qsTr("正在连接声音引擎");
        if (vm.state === "error" && !vm.connected) return qsTr("重新连接");
        return qsTr("开始变声");
    }

    function actionIcon() {
        if (running) return "stop";
        if (preparing) return "cancel";
        if (transitioning) return vm.state === "cancelling" ? "cancel" : "stop";
        if (needsDevices || vm.state === "error") return vm.connected ? "settings" : "retry";
        return "play";
    }

    function activateAction() {
        if (preparing || running) vm.toggleSession();
        else if (needsDevices) page.navigate(4);
        else if (vm.state === "error" && !vm.connected) vm.retry();
        else if (vm.canStart || vm.previewMode) vm.toggleSession();
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 15

        PageHeader { Layout.fillWidth: true; title: qsTr("首页") }

        StatusNotice {
            Layout.fillWidth: true
            text: page.vm.state === "error" ? page.vm.message : ""
            tone: "error"
            actionText: !page.vm.connected ? qsTr("重新连接") : qsTr("检查设置")
            onActivated: {
                if (!page.vm.connected && page.vm.retry !== undefined) page.vm.retry();
                else page.navigate(4);
            }
        }

        ScrollView {
            id: homeScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

            ColumnLayout {
                width: homeScroll.availableWidth
                spacing: 14

        ColumnLayout {
            id: mainColumn
            Layout.alignment: Qt.AlignHCenter
            Layout.fillWidth: true
            Layout.maximumWidth: 640
            spacing: 14

            RowLayout {
                Layout.fillWidth: true
                spacing: 14
                Rectangle {
                    width: 44; height: 44; radius: 13
                    color: T.Theme.accentTint
                    Glyph { anchors.centerIn: parent; name: "wave"; stroke: T.Theme.accent; width: 25; height: 25 }
                }
                ColumnLayout {
                    spacing: 2
                        Text { text: qsTr("当前音色"); color: T.Theme.secondary; font.pixelSize: T.Theme.fontLabel }
                    Text { text: page.voice; color: T.Theme.text; font.pixelSize: 17; font.weight: Font.DemiBold; elide: Text.ElideRight; Layout.maximumWidth: 280 }
                }
                Item { Layout.fillWidth: true }
                StudioButton {
                    text: qsTr("音色库"); iconName: "arrowRight"; tone: "subtle"
                    onClicked: page.navigate(1)
                }
            }

            Panel {
                Layout.fillWidth: true
                implicitHeight: 228
                color: T.Theme.audioPanel
                border.color: "#28594D"
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 14
                    spacing: 2
                    RowLayout {
                        Layout.fillWidth: true
                        Glyph { name: "wave"; stroke: T.Theme.accentBright; width: 16; height: 16 }
                        Text { text: qsTr("变声输出"); color: "#C7E6D9"; font.pixelSize: T.Theme.fontLabel }
                        Item { Layout.fillWidth: true }
                        Rectangle { width: 6; height: 6; radius: 3; color: page.running ? T.Theme.accentBright : "#719285" }
                        Text {
                            text: page.running ? qsTr("实时变声中") : page.preparing || page.transitioning ? page.vm.message : qsTr("待机")
                            color: "#C7E6D9"; font.pixelSize: T.Theme.fontCaption
                        }
                    }
                    Item {
                        Layout.alignment: Qt.AlignHCenter
                        Layout.preferredWidth: 192
                        Layout.preferredHeight: 164
                        VoiceWave {
                            anchors.centerIn: parent
                            width: 188
                            height: 188
                            waveState: page.vm.state
                            level: page.vm.outputLevel
                            hovered: actionButton.enabled && (actionButton.hovered || actionButton.visualFocus)
                            pressed: actionButton.down
                            motionEnabled: visible && page.Window.visibility !== Window.Minimized
                        }
                        Button {
                            id: actionButton
                            objectName: "mainSessionButton"
                            anchors.centerIn: parent
                            width: 84; height: 84
                            padding: 0
                            background: null
                            hoverEnabled: true
                            enabled: !page.transitioning && (page.preparing || page.running || page.needsDevices ||
                                     page.vm.canStart || page.vm.previewMode || page.vm.state === "error" && !page.vm.connected)
                            Accessible.name: page.actionName()
                            Accessible.description: page.vm.message
                            Keys.onReturnPressed: function(event) {
                                page.activateAction();
                                event.accepted = true;
                            }
                            onClicked: page.activateAction()
                            contentItem: Item {
                                Rectangle {
                                    anchors.fill: parent
                                    anchors.topMargin: 3
                                    radius: width / 2
                                    color: "#082B25"
                                    scale: actionButton.down ? 0.87 : 1
                                    Behavior on scale {
                                        NumberAnimation { duration: 190; easing.type: Easing.OutBack }
                                    }
                                }
                                Rectangle {
                                    anchors.fill: parent
                                    radius: width / 2
                                    color: actionButton.enabled ? T.Theme.accentBright : "#83AA9B"
                                    gradient: Gradient {
                                        GradientStop { position: 0; color: "#B9F8DE" }
                                        GradientStop { position: 0.62; color: T.Theme.accentBright }
                                        GradientStop { position: 1; color: "#6DDCB7" }
                                    }
                                    border.width: actionButton.visualFocus ? 2 : 0
                                    border.color: actionButton.visualFocus ? "#FFFFFF" : "#C0F8E1"
                                    scale: actionButton.down ? 0.87 : actionButton.hovered || actionButton.visualFocus ? 1.18 : 1
                                    transform: Translate {
                                        y: actionButton.down ? 5 : actionButton.hovered || actionButton.visualFocus ? -7 : 0
                                        Behavior on y { NumberAnimation { duration: 235; easing.type: Easing.OutBack } }
                                    }
                                    Behavior on scale {
                                        NumberAnimation { duration: 245; easing.type: Easing.OutBack }
                                    }
                                    Glyph {
                                        anchors.centerIn: parent
                                        name: page.actionIcon()
                                        stroke: T.Theme.audioPanel
                                        lineWidth: 2
                                        width: 29; height: 29
                                        rotation: page.preparing ? 90 : 0
                                        Behavior on rotation {
                                            NumberAnimation { duration: 210; easing.type: Easing.OutCubic }
                                        }
                                    }
                                }
                            }
                        }
                    }
                    Text {
                        Layout.alignment: Qt.AlignHCenter
                        Layout.topMargin: -2
                        text: page.actionName()
                        color: T.Theme.accentBright
                        font.pixelSize: 12
                        font.weight: Font.DemiBold
                    }
                }
            }

            Panel {
                Layout.fillWidth: true
                implicitHeight: (page.vm.mode === "cable" ? 136 : 90) + (page.routeLocked ? 24 : 0)
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 10
                    Text { text: qsTr("输出"); color: T.Theme.secondary; font.pixelSize: T.Theme.fontLabel }
                    SegmentedChoice {
                        objectName: "outputChoice"
                        Layout.fillWidth: true
                        options: [{key:"headphones",label:qsTr("仅耳机"),icon:"headphones"},
                                  {key:"cable",label:qsTr("虚拟麦克风"),icon:"microphone"}]
                        selectedKey: page.vm.mode
                        enabled: !page.routeLocked
                        onSelected: function(key) { page.vm.setMode(key); }
                    }
                    RowLayout {
                        visible: page.vm.mode === "cable"
                        Layout.fillWidth: true
                        spacing: 10
                        Text { text: qsTr("耳机监听"); color: T.Theme.secondary; font.pixelSize: T.Theme.fontLabel }
                        SegmentedChoice {
                            objectName: "monitorChoice"
                            Layout.fillWidth: true
                            options: [{key:"off",label:qsTr("不监听"),icon:"volumeOff"},
                                      {key:"on",label:qsTr("带监听"),icon:"headphones"}]
                            selectedKey: page.vm.monitoring ? "on" : "off"
                            enabled: !page.routeLocked
                            onSelected: function(key) { page.vm.setMonitoring(key === "on"); }
                        }
                    }
                    Text {
                        visible: page.vm.mode === "cable"
                        text: qsTr("在 VRChat 的麦克风列表选择「CABLE Output（VB-Audio）」。")
                        color: T.Theme.muted
                        font.pixelSize: 10
                        Layout.leftMargin: 1
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                    }
                    Text {
                        visible: page.routeLocked
                        text: page.routeLockMessage()
                        color: T.Theme.muted
                        font.pixelSize: T.Theme.fontCaption
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                    }
                }
            }

            Panel {
                visible: page.vm.mode === "cable" && page.vm.cableDevice < 0
                Layout.fillWidth: true
                implicitHeight: 118
                RowLayout {
                    anchors.fill: parent
                    anchors.margins: T.Theme.spaceMedium
                    spacing: T.Theme.spaceSmall
                    Glyph { name: "info"; stroke: T.Theme.warning; width: 20; height: 20 }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: T.Theme.spaceTight
                        Text { text: qsTr("未检测到 VB-CABLE"); color: T.Theme.text; font.pixelSize: T.Theme.fontBody; font.weight: Font.DemiBold }
                        Text {
                            text: qsTr("下载并解压驱动，以管理员身份运行安装程序，完成后重启电脑并刷新设备。安装可能改变 Windows 默认播放设备。")
                            color: T.Theme.secondary
                            font.pixelSize: T.Theme.fontLabel
                            wrapMode: Text.Wrap
                            Layout.fillWidth: true
                        }
                    }
                    StudioButton {
                        text: qsTr("官方安装说明")
                        iconName: "arrowRight"
                        tone: "subtle"
                        onClicked: Qt.openUrlExternally("https://vb-audio.com/Cable/")
                    }
                }
            }
        }
            }
        }

        Panel {
            Layout.fillWidth: true
            implicitHeight: 48
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 15; anchors.rightMargin: 15
                spacing: 10
                Glyph { name: "microphone"; stroke: T.Theme.accent; width: 17; height: 17 }
                Text {
                    text: page.vm.deviceStatus !== undefined ? page.vm.deviceStatus : qsTr("麦克风 → 耳机")
                    color: T.Theme.secondary
                    font.pixelSize: 11
                    elide: Text.ElideMiddle
                    Layout.fillWidth: true
                }
                StudioButton {
                    text: qsTr("设备"); iconName: "settings"; compact: true; tone: "subtle"
                    visible: page.needsDevices
                    onClicked: page.navigate(4)
                }
            }
        }
    }
}
