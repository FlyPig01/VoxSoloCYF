"""Route one open microphone to one virtual endpoint with optional conversion."""

from collections import deque
from contextlib import ExitStack
from threading import Lock
from time import perf_counter

import numpy as np

from .buffer import PcmBuffer

RATE = 48000
RAW_BLOCK_MS = 20
RAW = "raw"
CONVERTED = "converted"
SOURCES = (RAW, CONVERTED)


class LiveSession:
    def __init__(self, audio, engine, block_ms, cancelled, emit, *, source=CONVERTED,
                 prepare_engine=None, release_engine=None):
        self.audio = audio
        self.engine = engine
        self.block_ms = block_ms
        self.cancelled = cancelled
        self.emit = emit
        self.prepare_engine = prepare_engine
        self.release_engine = release_engine
        self.source = source
        self.frames = self.frame_count(source)
        self.input = PcmBuffer(3 * self.frames)
        self.outputs = []
        self.input_overflows = 0
        self.durations = deque(maxlen=8192)
        self.blocks = 0
        self.pitch = None
        self.route_lock = Lock()
        self.generation = 0
        self.prepared_generation = -1
        self.active_generation = -1

    def frame_count(self, source):
        block_ms = RAW_BLOCK_MS if source == RAW else self.block_ms
        return RATE * block_ms // 1000

    def switch_source(self, source):
        """Fence the old mode before acknowledging the switch on the control pipe."""
        if source not in SOURCES:
            raise ValueError("请选择原声或变声")
        with self.route_lock:
            if self.cancelled.is_set():
                raise RuntimeError("音频会话正在停止")
            if self.source == source:
                return
            self.source = source
            self.generation += 1
            self.frames = self.frame_count(source)
            self.input = PcmBuffer(3 * self.frames)
            for _, sink in self.outputs:
                sink.reset(self.frames, source)
            self.input_overflows = 0
            self.durations.clear()
            self.blocks = 0
            self.emit("route", {"source": source, "phase": "starting"})

    def _prepare(self, source, generation):
        if source == RAW:
            self.engine = None
            if self.release_engine is not None:
                self.release_engine()
        elif self.engine is None:
            if self.prepare_engine is None:
                raise RuntimeError("变声引擎不可用")
            self.engine = self.prepare_engine()
        elif generation:
            self.engine.reset()
        with self.route_lock:
            if self.generation == generation and not self.cancelled.is_set():
                if source == CONVERTED and self.engine is None:
                    raise RuntimeError("变声引擎不可用")
                self.prepared_generation = generation

    def push_input(self, data, overflow):
        with self.route_lock:
            if self.prepared_generation == self.generation and not self.cancelled.is_set():
                self.input_overflows += int(overflow)
                self.input.write(data)

    def fill_output(self, sink, target, underflow):
        with self.route_lock:
            if self.prepared_generation == self.generation and not self.cancelled.is_set():
                sink.fill(target, underflow)
            else:
                target.fill(0)

    def _mute(self):
        with self.route_lock:
            self.prepared_generation = -1

    def stats(self):
        timings = tuple(self.durations)
        return {
            "block_ms": self.frames * 1000 // RATE,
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
            **(self.engine.memory_stats() if self.engine is not None else {
                "allocated_bytes": 0, "reserved_bytes": 0,
                "peak_allocated_bytes": 0, "peak_reserved_bytes": 0,
            }),
        }

    def run(self, input_device, output_device, monitor_device, ready):
        block = None
        prepared = -1
        first_output_reported = False
        try:
            with ExitStack() as stack:
                capture = stack.enter_context(self.audio.capture(input_device, self.push_input))
                for device in dict.fromkeys((output_device, monitor_device)):
                    if device is None:
                        continue
                    with self.route_lock:
                        sink = OutputBuffer(self.frames, self.source)

                    def produce(target, underflow, output=sink):
                        self.fill_output(output, target, underflow)

                    playback = stack.enter_context(self.audio.playback(device, produce))
                    with self.route_lock:
                        sink.reset(self.frames, self.source)
                        self.outputs.append((playback, sink))
                stack.callback(self._mute)
                if self.cancelled.is_set():
                    return
                ready()
                audio_ready_at = perf_counter()
                last_update = perf_counter()
                last_block = last_update
                while not self.cancelled.is_set():
                    if not capture.active or any(not stream.active for stream, _ in self.outputs):
                        raise RuntimeError("音频设备已断开，请重新选择设备")
                    with self.route_lock:
                        generation, source, frames = self.generation, self.source, self.frames
                        if generation == prepared:
                            has_block = self.input.read_into(block, exact=True)
                            if self.active_generation != generation and self.outputs[0][1].first_output:
                                self.active_generation = generation
                                self.emit("route", {"source": source, "phase": "active"})
                                if not first_output_reported:
                                    first_output_reported = True
                                    self.emit("stage", {"stage": "first_audio", "status": "complete",
                                                         "elapsed_ms": round((perf_counter() - audio_ready_at) * 1000, 2),
                                                         "message": "首段音频已输出"})
                    if generation != prepared:
                        self._prepare(source, generation)
                        prepared = generation
                        block = np.empty(frames, dtype=np.float32)
                        last_block = perf_counter()
                        continue
                    if has_block:
                        last_block = perf_counter()
                        started = perf_counter()
                        result = block
                        if source == CONVERTED:
                            if self.pitch is not None:
                                self.engine.set_pitch(self.pitch)
                            result = self.engine.process(block)
                        if result.shape != block.shape or not np.isfinite(result).all():
                            raise RuntimeError("音频处理中出现无效数据，已停止输出")
                        np.clip(result, -1.0, 1.0, out=result)
                        with self.route_lock:
                            if generation != self.generation or self.cancelled.is_set():
                                continue
                            self.durations.append((perf_counter() - started) * 1000)
                            self.blocks += 1
                            for _, sink in self.outputs:
                                sink.buffer.write(result)
                            self.emit("levels", {"input": float(np.max(np.abs(block))),
                                                 "output": float(np.max(np.abs(result)))})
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
    def __init__(self, block_frames, source):
        self.reset(block_frames, source)

    def reset(self, block_frames, source):
        self.buffer = PcmBuffer(3 * block_frames)
        self.prime_frames = block_frames + RATE // (100 if source == RAW else 20)
        self.ready = False
        self.underrun = 0
        self.underflow = 0
        self.first_output = False

    def fill(self, target, underflow):
        target.fill(0)
        # Leave one small reserve for host scheduling jitter and independent clocks.
        if not self.ready and self.buffer.available < self.prime_frames:
            return
        self.ready = True
        self.underflow += int(underflow)
        count = self.buffer.read_into(target)
        if count:
            self.first_output = True
        if count < len(target):
            self.underrun += len(target) - count
            self.ready = False
