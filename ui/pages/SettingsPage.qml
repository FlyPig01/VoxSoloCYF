import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "settingsPage"
    required property var vm
    readonly property bool adjustable: ["running", "preparing", "cancelling", "stopping", "loading"].indexOf(vm.state) < 0
    readonly property bool pitchAdjustable: ["idle", "error", "running"].indexOf(vm.state) >= 0

    function supportedBlocks() {
        var values = vm.supportedBlocks !== undefined ? vm.supportedBlocks : [250];
        var result = [];
        for (var i = 0; i < values.length; ++i)
            result.push({id:values[i],name:values[i] + " ms"});
        return result;
    }
    function metric(key, digits) {
        var value = vm.stats[key];
        return value === undefined || value === null ? "—" : Number(value).toFixed(digits || 0);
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
        anchors.fill: parent; spacing: 22
        PageHeader { Layout.fillWidth: true; title: qsTr("设置"); subtitle: qsTr("设备、声音与软件偏好。") }
        ScrollView {
            id: scroll
            Layout.fillWidth: true; Layout.fillHeight: true
            clip: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: scroll.availableWidth
                spacing: 18
                Panel {
                    Layout.fillWidth: true; implicitHeight: devicesColumn.implicitHeight + 46
                    ColumnLayout {
                        id: devicesColumn
                        anchors.fill: parent; anchors.margins: 23; spacing: 17
                        RowLayout {
                            Glyph { name: "microphone"; stroke: T.Theme.accent; width: 19; height: 19 }
                            Text { text: qsTr("音频设备"); color: T.Theme.text; font.pixelSize: T.Theme.fontSection; font.weight: Font.DemiBold }
                            Item { Layout.fillWidth: true }
                            StudioButton { text: qsTr("刷新设备"); iconName: "retry"; compact: true; tone: "subtle"; enabled: page.adjustable; onClicked: page.vm.refreshDevices() }
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 18
                            ColumnLayout { Layout.fillWidth: true; spacing: 9; SectionLabel { text: qsTr("麦克风") } DeviceSelect { Layout.fillWidth: true; devices: page.vm.inputs; selectedId: page.vm.inputDevice; enabled: page.adjustable; placeholder: qsTr("请选择麦克风"); onDeviceSelected: function(id) { page.vm.setInput(id); } } }
                            ColumnLayout { Layout.fillWidth: true; spacing: 9; SectionLabel { text: qsTr("耳机输出") } DeviceSelect { Layout.fillWidth: true; devices: page.vm.outputs; selectedId: page.vm.outputDevice; enabled: page.adjustable; placeholder: qsTr("请选择耳机"); onDeviceSelected: function(id) { page.vm.setOutput(id); } } }
                        }
                        Text {
                            visible: !page.adjustable
                            text: qsTr("停止输出后可切换麦克风或耳机。")
                            color: T.Theme.muted; font.pixelSize: T.Theme.fontCaption; Layout.fillWidth: true; wrapMode: Text.Wrap
                        }
                    }
                }
                Panel {
                    Layout.fillWidth: true
                    implicitHeight: virtualColumn.implicitHeight + 46

                    ColumnLayout {
                        id: virtualColumn
                        anchors.fill: parent
                        anchors.margins: 23
                        spacing: 12

                        SectionLabel { text: qsTr("设置虚拟麦克风") }
                        RowLayout {
                            visible: page.vm.virtualMicrophoneName.length > 0
                            Layout.fillWidth: true
                            Text {
                                text: page.vm.virtualMicrophoneName
                                textFormat: Text.PlainText
                                color: T.Theme.text
                                font.pixelSize: T.Theme.fontBody
                                font.weight: Font.DemiBold
                                elide: Text.ElideMiddle
                                Layout.fillWidth: true
                            }
                            StudioButton {
                                text: qsTr("复制设备名")
                                compact: true
                                tone: "subtle"
                                onClicked: page.vm.copyVirtualMicrophoneName()
                            }
                        }
                        Text {
                            text: page.vm.routingHint
                            visible: text.length > 0
                            color: T.Theme.secondary
                            font.pixelSize: T.Theme.fontCaption
                            Layout.fillWidth: true
                            wrapMode: Text.Wrap
                        }
                        StatusNotice {
                            Layout.fillWidth: true
                            tone: "warning"
                            text: page.vm.virtualMicrophoneIsDefault
                                  ? qsTr("虚拟麦克风是 Windows 的默认输入之一。退出后，跟随系统默认的应用可能收不到声音。") : ""
                            actionText: qsTr("打开录制设备")
                            onActivated: page.vm.openWindowsSoundSettings()
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            StudioButton {
                                objectName: "testVirtualMicrophoneButton"
                                text: qsTr("测试虚拟麦克风")
                                iconName: "wave"
                                compact: true
                                visible: page.vm.cableDevice >= 0 && page.vm.capabilities.virtual_microphone_setup === true
                                enabled: page.vm.canConfigureVirtualMicrophone
                                onClicked: page.vm.testVirtualMicrophone()
                            }
                            StudioButton {
                                objectName: "installVirtualMicrophoneButton"
                                text: qsTr("安装虚拟麦克风")
                                iconName: "download"
                                compact: true
                                visible: page.vm.devicesReady && page.vm.cableDevice < 0 && page.vm.capabilities.virtual_microphone_setup === true
                                enabled: page.vm.canConfigureVirtualMicrophone
                                onClicked: installDriver.open()
                            }
                            StudioButton {
                                text: qsTr("应用音量混合器")
                                iconName: "settings"
                                compact: true
                                tone: "subtle"
                                visible: page.vm.cableDevice >= 0
                                onClicked: page.vm.openWindowsVolumeMixer()
                            }
                            StudioButton {
                                text: qsTr("打开录制设备")
                                iconName: "settings"
                                compact: true
                                tone: "subtle"
                                visible: page.vm.devicesReady && page.vm.cableDevice < 0
                                onClicked: page.vm.openWindowsSoundSettings()
                            }
                            Item { Layout.fillWidth: true }
                        }
                        Text {
                            visible: page.vm.cableDevice >= 0 && page.vm.capabilities.virtual_microphone_setup === true
                            text: qsTr("正在使用这个虚拟麦克风的应用会收到测试音。")
                            color: T.Theme.secondary
                            font.pixelSize: T.Theme.fontCaption
                            Layout.fillWidth: true
                            wrapMode: Text.Wrap
                        }
                        Text {
                            visible: text.length > 0
                            text: page.vm.virtualMicrophoneResult
                            textFormat: Text.PlainText
                            color: T.Theme.text
                            font.pixelSize: T.Theme.fontBody
                            Layout.fillWidth: true
                            wrapMode: Text.Wrap
                        }
                    }
                }
                Panel {
                    Layout.fillWidth: true; implicitHeight: soundColumn.implicitHeight + 46
                    ColumnLayout {
                        id: soundColumn
                        anchors.fill: parent; anchors.margins: 23; spacing: 17
                        RowLayout {
                            Glyph { name: "wave"; stroke: T.Theme.accent; width: 19; height: 19 }
                            Text { text: qsTr("声音"); color: T.Theme.text; font.pixelSize: T.Theme.fontSection; font.weight: Font.DemiBold }
                        }
                        RowLayout {
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4
                                Text { text: qsTr("变声音高"); color: T.Theme.text; font.pixelSize: T.Theme.fontBody }
                                Text {
                                    text: qsTr("0 保持原音高；正值升高，负值降低。12 个半音约为一个八度，不改变音量。")
                                    color: T.Theme.secondary
                                    font.pixelSize: T.Theme.fontCaption
                                    wrapMode: Text.Wrap
                                    Layout.fillWidth: true
                                }
                            }
                            Slider {
                                id: pitch
                                from: -12; to: 12; stepSize: 1; value: page.vm.pitch
                                enabled: page.pitchAdjustable
                                Layout.preferredWidth: 215
                                onMoved: page.vm.setPitch(Math.round(value))
                                background: Rectangle { x: pitch.leftPadding; y: pitch.topPadding + pitch.availableHeight / 2 - 2; width: pitch.availableWidth; height: 4; radius: 2; color: "#DFE8E3"; Rectangle { width: pitch.visualPosition * parent.width; height: parent.height; radius: 2; color: T.Theme.accent } }
                                handle: Rectangle { x: pitch.leftPadding + pitch.visualPosition * (pitch.availableWidth - width); y: pitch.topPadding + pitch.availableHeight / 2 - height / 2; width: 15; height: 15; radius: 8; color: T.Theme.accent }
                            }
                            Text { text: qsTr("%1%2 半音").arg(page.vm.pitch > 0 ? "+" : "").arg(page.vm.pitch); color: T.Theme.accent; font.pixelSize: T.Theme.fontBody; Layout.preferredWidth: 63; horizontalAlignment: Text.AlignRight }
                        }
                        Rectangle { Layout.fillWidth: true; height: 1; color: T.Theme.border }
                        RowLayout {
                            Text { text: qsTr("快捷键"); color: T.Theme.text; font.pixelSize: T.Theme.fontBody }
                            Item { Layout.fillWidth: true }
                            Text { text: qsTr("尚未开放"); color: T.Theme.muted; font.pixelSize: T.Theme.fontLabel }
                        }
                    }
                }
                Panel {
                    Layout.fillWidth: true; implicitHeight: dataRow.implicitHeight + 46
                    RowLayout {
                        id: dataRow
                        anchors.fill: parent; anchors.margins: 23; spacing: 20
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 9
                            RowLayout {
                                Glyph { name: "folder"; stroke: T.Theme.accent; width: 18; height: 18 }
                                Text { text: qsTr("数据位置"); color: T.Theme.text; font.pixelSize: T.Theme.fontBody; font.weight: Font.DemiBold }
                            }
                            Text { text: page.vm.dataDirectory; color: T.Theme.secondary; font.pixelSize: 10; elide: Text.ElideMiddle; Layout.fillWidth: true }
                        }
                        StudioButton { text: qsTr("打开数据文件夹"); iconName: "folder"; onClicked: page.vm.openDataDirectory() }
                    }
                }
                Panel {
                    Layout.fillWidth: true
                    implicitHeight: advancedColumn.implicitHeight + 46
                    ColumnLayout {
                        id: advancedColumn
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.margins: 23
                        spacing: 21
                        RowLayout {
                            Glyph { name: "settings"; stroke: T.Theme.accent; width: 18; height: 18 }
                            Text { text: qsTr("高级与诊断"); color: T.Theme.text; font.pixelSize: T.Theme.fontBody; font.weight: Font.DemiBold }
                            Item { Layout.fillWidth: true }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 20
                            RowLayout {
                                ColumnLayout { spacing: T.Theme.spaceTight; Text { text: qsTr("音频块长度"); color: T.Theme.text; font.pixelSize: T.Theme.fontBody } Text { text: qsTr("较小的音频块响应更快，需要更充足的处理余量。"); color: T.Theme.secondary; font.pixelSize: T.Theme.fontCaption; wrapMode: Text.Wrap; Layout.fillWidth: true } }
                                Item { Layout.fillWidth: true }
                                DeviceSelect { devices: page.supportedBlocks(); selectedId: page.vm.blockMs; enabled: page.adjustable; implicitWidth: 130; onDeviceSelected: function(id) { page.vm.setBlock(id); } }
                            }
                            Rectangle { Layout.fillWidth: true; height: 1; color: T.Theme.border }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 28
                                Metric { label: qsTr("处理耗时（95% 的音频块）"); value: page.metric("processing_p95_ms", 1); unit: qsTr("毫秒"); Layout.fillWidth: true }
                                Metric { label: qsTr("输出缺失帧"); value: page.metric("underrun_frames"); unit: qsTr("帧"); Layout.fillWidth: true }
                                Metric { label: qsTr("输入/输出丢弃帧"); value: page.metric("dropped_frames"); unit: qsTr("帧"); Layout.fillWidth: true }
                                Metric { label: qsTr("输入队列峰值"); value: page.metric("input_queue_max"); unit: qsTr("帧"); Layout.fillWidth: true }
                            }
                            Text { text: qsTr("这些数据统计变声引擎的分块处理和缓冲，不代表麦克风到游戏的总延迟。数据单位为帧，保留最近一次会话的数据。"); color: T.Theme.muted; font.pixelSize: 10; Layout.fillWidth: true; wrapMode: Text.Wrap }
                            LevelMeter { Layout.fillWidth: true; level: page.vm.inputLevel; label: qsTr("输入"); activeColor: T.Theme.audioCyan }
                            LevelMeter { Layout.fillWidth: true; level: page.vm.outputLevel; label: qsTr("输出"); activeColor: T.Theme.accent }
                            RowLayout {
                                StudioButton { text: qsTr("导出诊断报告"); iconName: "download"; enabled: page.vm.exportDiagnostics !== undefined; onClicked: page.vm.exportDiagnostics() }
                                StudioButton { text: qsTr("打开日志文件夹"); iconName: "folder"; enabled: page.vm.openLogsDirectory !== undefined; onClicked: page.vm.openLogsDirectory() }
                                Item { Layout.fillWidth: true }
                            }
                        }
                    }
                }
                Panel {
                    Layout.fillWidth: true; implicitHeight: aboutRow.implicitHeight + 46
                    RowLayout {
                        id: aboutRow
                        anchors.fill: parent; anchors.margins: 23
                        ColumnLayout { spacing: T.Theme.spaceTight; Text { text: qsTr("关于 VoxSoloCYF"); color: T.Theme.text; font.pixelSize: T.Theme.fontBody; font.weight: Font.DemiBold } Text { text: qsTr("本地实时变声"); color: T.Theme.secondary; font.pixelSize: T.Theme.fontLabel } }
                        Item { Layout.fillWidth: true }
                        Text { text: page.vm.appVersion !== undefined ? page.vm.appVersion : qsTr("版本信息待连接"); color: T.Theme.muted; font.pixelSize: 11; elide: Text.ElideRight }
                    }
                }
                Item { Layout.preferredHeight: 5 }
            }
        }
    }
}
