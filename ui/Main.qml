pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "components"
import "pages"
import "theme" as T

ApplicationWindow {
    id: window
    objectName: "voxsoloWindow"
    width: 1160
    height: 790
    minimumWidth: 1000
    minimumHeight: 700
    visible: true
    title: qsTr("VoxSoloCYF")
    color: T.Theme.background
    font.family: T.Theme.fontFamily
    property string page: "home"
    readonly property var navigationPages: [
        {key: "home", title: qsTr("首页")},
        {key: "voices", title: qsTr("音色库")},
        {key: "conversion", title: qsTr("音频变声")},
        {key: "settings", title: qsTr("设置")}
    ]
    readonly property int pageIndex: navigationPages.findIndex(item => item.key === page)
    property var appBridge: studio
    property bool closeToTray: false
    readonly property bool running: appBridge.state === "running"
    readonly property bool startupReady: appBridge.startupReady

    onClosing: function(event) {
        if (window.closeToTray && window.appBridge.trayAvailable) {
            event.accepted = false;
            window.appBridge.hideToTray();
        }
    }

    Rectangle {
        id: sidebar
        width: 205
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        color: T.Theme.surface
        enabled: window.startupReady
        Rectangle { width: 1; height: parent.height; anchors.right: parent.right; color: T.Theme.border }
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 20
            spacing: T.Theme.spaceTight
            RowLayout {
                Layout.topMargin: 13
                Layout.bottomMargin: 40
                spacing: 10
                Image { source: "assets/app-icon.svg"; Layout.preferredWidth: 30; Layout.preferredHeight: 30; sourceSize.width: 60; sourceSize.height: 60 }
                Text { text: qsTr("VoxSoloCYF"); color: T.Theme.text; font.pixelSize: T.Theme.fontSection; font.weight: Font.DemiBold }
            }
            Item {
                Layout.fillWidth: true
                implicitHeight: navigation.implicitHeight
                Rectangle {
                    y: window.pageIndex * (height + navigation.spacing)
                    width: parent.width
                    height: 44
                    radius: 8
                    color: T.Theme.accentTint
                    Behavior on y { NumberAnimation { duration: 200; easing.type: Easing.OutCubic } }

                    Rectangle {
                        anchors.left: parent.left
                        anchors.leftMargin: 5
                        anchors.verticalCenter: parent.verticalCenter
                        width: 3; height: 23; radius: 2
                        color: T.Theme.accent
                    }
                }
                ColumnLayout {
                    id: navigation
                    anchors.fill: parent
                    spacing: T.Theme.spaceTight

                    Repeater {
                        model: window.navigationPages
                        delegate: Button {
                            id: navButton
                            required property var modelData
                            readonly property bool current: window.page === modelData.key
                            objectName: "navigation-" + modelData.key
                            Layout.fillWidth: true
                            Layout.preferredHeight: 44
                            leftPadding: 20
                            rightPadding: 10
                            hoverEnabled: true
                            Accessible.name: modelData.title
                            Accessible.checkable: true
                            Accessible.checked: current
                            onClicked: window.page = modelData.key
                            Keys.onReturnPressed: window.page = modelData.key
                            Keys.onEnterPressed: window.page = modelData.key

                            contentItem: RowLayout {
                                spacing: 11
                                transform: Translate {
                                    x: navButton.down ? 1 : navButton.hovered || navButton.visualFocus ? 4 : 0
                                    Behavior on x { NumberAnimation { duration: 145; easing.type: Easing.OutCubic } }
                                }
                                NavIcon {
                                    kind: navButton.modelData.key
                                    stroke: navButton.current ? T.Theme.accent : T.Theme.secondary
                                    Layout.preferredWidth: 19; Layout.preferredHeight: 20
                                    scale: navButton.down ? 0.95 : navButton.hovered || navButton.visualFocus ? 1.14 : 1
                                    Behavior on scale { NumberAnimation { duration: 145; easing.type: Easing.OutCubic } }
                                }
                                Text {
                                    text: navButton.modelData.title
                                    color: navButton.current ? T.Theme.accent : T.Theme.secondary
                                    font.pixelSize: 13
                                    font.weight: navButton.current ? Font.DemiBold : Font.Normal
                                }
                                Item { Layout.fillWidth: true }
                            }
                            background: Item {
                                Rectangle {
                                    anchors.fill: parent
                                    radius: 8
                                    color: T.Theme.subtle
                                    opacity: navButton.hovered && !navButton.current ? 1 : 0
                                    Behavior on opacity { NumberAnimation { duration: 130 } }
                                }
                                Rectangle {
                                    anchors.fill: parent
                                    radius: 8
                                    color: "transparent"
                                    visible: navButton.visualFocus
                                    border.width: 2
                                    border.color: T.Theme.accent
                                }
                            }
                        }
                    }
                }
            }
            Item { Layout.fillHeight: true }
            Rectangle { Layout.fillWidth: true; height: 1; color: T.Theme.border; Layout.bottomMargin: 10 }
            Text {
                objectName: "appVersionLabel"
                text: window.appBridge.appVersion
                color: T.Theme.muted
                font.pixelSize: T.Theme.fontCaption
            }
            Text { visible: window.appBridge.previewMode; text: qsTr("界面预览"); color: T.Theme.muted; font.pixelSize: T.Theme.fontCaption; Layout.topMargin: T.Theme.spaceTight }
        }
    }

    ColumnLayout {
        id: applicationContent
        anchors.left: sidebar.right
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.leftMargin: 38
        anchors.rightMargin: 38
        anchors.topMargin: 32
        anchors.bottomMargin: 20
        spacing: 20
        enabled: window.startupReady
        StackLayout {
            id: pages
            objectName: "pageStack"
            currentIndex: window.pageIndex
            Layout.fillWidth: true
            Layout.fillHeight: true
            HomePage { vm: window.appBridge; onSettingsRequested: window.page = "settings" }
            VoicesPage { vm: window.appBridge }
            ConversionPage { vm: window.appBridge }
            SettingsPage { vm: window.appBridge }
        }
        Rectangle {
            visible: window.appBridge.toast.length > 0
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: Math.min(toastContent.implicitWidth + 32, window.width - 90)
            Layout.maximumWidth: window.width - 90
            implicitHeight: Math.max(50, toastContent.implicitHeight + 20)
            color: "#2F4C41"
            radius: T.Theme.radiusSmall

            RowLayout {
                id: toastContent
                anchors.fill: parent
                anchors.margins: 10
                spacing: 10
                Text {
                    Layout.fillWidth: true
                    Layout.maximumWidth: window.width - 120
                    text: window.appBridge.toast
                    wrapMode: Text.Wrap
                    color: "#FFFFFF"
                    font.pixelSize: T.Theme.fontBody
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Rectangle { width: 5; height: 5; radius: 3; color: window.appBridge.state === "error" ? T.Theme.danger : window.running ? T.Theme.accent : T.Theme.muted }
            Text { text: window.appBridge.message; color: window.appBridge.state === "error" ? T.Theme.danger : T.Theme.secondary; font.pixelSize: T.Theme.fontCaption; Layout.fillWidth: true; elide: Text.ElideRight }
            Text { text: window.running ? qsTr("麦克风已开启") : ""; color: T.Theme.accent; font.pixelSize: T.Theme.fontCaption }
        }
    }

    FocusScope {
        id: startupCurtain
        objectName: "startupCurtain"
        z: 1000
        anchors.fill: parent
        visible: !window.startupReady || dismissing
        enabled: visible
        focus: visible
        activeFocusOnTab: true
        property bool dismissing: false
        property bool observedReady: window.startupReady
        opacity: window.startupReady ? 0 : 1
        Behavior on opacity { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
        Keys.onPressed: function(event) { event.accepted = true; }

        onVisibleChanged: if (visible) forceActiveFocus()

        Connections {
            target: window.appBridge
            function onStartupReadyChanged() {
                if (window.startupReady && !startupCurtain.observedReady) {
                    startupCurtain.dismissing = true;
                    dismissTimer.start();
                } else if (!window.startupReady) {
                    startupCurtain.dismissing = false;
                    dismissTimer.stop();
                }
                startupCurtain.observedReady = window.startupReady;
            }
        }

        Timer {
            id: dismissTimer
            interval: 280
            onTriggered: startupCurtain.dismissing = false
        }

        Rectangle {
            anchors.fill: parent
            color: T.Theme.background

            MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.AllButtons
                hoverEnabled: true
                onPressed: function(mouse) { mouse.accepted = true; }
                onClicked: function(mouse) { mouse.accepted = true; }
                onWheel: function(wheel) { wheel.accepted = true; }
            }
        }

        ColumnLayout {
            anchors.centerIn: parent
            width: Math.min(parent.width - 48, 360)
            spacing: 9

            Item {
                Layout.alignment: Qt.AlignHCenter
                Layout.preferredWidth: 190
                Layout.preferredHeight: 190
                VoiceWave {
                    anchors.centerIn: parent
                    width: 190
                    height: 190
                    waveState: "preparing"
                    motionEnabled: startupCurtain.visible && window.visibility !== Window.Minimized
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
            Text {
                Layout.fillWidth: true
                text: qsTr("正在打开 VoxSoloCYF")
                horizontalAlignment: Text.AlignHCenter
                color: T.Theme.text
                font.pixelSize: T.Theme.fontSection
                font.weight: Font.DemiBold
            }
            Text {
                objectName: "startupStatus"
                Layout.fillWidth: true
                text: window.appBridge.startupError.length > 0
                      ? window.appBridge.startupError : window.appBridge.startupMessage
                horizontalAlignment: Text.AlignHCenter
                color: window.appBridge.startupError.length > 0 ? T.Theme.danger : T.Theme.secondary
                font.pixelSize: T.Theme.fontBody
                wrapMode: Text.Wrap
            }
            StudioButton {
                Layout.alignment: Qt.AlignHCenter
                visible: window.appBridge.startupError.length > 0
                text: qsTr("重试")
                iconName: "retry"
                tone: "primary"
                onClicked: window.appBridge.retry()
            }
        }
    }
}
