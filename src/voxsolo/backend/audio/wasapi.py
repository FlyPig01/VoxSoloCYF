"""48 kHz mono PCM streams backed by WASAPI shared mode."""

from contextlib import contextmanager
import ctypes
import logging
import os

import numpy as np
import sounddevice as sd

RATE = 48000
log = logging.getLogger("voxsolo.worker.audio")


@contextmanager
def com_apartment():
    """Balance COM on the actual thread that enumerates/opens WASAPI streams."""
    if os.name != "nt":
        yield
        return
    ole = ctypes.OleDLL("ole32")
    ole.CoInitializeEx.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    ole.CoInitializeEx.restype = ctypes.c_long
    ole.CoUninitialize.argtypes = ()
    # MTA is supported by WASAPI. An already initialized STA remains valid;
    # RPC_E_CHANGED_MODE must not be paired with CoUninitialize here.
    try:
        result = ole.CoInitializeEx(None, 0)
    except OSError as error:
        if getattr(error, "winerror", None) in (-2147417850, 0x80010106):
            result = -2147417850
        else:
            raise RuntimeError("无法初始化 Windows 音频线程，请停止后重试") from error
    balanced = result in (0, 1)
    if result < 0 and result != -2147417850:
        raise RuntimeError(f"Windows 音频线程 COM 初始化失败 (0x{result & 0xffffffff:08x})")
    try:
        yield
    finally:
        if balanced:
            ole.CoUninitialize()


class WasapiAudio:
    def devices(self):
        with com_apartment():
            return self._devices()

    def _devices(self):
        host = next((entry for entry in sd.query_hostapis() if "WASAPI" in entry["name"]), None)
        if host is None:
            raise RuntimeError("Windows WASAPI 设备不可用")
        inputs, outputs = [], []
        cable = None
        for index in host["devices"]:
            device = sd.query_devices(index)
            entry = {"id": index, "name": device["name"]}
            # Never offer the cable's receiving endpoint as a physical mic;
            # selecting it would feed our own converted output back into RVC.
            if device["max_input_channels"] and not device["name"].upper().startswith("CABLE"):
                inputs.append(entry)
            if device["max_output_channels"]:
                outputs.append(entry)
                if device["name"].startswith("CABLE Input ("):
                    cable = index
        return {"inputs": inputs, "outputs": outputs, "cable": cable}

    def _validate(self, device, kind):
        if type(device) is not int or device < 0:
            raise ValueError("请选择有效的音频设备")
        known = self.devices()[kind + "s"]
        if not any(entry["id"] == device for entry in known):
            raise ValueError("所选音频设备已断开，请刷新设备列表")

    @contextmanager
    def capture(self, device, consume):
        with com_apartment():
            with self._capture(device, consume) as stream:
                yield stream

    @contextmanager
    def _capture(self, device, consume):
        self._validate(device, "input")
        selected = sd.query_devices(device)
        if selected["name"].upper().startswith("CABLE"):
            raise ValueError("请选择实体麦克风，不能将虚拟音频线作为输入")

        def callback(data, frames, timing, status):
            consume(data[:, 0], bool(status.input_overflow))

        sd.check_input_settings(device, channels=1, samplerate=RATE, dtype="float32")
        stream = sd.InputStream(device=device, samplerate=RATE, channels=1, dtype="float32",
                                callback=callback, blocksize=0, latency="low")
        try:
            stream.start()
            yield stream
        finally:
            try:
                stream.abort()
            finally:
                stream.close()

    @contextmanager
    def playback(self, device, produce):
        with com_apartment():
            with self._playback(device, produce) as stream:
                yield stream

    @contextmanager
    def _playback(self, device, produce):
        self._validate(device, "output")
        channels = min(2, sd.query_devices(device)["max_output_channels"])

        def callback(data, frames, timing, status):
            produce(data[:, 0], bool(status.output_underflow))
            if channels == 2:
                data[:, 1] = data[:, 0]

        sd.check_output_settings(device, channels=channels, samplerate=RATE, dtype="float32")
        stream = sd.OutputStream(device=device, samplerate=RATE, channels=channels, dtype="float32",
                                 callback=callback, blocksize=0, latency="low")
        try:
            stream.start()
            yield stream
        finally:
            try:
                stream.abort()
            finally:
                stream.close()
