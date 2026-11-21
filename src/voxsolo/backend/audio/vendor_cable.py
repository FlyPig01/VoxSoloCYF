"""Install a pinned, verified VB-Audio driver through the vendor's setup."""

from contextlib import ExitStack
import ctypes
from ctypes import wintypes
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

from .windows_endpoints import _guid, default_capture_endpoints, is_cable_present


# Official release published at https://vb-audio.com/Cable/.
_PACKAGE_URL = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip"
_PACKAGE_SHA256 = "bc44e8974191a5a2427d6c979e2dab08dbb09925f3f435dfa2f0ba3e45b6eb90"
_SIGNER_THUMBPRINT = "A77952D93229D0EC36E2543081EEA7D125732B9C"
_SETUP_NAME = "VBCABLE_Setup_x64.exe"


class _ShellExecution(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("mask", wintypes.ULONG),
        ("window", wintypes.HWND), ("verb", wintypes.LPCWSTR),
        ("file", wintypes.LPCWSTR), ("parameters", wintypes.LPCWSTR),
        ("directory", wintypes.LPCWSTR), ("show", ctypes.c_int),
        ("instance", wintypes.HINSTANCE), ("id_list", ctypes.c_void_p),
        ("class_name", wintypes.LPCWSTR), ("class_key", wintypes.HKEY),
        ("hotkey", wintypes.DWORD), ("icon_or_monitor", wintypes.HANDLE),
        ("process", wintypes.HANDLE),
    ]


def _download():
    with urlopen(_PACKAGE_URL, timeout=12) as response:
        if response.geturl() != _PACKAGE_URL:
            raise ValueError("驱动下载地址发生变化，请从 VB-Audio 官网安装。")
        archive = response.read(4 * 1024 * 1024)
    if hashlib.sha256(archive).hexdigest() != _PACKAGE_SHA256:
        raise ValueError("驱动包与已验证版本不一致，请从 VB-Audio 官网安装。")
    return archive


def _system_powershell():
    get_directory = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemDirectoryW
    get_directory.argtypes = (wintypes.LPWSTR, wintypes.UINT)
    get_directory.restype = wintypes.UINT
    path = ctypes.create_unicode_buffer(32768)
    length = get_directory(path, len(path))
    if not 0 < length < len(path):
        raise ctypes.WinError(ctypes.get_last_error())
    return Path(path.value) / "WindowsPowerShell/v1.0/powershell.exe"


def _verify_signature(setup):
    command = (
        "$ErrorActionPreference = 'Stop'; "
        "Import-Module (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Security'); "
        "$signature = Get-AuthenticodeSignature -LiteralPath $env:VOXSOLO_DRIVER_SETUP; "
        "if ($signature.Status -ne 'Valid') { exit 1 }; "
        "[Console]::Write($signature.SignerCertificate.Thumbprint)"
    )
    signature = subprocess.run([str(_system_powershell()), "-NoProfile", "-NonInteractive", "-Command", command],
                               capture_output=True, timeout=20, text=True, encoding="ascii", errors="replace",
                               creationflags=subprocess.CREATE_NO_WINDOW,
                               env={**os.environ, "VOXSOLO_DRIVER_SETUP": str(setup)})
    if signature.returncode or signature.stdout.strip().upper() != _SIGNER_THUMBPRINT:
        raise ValueError("无法验证 VB-Audio 驱动安装程序的签名。")


def _lock_payload(directory, stack):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    for file in directory.iterdir():
        # Hold read-only handles denying write/delete during the elevation handoff.
        handle = open_file(str(file), 0x80000000, 1, None, 3, 0x00200000, None)
        if handle in (None, ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        stack.callback(close, handle)


def _run_vendor_setup(setup):
    shell = ctypes.WinDLL("shell32", use_last_error=True).ShellExecuteExW
    shell.argtypes = (ctypes.POINTER(_ShellExecution),)
    shell.restype = wintypes.BOOL
    execute = _ShellExecution(size=ctypes.sizeof(_ShellExecution), mask=0x40 | 0x100,
                              verb="runas", file=str(setup), directory=str(setup.parent), show=1)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    set_dll_directory = kernel.SetDllDirectoryW
    set_dll_directory.argtypes = (wintypes.LPCWSTR,)
    set_dll_directory.restype = wintypes.BOOL
    bundle_directory = getattr(sys, "_MEIPASS", None)
    if bundle_directory and not set_dll_directory(None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        launched = shell(ctypes.byref(execute))
        error = ctypes.get_last_error() if not launched else 0
    finally:
        if bundle_directory:
            set_dll_directory(bundle_directory)
    if not launched:
        if error == 1223:  # The user declined elevation.
            return None
        raise ctypes.WinError(error)
    if not execute.process:
        raise RuntimeError("无法等待驱动安装程序退出。")
    wait = kernel.WaitForSingleObject
    wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    wait.restype = wintypes.DWORD
    get_code = kernel.GetExitCodeProcess
    get_code.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    get_code.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    try:
        code = wintypes.DWORD()
        if wait(execute.process, 0xffffffff) != 0 or not get_code(execute.process, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return code.value
    finally:
        close(execute.process)


def _profile_temp():
    # Honor the actual Windows per-user temporary directory, even when the worker's
    # process environment redirects ordinary caches to a user-selected app folder.
    shell = ctypes.WinDLL("shell32")
    known_folder = shell.SHGetKnownFolderPath
    known_folder.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p))
    known_folder.restype = ctypes.c_long
    value = ctypes.c_void_p()
    result = known_folder(_guid("F1B32785-6FBA-4FCF-9D55-7B8E7F157091"), 0, None, ctypes.byref(value))
    if result < 0:
        raise OSError("无法访问 Windows 的用户临时目录。")
    try:
        temporary = (Path(ctypes.wstring_at(value)) / "Temp").resolve(strict=True)
    finally:
        free = ctypes.WinDLL("ole32").CoTaskMemFree
        free.argtypes = (ctypes.c_void_p,)
        free.restype = None
        free(value)
    return temporary


def _driver_present():
    import winreg

    # The vendor can show a Remove Driver prompt if it is registered but its
    # endpoints have not appeared yet (for example, before reboot).
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\VBAudioVACMME"):
            return True
    except FileNotFoundError:
        return is_cable_present()


def install_cable(cancelled):
    try:
        if _driver_present():
            return {"status": "already_installed"}
        if cancelled.is_set():
            return {"status": "cancelled"}
        before = default_capture_endpoints()
        archive = _download()
        with TemporaryDirectory(prefix="voxsolo-cable-", dir=_profile_temp()) as directory, ExitStack() as stack:
            directory = Path(directory)
            with ZipFile(io.BytesIO(archive)) as package:
                # The archive hash identifies every file. A flat layout keeps writes inside this directory.
                for member in package.infolist():
                    if member.is_dir() or Path(member.filename).name != member.filename:
                        raise ValueError("VB-Audio 驱动包的文件结构无法验证。")
                    (directory / member.filename).write_bytes(package.read(member))
                _lock_payload(directory, stack)
                if any((directory / member).read_bytes() != package.read(member) for member in package.namelist()):
                    raise ValueError("VB-Audio 驱动安装文件已发生变化。")
            setup = directory / _SETUP_NAME
            _verify_signature(setup)
            if cancelled.is_set():
                return {"status": "cancelled"}
            # A driver installed while we downloaded the package must never be reconfigured.
            if _driver_present():
                return {"status": "already_installed"}
            code = _run_vendor_setup(setup)
            if code in (None, 1223):
                return {"status": "cancelled"}
            if code not in (0, 3010):
                raise RuntimeError("VB-Audio 安装未完成，请查看安装窗口中的结果。")
        if code == 0 and not _driver_present():
            return {"status": "cancelled"}
        return {"status": "restart_required", "default_capture_changed": default_capture_endpoints() != before}
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("未能完成虚拟麦克风安装。请检查网络，或从 VB-Audio 官网获取安装程序。") from error
