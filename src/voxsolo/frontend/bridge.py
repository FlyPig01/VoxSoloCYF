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
from PySide6.QtGui import QDesktopServices
from voxsolo.shared.protocol import VERSION
from voxsolo.shared.release import PRODUCT_VERSION, runtime_identity
from voxsolo.shared.runtime_env import PYTHON_UTF8_ENV

from .transport import WorkerTransport
from .strings import tr, user_message
from .settings_store import SettingsStore
from .windows import WorkerJob

log = logging.getLogger("voxsolo.frontend")


class UiState(StrEnum):
    IDLE = "idle"
    LOADING = "loading"
    PREPARING = "preparing"
    RUNNING = "running"
    CANCELLING = "cancelling"
    STOPPING = "stopping"
    RECORDING = "recording"
    PLAYING = "playing"
    ERROR = "error"


class UiStateMachine:
    transitions = {
        UiState.IDLE: {UiState.IDLE, UiState.LOADING, UiState.PREPARING, UiState.RECORDING, UiState.PLAYING, UiState.ERROR},
        UiState.LOADING: {UiState.LOADING, UiState.IDLE, UiState.PREPARING, UiState.RECORDING, UiState.CANCELLING,
                          UiState.STOPPING, UiState.ERROR},
        UiState.PREPARING: {UiState.PREPARING, UiState.RUNNING, UiState.CANCELLING, UiState.STOPPING,
                            UiState.IDLE, UiState.ERROR},
        UiState.RUNNING: {UiState.RUNNING, UiState.STOPPING, UiState.IDLE, UiState.ERROR, UiState.PREPARING},
        UiState.CANCELLING: {UiState.CANCELLING, UiState.IDLE, UiState.ERROR},
        UiState.STOPPING: {UiState.STOPPING, UiState.IDLE, UiState.ERROR},
        UiState.RECORDING: {UiState.RECORDING, UiState.LOADING, UiState.STOPPING, UiState.IDLE, UiState.ERROR},
        UiState.PLAYING: {UiState.PLAYING, UiState.STOPPING, UiState.IDLE, UiState.ERROR},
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
        self._input = -1
        self._output = -1
        self._pitch = max(-12, min(12, self._integer_setting("pitch", 0)))
        self._block = self._integer_setting("block_ms", 250)
        self._supported_blocks = [250, 200, 160] if preview else []
        if self._block not in (250, 200, 160):
            self._block = 250
        self._mode = str(self._settings.get("mode", "headphones"))
        if self._mode not in ("headphones", "cable"):
            self._mode = "headphones"
        self._monitor = bool(self._settings.get("monitor", False))
        self._state_machine = UiStateMachine(UiState.IDLE if preview else UiState.LOADING)
        self._message = tr("就绪") if preview else tr("正在连接声音引擎…")
        self._busy_operation = ""
        self._connected = False
        self._wire_connected = False
        self._devices_ready = preview
        self._capabilities = {"voice_preview": preview}
        self._identity = None
        self._job = None
        self._session_id = ""
        self._timeline = deque(maxlen=60)
        self._retry_after = 0.0
        self._operation_deadline = 0.0
        self._has_preview = False
        self._input_level = 0.0
        self._output_level = 0.0
        self._record_progress = 0.0
        self._record_started_at = 0.0
        self._preview_duration = 0.0
        self._play_progress = 0.0
        self._play_started_at = 0.0
        self._playing_kind = ""
        self._action_started_at = 0.0
        self._action_name = ""
        self._preview_phase = 0.0
        self._stats: dict = {}
        self._toast = ""
        self._toast_action = ""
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
        self._record_timer = QTimer(self)
        self._record_timer.setInterval(50)
        self._record_timer.timeout.connect(self._update_record_progress)
        self._preview_timer = QTimer(self)
        self._preview_timer.setInterval(80)
        self._preview_timer.timeout.connect(self._advance_preview)
        self._play_timer = QTimer(self)
        self._play_timer.setInterval(50)
        self._play_timer.timeout.connect(self._update_play_progress)
        if preview:
            self._inputs = [{"id": 0, "name": "耳机麦克风 · USB Audio"},
                            {"id": 1, "name": "麦克风阵列 · Realtek Audio"}]
            self._outputs = [{"id": 2, "name": "耳机 · USB Audio"},
                             {"id": 3, "name": "CABLE Input · VB-Audio"}]
            self._input, self._output, self._cable = 0, 2, 3

    def _integer_setting(self, key: str, default: int) -> int:
        value = self._settings.get(key)
        return value if type(value) is int else default

    def _persist(self) -> None:
        if self.preview or not self._devices_ready:
            return
        settings = {"schema": 1, "input": self._input, "output": self._output,
                    "input_name": self._device_name(self._inputs, self._input) or self._settings.get("input_name", ""),
                    "output_name": self._device_name(self._outputs, self._output) or self._settings.get("output_name", ""),
                    "pitch": self._pitch, "block_ms": self._block,
                    "mode": self._mode, "monitor": self._monitor}
        try:
            self._settings_store.write(settings)
            self._settings = settings
        except OSError as error:
            self._show_toast(f"设置未能保存：{error}")

    @staticmethod
    def _device_name(devices: list[dict], selected: int) -> str:
        return next((str(d["name"]) for d in devices if d["id"] == selected), "")

    @property
    def _state(self) -> UiState:
        return self._state_machine.state

    @_state.setter
    def _state(self, value: UiState | str) -> None:
        self._state_machine.transition(value)

    def _show_toast(self, text: str, action: str = "") -> None:
        self._toast = user_message(text)
        self._toast_action = action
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
        self._toast_action = ""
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
        self._has_preview = False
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
        self._has_preview = False
        self._record_timer.stop()
        self._preview_timer.stop()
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
        if expired or (self._operation_deadline and now >= self._operation_deadline):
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
                previous_state = self._state
                try:
                    if not self._set_state(data.get("state", self._state.value)):
                        return
                except ValueError:
                    log.warning("session=%s worker sent unknown state %r", self._session_id, data.get("state"))
                    return
                self._message = user_message(data.get("message", self._message))
                self._busy_operation = data.get("operation", self._busy_operation)
                self._has_preview = bool(data.get("has_preview", self._has_preview))
                self._preview_duration = max(0.0, float(data.get("preview_duration", self._preview_duration)))
                if self._state in ("preparing", "cancelling", "stopping", "loading"):
                    self._operation_deadline = monotonic() + 150
                elif self._state == "recording":
                    self._operation_deadline = monotonic() + 15
                else:
                    self._operation_deadline = 0.0
                if self._state == "recording" and previous_state != "recording":
                    self._record_started_at = monotonic()
                    self._record_progress = 0.0
                    self._record_timer.start()
                elif self._state != "recording":
                    self._record_timer.stop()
                    if self._state in ("idle", "error"):
                        self._record_progress = 0.0
                if self._state != "playing":
                    self._play_timer.stop()
                    self._play_progress = 0.0
                    self._play_started_at = 0.0
                    self._playing_kind = ""
                if self._action_started_at and self._state in ("running", "stopping", "cancelling", "idle", "error"):
                    elapsed_ms = (monotonic() - self._action_started_at) * 1000
                    log.info("session=%s action=%s backend_state=%s elapsed_ms=%.2f",
                             self._session_id, self._action_name, self._state, elapsed_ms)
                    self._action_started_at = 0.0
                    self._action_name = ""
                if self._state not in ("running", "recording", "playing"):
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
                    self._message = user_message(data["message"])
                    self.changed.emit()
            elif event == "error":
                self._set_state(UiState.ERROR)
                self._message = user_message(data.get("message", "声音处理失败。"))
                self._busy_operation = ""
                self._record_timer.stop()
                self._play_timer.stop()
                self.changed.emit()
            return
        operation, _ = self._pending.pop(message.get("id"), ("", 0.0))
        if not operation:
            return
        if not message.get("ok", False):
            error = user_message(message.get("error", "操作未能完成。"))
            if operation in ("hello", "list_devices"):
                self._on_failure(error)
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
            self._capabilities = {**capabilities, "voice_import": bool(capabilities.get("import_voice")),
                                  "voice_preview": bool(capabilities.get("preview"))}
            self._connected = True
            self._message = "正在检测音频设备…"
            self.changed.emit()
            self._command("list_devices")
        elif operation == "list_devices":
            if not self._devices_ready:
                self._state, self._message = "idle", "就绪"
            input_name = self._device_name(self._inputs, self._input) or self._settings.get("input_name")
            output_name = self._device_name(self._outputs, self._output) or self._settings.get("output_name")
            self._inputs = [d for d in result.get("inputs", []) if not d["name"].upper().startswith("CABLE")]
            self._outputs = [d for d in result.get("outputs", []) if not d["name"].upper().startswith("CABLE")]
            self._cable = result.get("cable")
            self._input = SettingsStore.restore_device(self._inputs, input_name)
            self._output = SettingsStore.restore_device(self._outputs, output_name)
            self._devices_ready = True
            log.info("session=%s Devices ready", self._session_id)
            self.changed.emit()
        elif operation == "save":
            self._show_toast("原声和变声录音已保存。", action="openRecordings")

    @staticmethod
    def _level(value: object) -> float:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.0

    def _update_record_progress(self) -> None:
        progress = min(1.0, (monotonic() - self._record_started_at) / 5.0)
        if progress != self._record_progress:
            self._record_progress = progress
            self.changed.emit()

    def _update_play_progress(self) -> None:
        if self._preview_duration <= 0 or not self._play_started_at:
            return
        progress = min(1.0, (monotonic() - self._play_started_at) / self._preview_duration)
        if progress != self._play_progress:
            self._play_progress = progress
            self.changed.emit()
        if self.preview and progress >= 1:
            self._play_timer.stop()
            self._state, self._message = "idle", "试听已就绪"
            self._playing_kind = ""
            self._play_started_at = 0.0
            self.changed.emit()

    def _advance_preview(self) -> None:
        self._preview_phase += 0.31
        self._input_level = 0.10
        self._output_level = 0.05 + 0.14 * (0.5 + 0.5 * math.sin(self._preview_phase))
        self.levelsChanged.emit()

    def _finish_preview_transition(self, state: str, message: str) -> None:
        if self._state not in ("preparing", "cancelling", "stopping"):
            return
        self._state = state
        self._busy_operation = "start" if state == "running" else ""
        self._message = message
        if state == "running":
            self._preview_timer.start()
        else:
            self._preview_timer.stop()
            self._input_level = self._output_level = 0.0
            self.levelsChanged.emit()
        self.changed.emit()

    def _toggle_preview_session(self) -> None:
        if self._state == "running":
            self._state, self._message = "stopping", "正在停止"
            self._preview_timer.stop()
            self.changed.emit()
            QTimer.singleShot(180, lambda: self._finish_preview_transition("idle", "就绪"))
        elif self._state == "preparing":
            self._state, self._message = "cancelling", "正在取消启动"
            self.changed.emit()
            QTimer.singleShot(180, lambda: self._finish_preview_transition("idle", "就绪"))
        elif self._state in ("idle", "error"):
            self._state, self._message, self._busy_operation = "preparing", "正在准备音色…", "start"
            self.changed.emit()
            QTimer.singleShot(650, lambda: self._finish_preview_transition("running", "实时转换中"))

    def _finish_preview_recording(self) -> None:
        if self._state != "recording":
            return
        self._record_timer.stop()
        self._record_progress = 1.0
        self._preview_duration = 5.0
        self._has_preview = True
        self._state, self._message = "idle", "试听已就绪"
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

    @Property(int, notify=changed)
    def pitch(self) -> int: return self._pitch

    @Property(int, notify=changed)
    def blockMs(self) -> int: return self._block

    @Property(str, notify=changed)
    def mode(self) -> str: return self._mode

    @Property(bool, notify=changed)
    def monitoring(self) -> bool: return self._monitor

    @Property(str, notify=changed)
    def state(self) -> str: return self._state.value

    @Property(str, notify=changed)
    def busyOperation(self) -> str: return self._busy_operation

    @Property(str, notify=changed)
    def message(self) -> str: return self._message

    @Property(str, notify=changed)
    def toast(self) -> str: return self._toast

    @Property(str, notify=changed)
    def toastAction(self) -> str: return self._toast_action

    @Property(bool, notify=changed)
    def connected(self) -> bool: return self._connected

    @Property(bool, constant=True)
    def previewMode(self) -> bool: return self.preview

    @Property(bool, notify=changed)
    def hasPreview(self) -> bool: return self._has_preview

    @Property(float, notify=changed)
    def recordProgress(self) -> float: return self._record_progress

    @Property(float, notify=changed)
    def previewDuration(self) -> float: return self._preview_duration

    @Property(float, notify=changed)
    def playProgress(self) -> float: return self._play_progress

    @Property(str, notify=changed)
    def playingKind(self) -> str: return self._playing_kind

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

    @Property(bool, notify=changed)
    def needsDevices(self):
        if not self._devices_ready:
            return False
        local_output_needed = self._mode == "headphones" or self._monitor
        return self._input < 0 or (local_output_needed and self._output < 0) or (self._mode == "cable" and self._cable is None)

    @Property(bool, notify=changed)
    def canStart(self):
        return (self._connected or self.preview) and self._devices_ready and not self.needsDevices and self._state in ("idle", "error")

    @Property(bool, notify=changed)
    def canStop(self):
        return self._connected and self._devices_ready and self._state in (
            "running", "preparing", "cancelling", "stopping", "loading", "recording", "playing")

    @Property(str, notify=changed)
    def deviceStatus(self):
        if not self._devices_ready:
            saved = self._settings.get("input_name")
            return f"{saved} · 等待确认" if saved else "正在检测设备"
        mic = self._device_name(self._inputs, self._input) or "请选择麦克风"
        output = ("CABLE Input" if self._cable is not None else "未检测到 VB-CABLE") if self._mode == "cable" else (
            self._device_name(self._outputs, self._output) or "请选择耳机")
        return f"{mic}  →  {output}"

    @Property(str, constant=True)
    def voiceName(self): return "VCTK p231"

    @Property(str, constant=True)
    def voiceDescription(self): return "女声 · RVC v2"

    @Property(str, notify=changed)
    def appVersion(self): return (self._identity or {}).get("product_version", PRODUCT_VERSION)

    @Property(str, notify=statsChanged)
    def diagnosticsText(self):
        return json.dumps(self._stats, ensure_ascii=False, indent=2) if self._stats else "启动变声后将显示运行数据。"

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

    @Slot(str)
    def setMode(self, value: str) -> None:
        if value in ("headphones", "cable"):
            self._mode = value
            self._save_timer.start()
            self.changed.emit()

    @Slot(bool)
    def setMonitoring(self, value: bool) -> None:
        self._monitor = value
        self._save_timer.start()
        self.changed.emit()

    @Slot()
    def refreshDevices(self) -> None: self._command("list_devices")

    @Slot()
    def toggleSession(self) -> None:
        if self.preview:
            self._toggle_preview_session()
            return

        if self._state in ("preparing", "running"):
            previous_state = self._state
            next_state = "cancelling" if previous_state == "preparing" else "stopping"
            state_started_at = monotonic()
            self._state = next_state
            self._message = "正在取消启动" if next_state == "cancelling" else "正在停止"
            self._action_started_at = monotonic()
            self._action_name = next_state
            self.changed.emit()
            QTimer.singleShot(0, lambda: self._log_action_state_update(next_state, state_started_at))
            if not self._command("stop") and self._state == next_state:
                self._state = previous_state
                self._message = "正在加载音色" if previous_state == "preparing" else "实时转换中"
                self.changed.emit()
            return

        if not self.canStart or self._state in ("cancelling", "stopping"):
            return
        self._state = "preparing"
        self._busy_operation = "start"
        self._message = "正在加载音色"
        self._action_started_at = monotonic()
        self._action_name = "start"
        state_started_at = self._action_started_at
        self.changed.emit()
        QTimer.singleShot(0, lambda: self._log_action_state_update("start", state_started_at))
        arguments = {"input": self._input,
                     "output": self._cable if self._mode == "cable" else self._output,
                     "monitor": self._output if self._mode == "cable" and self._monitor else None,
                     "mode": self._mode, "pitch": self._pitch, "block_ms": self._block}
        if not self._command("start", arguments) and self._state == "preparing":
            self._state = "idle"
            self._busy_operation = ""
            self._message = "就绪"
            self._action_started_at = 0.0
            self._action_name = ""
            self.changed.emit()

    @Slot()
    def recordPreview(self) -> None:
        if self.preview:
            if self._state in ("idle", "error"):
                self._record_progress = 0.0
                self._record_started_at = monotonic()
                self._has_preview = False
                self._state, self._message = "recording", "正在录音，请说话"
                self._record_timer.start()
                QTimer.singleShot(5000, self._finish_preview_recording)
                self.changed.emit()
            return
        if self._input < 0:
            self._show_toast("请先选择麦克风。")
            return
        self._command("record", {"input": self._input, "pitch": self._pitch, "block_ms": self._block})

    @Slot(str)
    def playPreview(self, kind: str) -> None:
        if self.preview:
            if self._state == "playing":
                self._play_timer.stop()
                self._state, self._message = "idle", "试听已就绪"
                self._playing_kind = ""
                self._play_started_at = 0.0
                self._play_progress = 0.0
                self.changed.emit()
            elif self._has_preview and self._state == "idle":
                self._playing_kind = kind
                self._play_progress = 0.0
                self._play_started_at = monotonic()
                self._state, self._busy_operation, self._message = "playing", "play", "正在播放试听"
                self._play_timer.start()
                self.changed.emit()
            return
        if self._state == "playing":
            self._state, self._message = "stopping", "正在停止播放"
            self._action_started_at = monotonic()
            self._action_name = "stop_playback"
            self.changed.emit()
            if not self._command("stop") and self._state == "stopping":
                self._state = "playing"
                self._message = "正在播放试听"
                self.changed.emit()
            return
        if self._output < 0:
            self._show_toast("请先选择耳机输出。")
            return
        if not self._has_preview or self._state != "idle":
            return
        self._playing_kind = kind
        self._play_progress = 0.0
        self._play_started_at = monotonic()
        self._state, self._busy_operation, self._message = "playing", "play", "正在播放试听"
        self._play_timer.start()
        self.changed.emit()
        if not self._command("play", {"output": self._output, "kind": kind}) and self._state == "playing":
            self._play_timer.stop()
            self._state, self._busy_operation, self._message = "idle", "", "就绪"
            self._playing_kind = ""
            self._play_started_at = 0.0
            self.changed.emit()

    @Slot()
    def savePreview(self) -> None:
        if self.preview and self._has_preview:
            self._show_toast("界面预览不会写入录音文件。")
            return
        if self._has_preview and self._state == "idle":
            self._command("save")

    @Slot()
    def openDataDirectory(self) -> None:
        self._open_directory(self.root / "data")

    @Slot()
    def openRecordingsDirectory(self) -> None:
        self._open_directory(self.root / "data" / "recordings")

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
