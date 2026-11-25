"""Pace conversion with the input stream while keeping audio callbacks short."""

from collections import deque
from contextlib import ExitStack
from math import ceil
from threading import Event
from time import perf_counter, sleep

import numpy as np

from .buffer import PcmBuffer

RATE = 48000
OUTPUT_DRAIN_SECONDS = 0.2


class LiveSession:
    def __init__(self, audio, engine, block_ms, cancelled, emit):
        self.audio = audio
        self.engine = engine
        self.block_ms = block_ms
        self.cancelled = cancelled
        self.emit = emit
        self.frames = RATE * block_ms // 1000
        self.variable_output = getattr(engine, "variable_output", False) is True
        self.input = PcmBuffer(3 * self.frames)
        self.outputs = []
        self.input_overflows = 0
        self.durations = deque(maxlen=8192)
        self.blocks = 0
        self.pitch = None
        self.drift_budget_window = ceil(2000 / block_ms)
        self.drift_breaches = deque(maxlen=self.drift_budget_window)

    def push_input(self, data, overflow):
        self.input_overflows += int(overflow)
        self.input.write(data)

    def stats(self):
        timings = tuple(self.durations)
        stats = {
            "block_ms": self.block_ms,
            "blocks": self.blocks,
            "processing_p50_ms": round(float(np.percentile(timings, 50)), 2) if timings else 0.0,
            "processing_p95_ms": round(float(np.percentile(timings, 95)), 2) if timings else 0.0,
            "input_queue_max": self.input.peak,
            "output_queue_max": max((sink.buffer.peak for _, sink in self.outputs), default=0),
            "input_queue_frames": self.input.available,
            "output_queue_frames": max((sink.buffer.available for _, sink in self.outputs), default=0),
            "underrun_frames": sum(sink.underrun for _, sink in self.outputs),
            "dropped_frames": self.input.dropped + sum(sink.buffer.dropped for _, sink in self.outputs),
            "input_overflows": self.input_overflows,
            "output_underflows": sum(sink.underflow for _, sink in self.outputs),
            **self.engine.memory_stats(),
        }
        diagnostics = getattr(self.engine, "pitch_diagnostics", None)
        if diagnostics is not None:
            pitch = diagnostics()
            if isinstance(pitch, dict):
                stats["pitch_control"] = pitch
        return stats

    def _check_pitch_budget(self, elapsed_ms):
        if getattr(self.engine, "pitch_drift_active", False) is not True:
            return
        self.drift_breaches.append(elapsed_ms >= self.block_ms * 0.8)
        # Ignore one-off stalls. Retreat only after a complete two-second
        # rolling interval in which at least one quarter of blocks ran late.
        if (len(self.drift_breaches) == self.drift_budget_window
                and sum(self.drift_breaches) >= ceil(self.drift_budget_window / 4)):
            self.engine.limit_pitch_drift()

    def _gpu_backlog_requires_fallback(self, elapsed_ms):
        return (getattr(self.engine, "fallback_on_block_overrun", False) is True
                and (self.input.dropped > 0 or (
                    elapsed_ms > self.block_ms * 1.25 and self.input.available >= self.frames * 2
                )))

    def _mute_and_drain(self):
        for _, sink in self.outputs:
            sink.muted = True
        # Keep emitting zeros briefly so the virtual endpoint clears its queued audio.
        if any(stream.active and sink.first_output.is_set() for stream, sink in self.outputs):
            sleep(OUTPUT_DRAIN_SECONDS)

    def run(self, input_device, output_device, monitor_device, ready):
        block = np.empty(self.frames, dtype=np.float32)
        first_output_reported = False
        try:
            with ExitStack() as stack:
                source = stack.enter_context(self.audio.capture(input_device, self.push_input))
                for device in dict.fromkeys((output_device, monitor_device)):
                    if device is None:
                        continue
                    if self.variable_output:
                        sink = OutputBuffer(
                            self.frames, self.cancelled,
                            prime_frames=RATE * self.engine.output_prime_ms // 1000,
                            capacity_frames=RATE * self.engine.output_capacity_ms // 1000,
                            hold_ms=getattr(self.engine, "output_hold_ms", 0),
                        )
                    else:
                        sink = OutputBuffer(self.frames, self.cancelled)
                    playback = stack.enter_context(self.audio.playback(device, sink.fill))
                    self.outputs.append((playback, sink))
                # Mute even on a processing error, before either device starts closing.
                stack.callback(self._mute_and_drain)
                if self.cancelled.is_set():
                    return
                ready()
                audio_ready_at = perf_counter()
                last_update = perf_counter()
                last_block = last_update
                while not self.cancelled.is_set():
                    if not source.active or any(not stream.active for stream, _ in self.outputs):
                        raise RuntimeError("音频设备已断开，请重新选择设备")
                    if self.input.read_into(block, exact=True):
                        last_block = perf_counter()
                        pitch = self.pitch
                        if pitch is not None:
                            self.engine.set_pitch(pitch)
                        started = perf_counter()
                        result = self.engine.process(block)
                        if self.cancelled.is_set():
                            return
                        shape_invalid = result.ndim != 1 if self.variable_output else result.shape != block.shape
                        if shape_invalid or not np.isfinite(result).all():
                            raise RuntimeError("转换引擎返回了无效的音频块")
                        np.clip(result, -1.0, 1.0, out=result)
                        elapsed_ms = (perf_counter() - started) * 1000
                        self.durations.append(elapsed_ms)
                        if self._gpu_backlog_requires_fallback(elapsed_ms):
                            raise RuntimeError("GPU 实时处理跟不上音频输入，已请求切换到 CPU。")
                        self._check_pitch_budget(elapsed_ms)
                        self.blocks += 1
                        if len(result):
                            for _, sink in self.outputs:
                                sink.write(result)
                        input_level = float(np.max(np.abs(block)))
                        output_level = float(np.max(np.abs(result))) if len(result) else 0.0
                        self.emit("levels", {"input": input_level, "output": output_level})
                        if not first_output_reported and any(sink.first_output.is_set() for _, sink in self.outputs):
                            first_output_reported = True
                            self.emit("stage", {"stage": "first_audio", "status": "complete",
                                                 "elapsed_ms": round((perf_counter() - audio_ready_at) * 1000, 2),
                                                 "message": "首段变声音频已输出"})
                    elif perf_counter() - last_block > 3:
                        raise RuntimeError("采集设备未继续送出样本，请检查麦克风")
                    else:
                        self.cancelled.wait(0.002)
                    if perf_counter() - last_update >= 1:
                        self.emit("stats", self.stats())
                        last_update = perf_counter()
        finally:
            self.emit("stats", self.stats())


class OutputBuffer:
    def __init__(self, block_frames, cancelled, *, prime_frames=None, capacity_frames=None, hold_ms=0):
        self.buffer = PcmBuffer(capacity_frames if capacity_frames is not None else 3 * block_frames)
        self.cancelled = cancelled
        self.prime_frames = prime_frames if prime_frames is not None else block_frames + RATE // 20
        self.ready = False
        self.underrun = 0
        self.underflow = 0
        self.first_output = Event()
        self.muted = False
        self.hold_seconds = hold_ms / 1000 if type(hold_ms) in (int, float) else 0
        self.first_write = None

    def write(self, samples):
        if self.first_write is None:
            self.first_write = perf_counter()
        self.buffer.write(samples)

    def fill(self, target, underflow):
        target.fill(0)
        if self.muted or self.cancelled.is_set():
            return
        # Leave one small reserve for host scheduling jitter and independent clocks.
        if not self.ready and self.buffer.available < self.prime_frames:
            return
        if self.hold_seconds and not self.first_output.is_set() and (
            self.first_write is None or perf_counter() - self.first_write < self.hold_seconds
        ):
            return
        self.ready = True
        self.underflow += int(underflow)
        count = self.buffer.read_into(target)
        if count:
            self.first_output.set()
        if count < len(target):
            self.underrun += len(target) - count
            self.ready = False
