"""Pace conversion with the input stream while keeping audio callbacks short."""

from collections import deque
from contextlib import ExitStack
from threading import Event
from time import perf_counter

import numpy as np

from .buffer import PcmBuffer

RATE = 48000


class LiveSession:
    def __init__(self, audio, engine, block_ms, cancelled, emit):
        self.audio = audio
        self.engine = engine
        self.block_ms = block_ms
        self.cancelled = cancelled
        self.emit = emit
        self.frames = RATE * block_ms // 1000
        self.input = PcmBuffer(3 * self.frames)
        self.outputs = []
        self.input_overflows = 0
        self.durations = deque(maxlen=8192)
        self.blocks = 0
        self.pitch = None

    def push_input(self, data, overflow):
        self.input_overflows += int(overflow)
        self.input.write(data)

    def stats(self):
        timings = tuple(self.durations)
        return {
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

    def run(self, input_device, output_device, monitor_device, ready):
        block = np.empty(self.frames, dtype=np.float32)
        first_output_reported = False
        try:
            with ExitStack() as stack:
                source = stack.enter_context(self.audio.capture(input_device, self.push_input))
                for device in dict.fromkeys((output_device, monitor_device)):
                    if device is None:
                        continue
                    sink = OutputBuffer(self.frames, self.cancelled)
                    playback = stack.enter_context(self.audio.playback(device, sink.fill))
                    self.outputs.append((playback, sink))
                ready()
                audio_ready_at = perf_counter()
                last_update = perf_counter()
                last_block = last_update
                input_level = output_level = 0.0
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
                        if result.shape != block.shape or not np.isfinite(result).all():
                            raise RuntimeError("转换引擎返回了无效的音频块")
                        np.clip(result, -1.0, 1.0, out=result)
                        self.durations.append((perf_counter() - started) * 1000)
                        self.blocks += 1
                        for _, sink in self.outputs:
                            sink.buffer.write(result)
                        input_level = float(np.max(np.abs(block)))
                        output_level = float(np.max(np.abs(result)))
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
    def __init__(self, block_frames, cancelled):
        self.buffer = PcmBuffer(3 * block_frames)
        self.cancelled = cancelled
        self.prime_frames = block_frames + RATE // 20
        self.ready = False
        self.underrun = 0
        self.underflow = 0
        self.first_output = Event()

    def fill(self, target, underflow):
        target.fill(0)
        if self.cancelled.is_set():
            return
        # Leave one small reserve for host scheduling jitter and independent clocks.
        if not self.ready and self.buffer.available < self.prime_frames:
            return
        self.ready = True
        self.underflow += int(underflow)
        count = self.buffer.read_into(target)
        if count:
            self.first_output.set()
        if count < len(target):
            self.underrun += len(target) - count
            self.ready = False
