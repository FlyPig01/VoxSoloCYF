import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "components"

ApplicationWindow {
    id: window
    width: 1140
    height: 800
    minimumWidth: 1030
    minimumHeight: 730
    visible: true
    title: "VoxSolo · 实时声音工作台"
    color: "#101C27"
    font.family: "Microsoft YaHei UI"
    property int page: 0
    readonly property bool busy: ["loading", "recording", "playing"].indexOf(studio.state) >= 0
    readonly property bool running: studio.state === "running"
    readonly property bool adjustable: !busy && !running
    readonly property color mint: "#95DFC0"

    function metric(key, digits) {
        var value = studio.stats[key];
        return value === undefined || value === null ? "—" : Number(value).toFixed(digits || 0);
    }

    Rectangle {
        id: sidebar
        width: 190
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        color: "#0D1721"
        Rectangle { width: 1; anchors.right: parent.right; height: parent.height; color: "#25323D" }
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 22
            spacing: 0
            Row {
                spacing: 10
                Layout.topMargin: 9
                Rectangle {
                    width: 29; height: 29; radius: 8; color: "#95DFC0"
                    Row {
                        anchors.centerIn: parent; spacing: 3
                        Repeater {
                            model: [9, 17, 12]
                            Rectangle { width: 3; height: modelData; radius: 2; color: "#163B30"; anchors.verticalCenter: parent.verticalCenter }
                        }
                    }
                }
                Text { text: "VoxSolo"; font.pixelSize: 21; font.weight: Font.DemiBold; color: "#E3ECEE"; anchors.verticalCenter: parent.verticalCenter }
            }
            Text { text: "让声音，多一种可能"; color: "#6F8999"; font.pixelSize: 10; Layout.topMargin: 12; Layout.bottomMargin: 39 }
            Text { text: "工作台"; color: "#5E7786"; font.pixelSize: 10; Layout.bottomMargin: 13 }
            Repeater {
                model: [{name:"实时变声", icon:"◉"}, {name:"录音对比",icon:"◌"}, {name:"设备与设置",icon:"⊞"}]
                delegate: Rectangle {
                    required property int index
                    required property var modelData
                    Layout.fillWidth: true
                    Layout.preferredHeight: 45
                    Layout.bottomMargin: 8
                    radius: 9
                    color: window.page === index ? "#213A3D" : navMouse.containsMouse ? "#162733" : "transparent"
                    Rectangle { width: 3; height: 16; radius: 2; color: window.mint; visible: window.page === index; anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter }
                    Row {
                        spacing: 11; anchors.verticalCenter: parent.verticalCenter; anchors.left: parent.left; anchors.leftMargin: 14
                        Text { text: modelData.icon; font.pixelSize: 17; color: window.page === index ? window.mint : "#718997" }
                        Text { text: modelData.name; font.pixelSize: 12; color: window.page === index ? "#D7F0E7" : "#93A5B1"; anchors.verticalCenter: parent.verticalCenter }
                    }
                    MouseArea { id: navMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: window.page = index }
                }
            }
            Item { Layout.fillHeight: true }
            Rectangle {
                Layout.fillWidth: true; Layout.preferredHeight: 86; radius: 10; color: "#142630"; border.color: "#263F46"
                Column {
                    anchors.fill: parent; anchors.margins: 12; spacing: 8
                    Row { spacing: 6; Rectangle { width: 5; height: 5; radius: 3; color: window.mint; anchors.verticalCenter: parent.verticalCenter } Text { text: "本地声音处理"; color: "#A5CCBE"; font.pixelSize: 10 } }
                    Text { text: "语音在你的电脑上转换\n录音由你主动保存"; color: "#6E8C99"; font.pixelSize: 10; lineHeight: 1.4 }
                }
            }
            Text { text: "VoxSoloCYF  ·  测试版"; color: "#466271"; font.pixelSize: 9; Layout.topMargin: 18 }
        }
    }

    ColumnLayout {
        anchors.left: sidebar.right
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.margins: 28
        spacing: 20

        RowLayout {
            Layout.fillWidth: true
            Column {
                spacing: 6
                Text { text: ["实时变声", "录音对比", "设备与设置"][window.page]; color: "#E3EDF0"; font.pixelSize: 25; font.weight: Font.DemiBold }
                Text { text: ["从耳机试听开始，再把声音送入 VRChat。", "用同一句话，找到更适合你的声音。", "选好设备，让每一次启动都更轻松。"][window.page]; color: "#8198A7"; font.pixelSize: 11 }
            }
            Item { Layout.fillWidth: true }
            Rectangle {
                implicitWidth: statusRow.implicitWidth + 24; height: 31; radius: 16
                color: studio.state === "error" ? "#3A2B30" : "#19322F"
                border.color: studio.state === "error" ? "#6E4644" : "#2C4E43"
                Row {
                    id: statusRow; anchors.centerIn: parent; spacing: 7
                    Rectangle { width: 5; height: 5; radius: 3; color: studio.state === "error" ? "#E49A89" : window.mint; anchors.verticalCenter: parent.verticalCenter }
                    Text { text: studio.previewMode ? "界面预览" : studio.state === "error" ? "需要处理" : window.running ? "变声进行中" : studio.state === "loading" ? "引擎准备中" : studio.connected ? "本地引擎已连接" : "等待连接"; color: studio.state === "error" ? "#E7A99B" : "#A5CDBB"; font.pixelSize: 10 }
                }
            }
        }

        StackLayout {
            currentIndex: window.page
            Layout.fillWidth: true
            Layout.fillHeight: true

            ColumnLayout {
                spacing: 18
                RowLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    spacing: 18
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        radius: 14; color: "#182A37"; border.color: "#2B3D48"
                        ColumnLayout {
                            anchors.fill: parent; anchors.margins: 22; spacing: 14
                            RowLayout {
                                Text { text: "声音通道"; color: "#D8E6EA"; font.pixelSize: 14; font.weight: Font.DemiBold }
                                Item { Layout.fillWidth: true }
                                Text { text: "01  /  AUDIO ROUTING"; color: "#526E7D"; font.family: "Consolas"; font.pixelSize: 9 }
                            }
                            SectionLabel { text: "耳机麦克风"; Layout.topMargin: 5 }
                            DeviceSelect { Layout.fillWidth: true; devices: studio.inputs; selectedId: studio.inputDevice; enabled: window.adjustable; onDeviceSelected: function(id) { studio.setInput(id); } }
                            LevelMeter { Layout.fillWidth: true; level: studio.inputLevel; label: "输入" }
                            RowLayout {
                                Layout.fillWidth: true
                                SectionLabel { text: "声音发送到" }
                                Item { Layout.fillWidth: true }
                                Text { text: "建议先用耳机试听"; color: "#5E8590"; font.pixelSize: 10 }
                            }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 8
                                Repeater {
                                    model: [{key:"headphones",label:"◉  耳机试听"},{key:"cable",label:"↗  VRChat"}]
                                    delegate: Rectangle {
                                        required property var modelData
                                        Layout.fillWidth: true; height: 43; radius: 8
                                        color: studio.mode === modelData.key ? "#263F40" : "#132531"
                                        border.color: studio.mode === modelData.key ? "#7DBBA2" : "#344650"
                                        Text { anchors.centerIn: parent; text: modelData.label; color: studio.mode === modelData.key ? "#BCE5D1" : "#8DA4B0"; font.pixelSize: 12 }
                                        MouseArea { anchors.fill: parent; enabled: window.adjustable; cursorShape: Qt.PointingHandCursor; onClicked: studio.setMode(modelData.key) }
                                    }
                                }
                            }
                            DeviceSelect { Layout.fillWidth: true; devices: studio.outputs; selectedId: studio.mode === "cable" ? studio.cableDevice : studio.outputDevice; enabled: window.adjustable && studio.mode === "headphones"; onDeviceSelected: function(id) { studio.setOutput(id); } }
                            Text { text: studio.mode === "cable" ? "在 VRChat 麦克风中选择 CABLE Output。" : "佩戴耳机，避免外放声音被麦克风再次收录。"; color: "#78939F"; font.pixelSize: 10; wrapMode: Text.Wrap; Layout.fillWidth: true }
                            Item { Layout.fillHeight: true; Layout.minimumHeight: 3 }
                            LevelMeter { Layout.fillWidth: true; level: studio.outputLevel; label: "输出"; activeColor: "#8ABBD3" }
                            StudioButton {
                                Layout.fillWidth: true
                                text: window.running ? "■  停止变声" : studio.state === "loading" ? "声音引擎准备中…" : "开始实时变声  →"
                                tone: window.running ? "danger" : "primary"
                                enabled: !window.busy && (studio.connected || studio.previewMode)
                                onClicked: studio.toggleSession()
                            }
                        }
                    }
                    Rectangle {
                        Layout.preferredWidth: 288; Layout.fillHeight: true; radius: 14; color: "#182A37"; border.color: "#2B3D48"
                        ColumnLayout {
                            anchors.fill: parent; anchors.margins: 22; spacing: 14
                            RowLayout {
                                Text { text: "当前音色"; color: "#D8E6EA"; font.pixelSize: 14; font.weight: Font.DemiBold }
                                Item { Layout.fillWidth: true }
                                Text { text: "VOICE"; color: "#526E7D"; font.family: "Consolas"; font.pixelSize: 9 }
                            }
                            Rectangle {
                                Layout.fillWidth: true; Layout.preferredHeight: 125; radius: 11; color: "#1D343E"; border.color: "#324C52"
                                ColumnLayout {
                                    anchors.fill: parent; anchors.margins: 16; spacing: 7
                                    RowLayout {
                                        Rectangle { width: 28; height: 28; radius: 8; color: "#35564F"; Text { anchors.centerIn: parent; text: "声"; color: "#AFE1C9"; font.pixelSize: 13 } }
                                        Item { Layout.fillWidth: true }
                                        Text { text: "RVC v2"; color: "#88ABAD"; font.family: "Consolas"; font.pixelSize: 10 }
                                    }
                                    Text { text: "p231 · 女声"; color: "#D4E9E6"; font.pixelSize: 19; font.weight: Font.DemiBold }
                                    Text { text: "开发测试音色 / 可调整音高"; color: "#779A9D"; font.pixelSize: 10 }
                                }
                            }
                            RowLayout {
                                SectionLabel { text: "音高调整" }
                                Item { Layout.fillWidth: true }
                                Text { text: (studio.pitch > 0 ? "+" : "") + studio.pitch + " 半音"; color: window.mint; font.pixelSize: 12; font.family: "Consolas" }
                            }
                            Slider {
                                id: pitchSlider
                                Layout.fillWidth: true; from: -12; to: 12; stepSize: 1; value: studio.pitch
                                enabled: !window.busy
                                onMoved: studio.setPitch(Math.round(value))
                                background: Rectangle { x: pitchSlider.leftPadding; y: pitchSlider.topPadding + pitchSlider.availableHeight / 2 - 2; width: pitchSlider.availableWidth; height: 4; radius: 2; color: "#344953"; Rectangle { width: pitchSlider.visualPosition * parent.width; height: 4; radius: 2; color: "#80BEA6" } }
                                handle: Rectangle { x: pitchSlider.leftPadding + pitchSlider.visualPosition * (pitchSlider.availableWidth - width); y: pitchSlider.topPadding + pitchSlider.availableHeight / 2 - height / 2; width: 15; height: 15; radius: 8; color: "#B4E6D1"; border.color: "#31564B" }
                            }
                            RowLayout { Text { text: "−12"; color: "#5E7A89"; font.family: "Consolas"; font.pixelSize: 9 } Item { Layout.fillWidth: true } Text { text: "+12"; color: "#5E7A89"; font.family: "Consolas"; font.pixelSize: 9 } }
                            Text { text: "先保持自然说话，再小幅调整音高。\n不同设置可以用录音对比试听。"; color: "#7B96A3"; font.pixelSize: 10; lineHeight: 1.5; wrapMode: Text.Wrap; Layout.fillWidth: true }
                            Item { Layout.fillHeight: true }
                            Rectangle {
                                Layout.fillWidth: true; height: 47; radius: 8; color: "#132630"
                                RowLayout { anchors.fill: parent; anchors.margins: 12; Text { text: "处理块"; color: "#7E99A5"; font.pixelSize: 10 } Item { Layout.fillWidth: true } Text { text: studio.blockMs + " ms"; color: "#B1C8D0"; font.family: "Consolas"; font.pixelSize: 12 } }
                            }
                        }
                    }
                }
                Rectangle {
                    Layout.fillWidth: true; Layout.preferredHeight: 103; radius: 13; color: "#152733"; border.color: "#293E48"
                    RowLayout {
                        anchors.fill: parent; anchors.margins: 22; spacing: 25
                        Metric { label: "处理耗时 · p95"; value: window.metric("processing_p95_ms", 1); unit: "ms"; Layout.fillWidth: true }
                        Rectangle { width: 1; height: 39; color: "#30434D" }
                        Metric { label: "欠载帧"; value: window.metric("underrun_frames"); unit: "frames"; Layout.fillWidth: true }
                        Rectangle { width: 1; height: 39; color: "#30434D" }
                        Metric { label: "丢弃帧"; value: window.metric("dropped_frames"); unit: "frames"; Layout.fillWidth: true }
                        Rectangle { width: 1; height: 39; color: "#30434D" }
                        ColumnLayout { spacing: 6; Text { text: "一次录音，前后对比"; color: "#B7CBD1"; font.pixelSize: 11 } StudioButton { text: "打开录音对比  ↗"; compact: true; onClicked: window.page = 1 } }
                    }
                }
            }

            Rectangle {
                color: "#182A37"; radius: 14; border.color: "#2B3D48"
                ColumnLayout {
                    anchors.fill: parent; anchors.margins: 28; spacing: 23
                    RowLayout {
                        Column { spacing: 7; Text { text: "听见声音的变化"; color: "#DCE9EB"; font.pixelSize: 20; font.weight: Font.DemiBold } Text { text: "准备好后录制 5 秒自然说话，在同一段内容里比较原声与变声。"; color: "#7F99A6"; font.pixelSize: 11 } }
                        Item { Layout.fillWidth: true }
                        Text { text: "A / B"; color: "#4C6D7E"; font.family: "Consolas"; font.pixelSize: 29 }
                    }
                    Rectangle {
                        Layout.fillWidth: true; Layout.preferredHeight: 153; radius: 12; color: "#102530"; border.color: "#29434B"
                        Column {
                            anchors.centerIn: parent; spacing: 13
                            Row {
                                anchors.horizontalCenter: parent.horizontalCenter; height: 39; spacing: 4
                                Repeater {
                                    model: 49
                                    Rectangle {
                                        width: 4; radius: 2; anchors.verticalCenter: parent.verticalCenter
                                        height: studio.hasPreview ? 7 + Math.abs(Math.sin(index * .72) * Math.cos(index * .21)) * 31 : 3
                                        color: studio.hasPreview ? "#83CDB2" : "#38515F"
                                    }
                                }
                            }
                            Text { anchors.horizontalCenter: parent.horizontalCenter; text: studio.hasPreview ? "试听片段已准备好" : studio.state === "recording" ? "正在录音，请自然说话…" : "还没有录音 · 点击下方开始"; color: "#7F9EAA"; font.pixelSize: 11 }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 12
                        StudioButton { text: studio.state === "recording" ? "正在录音…" : studio.hasPreview ? "重新录制并转换" : "●  录制 5 秒并转换"; tone: "primary"; enabled: window.adjustable && (studio.connected || studio.previewMode); onClicked: studio.recordPreview() }
                        Item { Layout.fillWidth: true }
                        Text { text: "当前音高 " + (studio.pitch > 0 ? "+" : "") + studio.pitch; color: "#7E9CA8"; font.pixelSize: 11 }
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 16
                        Repeater {
                            model: [{name:"A · 原始声音",note:"麦克风录下的声音",kind:"original"},{name:"B · 变声结果",note:"p231 音色转换后的声音",kind:"converted"}]
                            delegate: Rectangle {
                                required property var modelData
                                Layout.fillWidth: true; height: 111; color: "#1E3440"; radius: 11; border.color: "#344B56"
                                RowLayout {
                                    anchors.fill: parent; anchors.margins: 17; spacing: 12
                                    Column { spacing: 9; Text { text: modelData.name; color: "#D7E6E8"; font.pixelSize: 13 } Text { text: modelData.note; color: "#7995A3"; font.pixelSize: 10 } }
                                    Item { Layout.fillWidth: true }
                                    StudioButton { text: "▶ 播放"; compact: true; enabled: studio.hasPreview && window.adjustable; onClicked: studio.playPreview(modelData.kind) }
                                }
                            }
                        }
                    }
                    Item { Layout.fillHeight: true }
                    RowLayout {
                        Text { text: "只在你主动录制时采集，保存后可在软件数据目录找到。"; color: "#6F8D9C"; font.pixelSize: 10; Layout.fillWidth: true; wrapMode: Text.Wrap }
                        StudioButton { text: "保存试听文件"; enabled: studio.hasPreview && window.adjustable; onClicked: studio.savePreview() }
                    }
                }
            }

            Rectangle {
                color: "#182A37"; radius: 14; border.color: "#2B3D48"
                ColumnLayout {
                    anchors.fill: parent; anchors.margins: 28; spacing: 17
                    RowLayout { Text { text: "音频设备"; color: "#D8E7EA"; font.pixelSize: 17; font.weight: Font.DemiBold } Item { Layout.fillWidth: true } StudioButton { text: "↻  刷新设备"; compact: true; enabled: window.adjustable; onClicked: studio.refreshDevices() } }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 20
                        ColumnLayout { Layout.fillWidth: true; spacing: 9; SectionLabel { text: "输入麦克风" } DeviceSelect { Layout.fillWidth: true; devices: studio.inputs; selectedId: studio.inputDevice; enabled: window.adjustable; onDeviceSelected: function(id) { studio.setInput(id); } } }
                        ColumnLayout { Layout.fillWidth: true; spacing: 9; SectionLabel { text: "耳机与试听输出" } DeviceSelect { Layout.fillWidth: true; devices: studio.outputs; selectedId: studio.outputDevice; enabled: window.adjustable; onDeviceSelected: function(id) { studio.setOutput(id); } } }
                    }
                    Rectangle { Layout.fillWidth: true; height: 1; color: "#2D434D"; Layout.topMargin: 5; Layout.bottomMargin: 5 }
                    Text { text: "实时处理"; color: "#D8E7EA"; font.pixelSize: 17; font.weight: Font.DemiBold }
                    RowLayout {
                        ColumnLayout { spacing: 7; Text { text: "音频块长度"; color: "#B9CDD4"; font.pixelSize: 12 } Text { text: "先用 250 ms 确认稳定，再尝试更小的音频块。"; color: "#7593A2"; font.pixelSize: 10 } }
                        Item { Layout.fillWidth: true }
                        DeviceSelect {
                            devices: [{id:250,name:"250 ms"},{id:200,name:"200 ms"},{id:160,name:"160 ms"},{id:120,name:"120 ms"}]
                            selectedId: studio.blockMs; enabled: window.adjustable
                            implicitWidth: 135; implicitHeight: 39
                            onDeviceSelected: function(id) { studio.setBlock(id); }
                        }
                    }
                    RowLayout {
                        ColumnLayout { spacing: 7; Text { text: "发送到 VRChat 时，同时监听"; color: "#B9CDD4"; font.pixelSize: 12 } Text { text: "通过耳机听到转换结果；会增加一条播放输出。"; color: "#7593A2"; font.pixelSize: 10 } }
                        Item { Layout.fillWidth: true }
                        Switch {
                            id: monitorSwitch
                            checked: studio.monitoring; enabled: window.adjustable
                            onToggled: studio.setMonitoring(checked)
                            indicator: Rectangle {
                                width: 44; height: 24; radius: 12
                                color: monitorSwitch.checked ? "#6BA88E" : "#334B58"
                                border.color: monitorSwitch.checked ? "#8FD0AF" : "#49616C"
                                Rectangle { x: monitorSwitch.checked ? 22 : 3; y: 3; width: 18; height: 18; radius: 9; color: monitorSwitch.checked ? "#D8F0E4" : "#9BAFB7"; Behavior on x { NumberAnimation { duration: 110 } } }
                            }
                        }
                    }
                    Rectangle {
                        Layout.fillWidth: true; Layout.preferredHeight: 75; color: "#19343A"; radius: 9; border.color: "#2A5052"
                        Column { anchors.fill: parent; anchors.margins: 14; spacing: 8; Text { text: studio.cableDevice >= 0 ? "✓  已检测到虚拟音频线" : "未检测到 VB-CABLE"; color: "#A5D5C4"; font.pixelSize: 11 } Text { text: "软件 → CABLE Input；VRChat 麦克风 → CABLE Output。"; color: "#769A9C"; font.pixelSize: 10 } }
                    }
                    Item { Layout.fillHeight: true }
                    Rectangle { Layout.fillWidth: true; height: 1; color: "#2D434D" }
                    RowLayout {
                        ColumnLayout { spacing: 6; Text { text: "软件数据目录"; color: "#B9CDD4"; font.pixelSize: 12 } Text { text: studio.dataDirectory; color: "#638696"; font.pixelSize: 10; elide: Text.ElideMiddle; Layout.maximumWidth: 440 } }
                        Item { Layout.fillWidth: true }
                        StudioButton { text: "打开文件夹  ↗"; compact: true; onClicked: studio.openDataDirectory() }
                    }
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            Rectangle { width: 5; height: 5; radius: 3; color: studio.state === "error" ? "#E4A18D" : "#5E9E8E" }
            Text { text: studio.message; color: studio.state === "error" ? "#DFA18F" : "#7994A3"; font.pixelSize: 10; elide: Text.ElideRight; Layout.fillWidth: true }
            Text { text: "LOCAL  /  48 kHz"; color: "#466575"; font.family: "Consolas"; font.pixelSize: 9 }
        }
    }

    Rectangle {
        visible: studio.toast.length > 0
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom; anchors.bottomMargin: 25
        width: Math.min(toastText.implicitWidth + 38, window.width - 80)
        height: toastText.implicitHeight + 28
        color: "#2D494C"; border.color: "#6D9F91"; radius: 10; z: 100
        Text { id: toastText; anchors.centerIn: parent; width: Math.min(implicitWidth, window.width - 120); text: studio.toast; wrapMode: Text.Wrap; color: "#DCEFE7"; font.pixelSize: 11 }
    }
}
