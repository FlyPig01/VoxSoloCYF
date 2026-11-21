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
    signal navigate(int destination)

    readonly property bool running: vm.busyOperation === "start" && vm.state === "running"
    readonly property bool preparing: vm.busyOperation === "start" && vm.state === "preparing"
    readonly property bool needsDevices: vm.needsDevices
    readonly property bool transitioning: vm.state === "cancelling" || vm.state === "stopping"
    readonly property bool routeLocked: vm.state !== "idle" && vm.state !== "error"
    readonly property bool hasCable: vm.cableDevice >= 0

    CalibrationDialog { id: calibration; vm: page.vm }

    function actionName() {
        if (preparing) return qsTr("取消启动");
        if (running) return vm.canUseConverted ? qsTr("开始变声") : qsTr("停止输出");
        if (transitioning) return vm.state === "cancelling" ? qsTr("正在取消启动") : qsTr("正在停止");
        if (vm.state === "loading") return qsTr("正在连接声音引擎");
        if (vm.state === "error" && !vm.connected) return qsTr("重新连接");
        if (needsDevices) return qsTr("设置设备");
        return qsTr("开始变声");
    }

    function actionIcon() {
        if (preparing) return "cancel";
        if (running) return vm.canUseConverted ? "play" : "stop";
        if (transitioning) return vm.state === "cancelling" ? "cancel" : "stop";
        if (vm.state === "error" && !vm.connected) return "retry";
        if (needsDevices) return "settings";
        return "play";
    }

    function activateAction() {
        if (preparing) vm.stopOutput();
        else if (running || vm.canStart) vm.toggleSession();
        else if (vm.state === "error" && !vm.connected) vm.retry();
        else if (needsDevices) page.navigate(4);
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

                    Panel {
                        Layout.fillWidth: true
                        implicitHeight: 278
                        color: T.Theme.audioPanel
                        border.color: "#28594D"
                        ColumnLayout {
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
                                    text: qsTr("当前模型")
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
                                visible: page.vm.voiceId.length > 0
                                Layout.alignment: Qt.AlignHCenter
                                text: "RVC v2"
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

                    RowLayout {
                        Layout.alignment: Qt.AlignHCenter
                        spacing: T.Theme.spaceSmall

                        StudioButton {
                            objectName: "rawSessionButton"
                            visible: page.vm.capabilities.live_sources === true && page.vm.routeSource !== "raw"
                            text: page.vm.routeSource === "converted" ? qsTr("切回原声") : qsTr("原声直通")
                            iconName: "microphone"
                            enabled: page.vm.canUseRaw
                            onClicked: page.vm.useRaw()
                        }
                        StudioButton {
                            objectName: "stopRawSessionButton"
                            visible: page.running && page.vm.canUseConverted
                            text: qsTr("停止输出")
                            iconName: "stop"
                            enabled: page.vm.canStop
                            onClicked: page.vm.stopOutput()
                        }
                        StudioButton {
                            objectName: "openCalibrationButton"
                            text: qsTr("一键调整音色")
                            iconName: "tune"
                            visible: page.vm.calibrationAvailable
                            enabled: page.vm.canOpenCalibration
                            onClicked: {
                                if (page.vm.openCalibration())
                                    calibration.open()
                            }
                        }
                    }

                    Panel {
                        Layout.fillWidth: true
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
                        implicitHeight: 44
                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: T.Theme.spaceMedium
                            anchors.rightMargin: T.Theme.spaceMedium
                            spacing: T.Theme.spaceSmall
                            Glyph {
                                name: "microphone"
                                stroke: T.Theme.accent
                                Layout.preferredWidth: 17
                                Layout.preferredHeight: 17
                            }
                            Text {
                                text: page.vm.deviceStatus
                                textFormat: Text.PlainText
                                color: T.Theme.secondary
                                font.pixelSize: T.Theme.fontLabel
                                elide: Text.ElideMiddle
                                Layout.fillWidth: true
                            }
                            StudioButton {
                                text: page.hasCable ? qsTr("设备") : qsTr("设置虚拟麦克风")
                                iconName: "settings"
                                compact: true
                                tone: "subtle"
                                visible: page.needsDevices
                                onClicked: page.navigate(4)
                            }
                        }
                    }
                }
            }
        }
    }
}
