import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "auditionPage"
    required property var vm
    readonly property bool idle: ["idle", "error"].indexOf(vm.state) >= 0
    readonly property bool recording: vm.state === "recording"
    readonly property bool canRecord: vm.canRecord !== undefined ? vm.canRecord : (vm.connected && idle && vm.inputDevice >= 0)
    readonly property bool canPlay: vm.hasPreview && idle && (vm.connected || vm.previewMode) && vm.outputDevice >= 0

    ColumnLayout {
        anchors.fill: parent
        spacing: 18
        PageHeader {
            Layout.fillWidth: true
            title: "试听"
            subtitle: "录一小段，再对比原声和变声。"
            StudioButton {
                text: "保存录音"; iconName: "download"
                enabled: page.vm.hasPreview && page.idle && page.vm.connected
                onClicked: page.vm.savePreview()
            }
        }

        Panel {
            Layout.fillWidth: true
            implicitHeight: 142
            RowLayout {
                anchors.fill: parent
                anchors.margins: 20
                spacing: 18
                Item {
                    width: 70; height: 70
                    ProgressRing {
                        anchors.fill: parent
                        progress: page.vm.recordProgress
                        activeColor: page.recording ? T.Theme.audioCyan : T.Theme.accent
                        thickness: 4
                    }
                    Glyph {
                        anchors.centerIn: parent
                        name: "microphone"
                        stroke: page.recording ? T.Theme.audioCyan : T.Theme.accent
                        width: 24; height: 24
                    }
                }
                ColumnLayout {
                    spacing: 6
                    Text {
                        text: page.recording ? "正在录音" : page.vm.state === "loading" ? page.vm.message : "录一句话"
                        color: T.Theme.text; font.pixelSize: 15; font.weight: Font.DemiBold
                    }
                    Text {
                        text: page.recording ? "像平时聊天一样自然说话" : "最多 5 秒，录音默认只保留在内存中。"
                        color: T.Theme.secondary; font.pixelSize: 12; wrapMode: Text.Wrap; Layout.fillWidth: true
                    }
                    Text {
                        visible: page.recording
                        text: Math.max(0, 5 - Math.floor(page.vm.recordProgress * 5)) + " 秒"
                        color: T.Theme.audioCyan; font.pixelSize: 11; font.weight: Font.DemiBold
                    }
                }
                Item { Layout.fillWidth: true }
                StudioButton {
                    id: recordButton
                    text: page.recording ? "录音中" : page.vm.hasPreview ? "重新录制" : "开始录音"
                    iconName: "microphone"
                    tone: "primary"
                    enabled: !page.recording && (page.canRecord || page.vm.previewMode)
                    onClicked: page.vm.recordPreview()
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 14
            Repeater {
                model: [
                    {name:"原声", kind:"original", note:"麦克风录下的声音", icon:"wave", color:T.Theme.accent},
                    {name:"变声", kind:"converted", note:"使用当前音色转换", icon:"audio", color:T.Theme.audioCyan}
                ]
                delegate: Panel {
                    id: comparisonCard
                    required property var modelData
                    readonly property bool playing: page.vm.state === "playing" && page.vm.playingKind === modelData.kind
                    Layout.fillWidth: true
                    implicitHeight: 194
                    border.color: playing ? modelData.color : T.Theme.border
                    border.width: playing ? 2 : 1
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 18
                        spacing: 12
                        RowLayout {
                            Layout.fillWidth: true
                            Rectangle {
                                width: 29; height: 29; radius: 9
                                color: comparisonCard.playing ? modelData.color : T.Theme.accentTint
                                Glyph { anchors.centerIn: parent; name: modelData.icon; stroke: comparisonCard.playing ? "#FFFFFF" : modelData.color; width: 17; height: 17 }
                            }
                            Text { text: modelData.name; color: T.Theme.text; font.pixelSize: 14; font.weight: Font.DemiBold }
                            Item { Layout.fillWidth: true }
                            Text {
                                visible: comparisonCard.playing
                                text: "播放中"
                                color: modelData.color; font.pixelSize: 10; font.weight: Font.DemiBold
                            }
                        }
                        Text {
                            text: page.vm.hasPreview ? modelData.note : "录制后可播放"
                            color: T.Theme.secondary; font.pixelSize: 11
                        }
                        Item { Layout.fillHeight: true }
                        RowLayout {
                            Layout.fillWidth: true
                            ProgressRing {
                                visible: comparisonCard.playing
                                width: 34; height: 34
                                progress: page.vm.playProgress
                                activeColor: modelData.color
                                thickness: 3
                            }
                            Glyph {
                                visible: !comparisonCard.playing
                                name: "wave"; stroke: T.Theme.border
                                width: 34; height: 20
                            }
                            Item { Layout.fillWidth: true }
                            Button {
                                width: 40; height: 40
                                hoverEnabled: true
                                Accessible.name: comparisonCard.playing ? "停止播放" : "播放" + modelData.name
                                ToolTip.visible: hovered || activeFocus
                                ToolTip.text: Accessible.name
                                enabled: comparisonCard.playing || page.canPlay
                                onClicked: page.vm.playPreview(modelData.kind)
                                contentItem: Item {
                                    Glyph {
                                        anchors.centerIn: parent
                                        name: comparisonCard.playing ? "stop" : "play"
                                        stroke: comparisonCard.playing ? "#FFFFFF" : T.Theme.accent
                                        width: 17; height: 17
                                    }
                                }
                                background: Rectangle {
                                    radius: 20
                                    color: !parent.enabled ? "#EEF1F0" : comparisonCard.playing ? T.Theme.accent : parent.hovered ? T.Theme.accentTint : T.Theme.surface
                                    border.width: comparisonCard.playing ? 0 : 1
                                    border.color: T.Theme.strongBorder
                                    Behavior on color { ColorAnimation { duration: 110 } }
                                }
                            }
                        }
                    }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            Glyph { name: "settings"; stroke: T.Theme.muted; width: 15; height: 15 }
            Text {
                text: "音高 " + (page.vm.pitch > 0 ? "+" : "") + page.vm.pitch + " 半音"
                color: T.Theme.secondary; font.pixelSize: 11
            }
            Item { Layout.fillWidth: true }
            Text {
                text: "试听文件不会自动保存"
                color: T.Theme.muted; font.pixelSize: 11
            }
        }
        Item { Layout.fillHeight: true }
    }
}
