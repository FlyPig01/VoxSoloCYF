"""Authenticated local JSON transport without audio, Qt waits, or pickle."""

from __future__ import annotations

from multiprocessing import AuthenticationError
from multiprocessing.connection import Client
import queue
import threading
import time

from PySide6.QtCore import QObject, Signal
from voxsolo.shared.protocol import receive_message, send_message


class WorkerTransport(QObject):
    connected = Signal()
    message = Signal(dict)
    failed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._outgoing: queue.Queue[dict] = queue.Queue(maxsize=32)
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    def connect_pipe(self, address: str, key: bytes) -> None:
        self._stopping.clear()
        self._thread = threading.Thread(target=self._run, args=(address, key), daemon=True,
                                        name="voxsolo-control-pipe")
        self._thread.start()

    def send(self, message: dict) -> None:
        self._outgoing.put_nowait(message)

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
                    send_message(connection, message)
                if connection.poll(0.04):
                    self.message.emit(receive_message(connection))
        except (OSError, EOFError, ValueError, AuthenticationError) as error:
            if not self._stopping.is_set():
                self.failed.emit(str(error) or "声音引擎连接已断开。")
        finally:
            if connection is not None:
                connection.close()
