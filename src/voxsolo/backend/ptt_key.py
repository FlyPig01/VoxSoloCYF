"""Observe one configurable PC key or key combination without consuming it."""

import ctypes
from threading import Event, Thread
from time import monotonic, sleep

from voxsolo.shared.ptt_key import DEFAULT_KEY, MODIFIER_VK, parse_key


class PttKey:
    """Poll GetAsyncKeyState while the GPU PTT session is active.

    The key is observed, not registered as a global hotkey: the foreground
    game also receives it. Polling starts only after the session is ready.
    """

    def __init__(self, label=DEFAULT_KEY):
        self.label, self.modifiers, self.vk = parse_key(label)
        self._on_press = None
        self._on_release = None
        self._stop = Event()
        self._ready = Event()
        self._thread = None
        self._error = None
        self._down = False

    def __call__(self, on_press, on_release):
        self._on_press = on_press
        self._on_release = on_release
        return self

    @property
    def active(self):
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def __enter__(self):
        if self._on_press is None or self._on_release is None:
            raise RuntimeError("发言键尚未绑定回调。")
        if self._thread is not None or self._stop.is_set():
            raise RuntimeError("发言键监听已使用。")
        self._thread = Thread(target=self._run, name="ptt-key", daemon=True)
        self._thread.start()
        if not self._ready.wait(2):
            self._close()
            raise RuntimeError("发言键监听启动超时。")
        if self._error is not None:
            self._close()
            raise RuntimeError(f"无法启动发言键监听：{self._error}") from self._error
        return self

    def __exit__(self, *_exc):
        self._close()

    def _close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(1)

    def _run(self):
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
            user32.GetAsyncKeyState.restype = ctypes.c_short
            def active():
                return bool(user32.GetAsyncKeyState(self.vk) & 0x8000) and all(
                    any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in MODIFIER_VK[name])
                    for name in self.modifiers
                )

            self._down = active()
            self._ready.set()
            while not self._stop.is_set():
                down = active()
                if down != self._down:
                    self._down = down
                    stamp = monotonic()
                    try:
                        (self._on_press if down else self._on_release)(stamp)
                    except Exception:
                        self._error = "处理发言键失败"
                        return
                sleep(0.008)
        except Exception as error:
            self._error = error
            self._ready.set()
