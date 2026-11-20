"""48 kHz mono PCM streams backed by WASAPI shared mode."""

from contextlib import contextmanager

import numpy as np
import sounddevice as sd

RATE = 48000


class WasapiAudio:
    def devices(self):
        host = next((entry for entry in sd.query_hostapis() if "WASAPI" in entry["name"]), None)
        if host is None:
            raise RuntimeError("Windows WASAPI 设备不可用")
        inputs, outputs = [], []
        cable = None
        for index in host["devices"]:
            device = sd.query_devices(index)
            entry = {"id": index, "name": device["name"]}
            if device["max_input_channels"]:
                inputs.append(entry)
            if device["max_output_channels"]:
                outputs.append(entry)
                if device["name"].startswith("CABLE Input ("):
                    cable = index
        return {"inputs": inputs, "outputs": outputs, "cable": cable}

    def _validate(self, device, kind):
        known = self.devices()[kind + "s"]
        if not any(entry["id"] == device for entry in known):
            raise ValueError("所选音频设备已断开，请刷新设备列表")

    @contextmanager
    def capture(self, device, consume):
        self._validate(device, "input")

        def callback(data, frames, timing, status):
            consume(data[:, 0], bool(status.input_overflow))

        sd.check_input_settings(device, channels=1, samplerate=RATE, dtype="float32")
        stream = sd.InputStream(device=device, samplerate=RATE, channels=1, dtype="float32",
                                callback=callback, blocksize=0, latency="low")
        try:
            stream.start()
            yield stream
        finally:
            stream.abort()
            stream.close()

    @contextmanager
    def playback(self, device, produce):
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
            stream.abort()
            stream.close()
