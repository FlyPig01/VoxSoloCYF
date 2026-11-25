"""Sentence-gated Seed-VC Base conversion for the GPU live route."""

from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
from threading import Condition, Event, Lock, Thread
from time import perf_counter, sleep

import numpy as np

from .buffer import PcmBuffer
from .live import OUTPUT_DRAIN_SECONDS, RATE

FRAME_MS = 20
SILENCE_MS = 800
TAIL_PADDING_MS = 160
MIN_SPEECH_MS = 250
MAX_SPEECH_MS = 12000
PREROLL_MS = 200
SPEECH_THRESHOLD = 0.012
SILENCE_THRESHOLD = 0.007
TAIL_THRESHOLD = 0.002
QUEUE_DEPTH = 12


@dataclass(frozen=True)
class Sentence:
    samples: np.ndarray
    index: int
    duration_ms: int
    trailing_silence_ms: int


@dataclass(frozen=True)
class QueuedSentence:
    sentence: Sentence
    speech_end_at: float
    queued_at: float


@dataclass(frozen=True)
class ConvertedSentence:
    job: QueuedSentence
    samples: np.ndarray
    started_at: float
    converted_at: float


class SentenceSegmenter:
    """Turn a continuous 20 ms stream into sentence-sized PCM chunks."""

    def __init__(self, rate=RATE, frame_ms=FRAME_MS, *, silence_ms=SILENCE_MS,
                 min_speech_ms=MIN_SPEECH_MS, max_speech_ms=MAX_SPEECH_MS,
                 preroll_ms=PREROLL_MS, speech_threshold=SPEECH_THRESHOLD,
                 silence_threshold=SILENCE_THRESHOLD):
        if rate <= 0 or frame_ms <= 0 or min_speech_ms <= 0 or max_speech_ms < min_speech_ms:
            raise ValueError("按句参数无效")
        self.rate = rate
        self.frame_ms = frame_ms
        self.silence_frames = max(1, int(round(silence_ms / frame_ms)))
        self.tail_padding_frames = max(1, int(round(TAIL_PADDING_MS / frame_ms)))
        self.min_frames = max(1, int(round(min_speech_ms / frame_ms)))
        self.max_frames = max(self.min_frames, int(round(max_speech_ms / frame_ms)))
        self.preroll_frames = max(0, int(round(preroll_ms / frame_ms)))
        self.speech_threshold = float(speech_threshold)
        self.silence_threshold = float(silence_threshold)
        self.pre_roll = deque(maxlen=self.preroll_frames)
        self.frames = []
        self.silent = 0
        self.voiced = 0
        self.speaking = False
        self.continuing = False
        self.index = 0

    @property
    def pending_ms(self):
        return len(self.frames) * self.frame_ms

    def push(self, frame: np.ndarray) -> list[Sentence]:
        frame = np.asarray(frame, dtype=np.float32).reshape(-1)
        if not len(frame):
            return []
        level = float(np.sqrt(np.mean(np.square(frame, dtype=np.float32))))
        if not self.speaking:
            threshold = self.silence_threshold if self.continuing else self.speech_threshold
            if level < threshold:
                self.pre_roll.append(frame.copy())
                if self.continuing:
                    self.silent += 1
                    if self.silent >= self.silence_frames:
                        self.continuing = False
                return []
            self.speaking = True
            self.frames = [item for item in self.pre_roll]
            self.pre_roll.clear()
            self.silent = 0
            self.voiced = 0
        self.frames.append(frame.copy())
        if level <= self.silence_threshold:
            self.silent += 1
        else:
            self.silent = 0
            self.voiced += 1
        if self.silent >= self.silence_frames:
            return self._finish()
        if len(self.frames) >= self.max_frames:
            return self._finish(at_limit=True)
        return []

    def flush(self) -> list[Sentence]:
        return self._finish() if self.speaking else []

    def _finish(self, *, at_limit=False) -> list[Sentence]:
        frames = self.frames
        silent = self.silent
        minimum = 1 if self.continuing else self.min_frames
        self.frames = []
        self.silent = silent if at_limit else 0
        self.speaking = False
        self.continuing = at_limit and self.voiced >= minimum
        self.pre_roll.clear()
        if self.voiced < minimum:
            self.voiced = 0
            return []
        self.voiced = 0
        # Keep weak consonants after the detected speech end and shorten only the quiet padding.
        for end in range(len(frames), len(frames) - silent, -1):
            if np.mean(np.square(frames[end - 1], dtype=np.float32)) >= TAIL_THRESHOLD ** 2:
                break
        else:
            end = len(frames) - silent
        frames = frames[:end + self.tail_padding_frames]
        samples = np.concatenate(frames).astype(np.float32, copy=False)
        if not len(samples):
            return []
        index = self.index
        self.index += 1
        return [Sentence(samples, index, int(round(len(samples) * 1000 / self.rate)), silent * self.frame_ms)]


class SentenceOutput:
    """Serve one complete waveform to an output stream without dropping frames."""

    def __init__(self, cancelled, stop):
        self.cancelled = cancelled
        self.stop = stop
        self.lock = Lock()
        self.samples = None
        self.cursor = 0
        self.first_at = None
        self.drained_at = None
        self.peak = 0
        self.level = 0.0
        self.underflow = 0
        self.ever_started = False

    def load(self, samples):
        with self.lock:
            self.samples = samples
            self.cursor = 0
            self.first_at = self.drained_at = None
            self.peak = max(self.peak, len(samples))

    def remaining(self):
        with self.lock:
            return len(self.samples) - self.cursor if self.samples is not None else 0

    def clear(self):
        with self.lock:
            self.samples = None
            self.level = 0.0

    def fill(self, target, underflow):
        target.fill(0)
        with self.lock:
            self.level = 0.0
            if self.samples is None or self.cancelled.is_set() or self.stop.is_set():
                return
            count = min(len(target), len(self.samples) - self.cursor)
            if not count:
                return
            pcm = self.samples[self.cursor:self.cursor + count]
            target[:count] = pcm
            self.cursor += count
            self.level = float(np.max(np.abs(pcm)))
            self.underflow += int(underflow)
            now = perf_counter()
            if self.first_at is None:
                self.first_at = now
                self.ever_started = True
            if self.cursor == len(self.samples):
                self.drained_at = now + count / RATE


class SentenceSession:
    """Capture microphone audio, convert completed sentences with Base, play them out."""

    block_ms = FRAME_MS
    frames = RATE * block_ms // 1000

    def __init__(self, audio, engine, reference, cancelled, emit):
        self.audio = audio
        self.engine = engine
        self.reference = reference
        self.cancelled = cancelled
        self.emit = emit
        self.stop = Event()
        self.input = PcmBuffer(RATE * 30)
        self.input_overflows = 0
        self.outputs = []
        self.condition = Condition()
        self.pending = deque(maxlen=QUEUE_DEPTH)
        self.pending_peak = 0
        self.converting = None
        self.converted = None
        self.playing = None
        self.segmenter = SentenceSegmenter(RATE, FRAME_MS)
        self.worker = None
        self.failure = None
        self.blocks = 0
        self.sentences = 0
        self.sentences_started = 0
        self.sentences_played = 0
        self.sentences_dropped = 0
        self.sentences_failed = 0
        self.durations = deque(maxlen=256)
        self.last_status = None
        self.last_started_index = None

    def push_input(self, data, overflow):
        if not self.cancelled.is_set() and not self.stop.is_set():
            self.input_overflows += int(overflow)
            self.input.write(data)

    def _enqueue(self, sentence, frame_end_at):
        speech_end_at = frame_end_at - sentence.trailing_silence_ms / 1000
        job = QueuedSentence(sentence, speech_end_at, perf_counter())
        with self.condition:
            dropped = self.pending[0] if len(self.pending) == QUEUE_DEPTH else None
            self.sentences_dropped += int(dropped is not None)
            self.pending.append(job)
            pending = len(self.pending)
            self.pending_peak = max(self.pending_peak, pending)
            self.condition.notify()
        if dropped is not None:
            self.emit("sentence", {"phase": "warning", "pending": pending, "index": dropped.sentence.index,
                                   "message": "转换队列已满，最早一句被丢弃"})

    def _convert_loop(self):
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.stop.is_set() or (self.pending and self.converted is None))
                    if self.stop.is_set() or self.cancelled.is_set():
                        return
                    job = self.pending.popleft()
                    self.converting = job
                started_at = perf_counter()
                message = ""
                try:
                    samples = self.engine.convert(job.sentence.samples, RATE, self.reference, self.stop)
                    if samples is None:
                        message = "没有返回音频"
                    else:
                        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
                        if not len(samples) or not np.isfinite(samples).all():
                            message = "返回音频无效"
                        else:
                            samples = np.clip(samples, -1, 1)
                except Exception as error:  # noqa: BLE001 - continue with the next sentence
                    message = str(error) or type(error).__name__
                converted_at = perf_counter()
                with self.condition:
                    self.converting = None
                    if self.stop.is_set() or self.cancelled.is_set():
                        return
                    if message:
                        self.sentences_failed += 1
                        self.emit("sentence", {"phase": "failed", "pending": len(self.pending),
                                               "index": job.sentence.index, "message": message})
                    else:
                        self.sentences += 1
                        self.durations.append((converted_at - started_at) * 1000)
                        self.converted = ConvertedSentence(job, samples, started_at, converted_at)
        except Exception as error:  # noqa: BLE001 - fatal queue failure
            self.failure = RuntimeError(f"GPU 按句队列中断：{error}")

    def _start_playback(self):
        if self.playing is not None:
            return
        with self.condition:
            if self.converted is None:
                return
            self.playing, self.converted = self.converted, None
            self.condition.notify()
        for _, sink in self.outputs:
            sink.load(self.playing.samples)

    def _report_status(self):
        details = {}
        with self.condition:
            pending = len(self.pending)
            job = self.converting or (self.converted.job if self.converted is not None else None)
        first_at = self.outputs[0][1].first_at if self.playing is not None else None
        if first_at is not None:
            phase = "playing"
            job = self.playing.job
            index = job.sentence.index
            if index != self.last_started_index:
                self.last_started_index = index
                self.sentences_started += 1
            details = {
                "speech_end_at": job.speech_end_at,
                "first_output_at": first_at,
                "segmentation_ms": round((job.queued_at - job.speech_end_at) * 1000, 2),
                "queue_wait_ms": round((self.playing.started_at - job.queued_at) * 1000, 2),
                "conversion_ms": round((self.playing.converted_at - self.playing.started_at) * 1000, 2),
                "output_wait_ms": round((first_at - self.playing.converted_at) * 1000, 2),
                "latency_ms": round((first_at - job.speech_end_at) * 1000, 2),
            }
        elif job is not None or pending or self.playing is not None:
            phase = "converting"
            if self.playing is not None:
                job = self.playing.job
        else:
            phase = "waiting"
        index = job.sentence.index if job is not None else None
        status = (phase, index, pending)
        if status != self.last_status:
            self.last_status = status
            if job is not None:
                details.update(index=index, duration_ms=job.sentence.duration_ms)
            self.emit("sentence", {"phase": phase, "pending": pending, **details})

    def _finish_playback(self):
        if self.playing is None or self.last_started_index != self.playing.job.sentence.index:
            return
        # The final callback still has audio queued in the endpoint.
        now = perf_counter()
        for stream, sink in self.outputs:
            if sink.drained_at is None or now < sink.drained_at + float(getattr(stream, "latency", 0)):
                return
        self.sentences_played += 1
        self.playing = None

    def stats(self):
        with self.condition:
            timings = tuple(self.durations)
            pending = len(self.pending)
            pending_peak = self.pending_peak
            converted = self.sentences
            dropped = self.sentences_dropped
            failed = self.sentences_failed
        memory = getattr(self.engine, "memory_stats", None)
        extra = memory() if callable(memory) else {}
        return {
            "block_ms": self.block_ms,
            "blocks": self.blocks,
            "processing_p50_ms": round(float(np.percentile(timings, 50)), 2) if timings else 0.0,
            "processing_p95_ms": round(float(np.percentile(timings, 95)), 2) if timings else 0.0,
            "input_queue_max": self.input.peak,
            "output_queue_max": max((sink.peak for _, sink in self.outputs), default=0),
            "input_queue_frames": self.input.available,
            "output_queue_frames": max((sink.remaining() for _, sink in self.outputs), default=0),
            "underrun_frames": 0,
            "dropped_frames": self.input.dropped,
            "input_overflows": self.input_overflows,
            "output_underflows": sum(sink.underflow for _, sink in self.outputs),
            "sentence_queue": pending,
            "sentence_queue_max": pending_peak,
            "sentences_converted": converted,
            "sentences_started": self.sentences_started,
            "sentences_played": self.sentences_played,
            "sentences_dropped": dropped,
            "sentences_failed": failed,
            "inference_steps": getattr(self.engine, "steps", None),
            **extra,
        }

    def _shutdown_outputs(self):
        for _, sink in self.outputs:
            sink.clear()
        if any(stream.active and sink.ever_started for stream, sink in self.outputs):
            sleep(OUTPUT_DRAIN_SECONDS)

    def _request_stop(self):
        self.stop.set()
        with self.condition:
            self.pending.clear()
            self.converted = None
            self.condition.notify()
        self.playing = None

    def run(self, input_device, output_device, monitor_device, ready):
        block = np.empty(self.frames, dtype=np.float32)
        try:
            with ExitStack() as stack:
                source = stack.enter_context(self.audio.capture(input_device, self.push_input))
                for device in dict.fromkeys((output_device, monitor_device)):
                    if device is None:
                        continue
                    sink = SentenceOutput(self.cancelled, self.stop)
                    playback = stack.enter_context(self.audio.playback(device, sink.fill))
                    self.outputs.append((playback, sink))
                stack.callback(self._shutdown_outputs)
                if self.cancelled.is_set():
                    return
                if not self.outputs:
                    raise ValueError("请选择有效的音频输出设备")
                try:
                    ready()
                    self._report_status()
                    worker = Thread(target=self._convert_loop, name="sentence-convert", daemon=True)
                    worker.start()
                    self.worker = worker
                    last_update = perf_counter()
                    last_block = last_update
                    while not self.cancelled.is_set():
                        if not source.active or any(not stream.active for stream, _ in self.outputs):
                            raise RuntimeError("音频设备已断开，请重新选择设备")
                        if self.input.read_into(block, exact=True):
                            last_block = perf_counter()
                            sentences = self.segmenter.push(block)
                            if sentences:
                                frame_end_at = last_block - self.input.available / RATE
                                for sentence in sentences:
                                    self._enqueue(sentence, frame_end_at)
                            self.blocks += 1
                            input_level = float(np.max(np.abs(block)))
                            self.emit("levels", {"input": input_level, "output": self.outputs[0][1].level})
                        elif perf_counter() - last_block > 3:
                            raise RuntimeError("采集设备未继续送出样本，请检查麦克风")
                        else:
                            self.cancelled.wait(0.005)
                        if self.failure is not None:
                            raise self.failure
                        self._finish_playback()
                        self._start_playback()
                        self._report_status()
                        if perf_counter() - last_update >= 1:
                            self.emit("stats", self.stats())
                            last_update = perf_counter()
                finally:
                    self._request_stop()
        finally:
            if self.worker is not None:
                self.worker.join()
            self.emit("stats", self.stats())
