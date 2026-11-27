import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "settingsPage"
    required property var vm
    property bool pttCapturing: false
    readonly property bool adjustable: ["running", "preparing", "cancelling", "stopping", "loading"].indexOf(vm.state) < 0
    function metric(key, digits) {
        var value = vm.stats[key];
        return value === undefined || value === null ? "—" : Number(value).toFixed(digits || 0);
    }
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

    ColumnLayout {
        anchors.fill: parent; spacing: 22
        PageHeader { Layout.fillWidth: true; title: qsTr("设置") }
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
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 9
                                SectionLabel { text: qsTr("实体麦克风") }
                                DeviceSelect {
                                    Layout.fillWidth: true
                                    devices: page.vm.inputs
                                    selectedId: page.vm.inputDevice
                                    enabled: page.adjustable
                                    placeholder: qsTr("请选择麦克风")
                                    onDeviceSelected: function(id) { page.vm.setInput(id); }
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 9
                                SectionLabel { text: qsTr("监听耳机") }
                                DeviceSelect {
                                    Layout.fillWidth: true
                                    devices: page.vm.outputs
                                    selectedId: page.vm.outputDevice
                                    enabled: page.adjustable
                                    placeholder: qsTr("请选择耳机")
                                    onDeviceSelected: function(id) { page.vm.setOutput(id); }
                                }
                            }
                        }
                        Text {
                            visible: !page.adjustable
                            text: qsTr("停止输出后可切换麦克风或耳机。")
                            color: T.Theme.muted; font.pixelSize: T.Theme.fontCaption; Layout.fillWidth: true; wrapMode: Text.Wrap
                        }
                    }
                }
                Panel {
                    Layout.fillWidth: true; implicitHeight: pttColumn.implicitHeight + 46
                    ColumnLayout {
                        id: pttColumn
                        anchors.fill: parent; anchors.margins: 23; spacing: 12
                        RowLayout {
                            Glyph {
                                name: "microphone"
                                stroke: T.Theme.accent
                                Layout.preferredWidth: 19
                                Layout.preferredHeight: 19
                            }
                            Text { text: qsTr("GPU 发言键"); color: T.Theme.text; font.pixelSize: T.Theme.fontSection; font.weight: Font.DemiBold }
                            Item { Layout.fillWidth: true }
                            Text { text: qsTr("整段录音，松手后转换"); color: T.Theme.muted; font.pixelSize: T.Theme.fontCaption }
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 16
                            Rectangle {
                                id: pttKeyButton
                                objectName: "pttKeyButton"
                                Layout.preferredWidth: 150
                                Layout.preferredHeight: 38
                                radius: 8
                                color: pttKeyMouse.containsMouse && page.adjustable ? T.Theme.accentTint : T.Theme.subtle
                                border.color: page.pttCapturing ? T.Theme.accent
                                    : pttKeyMouse.containsMouse && page.adjustable ? T.Theme.accent : T.Theme.strongBorder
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
                                    id: pttKeyMouse
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    enabled: page.adjustable
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: {
                                        page.pttCapturing = true;
                                        pttKeyButton.forceActiveFocus();
                                    }
                                }
                            }
                            Text {
                                Layout.fillWidth: true
                                text: qsTr("点左侧按键，直接按下想用的键或组合键；按住它说话，松开后自动转换。不要和游戏或 VRChat 用同一个组合键。")
                                color: T.Theme.secondary
                                font.pixelSize: T.Theme.fontMeta
                                wrapMode: Text.Wrap
                            }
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
