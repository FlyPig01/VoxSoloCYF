"""Boundary between diagnostic exception details and user-facing errors."""

import re


_INTERNAL_MARKERS = (
    "traceback", "modulenotfounderror", "importerror", "filenotfounderror", "winerror",
    "worker/", "voxsoloworker.exe", "site-packages", "torch.", "cuda:", "faiss.", "退出码",
)
_WINDOWS_PATH = re.compile(r"\b[A-Za-z]:[\\/]")
_UNC_PATH = re.compile(r"\\\\[^\\\s]+\\")
_EXECUTABLE = re.compile(r"\b[\w.-]+\.exe\b", re.IGNORECASE)
_CJK = re.compile(r"[\u3400-\u9fff]")


def user_error_message(detail: object) -> str:
    """Preserve authored Chinese guidance and hide implementation diagnostics."""
    message = str(detail).strip()
    lowered = message.casefold()
    if (not message or len(message) > 180 or "\n" in message or
            _WINDOWS_PATH.search(message) or _UNC_PATH.search(message) or _EXECUTABLE.search(message) or
            any(marker in lowered for marker in _INTERNAL_MARKERS)):
        return "操作未能完成。请重试；若问题仍在，请导出诊断报告。"
    if not _CJK.search(message):
        return "操作未能完成。请重试；若问题仍在，请导出诊断报告。"
    return message
