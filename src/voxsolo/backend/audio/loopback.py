"""Check the virtual cable with a short generated marker and memory-only capture."""

from threading import Event
from time import monotonic

import numpy as np
from scipy.signal import correlate, firwin
import sounddevice as sd

from .wasapi import RATE


def test_cable(playback_device, recording_device, cancelled):
    """Measure the selected playback-to-capture pair in WASAPI shared mode."""
    if cancelled.is_set():
        return None
    noise = np.random.default_rng(42).standard_normal(RATE // 8)
    marker = np.convolve(noise, firwin(41, 2600, fs=RATE), mode="same")
    marker = (0.04 * marker / np.max(np.abs(marker))).astype(np.float32)
    lead = RATE // 10
    probe = np.pad(marker, (lead, 0))
    received = np.empty(2 * RATE, dtype=np.float32)
    ready = Event()
    written = consumed = overflows = 0
    output_time = input_time = None

    def record(data, frames, timing, status):
        nonlocal consumed, overflows, input_time
        if input_time is None:
            input_time = monotonic() + timing.inputBufferAdcTime - timing.currentTime
        overflows += bool(status.input_overflow)
        count = min(frames, len(received) - consumed)
        received[consumed:consumed + count] = data[:count, 0]
        consumed += count
        ready.set()

    def play(data, frames, timing, status):
        nonlocal written, output_time
        data.fill(0)
        if cancelled.is_set():
            return
        if output_time is None:
            output_time = monotonic() + timing.outputBufferDacTime - timing.currentTime + lead / RATE
        count = min(frames, len(probe) - written)
        data[:count] = probe[written:written + count, None]
        written += count

    with sd.InputStream(device=recording_device, samplerate=RATE, channels=1,
                        dtype="float32", callback=record):
        if not ready.wait(0.4):
            raise RuntimeError("虚拟麦克风的录音端未返回数据，请刷新设备后重试。")
        if cancelled.is_set():
            return None
        channels = min(2, sd.query_devices(playback_device)["max_output_channels"])
        with sd.OutputStream(device=playback_device, samplerate=RATE, channels=channels,
                             dtype="float32", callback=play):
            if cancelled.wait(1.25):
                return None

    if written != len(probe) or consumed < len(marker) or overflows or output_time is None:
        return {"ok": False, "correlation": 0.0, "latency_ms": None}
    signal = received[:consumed]
    matches = correlate(signal, marker, mode="valid", method="fft")
    offset = int(np.argmax(matches))
    aligned = signal[offset:offset + len(marker)]
    scale = float(np.linalg.norm(marker) * np.linalg.norm(aligned))
    similarity = float(np.dot(marker, aligned) / scale) if scale else 0.0
    passed = similarity > 0.85 and float(np.max(np.abs(aligned))) > 0.001
    latency = round((input_time + offset / RATE - output_time) * 1000, 2) if passed else None
    return {"ok": passed, "correlation": round(min(1.0, similarity), 4), "latency_ms": latency}
