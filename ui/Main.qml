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
    property int page: 0
    property var appBridge: studio
    readonly property bool running: appBridge.state === "running"

    Rectangle {
        id: sidebar
        width: 205
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        color: T.Theme.surface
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
                    y: window.page * (height + navigation.spacing)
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
                        model: [qsTr("首页"), qsTr("音色库"), qsTr("试听"), qsTr("音频变声"), qsTr("训练"), qsTr("设置")]
                        delegate: Button {
                            id: navButton
                            required property int index
                            required property string modelData
                            readonly property bool current: window.page === index
                            objectName: "navigation-" + index
                            Layout.fillWidth: true
                            Layout.preferredHeight: 44
                            leftPadding: 20
                            rightPadding: 10
                            hoverEnabled: true
                            Accessible.name: modelData
                            Accessible.checkable: true
                            Accessible.checked: current
                            onClicked: window.page = index
                            Keys.onReturnPressed: window.page = index
                            Keys.onEnterPressed: window.page = index

                            contentItem: RowLayout {
                                spacing: 11
                                transform: Translate {
                                    x: navButton.down ? 1 : navButton.hovered || navButton.visualFocus ? 4 : 0
                                    Behavior on x { NumberAnimation { duration: 145; easing.type: Easing.OutCubic } }
                                }
                                NavIcon {
                                    kind: navButton.index
                                    stroke: navButton.current ? T.Theme.accent : T.Theme.secondary
                                    Layout.preferredWidth: 19; Layout.preferredHeight: 20
                                    scale: navButton.down ? 0.95 : navButton.hovered || navButton.visualFocus ? 1.14 : 1
                                    Behavior on scale { NumberAnimation { duration: 145; easing.type: Easing.OutCubic } }
                                }
                                Text {
                                    text: navButton.modelData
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
            RowLayout {
                spacing: 7
                Rectangle { width: 5; height: 5; radius: 3; color: T.Theme.accent }
                Text { text: qsTr("声音在本机处理"); color: T.Theme.muted; font.pixelSize: T.Theme.fontCaption }
            }
            Text { visible: window.appBridge.previewMode; text: qsTr("界面预览"); color: T.Theme.muted; font.pixelSize: T.Theme.fontCaption; Layout.topMargin: T.Theme.spaceTight }
        }
    }

    ColumnLayout {
        anchors.left: sidebar.right
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.leftMargin: 38
        anchors.rightMargin: 38
        anchors.topMargin: 32
        anchors.bottomMargin: 20
        spacing: 20
        StackLayout {
            id: pages
            objectName: "pageStack"
            currentIndex: window.page
            Layout.fillWidth: true
            Layout.fillHeight: true
            HomePage { vm: window.appBridge; onNavigate: function(destination) { window.page = destination; } }
            VoicesPage { vm: window.appBridge; onNavigate: function(destination) { window.page = destination; } }
            AuditionPage { vm: window.appBridge }
            ConversionPage { vm: window.appBridge }
            TrainingPage { vm: window.appBridge }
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
                    Layout.maximumWidth: window.width - 180
                    text: window.appBridge.toast
                    wrapMode: Text.Wrap
                    color: "#FFFFFF"
                    font.pixelSize: T.Theme.fontBody
                }
                StudioButton {
                    visible: window.appBridge.toastAction === "openRecordings"
                    text: qsTr("打开文件夹")
                    compact: true
                    onClicked: window.appBridge.openRecordingsDirectory()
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
}
