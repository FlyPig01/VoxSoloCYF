pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "conversionPage"
    required property var vm
    readonly property bool available: vm.capabilities.file_conversion === true
    readonly property var conversion: vm.fileConversion || ({})
    readonly property string phase: conversion.phase || "empty"
    readonly property var exportFormats: [
        { name: "WAV", suffix: "wav", filter: qsTr("WAV 音频 (*.wav)") },
        { name: "FLAC", suffix: "flac", filter: qsTr("FLAC 音频 (*.flac)") },
        { name: "MP3", suffix: "mp3", filter: qsTr("MP3 音频 (*.mp3)") }
    ]
    readonly property var selectedExportFormat: exportFormats[Math.max(0, exportFormat.currentIndex)]
    readonly property bool working: ["loading", "converting", "cancelling"].includes(phase)
    readonly property bool pitchAvailable: available && vm.filePitchAvailable
    readonly property bool canEditPitch: pitchAvailable && conversion.canChoose === true && !working
    readonly property bool autoPitch: pitchAvailable && vm.filePitchMode === "auto"
    readonly property bool autoPitchResult: autoPitch && conversion.resultPitchMode === "auto"
    readonly property bool autoPitchKnown: autoPitchResult
        && conversion.resultPitchAutoTenths !== undefined
        && conversion.resultPitchAutoTenths !== null

    function pitchValue(tenths) {
        const value = tenths / 10;
        return (value >= 0 ? "+" : "") + value.toFixed(1);
    }

    function autoPitchText() {
        if (page.working && page.conversion.operation === "convert_file")
            return qsTr("正在计算…");
        if (page.autoPitchKnown)
            return qsTr("本次 %1 半音").arg(page.pitchValue(page.conversion.resultPitchAutoTenths));
        if (page.autoPitchResult)
            return qsTr("未生效");
        return qsTr("转换后显示实际值");
    }

    function autoPitchHint() {
        if (page.autoPitchResult && !page.autoPitchKnown)
            return qsTr("自动音高需要原声和参考音色里都能检测到稳定音高；本次至少一边没有，因此没有调整。");
        return qsTr("自动音高把原声的中位音高对齐到当前音色的参考录音；正数升高，负数降低。");
    }

    function phaseText() {
        if (page.conversion.error)
            return page.conversion.error;
        if (page.phase === "loading")
            return qsTr("正在准备音频和音色模型…");
        if (page.phase === "converting")
            return qsTr("正在变声 %1%").arg(Math.floor((page.conversion.progress || 0) * 100));
        if (page.phase === "cancelling")
            return qsTr("正在取消…");
        if (page.phase === "cancelled")
            return qsTr("已取消，可以重新开始。");
        if (page.conversion.savedName)
            return qsTr("已导出 %1").arg(page.conversion.savedName);
        return "";
    }

    FileDialog {
        id: openAudio
        objectName: "conversionOpenDialog"
        title: qsTr("选择音频")
        nameFilters: [qsTr("音频和视频 (*.wav *.flac *.ogg *.mp3 *.m4a *.aac *.mp4)"), qsTr("所有文件 (*)")]
        onAccepted: page.vm.chooseConversionFile(selectedFile)
    }

    FileDialog {
        id: saveAudio
        objectName: "conversionSaveDialog"
        title: qsTr("导出音频")
        fileMode: FileDialog.SaveFile
        nameFilters: [page.selectedExportFormat.filter]
        defaultSuffix: page.selectedExportFormat.suffix
        onAccepted: page.vm.exportConversionAudio(selectedFile, defaultSuffix)
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: T.Theme.spaceMedium

        PageHeader {
            Layout.fillWidth: true
            title: qsTr("音频变声")
            subtitle: page.vm.fileEngine
        }

        StatusNotice {
            Layout.fillWidth: true
            text: page.available ? "" : qsTr("连接声音引擎后可转换音频。")
        }

        ScrollView {
            id: scroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: page.available
            clip: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

            ColumnLayout {
                width: scroll.availableWidth
                spacing: T.Theme.spaceMedium

                Panel {
                    Layout.fillWidth: true
                    implicitHeight: fileOptions.implicitHeight + 2 * T.Theme.spaceLarge

                    ColumnLayout {
                        id: fileOptions
                        anchors.fill: parent
                        anchors.margins: T.Theme.spaceLarge
                        spacing: T.Theme.spaceMedium

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: T.Theme.spaceMedium

                            Rectangle {
                                Layout.preferredWidth: 48
                                Layout.preferredHeight: 48
                                radius: T.Theme.radiusSmall
                                color: T.Theme.accentTint
                                Glyph {
                                    anchors.centerIn: parent
                                    width: 24
                                    height: 24
                                    name: "fileAudio"
                                    stroke: T.Theme.accent
                                }
                            }

                            Text {
                                Layout.fillWidth: true
                                text: page.conversion.fileName || qsTr("尚未选择音频")
                                textFormat: Text.PlainText
                                color: T.Theme.text
                                font.pixelSize: T.Theme.fontSection
                                font.weight: Font.DemiBold
                                elide: Text.ElideMiddle
                            }

                            StudioButton {
                                objectName: "chooseConversionFile"
                                text: page.conversion.fileName ? qsTr("更换文件") : qsTr("选择音频")
                                enabled: page.conversion.canChoose === true
                                onClicked: openAudio.open()
                            }
                        }

                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 1
                            color: T.Theme.border
                        }

                        RowLayout {
                            objectName: "fileConversionOptions"
                            Layout.fillWidth: true
                            spacing: T.Theme.spaceMedium

                            RowLayout {
                                spacing: T.Theme.spaceSmall
                                SectionLabel { text: qsTr("处理设备") }
                                SegmentedChoice {
                                    objectName: "fileComputeChoice"
                                    optionWidth: 68
                                    options: [{ key: "gpu", label: "GPU" }, { key: "cpu", label: "CPU" }]
                                    selectedKey: page.vm.fileCompute
                                    enabled: page.conversion.canChoose === true
                                    onSelected: function(key) { page.vm.setFileCompute(key); }
                                }
                            }

                            RowLayout {
                                visible: page.pitchAvailable
                                spacing: T.Theme.spaceSmall
                                SectionLabel { text: qsTr("音高") }
                                SegmentedChoice {
                                    objectName: "filePitchModeChoice"
                                    optionWidth: 52
                                    options: [{ key: "auto", label: qsTr("自动") },
                                              { key: "manual", label: qsTr("手动") }]
                                    selectedKey: page.vm.filePitchMode
                                    enabled: page.canEditPitch
                                    onSelected: function(key) { page.vm.setFilePitchMode(key); }
                                }

                                Rectangle {
                                    id: autoPitchBadge
                                    Layout.alignment: Qt.AlignVCenter
                                    visible: page.autoPitch
                                    implicitHeight: 22
                                    implicitWidth: autoPitchLabel.implicitWidth
                                        + (page.autoPitchKnown || page.autoPitchResult ? 16 : 0)
                                    radius: 6
                                    color: page.autoPitchKnown ? T.Theme.accentTint
                                        : page.autoPitchResult ? T.Theme.warningTint : "transparent"

                                    Text {
                                        id: autoPitchLabel
                                        anchors.centerIn: parent
                                        text: page.autoPitchText()
                                        color: page.autoPitchKnown ? T.Theme.accent
                                            : page.autoPitchResult ? T.Theme.warning : T.Theme.muted
                                        font.family: T.Theme.fontFamily
                                        font.pixelSize: T.Theme.fontLabel
                                        font.weight: page.autoPitchKnown ? Font.DemiBold : Font.Normal
                                    }

                                    HoverHandler { id: autoPitchHover }
                                    ToolTip.visible: autoPitchHover.hovered
                                    ToolTip.text: page.autoPitchHint()
                                    ToolTip.delay: 500
                                    Accessible.name: page.autoPitchText()
                                    Accessible.description: page.autoPitchHint()
                                }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                Layout.maximumWidth: 315
                                visible: page.pitchAvailable && page.vm.filePitchMode === "manual"
                                enabled: page.canEditPitch
                                spacing: T.Theme.spaceSmall

                                Slider {
                                    objectName: "filePitchSlider"
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 72
                                    Layout.preferredWidth: 168
                                    from: -24
                                    to: 24
                                    stepSize: 0.1
                                    snapMode: Slider.SnapAlways
                                    value: page.vm.filePitchTenths / 10
                                    palette.highlight: T.Theme.accent
                                    Accessible.name: qsTr("调整音高（半音）")
                                    onMoved: page.vm.setFilePitchTenths(Math.round(value * 10))
                                }
                                TextField {
                                    id: pitchInput
                                    objectName: "filePitchInput"
                                    Layout.preferredWidth: 76
                                    Layout.preferredHeight: 36
                                    inputMethodHints: Qt.ImhFormattedNumbersOnly
                                    horizontalAlignment: Text.AlignHCenter
                                    selectByMouse: true
                                    color: enabled ? T.Theme.text : T.Theme.secondary
                                    font.family: T.Theme.fontFamily
                                    font.pixelSize: T.Theme.fontBody
                                    Accessible.name: qsTr("手动输入音高（半音）")
                                    Accessible.description: qsTr("范围为负 24 到正 24，最多一位小数。")
                                    text: displayValue()
                                    onEditingFinished: commit()

                                    function displayValue(): string {
                                        return (page.vm.filePitchTenths / 10).toLocaleString(Qt.locale(), "f", 1);
                                    }

                                    function commit() {
                                        const input = text.trim().replace(",", ".");
                                        if (/^[+-]?(?:[0-9]{1,2}(?:\.[0-9])?|\.[0-9])$/.test(input)) {
                                            const tenths = Math.round(Number(input) * 10);
                                            if (tenths >= -240 && tenths <= 240)
                                                page.vm.setFilePitchTenths(tenths);
                                        }
                                        text = Qt.binding(displayValue);
                                    }

                                    background: Rectangle {
                                        color: pitchInput.enabled ? T.Theme.surface : T.Theme.subtle
                                        radius: T.Theme.radiusSmall
                                        border.color: pitchInput.activeFocus ? T.Theme.accent : T.Theme.strongBorder
                                    }
                                }
                                SectionLabel { text: qsTr("半音") }
                            }

                            Item { Layout.fillWidth: true }
                        }

                        Text {
                            Layout.fillWidth: true
                            visible: text.length > 0
                            text: page.vm.fileComputeNotice
                            wrapMode: Text.Wrap
                            color: T.Theme.secondary
                            font.pixelSize: T.Theme.fontCaption
                        }

                        RowLayout {
                            objectName: "fileActionRow"
                            Layout.fillWidth: true
                            spacing: T.Theme.spaceMedium

                            Panel {
                                objectName: "conversionVoice"
                                Layout.fillWidth: true
                                implicitHeight: selectedVoiceContent.implicitHeight + 2 * T.Theme.spaceSmall
                                color: T.Theme.subtle
                                border.color: T.Theme.border

                                RowLayout {
                                    id: selectedVoiceContent
                                    anchors.fill: parent
                                    anchors.margins: T.Theme.spaceSmall
                                    spacing: T.Theme.spaceSmall

                                    Rectangle {
                                        Layout.preferredWidth: 36
                                        Layout.preferredHeight: 36
                                        radius: T.Theme.radiusSmall
                                        color: T.Theme.accentTint
                                        Glyph {
                                            anchors.centerIn: parent
                                            width: 21
                                            height: 21
                                            name: "wave"
                                            stroke: T.Theme.accent
                                        }
                                    }

                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        spacing: 2

                                        SectionLabel { text: qsTr("当前音色") }
                                        Text {
                                            objectName: "conversionVoiceName"
                                            Layout.fillWidth: true
                                            text: page.conversion.voiceName || qsTr("未选择音色")
                                            textFormat: Text.PlainText
                                            elide: Text.ElideRight
                                            color: T.Theme.text
                                            font.pixelSize: T.Theme.fontSection
                                            font.weight: Font.DemiBold
                                        }
                                    }
                                }
                            }
                            StudioButton {
                                objectName: "cancelConversion"
                                text: qsTr("取消")
                                iconName: "cancel"
                                visible: page.conversion.canCancel === true || page.phase === "cancelling"
                                enabled: page.conversion.canCancel === true
                                onClicked: page.vm.cancelFileConversion()
                            }
                            StudioButton {
                                objectName: "startConversion"
                                text: qsTr("开始变声")
                                iconName: "play"
                                tone: "primary"
                                visible: !page.working
                                enabled: page.conversion.canConvert === true
                                onClicked: {
                                    if (pitchInput.visible && pitchInput.activeFocus)
                                        pitchInput.commit();
                                    page.vm.startFileConversion();
                                }
                            }
                        }

                        StatusNotice {
                            Layout.fillWidth: true
                            text: page.conversion.voiceUnavailable
                                  ? qsTr("当前音色不支持所选处理设备。请更换设备，或到音色库选择其他音色。")
                                  : !page.conversion.voiceId ? qsTr("请先在音色库选择音色。") : ""
                        }

                        ProgressBar {
                            Layout.fillWidth: true
                            visible: page.working
                            from: 0
                            to: 1
                            value: page.conversion.progress || 0
                            indeterminate: page.phase === "loading" || page.phase === "cancelling" || value <= 0
                            palette.highlight: T.Theme.accent
                        }
                    }
                }

                StatusNotice {
                    Layout.fillWidth: true
                    text: page.phaseText()
                    tone: page.conversion.error ? "error" : "neutral"
                }

                Panel {
                    Layout.fillWidth: true
                    implicitHeight: resultActions.implicitHeight + 2 * T.Theme.spaceLarge
                    visible: page.conversion.hasResult === true || (!page.working && !!page.conversion.fileName)

                    ColumnLayout {
                        id: resultActions
                        anchors.fill: parent
                        anchors.margins: T.Theme.spaceLarge
                        spacing: T.Theme.spaceSmall

                        Text {
                            Layout.fillWidth: true
                            text: page.conversion.hasResult && page.conversion.resultEngine
                                  ? qsTr("对比试听 · %1").arg(page.conversion.resultEngine)
                                  : page.conversion.hasResult ? qsTr("对比试听") : qsTr("试听")
                            color: T.Theme.text
                            font.pixelSize: T.Theme.fontSection
                            font.weight: Font.DemiBold
                        }

                        Text {
                            Layout.fillWidth: true
                            visible: page.conversion.hasResult && text.length > 0
                            text: [page.conversion.resultVoice, page.conversion.resultPitch].filter(Boolean).join(" · ")
                            textFormat: Text.PlainText
                            color: T.Theme.secondary
                            font.pixelSize: T.Theme.fontMeta
                            elide: Text.ElideRight
                        }

                        Text {
                            Layout.fillWidth: true
                            visible: page.conversion.hasResult && page.conversion.resultPitchMode === "auto"
                                && (page.conversion.resultPitchAutoTenths === null
                                    || page.conversion.resultPitchAutoTenths === undefined)
                            text: qsTr("原声或音色参考中没有检测到稳定人声，已保持原音高。")
                            textFormat: Text.PlainText
                            color: T.Theme.warning
                            font.pixelSize: T.Theme.fontLabel
                            wrapMode: Text.Wrap
                        }

                        Text {
                            Layout.fillWidth: true
                            visible: page.vm.outputDevice < 0
                            text: qsTr("请在设置中选择耳机输出。")
                            color: T.Theme.secondary
                            font.pixelSize: T.Theme.fontBody
                            wrapMode: Text.Wrap
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: T.Theme.spaceSmall

                            StudioButton {
                                objectName: "playOriginalConversion"
                                text: page.conversion.playing === "original" ? qsTr("停止原声") : qsTr("播放原声")
                                iconName: page.conversion.playing === "original" ? "stop" : "headphones"
                                enabled: page.conversion.playing === "original" ? page.conversion.canStopPlayback === true
                                         : page.conversion.canPlayOriginal === true
                                onClicked: {
                                    if (page.conversion.playing === "original")
                                        page.vm.stopConversionPlayback();
                                    else
                                        page.vm.playConversionAudio("original");
                                }
                            }
                            StudioButton {
                                objectName: "playConvertedConversion"
                                text: page.conversion.playing === "converted" ? qsTr("停止变声试听") : qsTr("播放变声")
                                iconName: page.conversion.playing === "converted" ? "stop" : "headphones"
                                visible: page.conversion.hasResult === true
                                enabled: page.conversion.playing === "converted" ? page.conversion.canStopPlayback === true
                                         : page.conversion.canPlayConverted === true
                                onClicked: {
                                    if (page.conversion.playing === "converted")
                                        page.vm.stopConversionPlayback();
                                    else
                                        page.vm.playConversionAudio("converted");
                                }
                            }
                            Item { Layout.fillWidth: true }
                            ComboBox {
                                id: exportFormat
                                objectName: "conversionExportFormat"
                                model: page.exportFormats
                                textRole: "name"
                                Layout.preferredHeight: 42
                                Layout.preferredWidth: 90
                                visible: page.conversion.hasResult === true
                                enabled: page.conversion.canExport === true
                                Accessible.name: qsTr("导出格式")
                                font.family: T.Theme.fontFamily
                                font.pixelSize: T.Theme.fontBody
                            }
                            StudioButton {
                                objectName: "exportConversion"
                                text: qsTr("导出音频")
                                iconName: "download"
                                tone: "primary"
                                visible: page.conversion.hasResult === true
                                enabled: page.conversion.canExport === true
                                onClicked: saveAudio.open()
                            }
                        }

                    }
                }
            }
        }
    }
}
