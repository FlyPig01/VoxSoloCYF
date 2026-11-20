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
    title: "VoxSoloCYF"
    color: T.Theme.background
    font.family: T.Theme.fontFamily
    property int page: 0
    readonly property bool running: studio.state === "running"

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
            spacing: 6
            RowLayout {
                Layout.topMargin: 13
                Layout.bottomMargin: 40
                spacing: 10
                Image { source: "assets/app-icon.svg"; Layout.preferredWidth: 30; Layout.preferredHeight: 30; sourceSize.width: 60; sourceSize.height: 60 }
                Text { text: "VoxSoloCYF"; color: T.Theme.text; font.pixelSize: 17; font.weight: Font.DemiBold }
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
                    spacing: 6

                    Repeater {
                        model: ["首页", "音色库", "试听", "音频变声", "训练", "设置"]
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
                Text { text: "声音在本机处理"; color: T.Theme.muted; font.pixelSize: 10 }
            }
            Text { visible: studio.previewMode; text: "界面预览"; color: T.Theme.muted; font.pixelSize: 10; Layout.topMargin: 6 }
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
            HomePage { vm: studio; onNavigate: function(destination) { window.page = destination; } }
            VoicesPage { vm: studio; onNavigate: function(destination) { window.page = destination; } }
            AuditionPage { vm: studio }
            ConversionPage { vm: studio }
            TrainingPage { vm: studio }
            SettingsPage { vm: studio }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Rectangle { width: 5; height: 5; radius: 3; color: studio.state === "error" ? T.Theme.danger : window.running ? T.Theme.accent : T.Theme.muted }
            Text { text: studio.message; color: studio.state === "error" ? T.Theme.danger : T.Theme.secondary; font.pixelSize: 10; Layout.fillWidth: true; elide: Text.ElideRight }
            Text { text: window.running ? "麦克风已开启" : ""; color: T.Theme.accent; font.pixelSize: 10 }
        }
    }

    Rectangle {
        visible: studio.toast.length > 0
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 25
        width: Math.min(toastText.implicitWidth + 36, window.width - 90)
        height: toastText.implicitHeight + 26
        color: "#2F4C41"; radius: 9; z: 100
        Text { id: toastText; anchors.centerIn: parent; width: Math.min(implicitWidth, window.width - 130); text: studio.toast; wrapMode: Text.Wrap; color: "#FFFFFF"; font.pixelSize: 12 }
    }
}
