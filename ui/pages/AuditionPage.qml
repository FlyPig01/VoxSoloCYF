pragma ComponentBehavior: Bound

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
            title: qsTr("试听")
            subtitle: qsTr("录一小段，再对比原声和变声。")
            StudioButton {
                text: qsTr("保存录音"); iconName: "download"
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
                        text: page.recording ? qsTr("正在录音") : page.vm.state === "loading" ? page.vm.message : qsTr("录一句话")
                        color: T.Theme.text; font.pixelSize: 15; font.weight: Font.DemiBold
                    }
                    Text {
                        text: page.recording ? qsTr("像平时聊天一样自然说话") : qsTr("最多 5 秒，录音默认只保留在内存中。")
                        color: T.Theme.secondary; font.pixelSize: 12; wrapMode: Text.Wrap; Layout.fillWidth: true
                    }
                    Text {
                        visible: page.recording
                        text: qsTr("%1 秒").arg(Math.max(0, 5 - Math.floor(page.vm.recordProgress * 5)))
                        color: T.Theme.audioCyan; font.pixelSize: 11; font.weight: Font.DemiBold
                    }
                }
                Item { Layout.fillWidth: true }
                StudioButton {
                    id: recordButton
                    text: page.recording ? qsTr("录音中") : page.vm.hasPreview ? qsTr("重新录制") : qsTr("开始录音")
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
                    {name:qsTr("原声"), kind:"original", note:qsTr("麦克风录下的声音"), icon:"wave", color:T.Theme.accent},
                    {name:qsTr("变声"), kind:"converted", note:qsTr("使用当前音色变声"), icon:"audio", color:T.Theme.audioCyan}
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
                                color: comparisonCard.playing ? comparisonCard.modelData.color : T.Theme.accentTint
                                Glyph { anchors.centerIn: parent; name: comparisonCard.modelData.icon; stroke: comparisonCard.playing ? "#FFFFFF" : comparisonCard.modelData.color; width: 17; height: 17 }
                            }
                            Text { text: comparisonCard.modelData.name; color: T.Theme.text; font.pixelSize: 14; font.weight: Font.DemiBold }
                            Item { Layout.fillWidth: true }
                            Text {
                                visible: comparisonCard.playing
                                text: qsTr("播放中")
                                color: comparisonCard.modelData.color; font.pixelSize: 10; font.weight: Font.DemiBold
                            }
                        }
                        Text {
                            text: page.vm.hasPreview ? comparisonCard.modelData.note : qsTr("录制后可播放")
                            color: T.Theme.secondary; font.pixelSize: 11
                        }
                        Item { Layout.fillHeight: true }
                        RowLayout {
                            Layout.fillWidth: true
                            ProgressRing {
                                visible: comparisonCard.playing
                                width: 34; height: 34
                                progress: page.vm.playProgress
                                activeColor: comparisonCard.modelData.color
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
                                Accessible.name: comparisonCard.playing ? qsTr("停止播放") : qsTr("播放%1").arg(comparisonCard.modelData.name)
                                id: playButton
                                ToolTip.visible: hovered || activeFocus
                                ToolTip.text: Accessible.name
                                enabled: comparisonCard.playing || page.canPlay
                                onClicked: page.vm.playPreview(comparisonCard.modelData.kind)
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
                                    color: !playButton.enabled ? "#EEF1F0" : comparisonCard.playing ? T.Theme.accent : playButton.hovered ? T.Theme.accentTint : T.Theme.surface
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
                text: qsTr("音高 %1%2 半音").arg(page.vm.pitch > 0 ? "+" : "").arg(page.vm.pitch)
                color: T.Theme.secondary; font.pixelSize: 11
            }
            Item { Layout.fillWidth: true }
            Text {
                text: qsTr("本次录音留在内存。重新录制或关闭软件会清除，点击“保存录音”才会写入文件。")
                color: T.Theme.muted; font.pixelSize: 11
            }
        }
        Item { Layout.fillHeight: true }
    }
}
