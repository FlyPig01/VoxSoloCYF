"""Monitor the launching process even while pipe accept/authentication blocks."""

import ctypes
from ctypes import wintypes
import logging
import os
from threading import Event, Lock, Thread
from time import monotonic

log = logging.getLogger("voxsolo.worker.lifecycle")


class ParentGuard:
    def __init__(self, pid, startup_timeout):
        if type(pid) is not int or pid <= 0 or pid == os.getpid():
            raise ValueError("Invalid parent process ID")
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        self.kernel.WaitForSingleObject.restype = wintypes.DWORD
        self.kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.handle = self.kernel.OpenProcess(0x00100000, False, pid)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "Cannot monitor the launching process")
        self.pid = pid
        self.stop = Event()
        self.lock = Lock()
        self.deadline = monotonic() + startup_timeout
        self.stage = "pipe authentication and protocol handshake"
        self.abort = None
        self.thread = Thread(target=self._run, name="voxsolo-parent-watch", daemon=True)

    def start(self):
        self.thread.start()

    def arm(self, stage, timeout):
        with self.lock:
            self.stage = stage
            self.deadline = monotonic() + timeout if timeout is not None else None

    def disarm(self):
        self.arm("connected", None)

    def _run(self):
        while not self.stop.wait(0.2):
            parent_exited = self.kernel.WaitForSingleObject(self.handle, 0) != 258
            with self.lock:
                expired = self.deadline is not None and monotonic() >= self.deadline
                stage = self.stage
            if not parent_exited and not expired:
                continue
            log.error("Parent/phase guard ended worker: parent=%s, expired=%s, stage=%s", self.pid, expired, stage)
            if self.abort is not None:
                try:
                    self.abort()
                except Exception:
                    log.exception("Could not request audio cancellation")
            # A blocked accept/authentication, driver or CUDA call cannot be
            # interrupted reliably from Python. Bound its lifetime explicitly.
            if not self.stop.wait(1.5):
                os._exit(4 if parent_exited else 5)
            return

    def close(self):
        self.stop.set()
        self.thread.join(timeout=0.5)
        self.kernel.CloseHandle(self.handle)
