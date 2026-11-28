"""Immediate action feedback in the UI bridge preview mode."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication

from voxsolo.frontend.bridge import StudioBridge


class FrontendActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.directory = TemporaryDirectory(prefix="voxsolo-frontend-action-")
        self.addCleanup(self.directory.cleanup)
        self.bridge = StudioBridge(Path(self.directory.name), preview=True)
        self.addCleanup(self.bridge.deleteLater)

    def test_start_and_cancel_update_state_on_click(self):
        self.bridge.toggleSession()
        self.assertEqual(self.bridge.state, "preparing")
        self.assertEqual(self.bridge.busyOperation, "start")

        self.bridge.toggleSession()
        self.assertEqual(self.bridge.state, "cancelling")

    def test_stop_updates_state_on_click(self):
        self.bridge._state = "preparing"
        self.bridge._state = "running"
        self.bridge._busy_operation = "start"
        self.bridge.toggleSession()
        self.assertEqual(self.bridge.state, "stopping")

    def test_voice_selection_persists_and_is_used_on_start(self):
        root = Path(self.directory.name)
        bridge = StudioBridge(root)
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._capabilities["live_conversion"] = True
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        catalog = {"voices": [{"id": "ssb0009", "name": "普通话女声 A"}, {"id": "ssb1711", "name": "普通话女声 B"}]}
        bridge._restore_voices(catalog)
        bridge.setVoice("missing")
        self.assertEqual(bridge.voiceId, "ssb0009")
        bridge.setVoice("ssb1711")
        self.assertEqual(bridge.voiceName, "普通话女声 B")
        bridge._persist()

        restarted = StudioBridge(root)
        self.addCleanup(restarted.deleteLater)
        restarted._restore_voices(catalog)
        self.assertEqual(restarted.voiceId, "ssb1711")
        bridge._command = Mock(return_value=True)
        bridge.toggleSession()
        bridge._command.assert_called_once_with("start", {
            "input": 2, "output": 4, "monitor": None, "mode": "cable", "voice_id": "ssb1711", "compute_device": "gpu", "ptt_key": "F8",
        })
        bridge._state = "running"
        bridge.setVoice("ssb0009")
        self.assertEqual(bridge.voiceId, "ssb1711")

    def test_error_message_is_not_overwritten_by_device_stage(self):
        self.bridge._connected = True
        self.bridge._state = "error"
        self.bridge._message = "麦克风采集中断，请检查音频设备后重试。"
        self.bridge._on_message({"event": "stage", "data": {
            "status": "running", "stage": "devices", "message": "正在检查音频设备…",
        }})
        self.assertEqual(self.bridge.message, "麦克风采集中断，请检查音频设备后重试。")
        self.bridge._on_message({"event": "status", "data": {
            "state": "error", "message": "发言键监听中断，请重新开始。",
        }})
        self.assertEqual(self.bridge.message, "发言键监听中断，请重新开始。")

    def test_empty_voice_catalog_disables_live(self):
        self.bridge._restore_voices({"voices": []})
        self.assertEqual(self.bridge.voiceId, "")
        self.assertEqual(self.bridge.voices, [])
        self.assertFalse(self.bridge.canStart)

    def test_legacy_headphones_mode_migrates_to_monitoring_with_cable(self):
        settings = self.bridge._settings_store
        settings.write({"mode": "headphones", "monitor": False, "unrelated": "keep"})
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._capabilities["live_conversion"] = True
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        bridge._restore_voices({"voices": self.bridge.voices})
        bridge._command = Mock(return_value=True)

        self.assertTrue(bridge.monitoring)
        bridge._persist()
        self.assertTrue(settings.read()["monitor"])
        self.assertNotIn("mode", settings.read())
        self.assertEqual(settings.read()["unrelated"], "keep")
        bridge.toggleSession()
        bridge._command.assert_called_once_with("start", {
            "input": 2, "output": 4, "monitor": 3, "mode": "cable", "voice_id": "ssb0009", "compute_device": "gpu", "ptt_key": "F8",
        })

    def test_converted_output_status_follows_worker_and_stops_once(self):
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._capabilities["live_conversion"] = True
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        bridge._restore_voices({"voices": self.bridge.voices})
        bridge._command = Mock(return_value=True)

        bridge.useConverted()
        bridge._command.assert_called_once_with("start", {
            "input": 2, "output": 4, "monitor": None, "mode": "cable", "voice_id": "ssb0009", "compute_device": "gpu", "ptt_key": "F8",
        })
        self.assertEqual(bridge.routePhase, "starting")
        bridge._on_message({"event": "status", "data": {"state": "running", "operation": "start"}})
        self.assertEqual(bridge.routePhase, "active")
        self.assertEqual(bridge.routeStatus, "变声输出中")
        bridge.toggleSession()
        bridge.stopOutput()
        bridge._command.assert_called_with("stop")
        self.assertEqual(bridge._command.call_count, 2)
        self.assertEqual(bridge.routeStatus, "正在停止输出")
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        self.assertEqual(bridge.routeStatus, "已停止输出")

    def test_sentence_event_drives_live_status_line(self):
        bridge = self.bridge
        bridge._connected = True
        bridge._state = "preparing"
        bridge._state = "running"
        bridge._busy_operation = "start"
        bridge._on_message({"event": "sentence", "data": {"phase": "waiting", "pending": 0}})
        self.assertEqual(bridge.routeStatus, "等待说话")
        bridge._on_message({"event": "sentence", "data": {"phase": "converting", "pending": 2}})
        self.assertEqual(bridge.routeStatus, "GPU 转换中 · 队列 2")
        bridge._on_message({"event": "sentence", "data": {"phase": "warning", "pending": 3}})
        bridge._on_message({"event": "sentence", "data": {"phase": "playing", "pending": 1}})
        self.assertEqual(bridge.routeStatus, "正在播出 · 队列 1")
        self.assertIn("最早一句被丢弃", bridge.toast)
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        self.assertEqual(bridge.routeStatus, "已停止输出")

    def test_virtual_microphone_test_and_install_do_not_open_real_mic(self):
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._capabilities["live_conversion"] = True
        bridge._state = "idle"
        bridge._capabilities = {"virtual_microphone_setup": True}
        bridge._command = Mock(return_value=True)
        bridge.installVirtualMicrophone()
        bridge._command.assert_called_once_with("install_virtual_microphone")
        self.assertFalse(bridge.canConfigureVirtualMicrophone)
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        bridge._cable = 4
        bridge.testVirtualMicrophone()
        bridge._command.assert_called_with("test_virtual_microphone")
        bridge._on_message({"event": "virtual_microphone_test", "data": {"ok": True}})
        self.assertEqual(bridge.virtualMicrophoneResult, "测试通过，虚拟麦克风已收到测试音。")

    def test_external_input_distinguishes_cable_from_windows_defaults(self):
        bridge = self.bridge
        bridge._pending[1] = ("list_devices", 0)
        result = {"inputs": [], "outputs": [], "cable": 4,
                  "virtual_microphone": {"name": "CABLE Output", "endpoint_id": "cable"}}

        for matches, windows_hint in (
            ((), "Windows 默认：其他设备"),
            (("communications",), "Windows 默认：部分用途为虚拟麦克风"),
            (("console", "multimedia", "communications"), "Windows 默认：已设为虚拟麦克风"),
        ):
            bridge._pending[1] = ("list_devices", 0)
            defaults = {role: {"endpoint_id": "cable" if role in matches else "mic"}
                        for role in ("console", "multimedia", "communications")}
            bridge._on_message({"id": 1, "ok": True, "result": {**result, "default_capture": defaults}})
            self.assertEqual(bridge.externalInputReady,
                             matches == ("console", "multimedia", "communications"))
            self.assertEqual(bridge.externalInputStatus, "CABLE Output")
            self.assertEqual(bridge.virtualMicrophoneSetupHint, windows_hint)
            self.assertEqual(bridge.defaultCaptureReadable, True)

    def test_default_input_names_and_role_query_failures_are_distinguished(self):
        bridge = self.bridge
        bridge._pending[1] = ("list_devices", 0)
        defaults = {
            "console": {"endpoint_id": "game-mic", "name": "游戏麦克风"},
            "multimedia": {"endpoint_id": "recording-mic", "name": "录音麦克风"},
            "communications": None,
        }
        bridge._on_message({"id": 1, "ok": True, "result": {
            "inputs": [], "outputs": [], "cable": 4,
            "virtual_microphone": {"name": "CABLE Output", "endpoint_id": "cable"},
            "default_capture": defaults,
        }})

        self.assertEqual(bridge.defaultCaptureConsoleName, "游戏麦克风")
        self.assertEqual(bridge.defaultCaptureMultimediaName, "录音麦克风")
        self.assertEqual(bridge.defaultCaptureCommunicationsName, "未设置")
        self.assertTrue(bridge.defaultCaptureOrdinaryRolesDiffer)
        self.assertTrue(bridge.defaultCaptureReadable)

        bridge._pending[2] = ("list_devices", 0)
        bridge._on_message({"id": 2, "ok": True, "result": {
            "inputs": [], "outputs": [], "cable": 4,
            "virtual_microphone": {"name": "CABLE Output", "endpoint_id": "cable"},
            "default_capture": {}, "default_capture_error": True,
        }})
        self.assertFalse(bridge.defaultCaptureReadable)
        self.assertFalse(bridge.externalInputReady)
        self.assertEqual(bridge.externalInputStatus, "CABLE Output")
        self.assertEqual(bridge.defaultCaptureMultimediaName, "暂时无法读取")
        self.assertEqual(bridge.virtualMicrophoneSetupHint, "Windows 默认：状态暂不可读")

    def test_startup_overlay_state_is_separate_from_runtime_errors(self):
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        self.assertFalse(bridge.startupReady)
        bridge._on_failure("启动失败")
        self.assertEqual(bridge.startupError, "启动失败")
        self.assertFalse(bridge.startupReady)

        bridge._startup_complete = True
        bridge._startup_error = ""
        bridge._on_failure("运行中断")
        self.assertEqual(bridge.startupError, "")

    def test_imported_reference_can_be_file_only(self):
        bridge = self.bridge
        bridge.preview = False
        bridge._connected = True
        bridge._capabilities["voice_import"] = True
        bridge._command = Mock(return_value=True)
        reference = str(Path(self.directory.name) / "参考录音.wav")
        with patch("voxsolo.frontend.bridge.QFileDialog.getOpenFileName", return_value=(reference, "")):
            bridge.importVoice()
        bridge._command.assert_called_once_with("import_voice", {"path": reference})
        self.assertEqual(bridge.busyOperation, "import_voice")

        imported = {"id": "imported", "name": "自定义音色", "live": False, "file": True}
        bridge._on_message({"event": "voices_imported", "data": {
            "voices": [*bridge.voices, imported], "selected": "imported",
        }})
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        bridge.setVoice("imported")
        self.assertEqual(bridge.voiceId, "imported")
        self.assertEqual(bridge.fileConversion["voiceId"], "imported")
        self.assertFalse(bridge.canStart)

        voice = next(entry for entry in bridge.voices if entry["id"] == "imported")
        self.assertTrue(voice["selectable"])
        self.assertTrue(voice["file"])
        self.assertFalse(voice["live"])

    def test_imported_voice_management_updates_selection_and_persists(self):
        root = Path(self.directory.name)
        bridge = StudioBridge(root)
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._wire_connected = bridge._devices_ready = True
        bridge._state = "idle"
        bridge._capabilities["voice_manage"] = True
        bridge._transport = Mock()
        builtin = {"id": "ssb0009", "name": "内置音色"}
        imported = {"id": "voice-local", "name": "原名称", "imported": True}
        bridge._restore_voices({"voices": [builtin, imported]}, "voice-local")
        bridge._file.has_result = True
        bridge._file.result_voice = imported["name"]

        bridge.deleteVoice("ssb0009")
        bridge._transport.send.assert_not_called()
        bridge.renameVoice("voice-local", "新名称")
        self.assertFalse(bridge.canSelectVoice)
        bridge.deleteVoice("voice-local")
        bridge._transport.send.assert_called_once_with({
            "id": 1, "op": "rename_voice", "args": {"voice_id": "voice-local", "name": "新名称"},
        })
        bridge._on_message({"id": 1, "ok": True, "result": {"voices": [builtin, {**imported, "name": "新名称"}]}})
        self.assertEqual(bridge.voiceId, "voice-local")
        self.assertEqual(bridge.voiceName, "新名称")
        self.assertEqual(bridge.fileConversion["resultVoice"], "新名称")
        self.assertTrue(bridge.canSelectVoice)

        bridge.deleteVoice("voice-local")
        bridge._on_message({"id": 2, "ok": True, "result": {"voices": [builtin]}})
        self.assertEqual(bridge.voiceId, "ssb0009")
        self.assertFalse(bridge.fileConversion["hasResult"])
        bridge._persist()
        self.assertEqual(bridge._settings_store.read()["voice_id"], "ssb0009")

    def test_file_only_worker_disables_live_controls(self):
        self.bridge._capabilities["live_conversion"] = False
        self.bridge._command = Mock(return_value=True)
        self.bridge.toggleSession()
        self.assertFalse(self.bridge.canStart)
        self.assertEqual(self.bridge.liveEngine, "")
        self.assertEqual(self.bridge.fileEngine, "GPU · Seed-VC v1 Base")
        self.bridge._command.assert_not_called()

    def test_live_gpu_fallback_updates_notice_and_keeps_file_on_gpu(self):
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._capabilities["live_conversion"] = True
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        bridge._restore_voices({"voices": [{"id": "ssb0009", "name": "音色 A", "cpu": True, "gpu": True}]})
        bridge._command = Mock(return_value=True)
        self.assertEqual((bridge.liveCompute, bridge.fileCompute), ("gpu", "gpu"))
        bridge.useConverted()
        bridge._on_message({"event": "status", "data": {"state": "running", "operation": "start"}})
        bridge._on_message({"event": "compute_fallback", "data": {
            "mode": "live", "reason": "GPU 实时推理中断", "retryable": True,
        }})
        self.assertEqual((bridge.liveCompute, bridge.fileCompute), ("cpu", "gpu"))
        self.assertIn("已自动切换到 CPU", bridge.liveComputeNotice)
        bridge.setLiveCompute("gpu")
        self.assertEqual(bridge.liveCompute, "cpu")
        bridge._on_message({"event": "status", "data": {
            "state": "preparing", "operation": "start", "message": "正在切换到 CPU",
        }})
        self.assertEqual(bridge.routeStatus, "正在切换到 CPU")
        bridge._on_message({"event": "status", "data": {"state": "running", "operation": "start"}})
        bridge.stopOutput()
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        self.assertIn("选择 GPU 可重试", bridge.liveComputeNotice)
        self.assertEqual(bridge.liveCompute, "cpu")
        bridge.setLiveCompute("gpu")
        self.assertEqual(bridge.liveComputeNotice, "")
        bridge.useConverted()
        self.assertEqual(bridge._command.call_args.args[1]["compute_device"], "gpu")

    def test_first_connection_with_no_gpu_selects_cpu_and_explains_why(self):
        bridge = self.bridge
        bridge._identity = {"build_id": "source", "product_version": bridge.appVersion}
        bridge._pending[1] = ("hello", 0)
        bridge._command = Mock(return_value=True)
        bridge._on_message({"id": 1, "ok": True, "result": {
            **bridge._identity,
            "protocol_version": 1,
            "capabilities": {"live_conversion": True, "file_conversion": True},
            "gpu_unavailable_reason": "未检测到可用的 NVIDIA GPU 或驱动",
            "voices": [{"id": "ssb0009", "name": "音色 A", "cpu": True, "gpu": True}],
        }})
        self.assertEqual((bridge.liveCompute, bridge.fileCompute), ("cpu", "cpu"))
        self.assertEqual(bridge.liveEngine, "CPU · MeanVC 2")
        self.assertIn("未检测到可用的 NVIDIA GPU 或驱动", bridge.fileComputeNotice)
        bridge.setLiveCompute("gpu")
        self.assertEqual(bridge.liveCompute, "cpu")


if __name__ == "__main__":
    unittest.main()
