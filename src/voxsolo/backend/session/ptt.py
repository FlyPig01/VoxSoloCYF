"""Record one PTT utterance, convert it during recording, and play it after release."""

import logging
from contextlib import ExitStack
from dataclasses import dataclass
from math import ceil, isfinite
from queue import Empty, Queue
from threading import Event, Lock, Thread
from time import monotonic

import numpy as np

from voxsolo.backend.audio.wasapi import RATE

log = logging.getLogger("voxsolo.worker.ptt")

MAX_RECORDING_SECONDS = 60
MIN_SEGMENT_SECONDS = 3.0
FIRST_SEGMENT_MAX_SECONDS = 4.0
LATER_SEGMENT_MAX_SECONDS = 6.0
ABSOLUTE_SEGMENT_MAX_SECONDS = 10.0
SILENCE_FRAME_SECONDS = 0.02
SILENCE_MIN_SECONDS = 0.15
SILENCE_FLOOR_FACTOR = 2.5
SILENCE_ABSOLUTE_FLOOR = 0.0015
EDGE_FADE_SECONDS = 0.005
RELEASE_DRAIN_MAX_SECONDS = 0.5
GAME_LEAD_SECONDS = 0.15
GAME_TAIL_SECONDS = 0.25


@dataclass
class Recording:
    start: float
    end: float | None = None
    samples: int = 0
    error: str = ""


class SegmentedOutput:
    """A continuous playback stream fed by converted segments."""

    def __init__(self, cancelled):
        self.cancelled = cancelled
        self.lock = Lock()
        self.segments = Queue()
        self.current = None
        self.cursor = 0
        self.closed = False
        self.finished = Event()
        self.underflow = 0
        self.first_at = None
        self.drained_at = None
        self.level = 0.0

    def add(self, pcm):
        self.segments.put(np.asarray(pcm, dtype=np.float32))

    def close(self):
        with self.lock:
            self.closed = True

    def fill(self, target, underflow, at):
        target.fill(0)
        with self.lock:
            self.level = 0.0
            if self.cancelled.is_set():
                return
            if self.current is None:
                try:
                    self.current = self.segments.get_nowait()
                    self.cursor = 0
                except Empty:
                    self.current = None
            if self.current is None:
                if self.closed and self.segments.empty():
                    self.finished.set()
                self.underflow += int(underflow)
                return
            count = min(len(target), len(self.current) - self.cursor)
            if count <= 0:
                self.current = None
                self.fill(target, underflow, at)
                return
            pcm = self.current[self.cursor:self.cursor + count]
            target[:count] = pcm
            self.cursor += count
            self.level = float(np.max(np.abs(pcm)))
            if self.first_at is None:
                self.first_at = at if isfinite(at) and at > 0 else monotonic()
            if self.cursor >= len(self.current):
                self.current = None
                self.cursor = 0
                if self.closed and self.segments.empty():
                    self.finished.set()
                    self.drained_at = (at if isfinite(at) and at > 0 else monotonic()) + count / RATE


class PttSession:
    """One held-key recording split at silence, converted during recording."""

    def __init__(self, audio, convert, cancelled, emit):
        self.audio = audio
        self.convert = convert
        self.cancelled = cancelled
        self.emit = emit
        self.lock = Lock()
        self.updated = Event()
        self.recording = None
        self.capture_end = None
        self.release_end = None
        self.pcm = np.empty(MAX_RECORDING_SECONDS * RATE, dtype=np.float32)
        self.released = Event()
        self.capture_drained = Event()
        self.done = Event()
        self.failed = ""
        self.ready = Queue()
        self.worker = None
        self.segments_made = 0

    def _status(self, phase, message):
        self.emit("sentence", {"phase": phase, "message": message})

    def press(self, at):
        with self.lock:
            if self.cancelled.is_set() or self.capture_end is None:
                return
            if self.recording is not None:
                return
            self.recording = Recording(at)
        self.updated.set()

    def release(self, at):
        with self.lock:
            self.release_end = at
            if self.recording is not None and self.recording.end is None:
                self.recording.end = at
        self.released.set()
        self.updated.set()

    def receive(self, data, overflow, at):
        with self.lock:
            self.capture_end = at + len(data) / RATE
            recording = self.recording
            if recording is None or recording.error:
                return
            first = max(0, ceil((recording.start - at) * RATE))
            last = len(data) if recording.end is None else min(len(data), ceil((recording.end - at) * RATE))
            if first >= last:
                return
            count = last - first
            if overflow:
                recording.error = "麦克风采集出现缺样，这句话未发送。请重说。"
            elif recording.samples + count > len(self.pcm):
                recording.error = "单次发言超过 60 秒，这句话未发送。请分句重说。"
            else:
                end = recording.samples + count
                self.pcm[recording.samples:end] = data[first:last]
                recording.samples = end
        self.updated.set()

    def _silence_cut(self, start, available, max_samples):
        if available < int(MIN_SEGMENT_SECONDS * RATE):
            return None
        frames = int(SILENCE_FRAME_SECONDS * RATE)
        count = available // frames
        if count <= 1:
            return None
        values = np.empty(count, dtype=np.float32)
        for index in range(count):
            block = self.pcm[start + index * frames:start + (index + 1) * frames]
            values[index] = float(np.sqrt(np.mean(block * block)))
        floor = float(np.percentile(values, 10)) if len(values) else 0.0
        threshold = max(floor * SILENCE_FLOOR_FACTOR, SILENCE_ABSOLUTE_FLOOR)
        min_frames = int(SILENCE_MIN_SECONDS / SILENCE_FRAME_SECONDS)
        min_end = start + int(MIN_SEGMENT_SECONDS * RATE)
        max_end = start + max_samples
        run_start = None
        for index, value in enumerate(values):
            absolute = start + index * frames
            if value < threshold:
                if run_start is None:
                    run_start = index
            elif run_start is not None:
                if absolute >= min_end and index - run_start >= min_frames:
                    midpoint = start + ((run_start + index) // 2) * frames
                    cut = max(min_end, min(midpoint, max_end))
                    if cut > start:
                        return cut
                run_start = None
        if run_start is not None and start + len(values) * frames >= min_end and len(values) - run_start >= min_frames:
            midpoint = start + ((run_start + len(values)) // 2) * frames
            cut = max(min_end, min(midpoint, max_end))
            if cut > start:
                return cut
        return None

    def _lowest_energy_cut(self, start, available, max_samples):
        min_end = start + int(MIN_SEGMENT_SECONDS * RATE)
        max_end = min(start + max_samples, available)
        if max_end <= min_end:
            return available
        frames = int(SILENCE_FRAME_SECONDS * RATE)
        best_at, best_value = max_end, float("inf")
        for absolute in range(min_end, max_end, frames):
            block = self.pcm[absolute:min(absolute + frames, max_end)]
            value = float(np.sqrt(np.mean(block * block)))
            if value < best_value:
                best_value = value
                best_at = absolute
        return best_at

    def _worker(self):
        try:
            segment_start = 0
            index = 0
            while not self.cancelled.is_set():
                with self.lock:
                    recording = self.recording
                    samples = recording.samples if recording is not None else 0
                    released = self.released.is_set()
                    drained = self.capture_drained.is_set()
                if released and not drained:
                    self.updated.wait(0.02)
                    self.updated.clear()
                    continue
                if recording is not None and recording.error:
                    self.failed = recording.error
                    return
                available = samples - segment_start
                if recording is None or available <= 0:
                    if released:
                        break
                    self.updated.wait(0.02)
                    self.updated.clear()
                    continue
                min_samples = int(MIN_SEGMENT_SECONDS * RATE)
                max_seconds = FIRST_SEGMENT_MAX_SECONDS if index == 0 else LATER_SEGMENT_MAX_SECONDS
                max_samples = min(int(max_seconds * RATE), int(ABSOLUTE_SEGMENT_MAX_SECONDS * RATE))
                if not released and available < min_samples:
                    self.updated.wait(0.02)
                    self.updated.clear()
                    continue
                if released:
                    cut = available
                    if available > int(ABSOLUTE_SEGMENT_MAX_SECONDS * RATE):
                        cut = int(ABSOLUTE_SEGMENT_MAX_SECONDS * RATE)
                else:
                    cut = self._silence_cut(segment_start, available, max_samples)
                    if cut is None:
                        if available < max_samples:
                            self.updated.wait(0.02)
                            self.updated.clear()
                            continue
                        cut = self._lowest_energy_cut(segment_start, available, max_samples)
                if cut <= segment_start:
                    cut = available
                segment = self.pcm[segment_start:cut].copy()
                segment_start = cut
                if len(segment) == 0:
                    if released:
                        break
                    continue
                fade = min(int(EDGE_FADE_SECONDS * RATE), len(segment) // 2)
                if fade > 0:
                    ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
                    segment[:fade] *= ramp
                    segment[-fade:] *= ramp[::-1]
                self._status("converting", f"正在转换第 {index + 1} 段")
                converted = self.convert(segment)
                if converted is None or self.cancelled.is_set():
                    if self.cancelled.is_set():
                        return
                    raise RuntimeError("分段转换没有返回音频。")
                self.ready.put(converted)
                self.segments_made = index + 1
                log.info("PTT segment ready index=%d frames=%d ready=%d released=%s drained=%s",
                         index + 1, len(converted), self.ready.qsize(),
                         self.released.is_set(), self.capture_drained.is_set())
                index += 1
                if released and segment_start >= samples:
                    break
        except Exception as error:
            self.failed = str(error) or "分段转换失败。"
        finally:
            self.done.set()

    def _play(self, stack, output_device, monitor_device, control):
        first = None
        while not self.cancelled.is_set():
            try:
                first = self.ready.get(timeout=0.05)
                break
            except Empty:
                if self.failed:
                    raise RuntimeError(self.failed)
                if self.done.is_set() and self.ready.empty():
                    # A tap or a silent press has no segment; that is not a
                    # session failure.  Return to waiting for the next press.
                    break
        if first is None:
            log.info("PTT playback skipped: no segment ready")
            return
        log.info("PTT playback first frames=%d ready=%d", len(first), self.ready.qsize())
        # Open the game microphone before starting the output stream, then give
        # VRChat the same lead the whole-utterance path used.
        if control is not None:
            control.set_muted(False, self.cancelled)
            if self.cancelled.wait(GAME_LEAD_SECONDS):
                return
        outputs = []
        # Prime every sink before opening the device so the first callback sees
        # audio, not an artificial underflow.
        sink = SegmentedOutput(self.cancelled)
        sink.add(first)
        monitor_sink = None
        if monitor_device is not None and monitor_device != output_device:
            monitor_sink = SegmentedOutput(self.cancelled)
            monitor_sink.add(first)
        output_stream = stack.enter_context(self.audio.playback(output_device, sink.fill, timestamped=True))
        outputs.append((output_stream, sink))
        if monitor_sink is not None:
            monitor_stream = stack.enter_context(self.audio.playback(monitor_device, monitor_sink.fill, timestamped=True))
            outputs.append((monitor_stream, monitor_sink))
        self._status("playing", "正在播放录音分段")
        while not self.cancelled.is_set():
            try:
                segment = self.ready.get(timeout=0.05)
            except Empty:
                if self.failed:
                    raise RuntimeError(self.failed)
                if self.done.is_set() and self.ready.empty():
                    break
                continue
            log.info("PTT playback add frames=%d ready=%d", len(segment), self.ready.qsize())
            for _, target in outputs:
                target.add(segment)
        log.info("PTT playback close: done=%s ready=%d failed=%r", self.done.is_set(), self.ready.qsize(), self.failed)
        for _, target in outputs:
            target.close()
        deadline = monotonic() + MAX_RECORDING_SECONDS + 5
        for stream, target in outputs:
            while not target.finished.wait(0.02):
                if self.cancelled.is_set():
                    return
                if not stream.active or monotonic() >= deadline:
                    raise RuntimeError("分段播放中断，请检查音频设备。")
            log.info("PTT playback finished: underflow=%s", target.underflow)
            if target.underflow:
                self._status("warning", "分段播放缓冲不足，可能有短暂空隙。")
        if not self.cancelled.wait(GAME_TAIL_SECONDS):
            if control is not None:
                control.set_muted(True, self.cancelled)

    def run(self, input_device, output_device, monitor_device, ready, *, osc, key):
        with ExitStack() as stack:
            capture = stack.enter_context(self.audio.capture(input_device, self.receive, timestamped=True))
            control = stack.enter_context(osc) if osc is not None else None
            if control is not None:
                control.set_muted(True, self.cancelled)
            listener = stack.enter_context(key(self.press, self.release))
            ready()
            self._status("waiting", f"按住 {key.label} 发言")
            self.worker = Thread(target=self._worker, name="ptt-segments", daemon=True)
            self.worker.start()
            while not self.cancelled.is_set():
                if self.released.is_set():
                    break
                if not capture.active:
                    raise RuntimeError("麦克风采集中断，请检查音频设备后重试。")
                if not listener.active:
                    raise RuntimeError("发言键监听中断，请重新开始。")
                self.released.wait(0.02)
            if self.cancelled.is_set():
                return
            # Release is timestamped by the key listener. Keep the input open
            # until capture has delivered audio through that instant; this is
            # deterministic instead of an arbitrary sleep.
            deadline = monotonic() + RELEASE_DRAIN_MAX_SECONDS
            while not self.cancelled.is_set():
                with self.lock:
                    capture_end = self.capture_end
                    release_end = self.release_end
                if capture_end is not None and release_end is not None and capture_end >= release_end:
                    break
                if monotonic() >= deadline:
                    log.warning("PTT release drain timed out: capture_end=%r release_end=%r",
                                capture_end, release_end)
                    break
                self.updated.wait(0.01)
                self.updated.clear()
            if not self.cancelled.is_set():
                self.capture_drained.set()
            self._play(stack, output_device, monitor_device, control)


def _crossfade(a, b, overlap):
    """Kept for tests/backward imports; segmented playback does not use it."""
    if overlap <= 0:
        return np.concatenate([a, b])
    a = np.asarray(a, dtype=np.float32)
    b = np.asarray(b, dtype=np.float32)
    count = min(overlap, len(a), len(b))
    fade_out = np.cos(np.linspace(0, np.pi / 2, count)) ** 2
    fade_in = np.cos(np.linspace(np.pi / 2, 0, count)) ** 2
    b[:count] = b[:count] * fade_in + a[-count:] * fade_out
    return np.concatenate([a[:-count], b])
