"""Capture a short comparison and play only to a physical listening device."""

from datetime import datetime
import logging
from pathlib import Path

import numpy as np

from .buffer import PcmBuffer
from .live import RATE

log = logging.getLogger("voxsolo.worker.preview")
TARGET_DBFS = -18.0
MAX_GAIN_DB = 18.0
PEAK_DBFS = -1.0
MIN_ACTIVE_DBFS = -60.0
RELATIVE_GATE_DB = -35.0
LEVEL_FRAME_MS = 20


def _active_rms(samples):
    """Estimate speech level without counting pauses as quiet speech."""
    frame_size = RATE * LEVEL_FRAME_MS // 1000
    starts = np.arange(0, len(samples), frame_size)
    if not len(starts):
        return 0.0
    counts = np.minimum(frame_size, len(samples) - starts)
    power = np.add.reduceat(np.square(samples, dtype=np.float64), starts) / counts
    gate = max(10 ** (MIN_ACTIVE_DBFS / 10), float(np.max(power)) * 10 ** (RELATIVE_GATE_DB / 10))
    active = power >= gate
    if not np.any(active):
        return 0.0
    return float(np.sqrt(np.sum(power[active] * counts[active]) / np.sum(counts[active])))


def prepare_playback(samples):
    """Return a level-matched copy; captured and converted PCM stay untouched."""
    result = np.array(samples, dtype=np.float32, copy=True)
    if result.ndim != 1 or not np.isfinite(result).all():
        raise ValueError("试听音频格式无效")
    if not len(result):
        return result
    peak = float(np.max(np.abs(result)))
    if peak == 0:
        return result
    active_rms = _active_rms(result)
    gain = min(10 ** (MAX_GAIN_DB / 20), 10 ** (TARGET_DBFS / 20) / active_rms) if active_rms else 1.0
    peak_limit = 10 ** (PEAK_DBFS / 20)
    gain = min(gain, peak_limit / peak)
    result *= gain
    # Keep float32 rounding inside the headroom limit as well.
    np.clip(result, -peak_limit, peak_limit, out=result)
    log.info("Audition playback active_dbfs=%s gain_db=%.2f peak_dbfs=%.2f",
             round(20 * np.log10(active_rms), 2) if active_rms else None,
             20 * np.log10(gain), 20 * np.log10(float(np.max(np.abs(result)))))
    return result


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
    # All level analysis and allocation happen before the audio callback starts.
    samples = prepare_playback(samples)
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
    """Save the captured/converted PCM only after an explicit user command."""
    import soundfile as sf

    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    for name, waveform in samples.items():
        sf.write(directory / f"{stamp}-{name}.wav", waveform, RATE, subtype="PCM_16")
    return str(directory)
