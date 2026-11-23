"""Measure paced source audio through the live session and local VB-CABLE."""

import argparse
from collections import deque
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from threading import Event, Timer
from time import monotonic, perf_counter, process_time, sleep
from types import SimpleNamespace

import numpy as np
from scipy.signal import correlate
import sounddevice as sd
import soundfile as sf

from verify_voxsolo_live import RATE, working_set

from voxsolo.backend.audio.fixture import FixtureAudio
from voxsolo.backend.audio.wasapi import WasapiAudio
from voxsolo.backend.engines.meanvc2 import MeanVcEngine, MeanVcPaths
from voxsolo.backend.session.buffer import PcmBuffer
from voxsolo.backend.session.live import LiveSession


ROOT = Path(__file__).resolve().parents[1]
ENCODER_SETTINGS = ("bn_window", "bn_stride", "required_cache_size", "asr_offset_init", "asr_offset_step")
P50_LIMIT_MS = 480
P95_LIMIT_MS = 500
WINDOW = RATE // 5
SEARCH_BEFORE = RATE // 10
SEARCH_AFTER = RATE * 2
MAX_WINDOWS = 180


class ExperimentalEncoderPaths(MeanVcPaths):
    """Keep 120+40 synthesis weights and use the separate 80 ms content encoder."""

    def load_runtime(self):
        runtime = super().load_runtime()
        settings = {key: runtime.MODEL_PATHS["40ms"][key] for key in ENCODER_SETTINGS}
        model_paths = {**runtime.MODEL_PATHS, "120ms": {**runtime.MODEL_PATHS["120ms"], **settings}}
        return SimpleNamespace(**{**vars(runtime), "MODEL_PATHS": model_paths})


def distribution(values):
    if not values:
        return None
    return {name: round(float(np.percentile(values, p)), 2)
            for name, p in (("p50", 50), ("p95", 95), ("max", 100))}


class SampleWindows:
    """Keep only planned PCM slices while tracking the complete sample timeline."""

    def __init__(self, positions, length):
        self.positions = positions
        self.length = length
        self.data = np.empty((len(positions), length), dtype=np.float32)
        self.next_window = 0
        self.used = 0

    def append(self, samples, offset=0):
        end = self.used + len(samples)
        for index in range(self.next_window, len(self.positions)):
            position = self.positions[index] + offset
            if position >= end:
                break
            first = max(position, self.used)
            last = min(position + self.length, end)
            if last > first:
                target = self.data[index]
                target[first - position:last - position] = samples[first - self.used:last - self.used]
            if last == position + self.length:
                self.next_window = index + 1
        self.used = end


class CableRecording:
    def __init__(self, seconds, *, windows=None, input_clock=None):
        self.data = np.empty(RATE * seconds, dtype=np.float32) if windows is None else None
        self.windows = windows
        self.input_clock = input_clock
        self.window_offset = None
        self.used = self.overflow = 0
        self.start = None
        self.callback_frames = set()
        self.tail_peaks = deque()

    def read(self, samples, frames, timing, status):
        if self.start is None:
            self.start = monotonic() + timing.inputBufferAdcTime - timing.currentTime
        self.callback_frames.add(frames)
        self.overflow += int(status.input_overflow)
        pcm = samples[:, 0]
        if self.windows is None:
            size = min(frames, self.data.size - self.used)
            if size > 0:
                self.data[self.used:self.used + size] = pcm[:size]
        else:
            if self.window_offset is None:
                nominal_start = self.input_clock()
                if nominal_start is not None:
                    self.window_offset = round((nominal_start - self.start) * RATE) - SEARCH_BEFORE
            if self.window_offset is None:
                self.windows.used += frames
            else:
                self.windows.append(pcm, self.window_offset)
        self.used += frames
        self.tail_peaks.append((self.used, float(np.max(np.abs(pcm)))))
        while self.tail_peaks[0][0] <= self.used - WINDOW:
            self.tail_peaks.popleft()

    def stream(self, device):
        return sd.InputStream(device=device, samplerate=RATE, channels=1, dtype="float32", latency="low",
                              callback=self.read)


class MeasuredFixture(FixtureAudio):
    def __init__(self, physical, path, stop, engine, initial_hold_ms):
        super().__init__(physical, path)
        self.first_input = None
        self.stop = stop
        self.engine = engine
        self.initial_hold_s = initial_hold_ms / 1000
        self.playback_latency = None
        self.playback_frames = set()
        self.first_output = None
        self.underruns = []

    @contextmanager
    def capture(self, device, consume):
        def push(pcm, overflow):
            if self.stop.is_set():
                return
            if self.first_input is None:
                self.first_input = monotonic()
            consume(pcm, overflow)

        with super().capture(device, push) as stream:
            yield stream

    @contextmanager
    def playback(self, device, produce):
        sink = produce.__self__

        def render(pcm, underrun):
            now = monotonic()
            self.playback_frames.add(len(pcm))
            first_generated = self.engine.first
            if self.initial_hold_s and (first_generated is None or now - first_generated < self.initial_hold_s):
                pcm.fill(0)
                return
            previous = sink.underrun
            produce(pcm, underrun)
            if self.first_output is None and sink.first_output.is_set():
                self.first_output = now
            if sink.underrun > previous:
                self.underruns.append({"from_first_generated_ms": round((now - first_generated) * 1000, 2),
                                       "frames": sink.underrun - previous})

        with super().playback(device, render) as stream:
            self.playback_latency = float(stream.latency)
            yield stream


class Bypass:
    variable_output = True
    output_capacity_ms = 400

    @staticmethod
    def process(block):
        return block.copy()

    @staticmethod
    def memory_stats():
        return {"cuda_peak_bytes": 0}


class MeasuredEngine:
    def __init__(self, engine, prime, windows, keep_pcm):
        self.engine = engine
        self.output_prime_ms = prime
        self.windows = windows
        self.keep_pcm = keep_pcm
        self.frames = []
        self.frame_counts = set()
        self.compute_ms = []
        self.producing_ms = []
        self.produced_at = []
        self.input_frames = 0
        self.input_frames_at_output = []
        self.first = None

    def __getattr__(self, name):
        return getattr(self.engine, name)

    def process(self, block):
        self.input_frames += len(block)
        start = perf_counter()
        pcm = self.engine.process(block)
        now = perf_counter()
        self.compute_ms.append((now - start) * 1000)
        if len(pcm):
            if self.first is None:
                self.first = now
            self.windows.append(pcm)
            self.frame_counts.add(len(pcm))
            if self.keep_pcm:
                self.frames.append(pcm.copy())
            self.producing_ms.append(self.compute_ms[-1])
            self.produced_at.append(now)
            self.input_frames_at_output.append(self.input_frames)
        return pcm


def align_recording(generated, recorded, nominal_start):
    points = []
    eligible = []
    count = min(generated.next_window, recorded.windows.next_window)
    for index in range(count):
        position = generated.positions[index]
        expected = generated.data[index]
        if np.std(expected) < 0.005:
            continue
        eligible.append(position / RATE)
        search = recorded.windows.data[index]
        offset = int(np.argmax(correlate(search, expected, mode="valid", method="fft")))
        aligned = search[offset:offset + WINDOW]
        score = float(np.corrcoef(aligned, expected)[0, 1])
        if score >= 0.85:
            delay_ms = 1000 * (recorded.start + (recorded.window_offset + offset) / RATE - nominal_start)
            expected_rms = float(np.sqrt(np.mean(expected ** 2)))
            gain = float(np.sqrt(np.mean(aligned ** 2))) / expected_rms
            residual = float(np.sqrt(np.mean((aligned / gain - expected) ** 2))) / expected_rms
            points.append({"position_s": position / RATE, "delay_ms": round(delay_ms, 2),
                           "correlation": round(score, 4), "cable_gain_db": round(20 * np.log10(gain), 4),
                           "gain_matched_residual_percent": round(100 * residual, 4)})
    return points, eligible, count


def run_case(audio, devices, source, engine, block, prime, seconds, input_capacity_ms=None, pcm_path=None,
             initial_hold_ms=0):
    stop = Event()
    playback = devices["cable"]
    record = devices["virtual_microphone"]["id"]
    spacing = max(0.5, seconds / MAX_WINDOWS)
    positions = [round(position * RATE) for position in np.arange(0.5, seconds - 1.5, spacing)]
    generated = SampleWindows(positions, WINDOW)
    measured = MeasuredEngine(engine, prime, generated, pcm_path is not None)
    fixture = MeasuredFixture(audio, source, stop, measured, initial_hold_ms)
    capture_windows = SampleWindows(positions, SEARCH_BEFORE + SEARCH_AFTER + WINDOW)
    capture = CableRecording(seconds + 4, windows=capture_windows, input_clock=lambda: fixture.first_input)
    stats = []
    stages = []
    cpu = []
    ready_time = before_time = before_cpu = None

    def emit(kind, data):
        nonlocal before_time, before_cpu
        if kind == "stats":
            now = perf_counter()
            used = process_time()
            if before_time is not None and now - before_time > 0.6:
                cpu.append(100 * (used - before_cpu) / (now - before_time))
            before_time, before_cpu = now, used
            stats.append((now - ready_time if ready_time is not None else 0, data))
        elif kind == "stage":
            stages.append(data)

    timeout = Timer(seconds, stop.set)

    def ready():
        nonlocal ready_time
        ready_time = perf_counter()
        timeout.start()

    session = LiveSession(fixture, measured, block, stop, emit)
    if input_capacity_ms is not None:
        session.input = PcmBuffer(RATE * input_capacity_ms // 1000)
    try:
        with capture.stream(record) as recording:
            reported_capture_latency = float(recording.latency)
            sleep(0.15)
            session.run(0, playback, None, ready)
            sleep(0.5)
    finally:
        timeout.cancel()

    end = stats[-1][1]
    if measured.first is None or fixture.first_input is None:
        raise RuntimeError("No audio was generated during the benchmark")
    value = {
        "source": source.name, "source_seconds": round(len(fixture.samples) / RATE, 2),
        "block_ms": block, "prime_ms": prime, "seconds": seconds,
        "initial_hold_ms": initial_hold_ms,
        "input_capacity_ms": input_capacity_ms if input_capacity_ms is not None else 3 * block,
        "processing_ms": distribution(measured.compute_ms), "producing_ms": distribution(measured.producing_ms),
        "production_gap_ms": distribution((1000 * np.diff(measured.produced_at)).tolist()),
        "produced_frame_counts": sorted(measured.frame_counts),
        "first_output_input_frame_counts": measured.input_frames_at_output[:8],
        "first_generated_ms_from_first_input": round(1000 * (measured.first - fixture.first_input), 2),
        "first_rendered_ms_from_first_generated": (round(1000 * (fixture.first_output - measured.first), 2)
                                                    if fixture.first_output is not None else None),
        "underrun_events": fixture.underruns,
        "first_written_ms_from_session_ready": stages[0]["elapsed_ms"] if stages else None,
        "playback_callback_frames": sorted(fixture.playback_frames), "capture_callback_frames": sorted(capture.callback_frames),
        "playback_reported_latency_ms": round(1000 * fixture.playback_latency, 2),
        "capture_reported_latency_ms": round(1000 * reported_capture_latency, 2),
        "capture_overflows": capture.overflow, "stats": end,
        "input_dropped_frames": session.input.dropped,
        "output_dropped_frames": sum(sink.buffer.dropped for _, sink in session.outputs),
        "silent_after_stop": bool(capture.used >= WINDOW and max((peak for _, peak in capture.tail_peaks), default=1) < 0.001),
        "cpu_percent_one_logical_core": distribution(cpu), "memory": working_set(os.getpid()),
        "ready_after_first_input_ms": round(1000 * (ready_time - fixture.first_input), 2),
    }
    if pcm_path is not None:
        sf.write(pcm_path, np.concatenate(measured.frames), RATE)
        value["generated_pcm"] = str(pcm_path)
    points, eligible, completed = align_recording(generated, capture, fixture.first_input)
    offsets = [point["delay_ms"] for point in points]
    segments = []
    for start in range(0, seconds, 60):
        finish = min(seconds, start + 60)
        segment_timing = [point["delay_ms"] for point in points if start <= point["position_s"] < finish]
        segment_stats = [item for elapsed, item in stats if start <= elapsed < finish]
        segments.append({"from_s": start, "to_s": finish, "matched_windows": len(segment_timing),
                         "timing_ms": distribution(segment_timing),
                         "input_queue_ms": distribution([item["input_queue_frames"] / (RATE / 1000) for item in segment_stats]),
                         "output_queue_ms": distribution([item["output_queue_frames"] / (RATE / 1000) for item in segment_stats])})
    value.update(correlated_windows=points, matched_timing_ms=distribution(offsets),
                 cable_gain_db=distribution([point["cable_gain_db"] for point in points]),
                 gain_matched_residual_percent=distribution([point["gain_matched_residual_percent"] for point in points]),
                 window_coverage={"planned": len(positions), "completed": completed, "non_silent": len(eligible),
                                  "matched": len(points), "spacing_seconds": spacing,
                                  "retained_pcm_bytes": generated.data.nbytes + capture_windows.data.nbytes},
                 minute_segments=segments,
                 input_timeline_intact=value["input_dropped_frames"] == 0)
    coverage = (len(points) >= 5 and len(points) * 2 >= len(eligible)
                and all(part["matched_windows"] for part in segments if part["to_s"] - part["from_s"] >= 20))
    value["clean"] = (coverage and value["silent_after_stop"]
                      and not any(end[name] for name in ("dropped_frames", "underrun_frames", "input_overflows",
                                                        "output_underflows")) and not capture.overflow)
    value["latency_pass"] = bool(value["clean"] and value["matched_timing_ms"]["p50"] <= P50_LIMIT_MS
                                 and value["matched_timing_ms"]["p95"] <= P95_LIMIT_MS)
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / ".work/realtime-path-p0.json")
    parser.add_argument("--seconds", type=int, default=12)
    parser.add_argument("--long-seconds", type=int, default=45)
    parser.add_argument("--source", choices=("source-22", "source-48"), default="source-22")
    parser.add_argument("--small-dispatch", action="store_true",
                        help="Compare 20 and 10 ms dispatch with a 120 ms input queue")
    parser.add_argument("--encoder-80-ms", action="store_true",
                        help="Probe the 80 ms content encoder with unmodified 120+40 weights")
    parser.add_argument("--startup-hold", type=int, nargs="*", metavar="MS",
                        help="Compare initial playback waits, optionally testing only specified delays")
    args = parser.parse_args()
    audio = WasapiAudio()
    devices = audio.devices()
    if devices["cable"] is None:
        raise ValueError("VB-CABLE is unavailable")
    mic = devices["virtual_microphone"]["id"]
    idle = CableRecording(2)
    with idle.stream(mic):
        sleep(0.6)
    peak = float(np.max(np.abs(idle.data[:idle.used])))
    if peak > 0.005:
        raise RuntimeError(f"VB-CABLE is carrying another signal (peak {peak:.5f}); skipped benchmark")

    report = {"timestamp": datetime.now().astimezone().isoformat(), "devices": devices, "idle_peak": peak,
              "latency_limit_ms": {"p50": P50_LIMIT_MS, "p95": P95_LIMIT_MS},
              "cable_only": [], "runs": [], "timing_method": "Correlate generated signal with ADC-timestamped"
              " VB-CABLE capture, relative to the first software input submission and sample indices."
              " When input samples drop, input timing is only indicative. WAV duration is not subtracted."
              " No physical microphone or game/network path. CPU percent is relative to one logical core."}
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def write():
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    for _ in range(3):
        report["cable_only"].append(audio.test_virtual_microphone(Event()))
    print(json.dumps({"cable_only": report["cable_only"]}), flush=True)
    write()

    assets = ROOT / ".work/meanvc2-probe"
    source = assets / f"inputs/{args.source}.wav"
    paths_type = ExperimentalEncoderPaths if args.encoder_80_ms else MeanVcPaths
    engine = MeanVcEngine(paths_type.for_app(ROOT, model="120ms"), assets / "embeddings/SSB0009-15s.npy", device="cpu")
    label = "meanvc2-120+40-cpu"
    if args.encoder_80_ms:
        label += "-experimental-80ms-encoder"

    def run(label, implementation, block, prime, seconds, fixture, input_capacity_ms=None, initial_hold_ms=0):
        pcm_path = None
        if implementation is engine:
            engine.torch.manual_seed(42)
            engine.reset()
            if args.encoder_80_ms and seconds <= 60:
                pcm_path = args.output.with_suffix(f".{block}-{prime}-{initial_hold_ms}-{seconds}s.wav")
        result = run_case(audio, devices, fixture, implementation, block, prime, seconds, input_capacity_ms, pcm_path,
                          initial_hold_ms)
        report["runs"].append({"label": label, **result})
        write()
        print(json.dumps({"label": label, **{key: value for key, value in result.items()
                                           if key not in ("correlated_windows", "minute_segments")}}, ensure_ascii=False), flush=True)
        return result

    run("bypass", Bypass(), 40, 50, min(args.seconds, 12), source)
    if not engine.warmup(Event()):
        raise RuntimeError("CPU engine warmup cancelled")
    try:
        if args.startup_hold is not None:
            if args.startup_hold:
                cases = [(20, 50, hold) for hold in args.startup_hold]
            else:
                cases = [(20, 120, 0), (20, 150, 0), (20, 50, 70), (20, 50, 80), (20, 50, 90)]
            input_capacity_ms = 120
        elif args.encoder_80_ms:
            cases = ((40, 50, 0), (20, 50, 0), (20, 100, 0), (10, 50, 0))
            input_capacity_ms = 120
        elif args.small_dispatch:
            cases = ((block, prime, 0) for block in (20, 10) for prime in (50, 100, 150))
            input_capacity_ms = 120
        else:
            cases = ((120, 50, 0), (40, 50, 0), (40, 100, 0), (40, 150, 0))
            input_capacity_ms = None
        for block, prime, hold in cases:
            run(label, engine, block, prime, args.seconds, source, input_capacity_ms, hold)
        candidates = [row for row in report["runs"] if row["label"] == label and row["latency_pass"]]
        if candidates and args.long_seconds:
            best = min(candidates, key=lambda row: row["matched_timing_ms"]["p95"])
            run(f"{label}-followup", engine, best["block_ms"], best["prime_ms"], args.long_seconds,
                assets / "inputs/source-48.wav", input_capacity_ms, best["initial_hold_ms"])
    finally:
        engine.restore_threads()


if __name__ == "__main__":
    main()
