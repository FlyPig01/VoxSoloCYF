"""Authenticated local JSON transport without audio, Qt waits, or pickle."""

from __future__ import annotations

import json
from multiprocessing.connection import Client
import queue
import threading
import time

from PySide6.QtCore import QObject, Signal


class WorkerTransport(QObject):
    connected = Signal()
    message = Signal(dict)
    failed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._outgoing: queue.Queue[dict] = queue.Queue()
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    def connect_pipe(self, address: str, key: bytes) -> None:
        self._stopping.clear()
        self._thread = threading.Thread(target=self._run, args=(address, key), daemon=True,
                                        name="voxsolo-control-pipe")
        self._thread.start()

    def send(self, message: dict) -> None:
        self._outgoing.put(message)

    def stop(self) -> None:
        self._stopping.set()

    def _run(self, address: str, key: bytes) -> None:
        connection = None
        try:
            deadline = time.monotonic() + 35
            while not self._stopping.is_set():
                try:
                    connection = Client(address, family="AF_PIPE", authkey=key)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise TimeoutError("声音引擎未能连接，请查看运行日志后重试。")
                    self._stopping.wait(0.1)
            if connection is None:
                return
            self.connected.emit()
            while not self._stopping.is_set():
                for _ in range(16):
                    try:
                        message = self._outgoing.get_nowait()
                    except queue.Empty:
                        break
                    connection.send_bytes(json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8"))
                if connection.poll(0.04):
                    raw = connection.recv_bytes(2 * 1024 * 1024)
                    message = json.loads(raw.decode("utf-8"))
                    if not isinstance(message, dict) or message.get("v") != 1:
                        raise ValueError("声音引擎返回了不兼容的控制消息。")
                    self.message.emit(message)
        except (OSError, EOFError, ValueError, TimeoutError) as error:
            if not self._stopping.is_set():
                self.failed.emit(str(error) or "声音引擎连接已断开。")
        finally:
            if connection is not None:
                connection.close()
