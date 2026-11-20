"""One-client Windows pipe with an explicit current-user DACL and no remote I/O.

Keep multiprocessing's authenticated PipeConnection framing, but do not use its
default named-pipe security descriptor. The parent-process watchdog bounds the
blocking connect/authentication phase. No audio or model dependency lives here.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os

PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
PIPE_MODE = 0x00000004 | 0x00000002 | PIPE_REJECT_REMOTE_CLIENTS
PIPE_OPEN_MODE = 0x00000003 | 0x40000000 | 0x00080000


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL)]


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


def _windows_libraries():
    if os.name != "nt":
        raise OSError("VoxSolo's authenticated local worker pipe requires Windows")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel.LocalFree.restype = ctypes.c_void_p
    security.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    security.OpenProcessToken.restype = wintypes.BOOL
    security.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                              wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    security.GetTokenInformation.restype = wintypes.BOOL
    security.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR))
    security.ConvertSidToStringSidW.restype = wintypes.BOOL
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.DWORD))
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    kernel.CreateNamedPipeW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_SecurityAttributes))
    kernel.CreateNamedPipeW.restype = wintypes.HANDLE
    return kernel, security


def _user_sid(kernel, security) -> str:
    token = wintypes.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        required = wintypes.DWORD()
        security.GetTokenInformation(token, 1, None, 0, ctypes.byref(required))  # TokenUser
        if not required.value:
            raise ctypes.WinError(ctypes.get_last_error())
        storage = ctypes.create_string_buffer(required.value)
        if not security.GetTokenInformation(token, 1, storage, len(storage), ctypes.byref(required)):
            raise ctypes.WinError(ctypes.get_last_error())
        token_user = ctypes.cast(storage, ctypes.POINTER(_SidAndAttributes)).contents
        sid_text = wintypes.LPWSTR()
        if not security.ConvertSidToStringSidW(token_user.Sid, ctypes.byref(sid_text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return sid_text.value
        finally:
            kernel.LocalFree(ctypes.cast(sid_text, ctypes.c_void_p))
    finally:
        kernel.CloseHandle(token)


class CurrentUserPipeListener:
    """Accept one same-user local Client, then keep the normal HMAC handshake.

    The only allow ACE is the worker's current user SID. The DACL is protected
    from inheritance; handles are not inheritable. FIRST_PIPE_INSTANCE and one
    maximum instance make a pre-existing or extra server instance fail closed.
    """

    def __init__(self, address: str, *, authkey: bytes):
        if not isinstance(authkey, bytes) or len(authkey) != 32:
            raise ValueError("The local worker pipe needs a 32-byte per-launch key")
        prefix = "\\\\.\\pipe\\voxsolo-"
        if (not isinstance(address, str) or not address.startswith(prefix)
                or not address[len(prefix):] or "\\" in address[len(prefix):]
                or len(address) > 256):
            raise ValueError("Only a local VoxSolo named pipe is permitted")
        self._kernel, security = _windows_libraries()
        self.address = address
        self.user_sid = _user_sid(self._kernel, security)
        self.security_sddl = f"O:{self.user_sid}D:P(A;;GA;;;{self.user_sid})"
        self.pipe_mode = PIPE_MODE
        self._authkey = authkey
        self._handle: int | None = None
        descriptor = ctypes.c_void_p()
        if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                self.security_sddl, 1, ctypes.byref(descriptor), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
            handle = self._kernel.CreateNamedPipeW(address, PIPE_OPEN_MODE, PIPE_MODE,
                                                   1, 65536, 65536, 0, ctypes.byref(attributes))
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            self._handle = handle
        finally:
            self._kernel.LocalFree(descriptor)

    def accept(self):
        import _winapi
        from multiprocessing.connection import PipeConnection, answer_challenge, deliver_challenge

        handle = self._handle
        if handle is None:
            raise OSError("The one-client worker listener is closed or already accepted")
        self._handle = None  # The returned connection owns it, including failure cleanup.
        connection = PipeConnection(handle)
        try:
            overlapped = _winapi.ConnectNamedPipe(handle, overlapped=True)
            try:
                _winapi.WaitForMultipleObjects([overlapped.event], False, _winapi.INFINITE)
            except BaseException:
                overlapped.cancel()
                raise
            finally:
                _, error = overlapped.GetOverlappedResult(True)
            if error:
                raise ctypes.WinError(error)
            deliver_challenge(connection, self._authkey)
            answer_challenge(connection, self._authkey)
            return connection
        except BaseException:
            connection.close()
            raise

    def close(self) -> None:
        if self._handle is not None:
            self._kernel.CloseHandle(self._handle)
            self._handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
