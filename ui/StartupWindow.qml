pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "components"
import "theme" as T

Window {
    id: startupWindow
    objectName: "voxsoloStartupWindow"
    required property var appBridge
    property bool closeToTray: false
    readonly property bool failed: appBridge.startupError.length > 0
    width: 376
    height: content.implicitHeight + 2 * T.Theme.spaceMedium
    flags: Qt.Window | Qt.FramelessWindowHint
    color: "transparent"
    visible: false
    title: "VoxSoloCYF"

    onClosing: function(event) {
        if (startupWindow.closeToTray && startupWindow.appBridge.trayAvailable) {
            event.accepted = false;
            startupWindow.appBridge.hideToTray();
        }
    }

    ColumnLayout {
        id: content
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.margins: T.Theme.spaceMedium
        spacing: 9

        Item {
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: 190
            Layout.preferredHeight: 190

            VoiceWave {
                objectName: "startupVoiceWave"
                anchors.fill: parent
                waveState: "preparing"
                motionEnabled: startupWindow.visible && startupWindow.visibility !== Window.Minimized
                               && !startupWindow.failed && !startupWindow.appBridge.startupReady
            }
            Image {
                anchors.centerIn: parent
                width: 66
                height: 66
                source: "assets/app-icon.svg"
                sourceSize.width: 132
                sourceSize.height: 132
                fillMode: Image.PreserveAspectFit
            }
        }

        Label {
            Layout.fillWidth: true
            text: qsTranslate("Main", "正在打开 VoxSoloCYF")
            horizontalAlignment: Text.AlignHCenter
            color: T.Theme.text
            style: Text.Outline
            styleColor: T.Theme.surface
            font.family: T.Theme.fontFamily
            font.pixelSize: T.Theme.fontSection
            font.weight: Font.DemiBold
        }
        Label {
            objectName: "startupStatus"
            Layout.fillWidth: true
            text: startupWindow.failed ? startupWindow.appBridge.startupError
                                       : startupWindow.appBridge.startupMessage
            horizontalAlignment: Text.AlignHCenter
            color: startupWindow.failed ? T.Theme.danger : T.Theme.text
            style: Text.Outline
            styleColor: T.Theme.surface
            font.family: T.Theme.fontFamily
            font.pixelSize: T.Theme.fontBody
            wrapMode: Text.Wrap
        }
        StudioButton {
            objectName: "startupRetry"
            Layout.alignment: Qt.AlignHCenter
            visible: startupWindow.failed
            text: qsTranslate("Main", "重试")
            iconName: "retry"
            tone: "primary"
            onClicked: startupWindow.appBridge.retry()
        }
    }
}
