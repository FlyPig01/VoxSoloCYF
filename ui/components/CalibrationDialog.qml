pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../theme" as T

Dialog {
    id: dialog
    objectName: "calibrationDialog"
    required property var vm
    readonly property string stage: vm.calibrationStage
    readonly property bool recording: stage === "recording"
    readonly property bool results: stage === "results"
    readonly property bool waiting: stage === "cancelling" || stage === "applying"
    readonly property bool showScript: stage === "setup" || recording
    property int remainingSeconds: 0

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: Math.min(536, parent.width - 48)
    padding: 24
    modal: true
    focus: true
    closePolicy: Popup.NoAutoClose

    Shortcut {
        sequence: "Esc"
        enabled: dialog.opened && !dialog.waiting
        onActivated: dialog.vm.cancelCalibration(false)
    }

    Timer {
        id: countdown
        interval: 1000
        repeat: true
        running: dialog.recording && dialog.remainingSeconds > 0
        onTriggered: dialog.remainingSeconds--
    }

    background: Panel {}

    Connections {
        target: dialog.vm
        function onChanged() {
            if (dialog.visible && dialog.stage === "closed")
                dialog.close()
        }
    }

    contentItem: ColumnLayout {
        spacing: T.Theme.spaceMedium

        RowLayout {
            Layout.fillWidth: true
            spacing: T.Theme.spaceSmall
            Glyph {
                name: "wave"
                stroke: T.Theme.accent
                Layout.preferredWidth: 24
                Layout.preferredHeight: 24
            }
            Text {
                text: qsTr("一键调整音色")
                color: T.Theme.text
                font.pixelSize: T.Theme.fontPageTitle
                font.weight: Font.DemiBold
                Layout.fillWidth: true
            }
        }

        Text {
            visible: dialog.stage === "setup"
            text: qsTr("用平时聊天的语速读两句话，约 13 秒。软件会比较几种设置，再请你试听。")
            color: T.Theme.secondary
            font.pixelSize: T.Theme.fontBody
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }

        Rectangle {
            visible: dialog.showScript
            Layout.fillWidth: true
            implicitHeight: scriptText.implicitHeight + 28
            radius: T.Theme.radiusSmall
            color: T.Theme.subtle

            Text {
                id: scriptText
                anchors.fill: parent
                anchors.margins: 14
                text: dialog.vm.calibrationScript
                textFormat: Text.PlainText
                color: T.Theme.text
                font.pixelSize: T.Theme.fontSection
                lineHeight: 1.35
                wrapMode: Text.Wrap
                onTextChanged: {
                    dialog.remainingSeconds = dialog.vm.calibrationPromptSeconds
                    if (dialog.recording && dialog.remainingSeconds > 0)
                        countdown.restart()
                }
            }
        }

        StatusNotice {
            Layout.fillWidth: true
            text: dialog.stage === "setup" ? dialog.vm.calibrationDeviceHint : dialog.vm.calibrationMessage
            tone: dialog.stage === "failed" ? "warning" : "neutral"
        }

        ProgressBar {
            visible: dialog.stage === "processing" || dialog.waiting
            Layout.fillWidth: true
            from: 0
            to: 1
            value: dialog.vm.calibrationProgress
            indeterminate: dialog.waiting || value <= 0
            palette.highlight: T.Theme.accent
        }

        Text {
            visible: dialog.results
            text: qsTr("戴上耳机试听，选咬字清楚、听起来自然的一份。")
            color: T.Theme.secondary
            font.pixelSize: T.Theme.fontBody
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }

        Repeater {
            model: dialog.results ? dialog.vm.calibrationChoices : []
            delegate: Panel {
                id: candidate
                required property int index
                required property string modelData
                readonly property bool playing: dialog.vm.calibrationPlaying === modelData
                Layout.fillWidth: true
                implicitHeight: candidateRow.implicitHeight + 20
                border.color: playing ? T.Theme.accent : T.Theme.border

                RowLayout {
                    id: candidateRow
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: T.Theme.spaceSmall
                    Text {
                        text: qsTr("试听 %1").arg(candidate.index === 0 ? "A" : "B")
                        color: T.Theme.text
                        font.pixelSize: T.Theme.fontBody
                        font.weight: Font.DemiBold
                        Layout.fillWidth: true
                    }
                    StudioButton {
                        text: candidate.playing ? qsTr("播放中") : qsTr("播放")
                        iconName: "headphones"
                        compact: true
                        enabled: dialog.vm.canReviewCalibration
                        onClicked: dialog.vm.playCalibration(candidate.modelData)
                    }
                    StudioButton {
                        text: qsTr("用这份")
                        compact: true
                        tone: "primary"
                        enabled: dialog.vm.canReviewCalibration
                        onClicked: dialog.vm.applyCalibration(candidate.modelData)
                    }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            Text {
                visible: dialog.recording && dialog.remainingSeconds > 0
                text: qsTr("剩余 %1 秒").arg(dialog.remainingSeconds)
                color: T.Theme.accent
                font.pixelSize: T.Theme.fontBody
            }
            Item { Layout.fillWidth: true }
            StudioButton {
                objectName: "cancelCalibrationButton"
                text: dialog.results ? qsTr("都不合适") : qsTr("取消")
                tone: "subtle"
                enabled: dialog.results ? dialog.vm.canReviewCalibration : !dialog.waiting
                onClicked: dialog.vm.cancelCalibration(dialog.results)
            }
            StudioButton {
                objectName: "recordCalibrationButton"
                visible: dialog.stage === "setup" || dialog.stage === "failed"
                text: dialog.stage === "failed" ? qsTr("重新录音") : qsTr("开始录音")
                iconName: "microphone"
                tone: "primary"
                enabled: dialog.vm.canRecordCalibration
                onClicked: dialog.vm.recordCalibration()
            }
        }
    }
}
