"""48 kHz mono PCM streams backed by WASAPI shared mode."""

from contextlib import contextmanager
import ctypes
import logging
from time import monotonic

import sounddevice as sd

from .windows_endpoints import (com_apartment, default_capture_endpoints, endpoint_active,
                                endpoint_info, is_cable_endpoint, is_standard_cable)

RATE = 48000
log = logging.getLogger("voxsolo.worker.audio")

class WasapiAudio:
    def __init__(self):
        # The sounddevice binding does not expose this public PortAudio extension.
        self._portaudio = ctypes.CDLL(sd._libname)
        self._imm_device = self._portaudio.PaWasapi_GetIMMDevice
        self._imm_device.argtypes = (ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))
        self._imm_device.restype = ctypes.c_int

    def _endpoint(self, index):
        pointer = ctypes.c_void_p()
        if self._imm_device(index, ctypes.byref(pointer)) != 0 or not pointer:
            raise OSError("无法读取所选 Windows 音频设备，请刷新设备。")
        # The pointer belongs to PortAudio. GetId and the property store are public IMMDevice calls.
        return endpoint_info(pointer) if endpoint_active(pointer) else None

    def devices(self):
        with com_apartment():
            return self._devices()

    def _devices(self):
        host = next((entry for entry in sd.query_hostapis() if "WASAPI" in entry["name"]), None)
        if host is None:
            raise RuntimeError("Windows WASAPI 设备不可用")
        inputs, outputs = [], []
        cable_outputs, cable_inputs = [], []
        for index in host["devices"]:
            device = sd.query_devices(index)
            try:
                info = self._endpoint(index)
            except OSError:
                log.warning("Could not inspect WASAPI endpoint %d", index, exc_info=True)
                continue
            if info is None:
                continue
            entry = {"id": index, "name": info["name"] or device["name"], "endpoint_id": info["endpoint_id"]}
            name = device["name"].upper()
            if device["max_input_channels"]:
                if is_standard_cable(info) and info["description"].upper() == "CABLE OUTPUT":
                    cable_inputs.append({**entry, "virtual": True})
                if not is_cable_endpoint(info) and not name.startswith("CABLE"):
                    inputs.append(entry)
            if device["max_output_channels"]:
                if is_standard_cable(info) and info["description"].upper() == "CABLE INPUT":
                    cable_outputs.append({**entry, "virtual": True})
                elif not is_cable_endpoint(info):
                    outputs.append(entry)
        # A single standard stereo pair is unambiguous. The 16-channel render
        # endpoint remains excluded even when its friendly name was edited.
        virtual_microphone = cable_inputs[0] if len(cable_inputs) == 1 else None
        cable = cable_outputs[0]["id"] if virtual_microphone and len(cable_outputs) == 1 else None
        default_capture_error = False
        try:
            defaults = default_capture_endpoints()
        except OSError:
            log.warning("Could not query Windows default recording roles", exc_info=True)
            defaults = {}
            default_capture_error = True
        return {"inputs": inputs, "outputs": outputs + cable_outputs,
                "cable": cable, "virtual_microphone": virtual_microphone,
                "default_capture": defaults, "default_capture_error": default_capture_error}

    def test_virtual_microphone(self, cancelled):
        from .loopback import test_cable

        with com_apartment():
            devices = self._devices()
            if devices["cable"] is None:
                raise ValueError("未找到可用的虚拟麦克风，请启用 VB-CABLE 后刷新设备。")
            return test_cable(devices["cable"], devices["virtual_microphone"]["id"], cancelled)

    def _validate(self, device, kind):
        if type(device) is not int or device < 0:
            raise ValueError("请选择有效的音频设备")
        known = self.devices()[kind + "s"]
        if not any(entry["id"] == device for entry in known):
            raise ValueError("所选音频设备已断开，请刷新设备列表")

    @contextmanager
    def capture(self, device, consume, *, timestamped=False):
        with com_apartment():
            with self._capture(device, consume, timestamped) as stream:
                yield stream

    @contextmanager
    def _capture(self, device, consume, timestamped=False):
        self._validate(device, "input")
        selected = sd.query_devices(device)
        if selected["name"].upper().startswith("CABLE"):
            raise ValueError("请选择实体麦克风，不能将虚拟音频线作为输入")

        def callback(data, frames, timing, status):
            if timestamped:
                start = monotonic() + timing.inputBufferAdcTime - timing.currentTime
                consume(data[:, 0], bool(status.input_overflow), start)
            else:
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
    def playback(self, device, produce, *, timestamped=False):
        with com_apartment():
            with self._playback(device, produce, timestamped) as stream:
                yield stream

    @contextmanager
    def _playback(self, device, produce, timestamped=False):
        self._validate(device, "output")
        channels = min(2, sd.query_devices(device)["max_output_channels"])

        def callback(data, frames, timing, status):
            if timestamped:
                start = monotonic() + timing.outputBufferDacTime - timing.currentTime
                produce(data[:, 0], bool(status.output_underflow), start)
            else:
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
