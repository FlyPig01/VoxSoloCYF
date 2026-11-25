"""File conversion controls follow the worker's audio operation lifecycle."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from PySide6.QtCore import QCoreApplication, QUrl

from voxsolo.frontend.bridge import StudioBridge


class FileConversionBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        directory = TemporaryDirectory(prefix="voxsolo-file-bridge-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.bridge = StudioBridge(self.root)
        self.addCleanup(self.bridge.deleteLater)
        self.bridge._state = "idle"
        self.bridge._connected = self.bridge._devices_ready = True
        self.bridge._capabilities = {"file_conversion": True, "live_conversion": True}
        self.bridge._restore_voices({"voices": [{"id": "ssb0009", "name": "音色 A"}, {"id": "v2", "name": "音色 B"}]})
        self.bridge._input, self.bridge._output, self.bridge._cable = 4, 5, 6
        self.bridge._command = Mock(return_value=True)
        self.source = self.root / "示例录音.wav"
        self.bridge.chooseConversionFile(QUrl.fromLocalFile(str(self.source)))

    def event(self, operation, phase, **data):
        self.bridge._on_message({
            "event": "file_conversion",
            "data": {"operation": operation, "phase": phase, **data},
        })

    def status(self, state, operation=""):
        self.bridge._on_message({"event": "status", "data": {"state": state, "operation": operation}})

    def convert(self):
        self.bridge.startFileConversion()
        self.status("preparing", "convert_file")
        self.event("convert_file", "ready")
        self.status("idle")

    def test_conversion_can_start_without_audio_devices_and_waits_for_worker_release(self):
        self.bridge._input, self.bridge._output, self.bridge._cable = -1, -1, None
        self.assertTrue(self.bridge.fileConversion["canConvert"])
        self.assertFalse(self.bridge.fileConversion["canPlayOriginal"])
        self.bridge.startFileConversion()
        self.bridge._command.assert_called_once_with("convert_file", {
            "path": str(self.source), "voice_id": "ssb0009", "compute_device": "gpu",
            "pitch_mode": "auto", "pitch_tenths": 0,
        })
        self.status("preparing", "convert_file")
        self.event("convert_file", "loading", progress=0.75)
        self.assertEqual(self.bridge.fileConversion["progress"], 0.75)
        self.event("convert_file", "converting", progress=0.5)
        self.assertEqual(self.bridge.fileConversion["progress"], 0.5)
        self.event("convert_file", "ready")
        self.assertFalse(self.bridge.fileConversion["canExport"])
        self.status("idle")
        self.assertEqual(self.bridge.fileConversion["phase"], "ready")
        self.assertTrue(self.bridge.fileConversion["canExport"])

    def test_switching_file_device_keeps_the_previous_results_actual_engine(self):
        self.convert()
        self.assertEqual(self.bridge.fileConversion["resultEngine"], "GPU · Seed-VC v1 Base")
        self.bridge.setFileCompute("cpu")
        self.assertEqual(self.bridge.fileEngine, "CPU · MeanVC 2")
        self.assertEqual(self.bridge.liveCompute, "gpu")
        self.assertEqual(self.bridge.fileConversion["resultEngine"], "GPU · Seed-VC v1 Base")
        self.bridge._persist()
        self.assertEqual(self.bridge._settings_store.read()["file_compute"], "cpu")
        self.assertEqual(self.bridge._settings_store.read()["live_compute"], "gpu")

    def test_file_pitch_is_sent_only_to_base_and_result_keeps_its_settings(self):
        self.assertTrue(self.bridge.filePitchAvailable)
        self.assertEqual(self.bridge.filePitchMode, "auto")
        self.bridge.setFilePitchMode("manual")
        self.bridge.setFilePitchTenths(89)
        self.bridge.setFilePitchTenths(241)
        self.assertEqual(self.bridge.filePitchTenths, 89)
        self.bridge.startFileConversion()
        self.assertEqual(self.bridge._command.call_args.args[1]["pitch_tenths"], 89)
        self.assertEqual(self.bridge._command.call_args.args[1]["pitch_mode"], "manual")
        self.bridge.setFilePitchTenths(-24)
        self.assertEqual(self.bridge.filePitchTenths, 89)
        self.status("preparing", "convert_file")
        self.event("convert_file", "ready", pitch_mode="manual", pitch_tenths=89)
        self.status("idle")
        self.bridge.setFilePitchTenths(-24)
        self.assertEqual(self.bridge.fileConversion["resultPitch"], "手动音高 +8.9 半音")
        self.bridge.setFileCompute("cpu")
        self.assertFalse(self.bridge.filePitchAvailable)
        self.bridge.startFileConversion()
        self.assertNotIn("pitch_mode", self.bridge._command.call_args.args[1])
        self.assertNotIn("pitch_tenths", self.bridge._command.call_args.args[1])

    def test_auto_pitch_result_reports_measured_shift(self):
        self.bridge.startFileConversion()
        self.status("preparing", "convert_file")
        self.event("convert_file", "ready", pitch_mode="auto", pitch_tenths=0, pitch_auto_tenths=32)
        self.status("idle")
        conversion = self.bridge.fileConversion
        self.assertEqual(conversion["resultPitch"], "自动音高 +3.2 半音")
        self.assertEqual(conversion["resultPitchMode"], "auto")
        self.assertEqual(conversion["resultPitchAutoTenths"], 32)

        self.bridge.setVoice("v2")
        conversion = self.bridge.fileConversion
        self.assertIsNone(conversion["resultPitchAutoTenths"])
        self.assertEqual(conversion["resultPitchMode"], "")

    def test_auto_pitch_zero_and_missing_are_distinguished(self):
        for value, expected, stored in ((0, "自动音高 +0.0 半音", 0), (None, "自动音高未生效", None)):
            with self.subTest(value=value):
                self.bridge.startFileConversion()
                self.status("preparing", "convert_file")
                data = {"pitch_mode": "auto", "pitch_tenths": 0}
                if value is not None:
                    data["pitch_auto_tenths"] = value
                self.event("convert_file", "ready", **data)
                self.status("idle")
                conversion = self.bridge.fileConversion
                self.assertEqual(conversion["resultPitch"], expected)
                self.assertEqual(conversion["resultPitchAutoTenths"], stored)

    def test_cancellation_latches_until_worker_finishes(self):
        self.bridge.startFileConversion()
        self.assertFalse(self.bridge.canStart)
        self.bridge.cancelFileConversion()
        self.bridge.cancelFileConversion()
        self.assertEqual(self.bridge._command.call_count, 2)
        self.bridge._command.assert_called_with("stop")
        self.status("preparing", "convert_file")
        self.event("convert_file", "converting", progress=0.2)
        self.assertEqual(self.bridge.fileConversion["phase"], "cancelling")
        self.status("cancelling", "convert_file")
        self.event("convert_file", "cancelled")
        self.status("idle")
        self.assertTrue(self.bridge.fileConversion["canConvert"])
        self.assertFalse(self.bridge.fileConversion["canExport"])
        self.assertTrue(self.bridge.canStart)

    def test_export_result_clears_when_the_file_voice_changes(self):
        self.convert()
        target = self.root / "导出结果.flac"
        self.bridge.exportConversionAudio(QUrl.fromLocalFile(str(target)), "flac")
        self.bridge._command.assert_called_with("export_file", {"path": str(target), "overwrite": True})
        self.status("preparing", "export_file")
        self.event("export_file", "saved", file_name=target.name)
        self.status("idle")
        self.assertEqual(self.bridge.fileConversion["savedName"], target.name)

        self.bridge.setVoice("v2")
        self.assertEqual(self.bridge.fileConversion["phase"], "selected")
        self.assertEqual(self.bridge.fileConversion["voiceName"], "音色 B")
        self.assertEqual(self.bridge.fileConversion["savedName"], "")
        self.assertFalse(self.bridge.fileConversion["canExport"])
        self.bridge.startFileConversion()
        self.assertEqual(self.bridge._command.call_args.args[1]["voice_id"], "v2")

    def test_unavailable_shared_voice_blocks_file_without_switching_voices(self):
        self.bridge._restore_voices({"voices": [
            {"id": "ssb0009", "name": "音色 A", "cpu": True, "gpu": True},
            {"id": "v2", "name": "音色 B", "cpu": False, "gpu": True},
        ]})
        self.bridge.setVoice("v2")
        self.bridge.setLiveCompute("cpu")
        self.bridge.setFileCompute("cpu")
        self.assertEqual(self.bridge.voiceId, "v2")
        self.assertEqual(self.bridge.fileConversion["voiceId"], "v2")
        self.assertEqual(self.bridge.fileConversion["voiceName"], "音色 B")
        self.assertTrue(self.bridge.fileConversion["voiceUnavailable"])
        self.assertFalse(self.bridge.canStart)
        self.assertFalse(self.bridge.fileConversion["canConvert"])
        self.bridge.startFileConversion()
        self.bridge._command.assert_not_called()

        self.bridge.setFileCompute("gpu")
        self.assertFalse(self.bridge.fileConversion["voiceUnavailable"])
        self.assertTrue(self.bridge.fileConversion["canConvert"])
        self.bridge.startFileConversion()
        self.assertEqual(self.bridge._command.call_args.args[1]["voice_id"], "v2")

    def test_playback_goes_to_the_physical_output_and_clears_on_disconnect(self):
        self.convert()
        self.bridge.playConversionAudio("converted")
        self.bridge._command.assert_called_with("play_file", {"kind": "converted", "output": 5})
        self.status("preparing", "play_file")
        self.event("play_file", "playing", kind="converted")
        self.assertEqual(self.bridge._operation_deadline, 0)
        self.assertTrue(self.bridge.fileConversion["canStopPlayback"])
        self.bridge._on_failure("声音引擎意外停止。")
        self.assertFalse(self.bridge.fileConversion["busy"])
        self.assertEqual(self.bridge.fileConversion["playing"], "")
        self.assertFalse(self.bridge.fileConversion["canExport"])

    def test_rejected_command_releases_start_controls(self):
        self.bridge.startFileConversion()
        self.bridge._pending[1] = ("convert_file", 0)
        self.bridge._on_message({"id": 1, "ok": False, "error": "请检查音色。"})
        self.assertEqual(self.bridge.fileConversion["phase"], "error")
        self.assertEqual(self.bridge.fileConversion["error"], "请检查音色。")
        self.assertTrue(self.bridge.fileConversion["canConvert"])
        self.assertTrue(self.bridge.canStart)

    def test_playing_original_retains_conversion(self):
        self.convert()
        self.bridge.playConversionAudio("original")
        self.bridge._command.assert_called_with("play_file", {
            "kind": "original", "path": str(self.source), "output": 5,
        })
        self.status("preparing", "play_file")
        self.assertEqual(self.bridge.fileConversion["playing"], "original")
        self.bridge.stopConversionPlayback()
        self.bridge._command.assert_called_with("stop")
        self.event("play_file", "stopped")
        self.status("idle")
        self.assertTrue(self.bridge.fileConversion["canExport"])

    def test_cancelled_conversion_retry_retains_previous_conversion(self):
        self.convert()
        self.bridge.startFileConversion()
        self.status("preparing", "convert_file")
        self.bridge.cancelFileConversion()
        self.bridge._command.assert_called_with("stop")
        self.event("convert_file", "cancelled")
        self.status("idle")
        self.assertEqual(self.bridge.fileConversion["phase"], "ready")
        self.assertTrue(self.bridge.fileConversion["canExport"])

    def test_failed_conversion_retry_preserves_prior_result_for_same_file_and_voice(self):
        self.convert()
        self.bridge.startFileConversion()
        self.status("preparing", "convert_file")
        self.event("convert_file", "error", error="音频读取失败。")
        self.status("error")
        self.assertTrue(self.bridge.fileConversion["canExport"])
        self.assertEqual(self.bridge.fileConversion["error"], "音频读取失败。")
