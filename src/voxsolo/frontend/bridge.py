"""Main-thread QObject view model. This module intentionally never imports torch."""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import secrets
import sys
import uuid

from PySide6.QtCore import QObject, Property, QProcess, QProcessEnvironment, QTimer, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl

from .transport import WorkerTransport


class StudioBridge(QObject):
    changed = Signal()
    levelsChanged = Signal()
    statsChanged = Signal()

    def __init__(self, root: Path, preview: bool = False, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.root = root
        self.preview = preview
        self._settings_path = root / "data" / "settings.json"
        self._settings = self._read_settings()
        self._inputs: list[dict] = []
        self._outputs: list[dict] = []
        self._cable: int | None = None
        self._input = int(self._settings.get("input", -1))
        self._output = int(self._settings.get("output", -1))
        self._pitch = max(-12, min(12, int(self._settings.get("pitch", 0))))
        self._block = int(self._settings.get("block_ms", 250))
        if self._block not in (250, 200, 160, 120):
            self._block = 250
        self._mode = str(self._settings.get("mode", "headphones"))
        if self._mode not in ("headphones", "cable"):
            self._mode = "headphones"
        self._monitor = bool(self._settings.get("monitor", False))
        self._state = "idle" if preview else "loading"
        self._message = "界面预览 · 未连接声音引擎" if preview else "正在连接声音引擎…"
        self._connected = False
        self._has_preview = False
        self._input_level = 0.0
        self._output_level = 0.0
        self._stats: dict = {}
        self._toast = ""
        self._next_id = 0
        self._pending: dict[int, str] = {}
        self._closing = False
        self._process: QProcess | None = None
        self._log_tail = ""
        self._transport = WorkerTransport(self)
        self._transport.connected.connect(self._on_connected)
        self._transport.message.connect(self._on_message)
        self._transport.failed.connect(self._on_failure)
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)
        if preview:
            self._inputs = [{"id": 0, "name": "耳机麦克风 · USB Audio"},
                            {"id": 1, "name": "麦克风阵列 · Realtek Audio"}]
            self._outputs = [{"id": 2, "name": "耳机 · USB Audio"},
                             {"id": 3, "name": "CABLE Input · VB-Audio"}]
            self._input, self._output, self._cable = 0, 2, 3

    def _read_settings(self) -> dict:
        try:
            data = json.loads(self._settings_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _persist(self) -> None:
        if self.preview:
            return
        settings = {"schema": 1, "input": self._input, "output": self._output,
                    "input_name": self._device_name(self._inputs, self._input),
                    "output_name": self._device_name(self._outputs, self._output),
                    "pitch": self._pitch, "block_ms": self._block,
                    "mode": self._mode, "monitor": self._monitor}
        try:
            self._settings_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._settings_path.with_suffix(".json.part")
            temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temporary, self._settings_path)
            self._settings = settings
        except OSError as error:
            self._show_toast(f"设置未能保存：{error}")

    @staticmethod
    def _device_name(devices: list[dict], selected: int) -> str:
        return next((str(d["name"]) for d in devices if d["id"] == selected), "")

    def _show_toast(self, text: str) -> None:
        self._toast = text
        self.changed.emit()
        self._toast_timer.start(5500)

    def _clear_toast(self) -> None:
        self._toast = ""
        self.changed.emit()

    @Slot()
    def launch(self) -> None:
        if self.preview or self._process is not None:
            return
        address = rf"\\.\pipe\voxsolo-{uuid.uuid4().hex}"
        key = secrets.token_bytes(32)
        process = QProcess(self)
        self._process = process
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("VOXSOLO_PIPE_KEY", key.hex())
        environment.insert("PYTHONDONTWRITEBYTECODE", "1")
        worker = self.root / "worker" / "VoxSoloWorker.exe"
        frozen = bool(getattr(sys, "frozen", False))
        if worker.is_file():
            program = str(worker)
            arguments = ["--root", str(self.root), "--pipe", address]
            environment.insert("PYINSTALLER_RESET_ENVIRONMENT", "1")
            for name in list(environment.keys()):
                if name.startswith("_PYI_") or name in ("_MEIPASS2", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QML_IMPORT_PATH", "PYTHONHOME", "PYTHONPATH"):
                    environment.remove(name)
            if frozen:
                bundle = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)).resolve()
                entries = environment.value("PATH").split(os.pathsep)
                environment.insert("PATH", os.pathsep.join(
                    entry for entry in entries if entry and not self._under(entry, bundle)))
        elif frozen:
            self._on_failure("未找到 worker/VoxSoloWorker.exe，请使用完整软件目录。")
            self._process = None
            return
        else:
            program = sys.executable
            arguments = ["-B", "-m", "voxsolo.backend.main", "--root", str(self.root), "--pipe", address]
            environment.insert("PYTHONPATH", str(self.root / "src"))
        process.setProgram(program)
        process.setArguments(arguments)
        process.setWorkingDirectory(str(self.root))
        process.setProcessEnvironment(environment)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self._read_worker_log)
        process.errorOccurred.connect(lambda error: self._on_failure(f"声音引擎启动失败：{process.errorString()}"))
        process.finished.connect(self._on_worker_finished)
        if frozen and os.name == "nt":
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        try:
            process.start()
        finally:
            if frozen and os.name == "nt":
                ctypes.windll.kernel32.SetDllDirectoryW(str(getattr(sys, "_MEIPASS", "")))
        self._transport.connect_pipe(address, key)

    @staticmethod
    def _under(entry: str, parent: Path) -> bool:
        try:
            return Path(entry).resolve().is_relative_to(parent)
        except (OSError, ValueError):
            return False

    def _read_worker_log(self) -> None:
        if self._process is not None:
            self._log_tail = (self._log_tail + bytes(self._process.readAllStandardOutput()).decode("utf-8", errors="replace"))[-16000:]

    def _on_worker_finished(self, exit_code: int, _status: QProcess.ExitStatus) -> None:
        if not self._closing:
            tail = self._log_tail.strip().splitlines()
            detail = tail[-1] if tail else f"退出码 {exit_code}"
            self._on_failure(f"声音引擎已退出：{detail}")

    @Slot()
    def _on_connected(self) -> None:
        self._connected = True
        if self._state == "loading":
            self._state, self._message = "idle", "选择设备，开始试听你的声音。"
        self.changed.emit()
        self._command("list_devices")

    @Slot(str)
    def _on_failure(self, message: str) -> None:
        if self._closing:
            return
        self._connected = False
        self._state, self._message = "error", message
        self._input_level = self._output_level = 0.0
        self.changed.emit()
        self.levelsChanged.emit()

    def _command(self, operation: str, arguments: dict | None = None) -> None:
        if self.preview:
            self._show_toast("当前是界面预览，启动正常模式后即可使用声音功能。")
            return
        if not self._connected:
            self._show_toast("声音引擎尚未连接。")
            return
        self._next_id += 1
        self._pending[self._next_id] = operation
        self._transport.send({"v": 1, "id": self._next_id, "op": operation, "args": arguments or {}})

    @Slot(dict)
    def _on_message(self, message: dict) -> None:
        if "event" in message:
            data = message.get("data", {})
            event = message["event"]
            if event == "status":
                self._state = data.get("state", self._state)
                self._message = data.get("message", self._message)
                self._has_preview = bool(data.get("has_preview", self._has_preview))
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
            elif event == "error":
                self._state, self._message = "error", str(data.get("message", "声音处理失败。"))
                self.changed.emit()
            return
        operation = self._pending.pop(message.get("id"), "")
        if not message.get("ok", False):
            self._show_toast(str(message.get("error", "操作未能完成。")))
            return
        result = message.get("result", {})
        if operation == "list_devices":
            self._inputs = result.get("inputs", [])
            self._outputs = result.get("outputs", [])
            self._cable = result.get("cable")
            self._input = self._restore_device(self._inputs, self._input, self._settings.get("input_name"))
            candidates = [d for d in self._outputs if d["id"] != self._cable] or self._outputs
            self._output = self._restore_device(candidates, self._output, self._settings.get("output_name"))
            self.changed.emit()
        elif operation == "record":
            self._has_preview = bool(result.get("has_preview", self._has_preview))
            self.changed.emit()
        elif operation == "save":
            path = result.get("path", result.get("directory", ""))
            self._show_toast(f"试听已保存{('：' + str(path)) if path else '到软件录音目录。'}")

    @staticmethod
    def _level(value: object) -> float:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _restore_device(devices: list[dict], selected: int, name: str | None) -> int:
        if name:
            matched = next((d["id"] for d in devices if d["name"] == name), None)
            if matched is not None:
                return matched
        if any(d["id"] == selected for d in devices):
            return selected
        return devices[0]["id"] if devices else -1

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
    def state(self) -> str: return self._state

    @Property(str, notify=changed)
    def message(self) -> str: return self._message

    @Property(str, notify=changed)
    def toast(self) -> str: return self._toast

    @Property(bool, notify=changed)
    def connected(self) -> bool: return self._connected

    @Property(bool, constant=True)
    def previewMode(self) -> bool: return self.preview

    @Property(bool, notify=changed)
    def hasPreview(self) -> bool: return self._has_preview

    @Property(float, notify=levelsChanged)
    def inputLevel(self) -> float: return self._input_level

    @Property(float, notify=levelsChanged)
    def outputLevel(self) -> float: return self._output_level

    @Property("QVariantMap", notify=statsChanged)
    def stats(self) -> dict: return self._stats

    @Property(str, constant=True)
    def dataDirectory(self) -> str: return str(self.root / "data")

    @Slot(int)
    def setInput(self, value: int) -> None:
        self._input = value; self._persist(); self.changed.emit()

    @Slot(int)
    def setOutput(self, value: int) -> None:
        self._output = value; self._persist(); self.changed.emit()

    @Slot(int)
    def setPitch(self, value: int) -> None:
        self._pitch = max(-12, min(12, value)); self._persist(); self.changed.emit()
        if self._state == "running": self._command("pitch", {"pitch": self._pitch})

    @Slot(int)
    def setBlock(self, value: int) -> None:
        if value in (250, 200, 160, 120):
            self._block = value; self._persist(); self.changed.emit()

    @Slot(str)
    def setMode(self, value: str) -> None:
        if value in ("headphones", "cable"):
            self._mode = value; self._persist(); self.changed.emit()

    @Slot(bool)
    def setMonitoring(self, value: bool) -> None:
        self._monitor = value; self._persist(); self.changed.emit()

    @Slot()
    def refreshDevices(self) -> None: self._command("list_devices")

    @Slot()
    def toggleSession(self) -> None:
        if self._state == "running":
            self._command("stop")
            return
        if self._input < 0 or self._output < 0:
            self._show_toast("请先选择耳机麦克风和耳机输出。")
            return
        if self._mode == "cable" and self._cable is None:
            self._show_toast("未检测到 VB-CABLE，请先在设备设置中检查虚拟音频线。")
            return
        self._command("start", {"input": self._input,
                               "output": self._cable if self._mode == "cable" else self._output,
                               "monitor": self._output if self._mode == "cable" and self._monitor else None,
                               "mode": self._mode, "pitch": self._pitch, "block_ms": self._block})

    @Slot()
    def recordPreview(self) -> None:
        if self._input < 0:
            self._show_toast("请先选择麦克风。")
            return
        self._command("record", {"input": self._input, "pitch": self._pitch, "block_ms": self._block})

    @Slot(str)
    def playPreview(self, kind: str) -> None:
        if self._output < 0:
            self._show_toast("请先选择耳机输出。")
            return
        self._command("play", {"output": self._output, "kind": kind})

    @Slot()
    def savePreview(self) -> None: self._command("save")

    @Slot()
    def openDataDirectory(self) -> None:
        directory = self.root / "data"
        directory.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    @Slot()
    def shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._persist()
        if self._connected:
            self._command("shutdown")
        if self._process is not None and self._process.state() != QProcess.ProcessState.NotRunning:
            if not self._process.waitForFinished(1400):
                self._process.terminate()
                if not self._process.waitForFinished(400):
                    self._process.kill()
                    self._process.waitForFinished(400)
        self._transport.stop()
