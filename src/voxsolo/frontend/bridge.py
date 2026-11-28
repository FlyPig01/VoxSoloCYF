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
from voxsolo.shared.engine_routes import ENGINE_NAMES, route_name
from voxsolo.shared.file_pitch import FilePitch
from voxsolo.shared.protocol import VERSION
from voxsolo.shared.release import PRODUCT_VERSION, runtime_identity
from voxsolo.shared.runtime_env import PYTHON_UTF8_ENV

from .file_conversion import FILE_OPERATIONS, FileConversion
from .transport import WorkerTransport
from .strings import tr, user_message
from .settings_store import SettingsStore
from voxsolo.shared.ptt_key import normalize_key
from .windows import WorkerJob

log = logging.getLogger("voxsolo.frontend")

_DEFAULT_VOICE_ID = "ssb0009"
_CAPTURE_ROLES = ("console", "multimedia", "communications")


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
    startupReadyChanged = Signal()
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
        self._default_capture: dict = {}
        self._default_capture_readable = preview
        self._virtual_microphone_default = False
        self._virtual_microphone_default_roles: frozenset[str] = frozenset()
        self._virtual_microphone_result = ""
        self._virtual_microphone_action = ""
        self._tray_available = False
        self._input = -1
        self._output = -1
        self._monitor = self._settings.get("monitor") is True or self._settings.get("mode") == "headphones"
        self._state_machine = UiStateMachine(UiState.IDLE if preview else UiState.LOADING)
        self._sentence_status = ""
        try:
            self._ptt_key = normalize_key(self._settings.get("ptt_key", "F8"))
        except ValueError:
            self._ptt_key = "F8"
        self._message = tr("就绪") if preview else tr("正在连接声音引擎…")
        self._startup_complete = preview
        self._startup_error = ""
        self._startup_message = tr("正在连接声音引擎…")
        self._busy_operation = ""
        self._connected = False
        self._wire_connected = False
        self._devices_ready = preview
        self._capabilities = {
            "live_conversion": True, "virtual_microphone_setup": True, "file_conversion": True,
        } if preview else {}
        self._compute_preference = {
            mode: "cpu" if self._settings.get(f"{mode}_compute") == "cpu" else "gpu"
            for mode in ENGINE_NAMES
        }
        self._gpu_reasons = {mode: "" for mode in ENGINE_NAMES}
        self._live_gpu_fallback_reason = ""
        self._file = FileConversion()
        self._file_preview_timer = QTimer(self, singleShot=True)
        self._file_preview_timer.timeout.connect(self._finish_file_preview)
        self._voices: dict[str, dict] = {}
        self._voice_id = ""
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
            self._restore_voices({"voices": [
                {"id": _DEFAULT_VOICE_ID, "name": tr("普通话女声 A"), "live": True, "file": True},
                {"id": "ssb1711", "name": tr("普通话女声 B"), "live": True, "file": True},
            ]})
            self._inputs = [{"id": 0, "name": "耳机麦克风 · USB Audio"},
                            {"id": 1, "name": "麦克风阵列 · Realtek Audio"}]
            self._outputs = [{"id": 2, "name": "耳机 · USB Audio"},
                             {"id": 3, "name": "CABLE Input · VB-Audio"}]
            self._input, self._output, self._cable = 0, 2, 3
            self._virtual_microphone_name = "CABLE Output (VB-Audio Virtual Cable)"
            self._default_capture = {
                "console": {"endpoint_id": "preview-mic", "name": "AULA-G7"},
                "multimedia": {"endpoint_id": "preview-mic", "name": "AULA-G7"},
                "communications": {"endpoint_id": "preview-cable", "name": self._virtual_microphone_name},
            }
            self._virtual_microphone_default_roles = frozenset({"communications"})
            self._virtual_microphone_default = True

    def _persist(self) -> None:
        if self.preview or not self._devices_ready:
            return
        settings = {**self._settings, "schema": 1, "input": self._input, "output": self._output,
                    "input_name": self._device_name(self._inputs, self._input) or self._settings.get("input_name", ""),
                    "output_name": self._device_name(self._outputs, self._output) or self._settings.get("output_name", ""),
                    "monitor": self._monitor, "ptt_key": self._ptt_key,
                    **{f"{mode}_compute": choice for mode, choice in self._compute_preference.items()}}
        for legacy_key in ("mode", "pitch", "block_ms"):
            settings.pop(legacy_key, None)
        if self._voice_id:
            settings["voice_id"] = self._voice_id
        else:
            settings.pop("voice_id", None)
        try:
            self._settings_store.write(settings)
            self._settings = settings
        except OSError as error:
            self._show_toast(f"设置未能保存：{error}")

    @staticmethod
    def _device_name(devices: list[dict], selected: int) -> str:
        return next((str(d["name"]) for d in devices if d["id"] == selected), "")

    def _restore_voices(self, result: dict, selected: str | None = None) -> None:
        catalog = result.get("voices", [])
        if not isinstance(catalog, list):
            catalog = []
        voices = {}
        for entry in catalog:
            if not isinstance(entry, dict):
                continue
            voice_id, name = entry.get("id"), entry.get("name")
            if not isinstance(voice_id, str) or not voice_id or not isinstance(name, str) or not name.strip():
                continue
            voice = {
                "id": voice_id, "name": name,
                **{field: entry[field] for field in ("description", "source", "license")
                   if isinstance(entry.get(field), str)},
            }
            voice["live"] = entry.get("live", True) is True
            voice["file"] = entry.get("file", True) is True
            voice["imported"] = entry.get("imported") is True
            for device in ("cpu", "gpu"):
                if device in entry:
                    voice[device] = entry[device] is True
            voices.setdefault(voice_id, voice)
        self._voices = voices
        self._restore_voice_selection(selected)
        self.voicesChanged.emit()
        self.changed.emit()

    def _restore_voice_selection(self, selected=None):
        selectable = [voice_id for voice_id, voice in self._voices.items() if self._voice_selectable(voice)]
        saved = self._voice_id or self._settings.get("voice_id")
        if isinstance(selected, str) and selected in selectable:
            self._update_voice_selection(selected)
        elif isinstance(saved, str) and saved in self._voices:
            self._update_voice_selection(saved)
        elif _DEFAULT_VOICE_ID in selectable:
            self._update_voice_selection(_DEFAULT_VOICE_ID)
        else:
            self._update_voice_selection(next(iter(selectable), ""))

    def _update_voice_selection(self, voice_id: str) -> None:
        if voice_id != self._voice_id:
            self._voice_id = voice_id
            self._file.reset_result()

    def _compute_device(self, mode):
        if self._compute_preference[mode] == "gpu" and not self._gpu_reason(mode):
            return "gpu"
        return "cpu"

    def _gpu_reason(self, mode):
        return self._gpu_reasons[mode] or (self._live_gpu_fallback_reason if mode == "live" else "")

    def _voice_usable(self, voice, mode):
        return voice.get(self._compute_device(mode), voice.get(mode)) is True

    def _voice_selectable(self, voice):
        return self._voice_usable(voice, "live") or self._voice_usable(voice, "file")

    def _compute_notice(self, mode):
        reason = self._gpu_reason(mode)
        if self._compute_preference[mode] != "gpu" or not reason:
            return ""
        if mode == "live" and not self._gpu_reasons[mode] and self.canSelectVoice:
            return tr("已切换到 CPU。选择 GPU 可重试。")
        return tr("已自动切换到 CPU。") + reason + "。"

    def _set_compute_device(self, mode, device):
        if not self.canSelectVoice or device not in ENGINE_NAMES[mode]:
            return
        if device == "gpu" and self._gpu_reasons[mode]:
            self._show_toast(self._gpu_reasons[mode])
            return
        if mode == "live" and device == "gpu":
            self._live_gpu_fallback_reason = ""
        self._compute_preference[mode] = device
        self._save_timer.start()
        self.voicesChanged.emit()
        self.changed.emit()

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
        self._startup_message = tr("正在连接声音引擎…")
        self._startup_error = ""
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
        self._startup_message = tr("正在连接声音引擎…")
        self.changed.emit()
        self._command("hello", {"build_id": self._identity["build_id"], "protocol_version": VERSION})

    @Slot(str)
    def _on_failure(self, message: str) -> None:
        if self._closing:
            return
        if not self._startup_complete:
            self._startup_error = user_message(message)
        self._connected = False
        self._wire_connected = False
        self._busy_operation = ""
        self._virtual_microphone_action = ""
        self._preview_timer.stop()
        if self._file.operation or self._file.has_result:
            self._file.reset_result()
            self._file.fail(user_message(message))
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
                previous_operation = self._busy_operation
                try:
                    if not self._set_state(data.get("state", self._state.value)):
                        return
                except ValueError:
                    log.warning("session=%s worker sent unknown state %r", self._session_id, data.get("state"))
                    return
                if data.get("state") == "error" or self._state != "error":
                    self._message = user_message(data.get("message", self._message))
                self._busy_operation = data.get("operation", self._busy_operation)
                if self._state in ("idle", "error"):
                    if self._file.operation in FILE_OPERATIONS and previous_operation == self._file.operation:
                        self._file.fail(tr("操作已结束，请重试。"))
                    self._virtual_microphone_action = ""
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
                    self._sentence_status = ""
                    self._input_level = self._output_level = 0.0
                    self.levelsChanged.emit()
                self.changed.emit()
            elif event == "levels":
                self._input_level = self._level(data.get("input", 0))
                self._output_level = self._level(data.get("output", 0))
                self.levelsChanged.emit()
            elif event == "sentence":
                if self._state == "running":
                    if data.get("phase") == "warning":
                        self._show_toast(tr("转换队列已满，最早一句被丢弃。"))
                    elif data.get("phase") == "failed":
                        self._show_toast(tr("这一句转换失败。"))
                    else:
                        self._sentence_status = self._sentence_text(data)
                        self.changed.emit()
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
                            and data.get("stage") in ("file_read", "model_load", "warmup", "file_convert")):
                        timeout = 185 if data["stage"] in ("model_load", "file_convert") else 150
                        self._operation_deadline = monotonic() + timeout
                    if self._state != "error":
                        self._message = user_message(data["message"])
                        self.changed.emit()
            elif event == "error":
                self._set_state(UiState.ERROR)
                self._message = user_message(data.get("message", "声音处理失败。"))
                if self._file.operation:
                    self._file.fail(self._message)
                if self._virtual_microphone_action:
                    self._virtual_microphone_result = self._message
                    self._virtual_microphone_action = ""
                if self._busy_operation == "import_voice":
                    self._show_toast(self._message)
                self._busy_operation = ""
                self.changed.emit()
            elif event == "file_conversion":
                self._on_file_conversion_event(data)
            elif event == "compute_fallback":
                mode = data.get("mode")
                if mode in ENGINE_NAMES:
                    reason = user_message(data.get("reason") or "GPU 无法使用")
                    if mode == "live" and data.get("retryable") is True:
                        self._live_gpu_fallback_reason = reason
                    else:
                        self._gpu_reasons[mode] = reason
                    self._show_toast(self._compute_notice(mode))
                    self.voicesChanged.emit()
                    self.changed.emit()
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
                if data.get("cpu_feature_pending"):
                    self._show_toast(tr("音色已导入。CPU 音色特征待生成，可先使用 GPU。"))
                else:
                    self._show_toast(tr("音色已导入。"))
            return
        operation, _ = self._pending.pop(message.get("id"), ("", 0.0))
        if not operation:
            return
        if not message.get("ok", False):
            error = user_message(message.get("error", "操作未能完成。"))
            if operation in ("hello", "list_devices"):
                self._on_failure(error)
            elif operation in FILE_OPERATIONS:
                if self._file.operation == operation:
                    self._file.fail(error)
                    self.changed.emit()
            elif operation == "stop" and self._file.operation and self._file.stopping:
                self._on_failure(error)
            elif operation in ("start", "stop"):
                self._on_failure(error)
            elif operation in ("install_virtual_microphone", "test_virtual_microphone"):
                self._virtual_microphone_action = ""
                self._virtual_microphone_result = error
                self.changed.emit()
            elif operation == "import_voice" and self._busy_operation == operation:
                self._busy_operation = ""
                self._set_state(UiState.IDLE)
                self._message = tr("就绪")
                self._show_toast(error)
            else:
                self._show_toast(error)
            return
        result = message.get("result", {})
        if operation in ("rename_voice", "delete_voice"):
            previous_voice = self._voice_id
            self._restore_voices(result)
            if self._voice_id != previous_voice:
                self._save_timer.start()
            elif operation == "rename_voice" and self._file.has_result:
                self._file.result_voice = self.voiceName
            self._show_toast(tr("音色已重命名。") if operation == "rename_voice" else tr("音色已删除。"))
        elif operation == "hello":
            if (result.get("build_id") != self._identity["build_id"] or result.get("protocol_version") != VERSION
                    or result.get("product_version") != self._identity["product_version"]):
                self._on_failure("软件组件版本不一致。请修复或重新安装软件。")
                return
            capabilities = result.get("capabilities", {})
            self._capabilities = dict(capabilities) if isinstance(capabilities, dict) else {}
            reason = result.get("gpu_unavailable_reason")
            self._gpu_reasons = {mode: user_message(reason) if isinstance(reason, str) and reason else ""
                                 for mode in ENGINE_NAMES}
            self._live_gpu_fallback_reason = ""
            self._restore_voices(result)
            self._connected = True
            self._startup_message = tr("正在检查音频设备…")
            notice = self._compute_notice("live") or self._compute_notice("file")
            if notice:
                self._show_toast(notice)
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
            default_capture = result.get("default_capture")
            self._default_capture = default_capture if isinstance(default_capture, dict) else {}
            self._default_capture_readable = (
                not result.get("default_capture_error", False)
                and all(role in self._default_capture for role in _CAPTURE_ROLES)
            )
            self._virtual_microphone_default_roles = frozenset(
                role for role, device in self._default_capture.items()
                if endpoint and isinstance(device, dict) and device.get("endpoint_id") == endpoint
            )
            self._virtual_microphone_default = bool(self._virtual_microphone_default_roles)
            self._input = SettingsStore.restore_device(self._inputs, input_name)
            self._output = SettingsStore.restore_device(self._outputs, output_name)
            self._devices_ready = True
            startup_was_complete = self._startup_complete
            self._startup_complete = True
            self._startup_error = ""
            self._startup_message = tr("就绪")
            if not startup_was_complete:
                self.startupReadyChanged.emit()
            if any(key in self._settings for key in ("mode", "pitch", "block_ms")):
                self._save_timer.start()
            log.info("session=%s Devices ready", self._session_id)
            self.changed.emit()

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
                    if job.phase != phase:
                        job.progress = 0.0
                    job.phase = phase
                    job.update_progress(data.get("progress"))
                    if not self.preview:
                        self._operation_deadline = monotonic() + (185 if phase == "converting" else 150)
            elif phase == "ready":
                job.result_engine = str(data.get("engine") or self.fileEngine)
                job.result_voice = str(self._voices.get(data.get("voice_id", self._voice_id), {}).get("name", ""))
                job.result_pitch = None
                job.result_auto_tenths = None
                if "pitch_mode" in data:
                    try:
                        job.result_pitch = FilePitch.from_args(data)
                    except ValueError:
                        log.warning("Invalid file pitch in result metadata")
                if job.result_pitch is not None and job.result_pitch.mode == "auto":
                    value = data.get("pitch_auto_tenths")
                    if type(value) is int and -1200 <= value <= 1200:
                        job.result_auto_tenths = value
                self._finish_file_conversion()
            elif phase == "cancelled":
                job.restore_phase("cancelled")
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

    def _finish_file_conversion(self) -> None:
        job = self._file
        job.has_result = True
        job.restore_phase()
        job.saved_name = ""
        job.end()

    def _finish_file_preview(self) -> None:
        operation = self._file.operation
        if operation == "convert_file":
            result = {"operation": operation, "phase": "ready"}
            if self.filePitchAvailable:
                result.update(pitch_mode=self._file.pitch.mode, pitch_tenths=self._file.pitch.tenths)
                if self._file.pitch.mode == "auto":
                    result["pitch_auto_tenths"] = 32
            self._on_file_conversion_event(result)
        elif operation == "play_file":
            self._on_file_conversion_event({"operation": operation, "phase": "stopped"})

    @staticmethod
    def _sentence_text(data: dict) -> str:
        phase = data.get("phase")
        pending = data.get("pending", 0)
        queue = tr(" · 队列 %1").replace("%1", str(pending)) if pending else ""
        if phase == "waiting":
            return tr("等待说话") + queue
        if phase == "queued":
            return tr("待转换 %1 句").replace("%1", str(pending or 1))
        if phase == "converting":
            return tr("GPU 转换中") + queue
        if phase == "playing":
            return tr("正在播出") + queue
        return ""

    @staticmethod
    def _level(value: object) -> float:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.0

    def _advance_preview(self) -> None:
        self._preview_phase += 0.31
        self._input_level = 0.10
        self._output_level = 0.05 + 0.14 * (0.5 + 0.5 * math.sin(self._preview_phase))
        self.levelsChanged.emit()

    def _finish_preview_transition(self) -> None:
        if self._state == "preparing":
            self._state = "running"
            self._message = self.routeStatus
            self._preview_timer.start()
        elif self._state in ("cancelling", "stopping"):
            self._state, self._busy_operation, self._message = "idle", "", tr("就绪")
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

    @Property(bool, notify=changed)
    def monitoring(self) -> bool: return self._monitor

    @Property(str, notify=changed)
    def pttKey(self) -> str: return self._ptt_key

    @Slot(str)
    def setPttKey(self, value: str) -> None:
        try:
            key = normalize_key(value)
        except ValueError as error:
            self._show_toast(str(error))
            self.changed.emit()
            return
        if key != self._ptt_key:
            self._ptt_key = key
            self._save_timer.start()
            self.changed.emit()

    @Property(str, notify=changed)
    def state(self) -> str: return self._state.value

    @Property(str, notify=changed)
    def busyOperation(self) -> str: return self._busy_operation

    @Property(str, notify=changed)
    def routePhase(self) -> str:
        if self._busy_operation == "start":
            if self._state == "preparing":
                return "starting"
            if self._state == "running":
                return "active"
        return "stopped"

    @Property(str, notify=changed)
    def routeStatus(self) -> str:
        if self._state in ("cancelling", "stopping") and self._busy_operation == "start":
            return tr("正在停止输出")
        if self.routePhase == "starting":
            return self._message
        if self.routePhase == "active":
            return self._sentence_status or tr("变声输出中")
        return tr("已停止输出")

    @Property(bool, notify=changed)
    def trayAvailable(self) -> bool: return self._tray_available

    @Property(str, notify=changed)
    def message(self) -> str: return self._message

    @Property(str, notify=changed)
    def toast(self) -> str: return self._toast

    @Property(bool, notify=changed)
    def connected(self) -> bool: return self._connected

    @Property(bool, notify=startupReadyChanged)
    def startupReady(self) -> bool: return self._startup_complete

    @Property(str, notify=changed)
    def startupError(self) -> str: return self._startup_error

    @Property(str, notify=changed)
    def startupMessage(self) -> str: return self._startup_message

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

    @Property("QVariantMap", notify=changed)
    def capabilities(self): return self._capabilities

    @Property("QVariantMap", notify=changed)
    def fileConversion(self) -> dict:
        job = self._file
        voice_id = self._voice_id
        voice = self._voices.get(voice_id, {})
        voice_usable = self._voice_usable(voice, "file")
        can_choose = bool(self._capabilities.get("file_conversion") and self.canSelectVoice)
        has_file = job.source is not None
        can_convert = can_choose and has_file and voice_usable
        can_play = can_choose and self._output >= 0
        pitch_label = ""
        if job.result_pitch is not None:
            if job.result_pitch.mode == "auto":
                pitch_label = (tr("自动音高未生效") if job.result_auto_tenths is None else
                               tr("自动音高 {shift} 半音").format(
                                   shift=f"{job.result_auto_tenths / 10:+.1f}"))
            else:
                pitch_label = tr("手动音高 {shift} 半音").format(shift=f"{job.result_pitch.tenths / 10:+.1f}")
        return {
            "fileName": job.source.name if job.source else "",
            "suggestedName": f"{job.source.stem}-变声.wav" if job.source else "",
            "voiceId": voice_id, "voiceName": voice.get("name", ""),
            "voiceUnavailable": bool(voice_id and not voice_usable),
            "phase": job.phase, "progress": job.progress, "playing": job.playing,
            "error": job.error, "savedName": job.saved_name, "stopping": job.stopping,
            "busy": bool(job.operation), "operation": job.operation, "hasResult": job.has_result,
            "resultEngine": job.result_engine, "resultVoice": job.result_voice, "resultPitch": pitch_label,
            "resultPitchMode": job.result_pitch.mode if job.result_pitch is not None else "",
            "resultPitchAutoTenths": job.result_auto_tenths,
            "canChoose": can_choose,
            "canConvert": can_convert,
            "canPlayOriginal": can_play and has_file,
            "canPlayConverted": can_play and job.has_result,
            "canExport": can_choose and job.has_result,
            "canCancel": job.operation == "convert_file" and not job.stopping,
            "canStopPlayback": job.operation == "play_file" and not job.stopping,
        }

    @Property(bool, notify=changed)
    def needsDevices(self):
        if not self._devices_ready:
            return False
        return self._input < 0 or self._cable is None or (self._monitor and self._output < 0)

    @Property(bool, notify=changed)
    def canStart(self):
        return (self.liveAvailable and self.canSelectVoice and self._devices_ready
                and not self.needsDevices and self._voice_usable(self._voices.get(self._voice_id, {}), "live"))

    @Property(bool, notify=changed)
    def liveAvailable(self) -> bool:
        return self._capabilities.get("live_conversion") is True

    @Property(str, notify=changed)
    def liveEngine(self) -> str:
        return route_name("live", self.liveCompute) if self.liveAvailable else ""

    @Property(str, notify=changed)
    def fileEngine(self) -> str:
        return route_name("file", self.fileCompute) if self._capabilities.get("file_conversion") else ""

    @Property(str, notify=changed)
    def liveCompute(self) -> str: return self._compute_device("live")

    @Property(str, notify=changed)
    def fileCompute(self) -> str: return self._compute_device("file")

    @Property(bool, notify=changed)
    def filePitchAvailable(self) -> bool:
        return self._capabilities.get("file_conversion") is True and self.fileCompute == "gpu"

    @Property(str, notify=changed)
    def filePitchMode(self) -> str: return self._file.pitch.mode

    @Property(int, notify=changed)
    def filePitchTenths(self) -> int: return self._file.pitch.tenths

    @Slot(str)
    def setFilePitchMode(self, mode: str) -> None:
        if self.filePitchAvailable and self.canSelectVoice and mode in ("auto", "manual"):
            pitch = FilePitch(mode, self._file.pitch.tenths)
            if self._file.pitch != pitch:
                self._file.pitch = pitch
                self.changed.emit()

    @Slot(int)
    def setFilePitchTenths(self, tenths: int) -> None:
        if (self.filePitchAvailable and self.canSelectVoice and self._file.pitch.mode == "manual"
                and type(tenths) is int and -240 <= tenths <= 240 and tenths != self._file.pitch.tenths):
            self._file.pitch = FilePitch("manual", tenths)
            self.changed.emit()

    @Property(str, notify=changed)
    def liveComputeNotice(self) -> str: return self._compute_notice("live")

    @Property(str, notify=changed)
    def fileComputeNotice(self) -> str: return self._compute_notice("file")

    @Slot(str)
    def setLiveCompute(self, device: str) -> None: self._set_compute_device("live", device)

    @Slot(str)
    def setFileCompute(self, device: str) -> None: self._set_compute_device("file", device)

    @Property(bool, notify=changed)
    def canUseConverted(self) -> bool:
        return self.canStart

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

    @Property(bool, notify=changed)
    def virtualMicrophoneIsDefault(self) -> bool:
        return self._virtual_microphone_default

    @Property(bool, notify=changed)
    def externalInputReady(self) -> bool:
        return {"console", "multimedia", "communications"} <= self._virtual_microphone_default_roles

    def _default_capture_name(self, role: str) -> str:
        if not self._default_capture_readable:
            return tr("暂时无法读取")
        endpoint = self._default_capture.get(role)
        if not isinstance(endpoint, dict):
            return tr("未设置")
        return str(endpoint.get("name") or tr("未命名设备"))

    @Property(bool, notify=changed)
    def defaultCaptureReadable(self) -> bool:
        return self._default_capture_readable

    @Property(str, notify=changed)
    def defaultCaptureConsoleName(self) -> str:
        return self._default_capture_name("console")

    @Property(str, notify=changed)
    def defaultCaptureMultimediaName(self) -> str:
        return self._default_capture_name("multimedia")

    @Property(str, notify=changed)
    def defaultCaptureCommunicationsName(self) -> str:
        return self._default_capture_name("communications")

    @Property(bool, notify=changed)
    def defaultCaptureOrdinaryRolesDiffer(self) -> bool:
        if not self._default_capture_readable:
            return False
        console = self._default_capture.get("console")
        multimedia = self._default_capture.get("multimedia")
        if console is None or multimedia is None:
            return console is not multimedia
        console_id = console.get("endpoint_id")
        multimedia_id = multimedia.get("endpoint_id")
        if console_id is not None and multimedia_id is not None:
            return console_id != multimedia_id
        return console.get("name") != multimedia.get("name")

    @Property(str, notify=changed)
    def externalInputStatus(self) -> str:
        if not self._devices_ready:
            return tr("正在检测虚拟麦克风…")
        if self._cable is None:
            return tr("未检测到可用的虚拟麦克风")
        return self._virtual_microphone_name or tr("虚拟麦克风")

    @Property(str, notify=changed)
    def virtualMicrophoneSetupHint(self) -> str:
        if not self._devices_ready or self._cable is None:
            return ""
        if not self._default_capture_readable:
            return tr("Windows 默认：状态暂不可读")
        if self.externalInputReady:
            return tr("Windows 默认：已设为虚拟麦克风")
        if self._virtual_microphone_default_roles:
            return tr("Windows 默认：部分用途为虚拟麦克风")
        return tr("Windows 默认：其他设备")

    @Property(bool, notify=changed)
    def canConfigureVirtualMicrophone(self) -> bool:
        return (bool(self._capabilities.get("virtual_microphone_setup")) and self._devices_ready
                and (self._connected or self.preview)
                and self._state in ("idle", "error") and not self._virtual_microphone_action and not self._file.operation)

    @Property(str, notify=changed)
    def virtualMicrophoneResult(self) -> str:
        return self._virtual_microphone_result

    @Property("QVariantList", notify=voicesChanged)
    def voices(self) -> list[dict]:
        return [{**voice, "live": self._voice_usable(voice, "live"), "file": self._voice_usable(voice, "file"),
                 "selectable": self._voice_selectable(voice)} for voice in self._voices.values()]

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
        return ((self._connected or self.preview) and not self._virtual_microphone_action
                and not self._file.operation and self._state in ("idle", "error")
                and not any(op in ("rename_voice", "delete_voice") for op, _ in self._pending.values()))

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
        if (self.canSelectVoice and self._voice_selectable(self._voices.get(voice_id, {}))
                and voice_id != self._voice_id):
            self._update_voice_selection(voice_id)
            self._save_timer.start()
            self.changed.emit()

    def _manage_voice(self, operation: str, voice_id: str, **arguments) -> None:
        if (self.canSelectVoice and self._capabilities.get("voice_manage")
                and self._voices.get(voice_id, {}).get("imported")
                and self._command(operation, {"voice_id": voice_id, **arguments})):
            self.changed.emit()

    @Slot(str, str)
    def renameVoice(self, voice_id: str, name: str) -> None:
        if self._voices.get(voice_id, {}).get("name") != name.strip():
            self._manage_voice("rename_voice", voice_id, name=name)

    @Slot(str)
    def deleteVoice(self, voice_id: str) -> None:
        self._manage_voice("delete_voice", voice_id)

    @Slot(QUrl)
    def chooseConversionFile(self, url: QUrl) -> None:
        if not self.fileConversion["canChoose"]:
            return
        path = Path(url.toLocalFile())
        if url.isLocalFile() and path.is_absolute():
            self._file.source = path
            self._file.reset_result()
            self.changed.emit()

    @Slot()
    def startFileConversion(self) -> None:
        if not self.fileConversion["canConvert"]:
            return
        args = {"path": str(self._file.source), "voice_id": self._voice_id, "compute_device": self.fileCompute}
        if self.filePitchAvailable:
            pitch = self._file.pitch
            args.update(pitch_mode=pitch.mode, pitch_tenths=pitch.tenths if pitch.mode == "manual" else 0)
        if not self.preview and not self._command("convert_file", args):
            return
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
                "operation": job.operation,
                "phase": "cancelled" if job.operation == "convert_file" else "stopped",
            })
        else:
            self.changed.emit()

    @Slot(QUrl, str)
    def exportConversionAudio(self, url: QUrl, format_name: str) -> None:
        if not self.fileConversion["canExport"]:
            return
        path = Path(url.toLocalFile())
        if (format_name not in ("wav", "flac", "mp3") or not url.isLocalFile() or not path.is_absolute()
                or path.suffix.casefold() != f".{format_name}"):
            self._file.error = tr("请选择与导出格式相符的文件扩展名。")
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
        if not self.canSelectVoice or not self._capabilities.get("voice_import"):
            return
        source, _ = QFileDialog.getOpenFileName(
            None, tr("选择参考录音"), "", tr("音频 (*.wav *.flac *.ogg *.mp3 *.m4a *.aac)"))
        if source and self._command("import_voice", {"path": source}):
            self._busy_operation = "import_voice"
            self._set_state(UiState.PREPARING)
            self._message = tr("正在导入参考录音…")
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
    def refreshDevices(self) -> None:
        if self._connected and self._state in ("idle", "error") and not self._file.operation:
            self._command("list_devices")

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

    @Slot()
    def toggleSession(self) -> None:
        if self.canUseConverted:
            self.useConverted()
        elif self.canStop:
            self.stopOutput()

    @Slot()
    def useConverted(self) -> None:
        if not self.canUseConverted:
            return
        arguments = {"input": self._input, "output": self._cable,
                     "monitor": self._output if self._monitor else None,
                     "mode": "cable", "voice_id": self._voice_id, "compute_device": self.liveCompute,
                     "ptt_key": self._ptt_key}
        if not self.preview and not self._command("start", arguments):
            return
        self._state = "preparing"
        self._busy_operation = "start"
        self._sentence_status = ""
        self._message = tr("正在准备变声")
        self._action_started_at = monotonic()
        self._action_name = "start"
        state_started_at = self._action_started_at
        self.changed.emit()
        QTimer.singleShot(0, lambda: self._log_action_state_update("start", state_started_at))
        if self.preview:
            self._preview_transition_timer.start(650)

    @Slot()
    def stopOutput(self) -> None:
        if not self.canStop or (not self.preview and not self._command("stop")):
            return
        next_state = "cancelling" if self._state == "preparing" else "stopping"
        self._state = next_state
        self._sentence_status = ""
        self._message = tr("正在停止输出")
        self._action_started_at = monotonic()
        self._action_name = next_state
        self.changed.emit()
        if self.preview:
            self._preview_timer.stop()
            self._preview_transition_timer.start(180)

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
