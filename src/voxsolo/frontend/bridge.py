"""Main-thread QObject view model. This module intentionally never imports torch."""

from __future__ import annotations

import ctypes
from collections import deque
from enum import StrEnum
import json
import logging
import math
import os
from pathlib import Path
import queue
import secrets
import sys
from time import monotonic
import uuid

from PySide6.QtCore import QObject, Property, QProcess, QProcessEnvironment, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QFileDialog
from voxsolo.shared.protocol import VERSION
from voxsolo.shared.release import PRODUCT_VERSION, runtime_identity
from voxsolo.shared.runtime_env import PYTHON_UTF8_ENV

from .file_conversion import FILE_OPERATIONS, FileConversion
from .transport import WorkerTransport
from .strings import calibration_failure, tr, user_message
from .settings_store import SettingsStore
from .windows import WorkerJob

log = logging.getLogger("voxsolo.frontend")

_DEFAULT_VOICE_ID = "p231"
_DEFAULT_VOICE = {
    "id": _DEFAULT_VOICE_ID,
    "name": "VCTK p231",
    "description": "女声 · RVC v2",
    "source": "Nekochu p231 · CSTR VCTK 0.92",
    "license": "Apache-2.0（模型） · CC BY 4.0（语料）",
}
_PREVIEW_CALIBRATION_PROMPTS = [
    "下班后我想买瓶水，你也一起去吗？",
    "雨要是下大了，我们就晚点出发吧。",
]


class UiState(StrEnum):
    IDLE = "idle"
    LOADING = "loading"
    PREPARING = "preparing"
    RUNNING = "running"
    CANCELLING = "cancelling"
    STOPPING = "stopping"
    ERROR = "error"


class UiStateMachine:
    transitions = {
        UiState.IDLE: {UiState.IDLE, UiState.LOADING, UiState.PREPARING, UiState.ERROR},
        UiState.LOADING: {UiState.LOADING, UiState.IDLE, UiState.PREPARING, UiState.CANCELLING,
                          UiState.STOPPING, UiState.ERROR},
        UiState.PREPARING: {UiState.PREPARING, UiState.RUNNING, UiState.CANCELLING, UiState.STOPPING,
                            UiState.IDLE, UiState.ERROR},
        UiState.RUNNING: {UiState.RUNNING, UiState.STOPPING, UiState.IDLE, UiState.ERROR, UiState.PREPARING},
        UiState.CANCELLING: {UiState.CANCELLING, UiState.IDLE, UiState.ERROR},
        UiState.STOPPING: {UiState.STOPPING, UiState.IDLE, UiState.ERROR},
        UiState.ERROR: {UiState.ERROR, UiState.IDLE, UiState.LOADING, UiState.PREPARING},
    }

    def __init__(self, initial: UiState) -> None:
        self.state = initial

    def transition(self, target: UiState | str) -> UiState:
        next_state = UiState(target)
        if next_state not in self.transitions[self.state]:
            raise ValueError(f"Invalid UI state transition {self.state.value} -> {next_state.value}")
        self.state = next_state
        return next_state


class StudioBridge(QObject):
    changed = Signal()
    levelsChanged = Signal()
    statsChanged = Signal()
    voicesChanged = Signal()
    trayRequested = Signal()

    def __init__(self, root: Path, preview: bool = False, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.root = root
        self.inherited_temp = {}
        self.preview = preview
        self._settings_store = SettingsStore(root / "data" / "settings.json")
        self._settings = self._settings_store.read()
        self._inputs: list[dict] = []
        self._outputs: list[dict] = []
        self._cable: int | None = None
        self._virtual_microphone_name = ""
        self._virtual_microphone_default = False
        self._virtual_microphone_result = ""
        self._virtual_microphone_action = ""
        self._tray_available = False
        self._input = -1
        self._output = -1
        self._pitch = max(-12, min(12, self._integer_setting("pitch", 0)))
        self._block = self._integer_setting("block_ms", 250)
        self._supported_blocks = [250, 200, 160] if preview else []
        if self._block not in (250, 200, 160):
            self._block = 250
        self._monitor = self._settings.get("monitor") is True or self._settings.get("mode") == "headphones"
        self._state_machine = UiStateMachine(UiState.IDLE if preview else UiState.LOADING)
        self._message = tr("就绪") if preview else tr("正在连接声音引擎…")
        self._busy_operation = ""
        self._route_source = "stopped"
        self._route_phase = "stopped"
        self._requested_source = ""
        self._route_deadline = 0.0
        self._connected = False
        self._wire_connected = False
        self._devices_ready = preview
        self._capabilities = {
            "calibration": True, "live_sources": True, "virtual_microphone_setup": True, "file_conversion": True,
        } if preview else {}
        self._file = FileConversion()
        self._file_preview_timer = QTimer(self, singleShot=True)
        self._file_preview_timer.timeout.connect(self._finish_file_preview)
        self._calibration_prompts = list(_PREVIEW_CALIBRATION_PROMPTS) if preview else []
        self._calibration_stage = "closed"
        self._calibration_message = ""
        self._calibration_prompt = ""
        self._calibration_prompt_seconds = 0
        self._calibration_progress = 0.0
        self._calibration_choices: list[str] = []
        self._calibration_playing = ""
        self._calibration_preview_token = 0
        self._voices = {_DEFAULT_VOICE_ID: _DEFAULT_VOICE}
        self._voice_id = _DEFAULT_VOICE_ID
        self._worker_has_voice_catalog = False
        self._identity = None
        self._job = None
        self._session_id = ""
        self._timeline = deque(maxlen=60)
        self._retry_after = 0.0
        self._operation_deadline = 0.0
        self._input_level = 0.0
        self._output_level = 0.0
        self._action_started_at = 0.0
        self._action_name = ""
        self._preview_phase = 0.0
        self._stats: dict = {}
        self._toast = ""
        self._next_id = 0
        self._pending: dict[int, tuple[str, float]] = {}
        self._closing = False
        self._process: QProcess | None = None
        self._log_tail = ""
        self._transport = None
        self._save_timer = QTimer(self, singleShot=True, interval=300)
        self._save_timer.timeout.connect(self._persist)
        self._pitch_timer = QTimer(self, singleShot=True, interval=100)
        self._pitch_timer.timeout.connect(self._send_pitch)
        self._deadline_timer = QTimer(self, interval=350)
        self._deadline_timer.timeout.connect(self._check_deadlines)
        self._deadline_timer.start()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)
        self._preview_timer = QTimer(self)
        self._preview_timer.setInterval(80)
        self._preview_timer.timeout.connect(self._advance_preview)
        self._preview_transition_timer = QTimer(self, singleShot=True)
        self._preview_transition_timer.timeout.connect(self._finish_preview_transition)
        if preview:
            self._inputs = [{"id": 0, "name": "耳机麦克风 · USB Audio"},
                            {"id": 1, "name": "麦克风阵列 · Realtek Audio"}]
            self._outputs = [{"id": 2, "name": "耳机 · USB Audio"},
                             {"id": 3, "name": "CABLE Input · VB-Audio"}]
            self._input, self._output, self._cable = 0, 2, 3
            self._virtual_microphone_name = "CABLE Output (VB-Audio Virtual Cable)"

    def _integer_setting(self, key: str, default: int) -> int:
        value = self._settings.get(key)
        return value if type(value) is int else default

    def _persist(self) -> None:
        if self.preview or not self._devices_ready:
            return
        settings = {**self._settings, "schema": 1, "input": self._input, "output": self._output,
                    "input_name": self._device_name(self._inputs, self._input) or self._settings.get("input_name", ""),
                    "output_name": self._device_name(self._outputs, self._output) or self._settings.get("output_name", ""),
                    "pitch": self._pitch, "block_ms": self._block,
                    "monitor": self._monitor}
        settings.pop("mode", None)
        if self._worker_has_voice_catalog and self._voice_id:
            settings["voice_id"] = self._voice_id
        try:
            self._settings_store.write(settings)
            self._settings = settings
        except OSError as error:
            self._show_toast(f"设置未能保存：{error}")

    @staticmethod
    def _device_name(devices: list[dict], selected: int) -> str:
        return next((str(d["name"]) for d in devices if d["id"] == selected), "")

    def _restore_voices(self, result: dict, selected: str | None = None) -> None:
        self._worker_has_voice_catalog = "voices" in result
        catalog = result.get("voices", [_DEFAULT_VOICE])
        if not isinstance(catalog, list):
            catalog = []
        voices = {}
        for entry in catalog:
            if not isinstance(entry, dict):
                continue
            voice_id, name = entry.get("id"), entry.get("name")
            if not isinstance(voice_id, str) or not voice_id or not isinstance(name, str) or not name.strip():
                continue
            voices.setdefault(voice_id, {
                "id": voice_id, "name": name,
                **{field: entry[field] for field in ("description", "source", "license")
                   if isinstance(entry.get(field), str)},
            })
        self._voices = voices
        saved = selected or self._settings.get("voice_id")
        if isinstance(saved, str) and saved in voices:
            self._voice_id = saved
        elif _DEFAULT_VOICE_ID in voices:
            self._voice_id = _DEFAULT_VOICE_ID
        else:
            self._voice_id = next(iter(voices), "")
        self.voicesChanged.emit()

    @property
    def _state(self) -> UiState:
        return self._state_machine.state

    @_state.setter
    def _state(self, value: UiState | str) -> None:
        self._state_machine.transition(value)

    def _show_toast(self, text: str) -> None:
        self._toast = user_message(text)
        self.changed.emit()
        self._toast_timer.start(5500)

    def _set_state(self, state: UiState | str) -> bool:
        try:
            self._state = state
        except ValueError:
            log.warning("session=%s rejected state transition %s -> %s",
                        self._session_id, self._state.value, UiState(state).value)
            return False
        return True

    def _clear_toast(self) -> None:
        self._toast = ""
        self.changed.emit()

    @Slot()
    def launch(self) -> None:
        if self.preview or self._closing or self._process is not None:
            return
        try:
            self._identity = runtime_identity(self.root)
        except RuntimeError as error:
            self._on_failure(str(error))
            return
        self._set_state(UiState.LOADING)
        self._message = tr("正在连接声音引擎…")
        self._devices_ready = False
        self.changed.emit()
        address = rf"\\.\pipe\voxsolo-{uuid.uuid4().hex}"
        key = secrets.token_bytes(32)
        self._session_id = uuid.uuid4().hex
        log.info("session=%s Launching worker", self._session_id)
        process = QProcess(self)
        self._process = process
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("VOXSOLO_PIPE_KEY", key.hex())
        environment.insert("PYTHONDONTWRITEBYTECODE", "1")
        for name, value in PYTHON_UTF8_ENV.items():
            environment.insert(name, value)
        for name, value in self.inherited_temp.items():
            if value:
                environment.insert(name, value)
        worker = self.root / "worker" / "VoxSoloWorker.exe"
        frozen = bool(getattr(sys, "frozen", False))
        if worker.is_file():
            program = str(worker)
            arguments = []
            environment.insert("PYINSTALLER_RESET_ENVIRONMENT", "1")
            for name in list(environment.keys()):
                if name in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QML_IMPORT_PATH", "PYTHONHOME", "PYTHONPATH"):
                    environment.remove(name)
            if frozen:
                bundle = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)).resolve()
                entries = environment.value("PATH").split(os.pathsep)
                environment.insert("PATH", os.pathsep.join(
                    entry for entry in entries if entry and not self._under(entry, bundle)))
        elif frozen:
            log.error("session=%s required worker executable is missing", self._session_id)
            self._on_failure("声音引擎文件不完整。请修复或重新安装软件。")
            self._process = None
            return
        else:
            program = sys.executable
            arguments = ["-B", "-m", "voxsolo.backend.main"]
            environment.insert("PYTHONPATH", str(self.root / "src"))
        arguments += ["--root", str(self.root), "--pipe", address, "--parent-pid", str(os.getpid()),
                      "--session-id", self._session_id]
        process.setProgram(program)
        process.setArguments(arguments)
        process.setWorkingDirectory(str(self.root))
        process.setProcessEnvironment(environment)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self._read_worker_log)
        process.errorOccurred.connect(lambda error: self._on_process_error(process, error))
        process.finished.connect(self._on_worker_finished)
        process.started.connect(self._attach_job)
        self._transport = WorkerTransport(self)
        self._transport.connected.connect(self._on_connected)
        self._transport.message.connect(self._on_message)
        self._transport.failed.connect(self._on_failure)
        if frozen and os.name == "nt":
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        try:
            process.start()
        finally:
            if frozen and os.name == "nt":
                ctypes.windll.kernel32.SetDllDirectoryW(str(getattr(sys, "_MEIPASS", "")))
        if self._process is process:
            self._transport.connect_pipe(address, key)

    @Slot()
    def _attach_job(self) -> None:
        if os.name == "nt" and self._process is not None:
            try:
                self._job = WorkerJob()
                self._job.assign(self._process.processId())
            except OSError:
                log.exception("session=%s Job Object unavailable, worker parent watch is active", self._session_id)

    def _detach_transport(self) -> None:
        if self._transport is None:
            return
        self._transport.stop()
        self._transport.connected.disconnect(self._on_connected)
        self._transport.message.disconnect(self._on_message)
        self._transport.failed.disconnect(self._on_failure)
        self._transport = None

    @staticmethod
    def _under(entry: str, parent: Path) -> bool:
        try:
            return Path(entry).resolve().is_relative_to(parent)
        except (OSError, ValueError):
            return False

    def _read_worker_log(self) -> None:
        if self._process is not None:
            payload = bytes(self._process.readAllStandardOutput())
            try:
                decoded = payload.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                log.exception("session=%s worker output violated the UTF-8 contract", self._session_id)
                decoded = payload.decode("utf-8", errors="backslashreplace")
            self._log_tail = (self._log_tail + decoded)[-16000:]

    def _on_process_error(self, process: QProcess, error: QProcess.ProcessError) -> None:
        log.error("session=%s worker process error=%s detail=%s", self._session_id, error, process.errorString())
        self._on_failure("声音引擎无法启动。请重试；若问题仍在，请导出诊断报告。")

    def _on_worker_finished(self, exit_code: int, _status: QProcess.ExitStatus) -> None:
        process = self._process
        self._process = None
        if process:
            process.deleteLater()
        if self._job:
            self._job.close()
            self._job = None
        self._detach_transport()
        if not self._closing:
            tail = self._log_tail.strip().splitlines()
            detail = tail[-1] if tail else f"退出码 {exit_code}"
            log.error("session=%s worker exited code=%s status=%s detail=%s",
                      self._session_id, exit_code, _status, detail)
            if self._state != "error" or self._wire_connected:
                self._on_failure("声音引擎意外停止。请重新连接；若问题仍在，请导出诊断报告。")
            self.changed.emit()

    @Slot()
    def _on_connected(self) -> None:
        self._wire_connected = True
        self._message = "正在检查程序版本…"
        self.changed.emit()
        self._command("hello", {"build_id": self._identity["build_id"], "protocol_version": VERSION})

    @Slot(str)
    def _on_failure(self, message: str) -> None:
        if self._closing:
            return
        self._connected = False
        self._wire_connected = False
        self._busy_operation = ""
        self._reset_route()
        self._virtual_microphone_action = ""
        self._preview_timer.stop()
        if self._file.operation or self._file.phase == "ready":
            self._file.reset_result()
            self._file.fail(user_message(message))
        if self._calibration_stage != "closed":
            self._set_calibration_stage("failed", user_message(message))
        self._operation_deadline = 0.0
        self._pending.clear()
        self._retry_after = monotonic() + 1.0
        log.warning("session=%s %s", self._session_id, message)
        self._set_state(UiState.ERROR)
        self._message = user_message(message)
        self._input_level = self._output_level = 0.0
        self.changed.emit()
        self.levelsChanged.emit()
        self._detach_transport()
        if self._process is not None:
            if self._process.state() == QProcess.ProcessState.NotRunning:
                self._on_worker_finished(-1, QProcess.ExitStatus.CrashExit)
            else:
                self._process.kill()

    def _check_deadlines(self) -> None:
        now = monotonic()
        expired = next((op for op, deadline in self._pending.values() if now >= deadline), None)
        if (expired or (self._operation_deadline and now >= self._operation_deadline)
                or (self._route_deadline and now >= self._route_deadline)):
            self._on_failure("声音引擎响应超时，请重新连接后再试。")

    def _log_action_state_update(self, action: str, started_at: float) -> None:
        log.info("session=%s action=%s click_to_ui_state_ms=%.2f",
                 self._session_id, action, (monotonic() - started_at) * 1000)

    def _command(self, operation: str, arguments: dict | None = None) -> bool:
        if self.preview:
            self._show_toast("当前是界面预览，启动正常模式后即可使用声音功能。")
            return False
        if not self._wire_connected or self._transport is None:
            self._show_toast("声音引擎尚未连接。")
            return False
        self._next_id += 1
        try:
            self._transport.send({"id": self._next_id, "op": operation, "args": arguments or {}})
        except queue.Full:
            self._on_failure("声音引擎未能及时处理命令，请重新连接。")
            return False
        self._pending[self._next_id] = (operation, monotonic() + 12.0)
        return True

    @Slot(dict)
    def _on_message(self, message: dict) -> None:
        if "event" in message:
            if not self._connected:
                return
            data = message.get("data", {})
            event = message["event"]
            if event == "status":
                previous_operation = self._busy_operation
                try:
                    if not self._set_state(data.get("state", self._state.value)):
                        return
                except ValueError:
                    log.warning("session=%s worker sent unknown state %r", self._session_id, data.get("state"))
                    return
                self._message = user_message(data.get("message", self._message))
                self._busy_operation = data.get("operation", self._busy_operation)
                if self._state in ("idle", "error"):
                    if self._file.operation in FILE_OPERATIONS and previous_operation == self._file.operation:
                        self._file.fail(tr("操作已结束，请重试。"))
                    self._reset_route()
                    self._virtual_microphone_action = ""
                    if previous_operation == "calibration_play":
                        self._calibration_playing = ""
                    if self._calibration_stage == "cancelling" and previous_operation == "calibrate":
                        self._set_calibration_stage("closed")
                if self._busy_operation == "install_virtual_microphone":
                    # The interactive vendor setup can wait for a Windows dialog.
                    self._operation_deadline = 0.0
                elif self._state in ("preparing", "cancelling", "stopping", "loading"):
                    self._operation_deadline = monotonic() + 150
                else:
                    self._operation_deadline = 0.0
                if self._action_started_at and self._state in ("running", "stopping", "cancelling", "idle", "error"):
                    elapsed_ms = (monotonic() - self._action_started_at) * 1000
                    log.info("session=%s action=%s backend_state=%s elapsed_ms=%.2f",
                             self._session_id, self._action_name, self._state, elapsed_ms)
                    self._action_started_at = 0.0
                    self._action_name = ""
                if self._state != "running":
                    self._input_level = self._output_level = 0.0
                    self.levelsChanged.emit()
                self.changed.emit()
            elif event == "levels":
                self._input_level = self._level(data.get("input", 0))
                self._output_level = self._level(data.get("output", 0))
                self.levelsChanged.emit()
            elif event == "stats":
                self._stats = data
                self.statsChanged.emit()
            elif event == "stage":
                self._timeline.append(data)
                if data.get("status") == "complete":
                    log.info("session=%s stage=%s elapsed_ms=%s", self._session_id,
                             data.get("stage"), data.get("elapsed_ms"))
                if data.get("status") == "running" and data.get("message"):
                    if (self._file.operation in FILE_OPERATIONS and not self._file.stopping
                            and data.get("stage") in ("file_read", "model_load", "warmup")):
                        self._operation_deadline = monotonic() + 150
                    if data.get("stage") == "calibration_search" and self._calibration_stage in ("recording", "processing"):
                        self._operation_deadline = monotonic() + 365
                        self._set_calibration_stage("processing", tr("正在比较不同的变声设置…"))
                    self._message = user_message(data["message"])
                    self.changed.emit()
            elif event == "error":
                self._set_state(UiState.ERROR)
                self._message = user_message(data.get("message", "声音处理失败。"))
                self._reset_route()
                if self._file.operation:
                    self._file.fail(self._message)
                if self._virtual_microphone_action:
                    self._virtual_microphone_result = self._message
                    self._virtual_microphone_action = ""
                if self._calibration_stage in ("recording", "processing"):
                    self._set_calibration_stage("failed", self._message)
                elif self._calibration_playing:
                    self._calibration_playing = ""
                    self._calibration_message = self._message
                if self._busy_operation == "import_voice":
                    self._show_toast(self._message)
                self._busy_operation = ""
                self.changed.emit()
            elif event in ("calibration_prompt", "calibration_progress", "calibration_result"):
                self._on_calibration_event(event, data)
            elif event == "route":
                self._on_route_event(data)
            elif event == "file_conversion":
                self._on_file_conversion_event(data)
            elif event == "virtual_microphone_test":
                self._virtual_microphone_result = tr("测试通过，虚拟麦克风已收到测试音。") if data.get("ok") else tr("未收到测试音，请检查虚拟麦克风设备后重试。")
                self.changed.emit()
            elif event == "virtual_microphone_install":
                self._virtual_microphone_result = {
                    "installed": tr("安装完成，请刷新设备。"),
                    "already_installed": tr("已检测到虚拟麦克风，请刷新设备。"),
                    "restart_required": tr("请重启 Windows，再刷新设备。"),
                    "cancelled": tr("已取消安装。"),
                }.get(data.get("status"), tr("安装结束，请刷新设备。"))
                if data.get("default_capture_changed"):
                    self._virtual_microphone_result += " " + tr("Windows 默认输入已变化，请在录制设备中确认。")
                self.changed.emit()
            elif event == "voices_imported":
                self._restore_voices(data, data.get("selected"))
                self._save_timer.start()
                self._show_toast("音色已导入并选中。")
            return
        operation, _ = self._pending.pop(message.get("id"), ("", 0.0))
        if not operation:
            return
        if not message.get("ok", False):
            error = user_message(message.get("error", "操作未能完成。"))
            if operation in ("hello", "list_devices"):
                self._on_failure(error)
            elif operation in ("calibrate", "calibration_play", "calibration_confirm", "calibration_discard"):
                self._handle_calibration_failure(operation, error)
            elif operation in FILE_OPERATIONS:
                if self._file.operation == operation:
                    self._file.fail(error)
                    self.changed.emit()
            elif operation == "stop" and self._file.operation and self._file.stopping:
                self._on_failure(error)
            elif operation == "stop" and self._calibration_stage == "cancelling":
                self._set_calibration_stage("failed", error)
            elif operation in ("start", "switch_source", "stop"):
                self._on_failure(error)
            elif operation in ("install_virtual_microphone", "test_virtual_microphone"):
                self._virtual_microphone_action = ""
                self._virtual_microphone_result = error
                self.changed.emit()
            else:
                self._show_toast(error)
            return
        result = message.get("result", {})
        if operation == "hello":
            if (result.get("build_id") != self._identity["build_id"] or result.get("protocol_version") != VERSION
                    or result.get("product_version") != self._identity["product_version"]):
                self._on_failure("软件组件版本不一致。请修复或重新安装软件。")
                return
            supported = result.get("supported_block_ms", [])
            if not supported or any(type(value) is not int or value <= 0 for value in supported):
                self._on_failure("声音引擎未返回可用的音频设置。")
                return
            self._supported_blocks = sorted(set(supported), reverse=True)
            if self._block not in self._supported_blocks:
                self._block = self._supported_blocks[0]
            capabilities = result.get("capabilities", {})
            self._capabilities = {**capabilities, "voice_import": bool(capabilities.get("import_voice"))}
            self._calibration_prompts = [prompt["text"] for prompt in result.get("calibration_prompts", [])
                                         if isinstance(prompt, dict) and isinstance(prompt.get("text"), str)]
            self._restore_voices(result)
            self._connected = True
            self._message = "正在检测音频设备…"
            self.changed.emit()
            self._command("list_devices")
        elif operation == "list_devices":
            if not self._devices_ready:
                self._state, self._message = "idle", "就绪"
            input_name = self._device_name(self._inputs, self._input) or self._settings.get("input_name")
            output_name = self._device_name(self._outputs, self._output) or self._settings.get("output_name")
            self._inputs = [d for d in result.get("inputs", []) if not d.get("virtual") and not d["name"].upper().startswith("CABLE")]
            self._outputs = [d for d in result.get("outputs", []) if not d.get("virtual") and not d["name"].upper().startswith("CABLE")]
            self._cable = result.get("cable")
            virtual_microphone = result.get("virtual_microphone") or {}
            self._virtual_microphone_name = str(virtual_microphone.get("name", "")) if self._cable is not None else ""
            endpoint = virtual_microphone.get("endpoint_id")
            self._virtual_microphone_default = bool(endpoint and any(
                isinstance(device, dict) and device.get("endpoint_id") == endpoint
                for device in (result.get("default_capture") or {}).values()
            ))
            self._input = SettingsStore.restore_device(self._inputs, input_name)
            self._output = SettingsStore.restore_device(self._outputs, output_name)
            self._devices_ready = True
            if "mode" in self._settings:
                self._save_timer.start()
            log.info("session=%s Devices ready", self._session_id)
            self.changed.emit()
        elif operation == "calibration_confirm":
            self._set_calibration_stage("closed")
            self._show_toast("已应用这份调整。")
        elif operation == "calibration_discard":
            self._set_calibration_stage("closed")
        elif operation == "stop" and self._calibration_stage == "cancelling" and self._state in ("idle", "error"):
            self._set_calibration_stage("closed")

    def _on_file_conversion_event(self, data: dict) -> None:
        job = self._file
        if not job.operation or data.get("operation") != job.operation:
            return
        phase = data.get("phase")
        if phase == "error":
            job.fail(user_message(data.get("error") or "音频操作失败，请重试。"))
        elif job.operation == "convert_file":
            if phase in ("loading", "converting"):
                if not job.stopping:
                    job.phase = phase
                    job.update_progress(data.get("progress"))
                    if not self.preview:
                        self._operation_deadline = monotonic() + 150
            elif phase in ("ready", "cancelled"):
                job.phase = phase
                job.progress = 1.0 if phase == "ready" else 0.0
                job.end()
        elif job.operation == "play_file":
            if phase == "playing" and not job.stopping:
                self._operation_deadline = 0.0
            elif phase == "stopped":
                job.end()
        elif phase == "saved":
            job.saved_name = str(data.get("file_name", ""))
            job.end()
        self.changed.emit()

    def _finish_file_preview(self) -> None:
        operation = self._file.operation
        if operation == "convert_file":
            self._on_file_conversion_event({"operation": operation, "phase": "ready"})
        elif operation == "play_file":
            self._on_file_conversion_event({"operation": operation, "phase": "stopped"})

    def _reset_route(self) -> None:
        self._route_source = self._route_phase = "stopped"
        self._requested_source = ""
        self._route_deadline = 0.0

    def _on_route_event(self, data: dict) -> None:
        source, phase = data.get("source"), data.get("phase")
        if phase in ("stopped", "error"):
            self._reset_route()
        elif (self._state in ("preparing", "running") and self._busy_operation == "start"
              and source in ("raw", "converted") and phase in ("starting", "active")):
            self._route_source, self._route_phase = source, phase
            if source == self._requested_source:
                self._requested_source = ""
            self._route_deadline = monotonic() + 150 if phase == "starting" else 0.0
        else:
            return
        self.changed.emit()

    @staticmethod
    def _level(value: object) -> float:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.0

    def _set_calibration_stage(self, stage: str, message: str = "") -> None:
        self._calibration_stage = stage
        self._calibration_message = message
        self._calibration_progress = 0.0
        if stage == "closed":
            self._calibration_prompt = ""
            self._calibration_prompt_seconds = 0
            self._calibration_choices = []
            self._calibration_playing = ""
            self._calibration_preview_token += 1
        elif stage == "failed":
            self._calibration_playing = ""
        self.changed.emit()

    def _on_calibration_event(self, event: str, data: dict) -> None:
        if self._calibration_stage not in ("recording", "processing"):
            return
        if event == "calibration_prompt":
            self._calibration_prompt = str(data.get("text", ""))
            duration = data.get("seconds")
            self._calibration_prompt_seconds = duration if type(duration) is int and 0 < duration <= 30 else 0
            self._set_calibration_stage("recording", tr("正在录音，请读屏幕上的句子。"))
        elif event == "calibration_progress":
            done, total = data.get("done"), data.get("total")
            message = tr("正在准备声音模型…")
            if type(done) is int and type(total) is int and total > 0:
                self._calibration_progress = self._level(done / total)
                message = tr("正在比较变声设置（%1 / %2）").replace("%1", str(done)).replace("%2", str(total))
            self._calibration_stage = "processing"
            self._calibration_message = message
            self.changed.emit()
        elif data.get("status") == "cancelled":
            self._set_calibration_stage("closed")
        else:
            self._calibration_choices = list(dict.fromkeys(
                candidate["id"] for candidate in data.get("candidates", [])
                if isinstance(candidate, dict) and isinstance(candidate.get("id"), str) and candidate["id"]
            ))[:2]
            if self._calibration_choices:
                self._set_calibration_stage("results")
            else:
                self._set_calibration_stage("failed", calibration_failure(data.get("status"), data.get("reasons", [])))

    def _handle_calibration_failure(self, operation: str, message: str) -> None:
        if self._calibration_stage == "closed":
            return
        if operation == "calibration_play":
            self._calibration_playing = ""
        elif operation in ("calibration_confirm", "calibration_discard"):
            self._calibration_stage = "results"
        elif self._calibration_stage != "cancelling":
            self._set_calibration_stage("failed", message)
            return
        self._calibration_message = message
        self.changed.emit()

    def _complete_preview_calibration(self, token: int) -> None:
        if token == self._calibration_preview_token and self._calibration_stage == "processing":
            self._on_calibration_event("calibration_result", {
                "status": "ready", "candidates": [{"id": "previewA"}, {"id": "previewB"}]
            })

    def _advance_preview_calibration(self, token: int) -> None:
        if token == self._calibration_preview_token and self._calibration_stage == "recording":
            self._on_calibration_event("calibration_progress", {"done": 1, "total": 3})
            QTimer.singleShot(1000, lambda: self._complete_preview_calibration(token))

    def _advance_preview(self) -> None:
        self._preview_phase += 0.31
        self._input_level = 0.10
        self._output_level = 0.05 + 0.14 * (0.5 + 0.5 * math.sin(self._preview_phase))
        self.levelsChanged.emit()

    def _finish_preview_transition(self) -> None:
        if self._state in ("preparing", "running") and self._requested_source:
            self._state = "running"
            self._on_route_event({"source": self._requested_source, "phase": "active"})
            self._message = self.routeStatus
            self._preview_timer.start()
        elif self._state in ("cancelling", "stopping"):
            self._state, self._busy_operation, self._message = "idle", "", tr("就绪")
            self._reset_route()
            self._preview_timer.stop()
            self._input_level = self._output_level = 0.0
            self.levelsChanged.emit()
        self.changed.emit()

    @Property("QVariantList", notify=changed)
    def inputs(self) -> list[dict]: return self._inputs

    @Property("QVariantList", notify=changed)
    def outputs(self) -> list[dict]: return self._outputs

    @Property(int, notify=changed)
    def inputDevice(self) -> int: return self._input

    @Property(int, notify=changed)
    def outputDevice(self) -> int: return self._output

    @Property(int, notify=changed)
    def cableDevice(self) -> int: return self._cable if self._cable is not None else -1

    @Property(str, notify=changed)
    def virtualMicrophoneName(self) -> str: return self._virtual_microphone_name

    @Property(bool, notify=changed)
    def devicesReady(self) -> bool: return self._devices_ready

    @Property(int, notify=changed)
    def pitch(self) -> int: return self._pitch

    @Property(int, notify=changed)
    def blockMs(self) -> int: return self._block

    @Property(bool, notify=changed)
    def monitoring(self) -> bool: return self._monitor

    @Property(str, notify=changed)
    def state(self) -> str: return self._state.value

    @Property(str, notify=changed)
    def busyOperation(self) -> str: return self._busy_operation

    @Property(str, notify=changed)
    def routeSource(self) -> str: return self._requested_source or self._route_source

    @Property(str, notify=changed)
    def routePhase(self) -> str: return "starting" if self._requested_source else self._route_phase

    @Property(str, notify=changed)
    def routeStatus(self) -> str:
        if self._state in ("cancelling", "stopping") and self._busy_operation == "start":
            return tr("正在停止输出")
        if self.routePhase == "starting":
            return tr("正在准备变声") if self.routeSource == "converted" else tr("正在切换原声")
        if self.routePhase == "active":
            return tr("原声输出中") if self.routeSource == "raw" else tr("变声输出中")
        return tr("已停止输出")

    @Property(bool, notify=changed)
    def trayAvailable(self) -> bool: return self._tray_available

    @Property(str, notify=changed)
    def message(self) -> str: return self._message

    @Property(str, notify=changed)
    def toast(self) -> str: return self._toast

    @Property(bool, notify=changed)
    def connected(self) -> bool: return self._connected

    @Property(bool, constant=True)
    def previewMode(self) -> bool: return self.preview

    @Property(float, notify=levelsChanged)
    def inputLevel(self) -> float: return self._input_level

    @Property(float, notify=levelsChanged)
    def outputLevel(self) -> float: return self._output_level

    @Property("QVariantMap", notify=statsChanged)
    def stats(self) -> dict: return self._stats

    @Property(str, constant=True)
    def dataDirectory(self) -> str: return str(self.root / "data")

    @Property("QVariantList", notify=changed)
    def supportedBlocks(self): return self._supported_blocks

    @Property("QVariantMap", notify=changed)
    def capabilities(self): return self._capabilities

    @Property("QVariantMap", notify=changed)
    def fileConversion(self) -> dict:
        job = self._file
        voice_id = job.voice_id or self._voice_id
        can_choose = bool(self._capabilities.get("file_conversion") and self.canSelectVoice)
        has_file = job.source is not None
        has_result = job.phase == "ready"
        can_play = can_choose and self._output >= 0
        return {
            "fileName": job.source.name if job.source else "",
            "suggestedName": f"{job.source.stem}-变声.wav" if job.source else "",
            "voiceId": voice_id, "voiceName": self._voices.get(voice_id, {}).get("name", ""),
            "phase": job.phase, "progress": job.progress, "playing": job.playing,
            "error": job.error, "savedName": job.saved_name, "stopping": job.stopping,
            "busy": bool(job.operation),
            "canChoose": can_choose,
            "canConvert": can_choose and has_file and voice_id in self._voices,
            "canPlayOriginal": can_play and has_file,
            "canPlayConverted": can_play and has_result,
            "canExport": can_choose and has_result,
            "canCancel": job.operation == "convert_file" and not job.stopping,
            "canStopPlayback": job.operation == "play_file" and not job.stopping,
        }

    @Property(bool, notify=changed)
    def calibrationAvailable(self) -> bool:
        return bool(self._capabilities.get("calibration") and self._calibration_prompts)

    @Property(bool, notify=changed)
    def canOpenCalibration(self) -> bool:
        return (self.calibrationAvailable and self._devices_ready and bool(self._voice_id)
                and self.canSelectVoice)

    @Property(bool, notify=changed)
    def canRecordCalibration(self) -> bool:
        return (self._calibration_stage in ("setup", "failed") and self.calibrationAvailable
                and (self._connected or self.preview) and self._state in ("idle", "error")
                and self._input >= 0 and self._output >= 0 and bool(self._voice_id))

    @Property(bool, notify=changed)
    def canReviewCalibration(self) -> bool:
        return (self._calibration_stage == "results" and not self._calibration_playing
                and self._state in ("idle", "error") and (self._connected or self.preview))

    @Property(str, notify=changed)
    def calibrationStage(self) -> str: return self._calibration_stage

    @Property(str, notify=changed)
    def calibrationMessage(self) -> str: return self._calibration_message

    @Property(str, notify=changed)
    def calibrationScript(self) -> str:
        if self._calibration_stage == "recording":
            return self._calibration_prompt or tr("正在打开麦克风…")
        return "\n".join(self._calibration_prompts)

    @Property(int, notify=changed)
    def calibrationPromptSeconds(self) -> int: return self._calibration_prompt_seconds

    @Property(str, notify=changed)
    def calibrationDeviceHint(self) -> str:
        if self._input < 0 or self._output < 0:
            return tr("请先在设置里选择麦克风和耳机，再开始调整。")
        return ""

    @Property(float, notify=changed)
    def calibrationProgress(self) -> float: return self._calibration_progress

    @Property("QVariantList", notify=changed)
    def calibrationChoices(self) -> list[str]: return self._calibration_choices

    @Property(str, notify=changed)
    def calibrationPlaying(self) -> str: return self._calibration_playing

    @Property(bool, notify=changed)
    def needsDevices(self):
        if not self._devices_ready:
            return False
        return self._input < 0 or self._cable is None or (self._monitor and self._output < 0)

    @Property(bool, notify=changed)
    def canStart(self):
        return self._can_start_audio() and bool(self._voice_id)

    def _can_start_audio(self):
        return (self._calibration_stage == "closed" and (self._connected or self.preview) and self._devices_ready
                and not self.needsDevices and not self._virtual_microphone_action and not self._file.operation
                and self._state in ("idle", "error"))

    @Property(bool, notify=changed)
    def canUseRaw(self) -> bool:
        return bool(self._capabilities.get("live_sources") and self.routeSource != "raw"
                    and not self._requested_source and (self._can_start_audio() or self.canStop))

    @Property(bool, notify=changed)
    def canUseConverted(self) -> bool:
        return self.canStart or (self.canStop and self.routeSource == "raw" and bool(self._voice_id)
                                 and not self._requested_source)

    @Property(bool, notify=changed)
    def canStop(self):
        return ((self._connected or self.preview) and self._busy_operation == "start"
                and self._state in ("preparing", "running"))

    @Property(str, notify=changed)
    def deviceStatus(self):
        if not self._devices_ready:
            saved = self._settings.get("input_name")
            return f"{saved} · 等待确认" if saved else "正在检测设备"
        if self._cable is None:
            return tr("需要配置虚拟麦克风")
        if self._input < 0:
            return tr("请选择麦克风")
        if self._monitor and self._output < 0:
            return tr("请选择监听耳机")
        return tr("已检测到虚拟麦克风")

    @Property(str, notify=changed)
    def routingHint(self) -> str:
        if not self._devices_ready:
            return ""
        if self._cable is None:
            return tr("安装 VB-Audio 提供的 VB-CABLE 并刷新设备。已安装时，请在 Windows 中确认播放端和录制端均已启用。")
        return tr("在需要变声的软件里选一次这个录音设备。也可以在 Windows 的应用音量混合器里为支持的应用单独指定输入。")

    @Property(bool, notify=changed)
    def virtualMicrophoneIsDefault(self) -> bool:
        return self._virtual_microphone_default

    @Property(bool, notify=changed)
    def canConfigureVirtualMicrophone(self) -> bool:
        return (bool(self._capabilities.get("virtual_microphone_setup")) and self._devices_ready
                and (self._connected or self.preview) and self._calibration_stage == "closed"
                and self._state in ("idle", "error") and not self._virtual_microphone_action and not self._file.operation)

    @Property(str, notify=changed)
    def virtualMicrophoneResult(self) -> str:
        return self._virtual_microphone_result

    @Property("QVariantList", notify=voicesChanged)
    def voices(self) -> list[dict]: return list(self._voices.values())

    @Property(str, notify=changed)
    def voiceId(self) -> str: return self._voice_id

    @Property(str, notify=changed)
    def voiceName(self) -> str:
        return self._voices[self._voice_id]["name"] if self._voice_id else tr("暂无可用音色")

    @Property(str, notify=changed)
    def voiceDescription(self) -> str:
        return self._voices.get(self._voice_id, {}).get("description", "")

    @Property(bool, notify=changed)
    def canSelectVoice(self) -> bool:
        return (self._calibration_stage == "closed" and (self._connected or self.preview)
                and not self._virtual_microphone_action and not self._file.operation
                and self._state in ("idle", "error"))

    @Property(str, notify=changed)
    def appVersion(self): return (self._identity or {}).get("product_version", PRODUCT_VERSION)

    @Slot()
    def retry(self):
        if self._process is None and monotonic() >= self._retry_after:
            self.launch()

    @Slot()
    def exportDiagnostics(self):
        try:
            directory = self.root / "data" / "reports"
            directory.mkdir(parents=True, exist_ok=True)
            report = directory / f"diagnostics-{uuid.uuid4().hex[:8]}.json"
            report.write_text(json.dumps({"session": self._session_id, "release": self._identity,
                "state": self._state.value, "status": self._message, "devices": self.deviceStatus,
                "stats": self._stats, "timeline": list(self._timeline), "logs": {
                    "frontend": self._session_log("frontend.log"), "worker": self._session_log("worker.log"),
                    "worker_stdout": self._log_tail}}, ensure_ascii=False, indent=2), encoding="utf-8")
            self._show_toast("诊断报告已保存。")
        except OSError as error:
            self._show_toast(str(error))

    def _session_log(self, filename: str) -> list[str]:
        if not self._session_id:
            return []
        try:
            with (self.root / "data" / "logs" / filename).open("rb") as log_file:
                log_file.seek(max(0, log_file.seek(0, os.SEEK_END) - 128 * 1024))
                lines = log_file.read().decode("utf-8", errors="replace").splitlines()
        except OSError:
            return []
        marker = f"session={self._session_id}"
        return [line for line in lines if marker in line][-80:]

    @Slot()
    def openLogsDirectory(self):
        self._open_directory(self.root / "data" / "logs")

    @Slot(str)
    def setVoice(self, voice_id: str) -> None:
        if self.canSelectVoice and voice_id in self._voices and voice_id != self._voice_id:
            self._voice_id = voice_id
            self._save_timer.start()
            self.changed.emit()

    @Slot(QUrl)
    def chooseConversionFile(self, url: QUrl) -> None:
        if not self.fileConversion["canChoose"]:
            return
        path = Path(url.toLocalFile())
        if url.isLocalFile() and path.is_absolute():
            self._file.source = path
            self._file.reset_result()
            self.changed.emit()

    @Slot(str)
    def setFileConversionVoice(self, voice_id: str) -> None:
        if (self.fileConversion["canChoose"] and voice_id in self._voices
                and voice_id != self.fileConversion["voiceId"]):
            self._file.voice_id = voice_id
            self._file.reset_result()
            self.changed.emit()

    @Slot(str)
    def startFileConversion(self, voice_id: str) -> None:
        if not self.fileConversion["canConvert"] or voice_id not in self._voices:
            return
        args = {
            "path": str(self._file.source), "voice_id": voice_id,
            "pitch": self._pitch, "block_ms": self._block,
        }
        if self._input >= 0:
            args["input"] = self._input
        if not self.preview and not self._command("convert_file", args):
            return
        self._file.voice_id = voice_id
        self._file.begin("convert_file")
        self.changed.emit()
        if self.preview:
            self._on_file_conversion_event({"operation": "convert_file", "phase": "converting", "progress": 0.4})
            self._file_preview_timer.start(850)

    @Slot()
    def cancelFileConversion(self) -> None:
        if self.fileConversion["canCancel"]:
            self._stop_file_operation()

    @Slot(str)
    def playConversionAudio(self, kind: str) -> None:
        permission = {"original": "canPlayOriginal", "converted": "canPlayConverted"}.get(kind)
        if not permission or not self.fileConversion[permission]:
            return
        args = {"kind": kind, "output": self._output}
        if kind == "original":
            args["path"] = str(self._file.source)
        if not self.preview and not self._command("play_file", args):
            return
        self._file.begin("play_file", playing=kind)
        self.changed.emit()
        if self.preview:
            self._file_preview_timer.start(1000)

    @Slot()
    def stopConversionPlayback(self) -> None:
        if self.fileConversion["canStopPlayback"]:
            self._stop_file_operation()

    def _stop_file_operation(self) -> None:
        if not self.preview and not self._command("stop"):
            return
        job = self._file
        job.stopping = True
        if job.operation == "convert_file":
            job.phase = "cancelling"
        if self.preview:
            self._file_preview_timer.stop()
            self._on_file_conversion_event({
                "operation": job.operation, "phase": "cancelled" if job.operation == "convert_file" else "stopped",
            })
        else:
            self.changed.emit()

    @Slot(QUrl)
    def exportConversionWav(self, url: QUrl) -> None:
        if not self.fileConversion["canExport"]:
            return
        path = Path(url.toLocalFile())
        if not url.isLocalFile() or not path.is_absolute() or path.suffix.lower() != ".wav":
            self._file.error = tr("请选择 WAV 文件作为导出位置。")
            self.changed.emit()
            return
        if not self.preview and not self._command("export_file", {"path": str(path), "overwrite": True}):
            return
        self._file.begin("export_file")
        self._file.saved_name = ""
        if self.preview:
            self._on_file_conversion_event({"operation": "export_file", "phase": "saved", "file_name": path.name})
        else:
            self.changed.emit()

    @Slot()
    def importVoice(self) -> None:
        if not self.canSelectVoice or not self._capabilities.get("import_voice"):
            return
        model, _ = QFileDialog.getOpenFileName(None, tr("选择 RVC v2 音色"), "", "RVC (*.pth)")
        if not model:
            return
        index, _ = QFileDialog.getOpenFileName(
            None, tr("选择配套检索索引，可取消跳过"), str(Path(model).parent), "FAISS (*.index)")
        if self._command("import_voice", {"model": model, "index": index}):
            self._busy_operation = "import_voice"
            self._set_state(UiState.PREPARING)
            self._message = tr("正在检查并导入音色")
            self.changed.emit()

    @Slot(int)
    def setInput(self, value: int) -> None:
        self._input = value
        self._save_timer.start()
        self.changed.emit()

    @Slot(int)
    def setOutput(self, value: int) -> None:
        self._output = value
        self._save_timer.start()
        self.changed.emit()

    @Slot(int)
    def setPitch(self, value: int) -> None:
        self._pitch = max(-12, min(12, value))
        self._save_timer.start()
        self._pitch_timer.start()
        self.changed.emit()

    def _send_pitch(self):
        if self._state == "running":
            self._command("pitch", {"pitch": self._pitch})

    @Slot(int)
    def setBlock(self, value: int) -> None:
        if value in self._supported_blocks:
            self._block = value
            self._save_timer.start()
            self.changed.emit()

    @Slot(bool)
    def setMonitoring(self, value: bool) -> None:
        if self._state not in ("idle", "error"):
            return
        self._monitor = value
        self._save_timer.start()
        self.changed.emit()

    @Slot()
    def openWindowsSoundSettings(self) -> None:
        if os.name == "nt":
            control = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "control.exe"
            started, _ = QProcess.startDetached(str(control), ["mmsys.cpl,,1"])
            if started:
                return
        if not QDesktopServices.openUrl(QUrl("ms-settings:sound")):
            self._show_toast(tr("请打开 Windows 的「设置 → 系统 → 声音 → 更多声音设置 → 录制」。"))

    @Slot()
    def refreshDevices(self) -> None: self._command("list_devices")

    @Slot()
    def openWindowsVolumeMixer(self) -> None:
        if not QDesktopServices.openUrl(QUrl("ms-settings:apps-volume")):
            self.openWindowsSoundSettings()

    @Slot()
    def copyVirtualMicrophoneName(self) -> None:
        if self._virtual_microphone_name:
            QGuiApplication.clipboard().setText(self._virtual_microphone_name)
            self._show_toast(tr("已复制虚拟麦克风名称。"))

    def _configure_virtual_microphone(self, operation: str, progress: str) -> None:
        if self.canConfigureVirtualMicrophone and self._command(operation):
            self._virtual_microphone_action = operation
            self._virtual_microphone_result = progress
            self.changed.emit()

    @Slot()
    def testVirtualMicrophone(self) -> None:
        if self._cable is not None:
            self._configure_virtual_microphone("test_virtual_microphone", tr("正在测试虚拟麦克风…"))

    @Slot()
    def installVirtualMicrophone(self) -> None:
        if self._cable is None:
            self._configure_virtual_microphone("install_virtual_microphone", tr("正在准备驱动安装…"))

    def enable_tray(self) -> None:
        self._tray_available = True
        self.changed.emit()

    @Slot()
    def hideToTray(self) -> None:
        if self._tray_available:
            self.trayRequested.emit()

    @Slot(result=bool)
    def openCalibration(self) -> bool:
        if not self.canOpenCalibration:
            return False
        self._set_calibration_stage("setup")
        return True

    @Slot()
    def recordCalibration(self) -> None:
        if not self.canRecordCalibration:
            return
        self._calibration_choices = []
        self._calibration_prompt = ""
        self._calibration_prompt_seconds = 0
        self._set_calibration_stage("recording")
        if self.preview:
            self._on_calibration_event("calibration_prompt", {"text": self._calibration_prompts[0], "seconds": 2})
            self._calibration_preview_token += 1
            token = self._calibration_preview_token
            QTimer.singleShot(1200, lambda: self._advance_preview_calibration(token))
        elif not self._command("calibrate", {
            "input": self._input, "voice_id": self._voice_id, "block_ms": self._block, "pitch": self._pitch,
        }):
            if self._calibration_stage == "recording":
                self._set_calibration_stage("failed", self._toast)

    @Slot(str)
    def playCalibration(self, candidate: str) -> None:
        if not self.canReviewCalibration or candidate not in self._calibration_choices:
            return
        self._calibration_playing = candidate
        self._calibration_message = ""
        self.changed.emit()
        if self.preview:
            QTimer.singleShot(800, self._finish_preview_calibration_playback)
        elif not self._command("calibration_play", {"id": candidate, "output": self._output}):
            self._handle_calibration_failure("calibration_play", self._toast)

    def _finish_preview_calibration_playback(self) -> None:
        self._calibration_playing = ""
        self.changed.emit()

    @Slot(str)
    def applyCalibration(self, candidate: str) -> None:
        if not self.canReviewCalibration or candidate not in self._calibration_choices:
            return
        if self.preview:
            self._set_calibration_stage("closed")
            return
        self._set_calibration_stage("applying", tr("正在应用这份调整…"))
        if not self._command("calibration_confirm", {"id": candidate}):
            self._handle_calibration_failure("calibration_confirm", self._toast)

    @Slot(bool)
    def cancelCalibration(self, rejected: bool = False) -> None:
        stage = self._calibration_stage
        if stage in ("applying", "cancelling") or self._calibration_playing:
            return
        if self.preview or stage in ("closed", "setup", "failed"):
            self._set_calibration_stage("closed")
        elif stage == "results" and self.canReviewCalibration:
            self._set_calibration_stage("cancelling", tr("正在结束调整…"))
            if not self._command("calibration_discard", {"reject": rejected}):
                self._handle_calibration_failure("calibration_discard", self._toast)
        elif stage in ("recording", "processing"):
            self._set_calibration_stage("cancelling", tr("正在取消调整…"))
            if not self._command("stop") and self._calibration_stage == "cancelling":
                self._set_calibration_stage("failed", self._toast)

    @Slot()
    def toggleSession(self) -> None:
        if self.canUseConverted:
            self.useConverted()
        elif self.canStop:
            self.stopOutput()

    @Slot()
    def useConverted(self) -> None:
        if self.canUseConverted:
            self._use_source("converted")

    @Slot()
    def useRaw(self) -> None:
        if self.canUseRaw:
            self._use_source("raw")

    @Slot()
    def stopOutput(self) -> None:
        if not self.canStop or (not self.preview and not self._command("stop")):
            return
        next_state = "cancelling" if self._state == "preparing" else "stopping"
        self._state = next_state
        self._message = tr("正在停止输出")
        self._action_started_at = monotonic()
        self._action_name = next_state
        self.changed.emit()
        if self.preview:
            self._preview_timer.stop()
            self._preview_transition_timer.start(180)

    def _use_source(self, source: str) -> None:
        if self.canStop:
            if self.preview or self._command("switch_source", {"source": source}):
                self._requested_source = source
                self._route_deadline = monotonic() + 150
                self.changed.emit()
                if self.preview:
                    self._preview_transition_timer.start(350)
            return
        arguments = {"input": self._input,
                     "output": self._cable, "monitor": self._output if self._monitor else None,
                     "mode": "cable", "pitch": self._pitch, "block_ms": self._block}
        if self._capabilities.get("live_sources"):
            arguments["source"] = source
        if self._worker_has_voice_catalog:
            arguments["voice_id"] = self._voice_id
        if not self.preview and not self._command("start", arguments):
            return
        self._state = "preparing"
        self._busy_operation = "start"
        if self._capabilities.get("live_sources"):
            self._requested_source = source
            self._route_deadline = monotonic() + 150
        self._message = tr("正在准备变声") if source == "converted" else tr("正在打开麦克风")
        self._action_started_at = monotonic()
        self._action_name = "start"
        state_started_at = self._action_started_at
        self.changed.emit()
        QTimer.singleShot(0, lambda: self._log_action_state_update("start", state_started_at))
        if self.preview:
            self._preview_transition_timer.start(650)

    @Slot()
    def openDataDirectory(self) -> None:
        self._open_directory(self.root / "data")

    def _open_directory(self, directory):
        try:
            directory.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))
        except OSError as error:
            self._show_toast(str(error))

    @Slot()
    def shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._persist()
        if self._wire_connected:
            self._command("shutdown")
        if self._process is not None and self._process.state() != QProcess.ProcessState.NotRunning:
            process = self._process
            if not process.waitForFinished(1600):
                process.kill()
                process.waitForFinished(400)
        if self._job:
            self._job.close()
        self._detach_transport()
