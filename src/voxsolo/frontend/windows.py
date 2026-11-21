"""Windows process ownership and desktop single-instance activation."""

import ctypes
from ctypes import wintypes
import getpass
import hashlib
import os
from time import monotonic, sleep

from PySide6.QtCore import QObject, QLockFile, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


class LocalInstance(QObject):
    activated = Signal()
    quitRequested = Signal()

    def __init__(self, root):
        super().__init__()
        identity = f"{getpass.getuser()}:{os.path.normcase(str(root))}".encode()
        self.name = "voxsolo-ui-" + hashlib.sha256(identity).hexdigest()[:24]
        self.lock = QLockFile(str(root / "data" / "desktop.lock"))
        self.lock.setStaleLockTime(0)
        self.server = QLocalServer(self)
        self.quit_server = QLocalServer(self)

    def acquire(self):
        if not self.lock.tryLock(0):
            socket = QLocalSocket()
            socket.connectToServer(self.name)
            if socket.waitForConnected(1000):
                socket.disconnectFromServer()
            return False
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        QLocalServer.removeServer(self.name)
        if not self.server.listen(self.name):
            self.lock.unlock()
            raise RuntimeError(self.server.errorString())
        self.server.newConnection.connect(self._activate)
        self.quit_server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        quit_name = self.name + "-quit"
        QLocalServer.removeServer(quit_name)
        if not self.quit_server.listen(quit_name):
            self.server.close()
            self.lock.unlock()
            raise RuntimeError(self.quit_server.errorString())
        self.quit_server.newConnection.connect(self._request_quit)
        return True

    def _activate(self):
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            socket.abort()
            socket.deleteLater()
        self.activated.emit()

    def _request_quit(self):
        while self.quit_server.hasPendingConnections():
            socket = self.quit_server.nextPendingConnection()
            socket.abort()
            socket.deleteLater()
        self.quitRequested.emit()

    def request_quit(self, timeout=10):
        """Wait for desktop shutdown to release its app-directory lock."""
        deadline = monotonic() + timeout
        requested = False
        while monotonic() < deadline:
            if self.lock.tryLock(0):
                self.lock.unlock()
                return True
            if not requested:
                socket = QLocalSocket()
                socket.connectToServer(self.name + "-quit")
                requested = socket.waitForConnected(200)
                socket.disconnectFromServer()
            sleep(0.1)
        return False

    def close(self):
        self.quit_server.close()
        self.server.close()
        self.lock.unlock()


class _BasicLimits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("active", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("basic", _BasicLimits), ("io", ctypes.c_uint64 * 6),
                ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t)]


class WorkerJob:
    def __init__(self):
        self.handle = None
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        k = self.kernel
        k.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        k.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.OpenProcess.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.handle = k.CreateJobObjectW(None, None)
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.handle or not k.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def assign(self, pid):
        k = self.kernel
        process = k.OpenProcess(0x101, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not k.AssignProcessToJobObject(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            k.CloseHandle(process)

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
