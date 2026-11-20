"""Capture a short comparison and play only to a physical listening device."""

from datetime import datetime
from pathlib import Path

import numpy as np

from .buffer import PcmBuffer
from .live import RATE


def record(audio, device, cancelled):
    limit = 5 * RATE
    pcm = np.empty(limit, dtype=np.float32)
    ring = PcmBuffer(limit + RATE)
    used = 0
    with audio.capture(device, lambda data, overflow: ring.write(data)) as source:
        while used < limit and not cancelled.is_set():
            if not source.active:
                raise RuntimeError("录音设备已断开")
            used += ring.read_into(pcm[used:])
            cancelled.wait(0.01)
    return pcm[:used]


def convert(audio, engine, block_ms, cancelled):
    size = RATE * block_ms // 1000
    blocks = []
    # Flush one block so the overlap-delayed end of the voice survives.
    for offset in range(0, len(audio) + size, size):
        if cancelled.is_set():
            return None
        block = np.zeros(size, dtype=np.float32)
        incoming = audio[offset:offset + size]
        block[:len(incoming)] = incoming
        blocks.append(engine.process(block))
    shift = RATE * 50 // 1000
    return np.clip(np.concatenate(blocks)[shift:shift + len(audio)], -1, 1)


def play(audio, device, samples, cancelled):
    cursor = 0

    def fill(target, underflow):
        nonlocal cursor
        target.fill(0)
        if cancelled.is_set():
            return
        count = min(len(target), len(samples) - cursor)
        target[:count] = samples[cursor:cursor + count]
        cursor += count

    with audio.playback(device, fill) as stream:
        while cursor < len(samples) and not cancelled.wait(0.01):
            if not stream.active:
                raise RuntimeError("试听设备已断开")
        cancelled.wait(max(0.1, float(stream.latency)))


def save(directory: Path, samples):
    import soundfile as sf

    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    for name, waveform in samples.items():
        sf.write(directory / f"{stamp}-{name}.wav", waveform, RATE, subtype="PCM_16")
    return str(directory)
