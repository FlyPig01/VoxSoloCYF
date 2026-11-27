"""Record one held PTT key and send its converted waveform through VB-CABLE."""

from contextlib import ExitStack
from dataclasses import dataclass
from math import ceil, isfinite
from threading import Event, Lock, Thread
from time import monotonic

import numpy as np

from voxsolo.backend.audio.wasapi import RATE

MAX_RECORDING_SECONDS = 60
GAME_LEAD_SECONDS = 0.15
GAME_TAIL_SECONDS = 0.25


@dataclass
class Recording:
    start: float
    end: float | None = None
    first_sample: float | None = None
    samples: int = 0
    error: str = ""


class PttOutput:
    """One whole utterance, drained by the audio callback without dropping frames."""

    def __init__(self, cancelled):
        self.cancelled = cancelled
        self.lock = Lock()
        self.samples = None
        self.cursor = 0
        self.first_at = None
        self.drained_at = None
        self.peak = 0
        self.level = 0.0
        self.underflow = 0
        self.ever_started = False
        self.finished = Event()

    def load(self, samples):
        with self.lock:
            self.samples = samples
            self.cursor = 0
            self.first_at = self.drained_at = None
            self.peak = max(self.peak, len(samples))
            self.underflow = 0
            self.finished.clear()

    def clear(self):
        with self.lock:
            self.samples = None
            self.level = 0.0

    def fill(self, target, underflow, at):
        target.fill(0)
        with self.lock:
            self.level = 0.0
            if self.samples is None or self.cancelled.is_set():
                return
            count = min(len(target), len(self.samples) - self.cursor)
            if not count:
                return
            pcm = self.samples[self.cursor:self.cursor + count]
            target[:count] = pcm
            self.cursor += count
            self.level = float(np.max(np.abs(pcm)))
            self.underflow += int(underflow)
            if self.first_at is None:
                self.first_at = at if isfinite(at) and at > 0 else monotonic()
                self.ever_started = True
            if self.cursor == len(self.samples):
                start = at if isfinite(at) and at > 0 else monotonic()
                self.drained_at = start + count / RATE
                self.finished.set()


class PttSession:
    """Record one held key, convert the whole utterance, play it, then mute."""

    def __init__(self, audio, convert, cancelled, emit):
        self.audio = audio
        self.convert = convert
        self.cancelled = cancelled
        self.emit = emit
        self.lock = Lock()
        self.updated = Event()
        self.recording = None
        self.capture_end = None
        self.busy = False
        self.rejected = False
        self.pcm = np.empty(MAX_RECORDING_SECONDS * RATE, dtype=np.float32)

    def _status(self, phase, message):
        self.emit("sentence", {"phase": phase, "message": message})

    def _convert_with_progress(self, pcm):
        started = monotonic()
        stop = Event()

        def report():
            while not stop.wait(1):
                self._status("converting", f"正在转换 {monotonic() - started:.0f} 秒")

        thread = Thread(target=report, name="ptt-convert-status", daemon=True)
        thread.start()
        try:
            return self.convert(pcm), monotonic() - started
        finally:
            stop.set()
            thread.join(1)

    def press(self, at):
        with self.lock:
            if self.cancelled.is_set() or self.capture_end is None:
                return
            if self.busy or self.recording is not None:
                self.rejected = True
            else:
                self.recording = Recording(at)
        self.updated.set()

    def release(self, at):
        with self.lock:
            if self.recording is not None and self.recording.end is None:
                self.recording.end = at
        self.updated.set()

    def receive(self, data, overflow, at):
        with self.lock:
            self.capture_end = at + len(data) / RATE
            recording = self.recording
            if recording is None or recording.error or self.capture_end <= recording.start:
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
                if recording.first_sample is None:
                    recording.first_sample = at + first / RATE
                end = recording.samples + count
                self.pcm[recording.samples:end] = data[first:last]
                recording.samples = end
        self.updated.set()

    def _take(self):
        with self.lock:
            rejected, self.rejected = self.rejected, False
            recording = self.recording
            if recording is not None and recording.end is not None and self.capture_end >= recording.end:
                self.recording = None
                self.busy = True
                count = 0 if recording.first_sample is None else min(
                    recording.samples, ceil((recording.end - recording.first_sample) * RATE))
                return rejected, None, recording, self.pcm[:max(0, count)]
            return rejected, recording, None, None

    def run(self, input_device, output_device, monitor_device, ready, *, osc, key):
        outputs = []
        with ExitStack() as stack:
            control = stack.enter_context(osc) if osc is not None else None
            for device in dict.fromkeys((output_device, monitor_device)):
                if device is None:
                    continue
                sink = PttOutput(self.cancelled)
                stream = stack.enter_context(self.audio.playback(device, sink.fill, timestamped=True))
                outputs.append((stream, sink))
            capture = stack.enter_context(self.audio.capture(input_device, self.receive, timestamped=True))
            if control is not None:
                control.set_muted(True, self.cancelled)
            deadline = monotonic() + 2
            while self.capture_end is None:
                if self.cancelled.wait(0.01):
                    return
                if not capture.active or monotonic() >= deadline:
                    raise RuntimeError("所选麦克风未送出采样，请检查设备后重试。")
            listener = stack.enter_context(key(self.press, self.release))
            ready()
            self._status("waiting", f"按住 {key.label} 发言")
            self._run(capture, outputs, control, listener)

    def _run(self, capture, outputs, control, listener):
        shown_recording = None
        while not self.cancelled.is_set():
            if not capture.active or any(not stream.active for stream, _ in outputs):
                raise RuntimeError("发言设备已断开，请刷新设备后重试。")
            if not listener.active:
                raise RuntimeError("发言键监听中断，请重新开始。")
            self.updated.clear()
            rejected, recording, completed, pcm = self._take()
            if rejected:
                self._status("warning", "上一句仍在处理，这次未录音。请等到提示后重说。")
            if completed is not None:
                try:
                    if completed.error:
                        self._status("failed", completed.error)
                        shown_recording = None
                        continue
                    if len(pcm):
                        self._status("converting", "正在转换 0 秒")
                        converted, elapsed = self._convert_with_progress(pcm)
                        if not self.cancelled.is_set():
                            self._send(outputs, control, converted, len(pcm), elapsed)
                    self._status("waiting", f"按住 {listener.label} 发言")
                finally:
                    with self.lock:
                        self.busy = False
                shown_recording = None
            elif recording is not None and recording is not shown_recording:
                self._status("recording", "正在录音，松开后自动发送")
                shown_recording = recording
            else:
                self.updated.wait(0.02)

    def _send(self, outputs, control, pcm, expected, elapsed=0.0):
        if pcm is None or pcm.shape != (expected,) or not np.isfinite(pcm).all():
            raise RuntimeError("本句变声结果不完整，系统未发送音频。")
        if control is not None:
            control.set_muted(False, self.cancelled)
            if self.cancelled.wait(GAME_LEAD_SECONDS):
                return
        target = "正在向游戏播放" if control is not None else "正在送出"
        self._status("playing", f"转换用时 {elapsed:.1f} 秒，{target}")
        for _, sink in outputs:
            sink.load(pcm)
        deadline = monotonic() + expected / RATE + 3
        for stream, sink in outputs:
            while not sink.finished.wait(0.01):
                if self.cancelled.is_set():
                    return
                if not stream.active or monotonic() >= deadline:
                    raise RuntimeError("发言播放中断，请检查虚拟麦克风。")
            if sink.underflow:
                raise RuntimeError("发言播放出现缺样，本句可能不完整。")
        tail_at = max(sink.drained_at for _, sink in outputs)
        if not self.cancelled.wait(max(0, tail_at - monotonic()) + GAME_TAIL_SECONDS):
            if control is not None:
                control.set_muted(True, self.cancelled)
