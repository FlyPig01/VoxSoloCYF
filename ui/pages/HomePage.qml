pragma ComponentBehavior: Bound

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
    signal settingsRequested()

    readonly property bool running: vm.busyOperation === "start" && vm.state === "running"
    readonly property bool preparing: vm.busyOperation === "start" && vm.state === "preparing"
    readonly property bool needsDevices: vm.liveAvailable && vm.needsDevices
    readonly property bool transitioning: vm.state === "cancelling" || vm.state === "stopping"
    readonly property bool routeLocked: vm.state !== "idle" && vm.state !== "error"
    property bool pttCapturing: false

    function keyName(key) {
        if (key >= Qt.Key_F1 && key <= Qt.Key_F12)
            return "F" + (key - Qt.Key_F1 + 1);
        if (key >= Qt.Key_A && key <= Qt.Key_Z)
            return String.fromCharCode(key);
        if (key >= Qt.Key_0 && key <= Qt.Key_9)
            return String.fromCharCode(key);
        if (key === Qt.Key_Space) return "SPACE";
        if (key === Qt.Key_Tab) return "TAB";
        if (key === Qt.Key_CapsLock) return "CAPSLOCK";
        return "";
    }

    function actionName() {
        if (preparing) return qsTr("取消启动");
        if (running) return qsTr("停止变声");
        if (transitioning) return vm.state === "cancelling" ? qsTr("正在取消启动") : qsTr("正在停止");
        if (vm.state === "loading") return qsTr("正在连接声音引擎");
        if (vm.state === "error" && !vm.connected) return qsTr("重新连接");
        if (vm.connected && !vm.liveAvailable) return qsTr("实时变声暂不可用");
        if (needsDevices) return qsTr("设置设备");
        return qsTr("开始变声");
    }

    function actionIcon() {
        if (preparing) return "cancel";
        if (running) return "stop";
        if (transitioning) return vm.state === "cancelling" ? "cancel" : "stop";
        if (vm.state === "error" && !vm.connected) return "retry";
        if (needsDevices) return "settings";
        return "play";
    }

    function activateAction() {
        if (preparing) vm.stopOutput();
        else if (running || vm.canStart) vm.toggleSession();
        else if (vm.state === "error" && !vm.connected) vm.retry();
        else if (needsDevices) page.settingsRequested();
    }

    Dialog {
        id: installDriver
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(460, page.width)
        modal: true
        title: qsTr("安装虚拟麦克风")
        standardButtons: Dialog.Ok | Dialog.Cancel
        onAccepted: page.vm.installVirtualMicrophone()
        contentItem: Label {
            text: qsTr("将从 VB-Audio 下载驱动，校验签名后启动厂商安装程序。Windows 会请求管理员授权，安装后可能需要重启。")
            wrapMode: Text.WordWrap
            color: T.Theme.text
        }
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
                else page.settingsRequested();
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

                    Panel {
                        Layout.fillWidth: true
                        implicitHeight: heroContent.implicitHeight + 28
                        color: T.Theme.audioPanel
                        border.color: "#28594D"
                        ColumnLayout {
                            id: heroContent
                            anchors.fill: parent
                            anchors.margins: 14
                            spacing: 2
                            RowLayout {
                                Layout.fillWidth: true
                                Item { Layout.fillWidth: true }
                                Rectangle {
                                    Layout.preferredWidth: 6
                                    Layout.preferredHeight: 6
                                    radius: 3
                                    color: page.vm.routePhase === "active" ? T.Theme.accentBright : "#719285"
                                }
                                Text {
                                    text: page.vm.routeStatus
                                    color: "#C7E6D9"
                                    font.pixelSize: T.Theme.fontCaption
                                    elide: Text.ElideRight
                                    Layout.maximumWidth: mainColumn.width / 2
                                }
                            }
                            RowLayout {
                                Layout.alignment: Qt.AlignHCenter
                                Glyph {
                                    name: "wave"
                                    stroke: T.Theme.accentBright
                                    Layout.preferredWidth: 16
                                    Layout.preferredHeight: 16
                                }
                                Text {
                                    text: qsTr("当前音色")
                                    color: "#C7E6D9"
                                    font.pixelSize: T.Theme.fontLabel
                                }
                            }
                            Text {
                                objectName: "activeModelName"
                                Layout.fillWidth: true
                                text: page.vm.voiceName
                                textFormat: Text.PlainText
                                color: T.Theme.surface
                                font.pixelSize: 22
                                font.weight: Font.DemiBold
                                horizontalAlignment: Text.AlignHCenter
                                elide: Text.ElideRight
                            }
                            Text {
                                visible: text.length > 0
                                Layout.alignment: Qt.AlignHCenter
                                text: page.vm.liveEngine
                                color: "#C7E6D9"
                                font.pixelSize: T.Theme.fontCaption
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
                                    enabled: !page.transitioning && (page.vm.canStop || page.vm.canUseConverted ||
                                             !page.routeLocked && page.needsDevices || page.vm.state === "error" && !page.vm.connected)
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
                        visible: page.vm.liveAvailable
                        implicitHeight: realtimeColumn.implicitHeight + 2 * T.Theme.spaceMedium
                        ColumnLayout {
                            id: realtimeColumn
                            anchors.fill: parent
                            anchors.margins: T.Theme.spaceMedium
                            spacing: T.Theme.spaceSmall
                            RowLayout {
                                Layout.fillWidth: true
                                Text {
                                    text: qsTr("实时设置")
                                    color: T.Theme.text
                                    font.pixelSize: T.Theme.fontSection
                                    font.weight: Font.DemiBold
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 10
                                Text {
                                    text: qsTr("处理方式")
                                    color: T.Theme.secondary
                                    font.pixelSize: T.Theme.fontLabel
                                }
                                SegmentedChoice {
                                    objectName: "liveComputeChoice"
                                    optionWidth: 105
                                    options: [{ key: "cpu", label: qsTr("CPU 实时") },
                                              { key: "gpu", label: qsTr("GPU 分段") }]
                                    selectedKey: page.vm.liveCompute
                                    enabled: page.vm.canSelectVoice
                                    onSelected: function(key) { page.vm.setLiveCompute(key); }
                                }
                                Item { Layout.fillWidth: true }
                                RowLayout {
                                    visible: page.vm.liveCompute === "gpu"
                                    spacing: 8
                                    Text {
                                        text: qsTr("GPU 发言键")
                                        color: T.Theme.secondary
                                        font.pixelSize: T.Theme.fontLabel
                                    }
                                    Rectangle {
                                        id: homePttKeyButton
                                        objectName: "homePttKeyButton"
                                        Layout.preferredWidth: 104
                                        Layout.preferredHeight: 34
                                        radius: 8
                                        color: homePttMouse.containsMouse && page.vm.canSelectVoice ? T.Theme.accentTint : T.Theme.subtle
                                        border.color: page.pttCapturing ? T.Theme.accent
                                            : homePttMouse.containsMouse && page.vm.canSelectVoice ? T.Theme.accent : T.Theme.strongBorder
                                        border.width: page.pttCapturing ? 2 : 1
                                        focus: page.pttCapturing
                                        activeFocusOnTab: true
                                        onActiveFocusChanged: if (!activeFocus && page.pttCapturing) page.pttCapturing = false
                                        Keys.onPressed: function(event) {
                                            if (event.key === Qt.Key_Escape && event.modifiers === Qt.NoModifier) {
                                                page.pttCapturing = false;
                                                event.accepted = true;
                                                return;
                                            }
                                            var name = page.keyName(event.key);
                                            if (name.length === 0) {
                                                event.accepted = true;
                                                return;
                                            }
                                            var parts = [];
                                            if (event.modifiers & Qt.ControlModifier) parts.push("CTRL");
                                            if (event.modifiers & Qt.ShiftModifier) parts.push("SHIFT");
                                            if (event.modifiers & Qt.AltModifier) parts.push("ALT");
                                            if (event.modifiers & Qt.MetaModifier) parts.push("WIN");
                                            parts.push(name);
                                            page.vm.setPttKey(parts.join("+"));
                                            page.pttCapturing = false;
                                            event.accepted = true;
                                        }
                                        Text {
                                            anchors.centerIn: parent
                                            text: page.pttCapturing ? qsTr("按下组合键…") : page.vm.pttKey
                                            color: page.pttCapturing ? T.Theme.accent : T.Theme.text
                                            font.pixelSize: T.Theme.fontBody
                                            font.weight: Font.DemiBold
                                        }
                                        MouseArea {
                                            id: homePttMouse
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            enabled: page.vm.canSelectVoice
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: {
                                                page.pttCapturing = true;
                                                homePttKeyButton.forceActiveFocus();
                                            }
                                        }
                                    }
                                }
                            }
                            Text {
                                Layout.fillWidth: true
                                visible: text.length > 0
                                text: page.vm.liveComputeNotice
                                wrapMode: Text.Wrap
                                color: T.Theme.warning
                                font.pixelSize: T.Theme.fontCaption
                            }
                        }
                    }

                    Panel {
                        Layout.fillWidth: true
                        visible: page.vm.liveAvailable
                        implicitHeight: monitorColumn.implicitHeight + 2 * T.Theme.spaceMedium
                        ColumnLayout {
                            id: monitorColumn
                            anchors.fill: parent
                            anchors.margins: T.Theme.spaceMedium
                            spacing: T.Theme.spaceSmall
                            SegmentedChoice {
                                objectName: "monitorChoice"
                                Layout.fillWidth: true
                                options: [{key: "off", label: qsTr("不监听"), icon: "volumeOff"},
                                          {key: "on", label: qsTr("监听"), icon: "headphones"}]
                                selectedKey: page.vm.monitoring ? "on" : "off"
                                enabled: !page.routeLocked
                                onSelected: function(key) { page.vm.setMonitoring(key === "on"); }
                            }
                            Text {
                                visible: page.vm.canStop
                                text: qsTr("停止输出后可切换监听。")
                                color: T.Theme.secondary
                                font.pixelSize: T.Theme.fontCaption
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                            }
                        }
                    }

                    Panel {
                        Layout.fillWidth: true
                        visible: page.vm.liveAvailable
                        implicitHeight: virtualMicrophoneColumn.implicitHeight + 2 * T.Theme.spaceMedium
                        RowLayout {
                            id: virtualMicrophoneColumn
                            anchors.fill: parent
                            anchors.margins: T.Theme.spaceMedium
                            spacing: T.Theme.spaceSmall
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: T.Theme.spaceSmall
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: T.Theme.spaceSmall
                                    Glyph {
                                        name: "microphone"
                                        stroke: T.Theme.accent
                                        Layout.preferredWidth: 18
                                        Layout.preferredHeight: 18
                                    }
                                    Text {
                                        text: qsTr("虚拟麦克风")
                                        color: T.Theme.text
                                        font.pixelSize: T.Theme.fontSection
                                        font.weight: Font.DemiBold
                                    }
                                    Item { Layout.fillWidth: true }
                                    Rectangle {
                                        Layout.preferredWidth: 8
                                        Layout.preferredHeight: 8
                                        radius: 4
                                        color: page.vm.cableDevice >= 0 ? T.Theme.accent : T.Theme.warning
                                    }
                                }
                                Text {
                                    objectName: "externalInputStatus"
                                    Layout.fillWidth: true
                                    text: page.vm.externalInputStatus
                                    textFormat: Text.PlainText
                                    color: page.vm.cableDevice >= 0 ? T.Theme.text : T.Theme.warning
                                    font.pixelSize: T.Theme.fontBody + 1
                                    font.weight: Font.DemiBold
                                    wrapMode: Text.Wrap
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: T.Theme.spaceSmall
                                    StudioButton {
                                        objectName: "virtualMicrophoneSetupButton"
                                        visible: page.vm.cableDevice >= 0
                                        text: qsTr("打开 Windows 录制设置")
                                        iconName: "settings"
                                        compact: true
                                        onClicked: page.vm.openWindowsSoundSettings()
                                    }
                                    StudioButton {
                                        objectName: "installVirtualMicrophoneButton"
                                        visible: page.vm.devicesReady && page.vm.cableDevice < 0
                                                 && page.vm.capabilities.virtual_microphone_setup === true
                                        text: qsTr("安装虚拟麦克风")
                                        iconName: "download"
                                        compact: true
                                        enabled: page.vm.canConfigureVirtualMicrophone
                                        onClicked: installDriver.open()
                                    }
                                    StudioButton {
                                        objectName: "testVirtualMicrophoneButton"
                                        visible: page.vm.cableDevice >= 0
                                                 && page.vm.capabilities.virtual_microphone_setup === true
                                        text: qsTr("测试连接")
                                        iconName: "wave"
                                        compact: true
                                        tone: "subtle"
                                        enabled: page.vm.canConfigureVirtualMicrophone
                                        onClicked: page.vm.testVirtualMicrophone()
                                    }
                                    Item { Layout.fillWidth: true }
                                }
                                Text {
                                    visible: page.vm.virtualMicrophoneSetupHint.length > 0
                                    Layout.fillWidth: true
                                    text: page.vm.virtualMicrophoneSetupHint
                                    textFormat: Text.PlainText
                                    color: page.vm.externalInputReady ? T.Theme.accent : T.Theme.warning
                                    font.pixelSize: T.Theme.fontLabel
                                    font.weight: Font.DemiBold
                                    wrapMode: Text.Wrap
                                }
                                Text {
                                    visible: page.vm.virtualMicrophoneResult.length > 0
                                    Layout.fillWidth: true
                                    text: page.vm.virtualMicrophoneResult
                                    textFormat: Text.PlainText
                                    color: T.Theme.secondary
                                    font.pixelSize: T.Theme.fontCaption
                                    wrapMode: Text.Wrap
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
