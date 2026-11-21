"""Exercise the packaged worker and VB-CABLE with a paced public WAV fixture."""

import argparse
from contextlib import contextmanager
import json
from multiprocessing.connection import Client
import os
from pathlib import Path
import secrets
import subprocess
import sys
from time import monotonic, sleep
import uuid

import numpy as np
import sounddevice as sd
import soundfile as sf
from scipy.signal import correlate, firwin

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from voxsolo.shared.protocol import receive_message, send_message

RATE = 48000
SAMPLE = ROOT / ".work" / "phase1" / "samples" / "5703-47212-0000.wav"
SOUND_WINDOW_MS = 10
SOUND_WINDOWS = 3
SOUND_RMS_THRESHOLD = 0.005


def first_sustained_sound(samples):
    """Find speech energy, excluding isolated WASAPI stream-opening clicks."""
    frames = RATE * SOUND_WINDOW_MS // 1000
    usable = len(samples) // frames * frames
    if usable < frames * SOUND_WINDOWS:
        raise RuntimeError("Capture is too short to detect sustained audio")
    windows = samples[:usable].reshape(-1, frames)
    rms = np.sqrt(np.mean(np.square(windows, dtype=np.float64), axis=1))
    counts = np.convolve((rms >= SOUND_RMS_THRESHOLD).astype(np.int8),
                         np.ones(SOUND_WINDOWS, dtype=np.int8), mode="valid")
    candidates = np.flatnonzero(counts == SOUND_WINDOWS)
    if not len(candidates):
        raise RuntimeError("No sustained converted audio captured")
    return int(candidates[0]) * frames


class CableCapture:
    def __init__(self, device, seconds):
        self.data = np.zeros(RATE * seconds, dtype=np.float32)
        self.used = 0
        self.overflows = 0
        self.started_at = None
        self.stream = sd.InputStream(device=device, samplerate=RATE, channels=1,
                                     dtype="float32", callback=self.capture)

    def capture(self, samples, frames, timing, status):
        if self.started_at is None:
            self.started_at = monotonic() + timing.inputBufferAdcTime - timing.currentTime
        self.overflows += int(status.input_overflow)
        count = min(frames, len(self.data) - self.used)
        self.data[self.used:self.used + count] = samples[:count, 0]
        self.used += count


def cable_probe(output, capture):
    buffer = np.zeros(RATE // 2, dtype=np.float32)
    noise = np.random.default_rng(42).standard_normal(RATE // 10)
    marker = np.convolve(noise, firwin(65, 3500, fs=RATE), mode="same").astype(np.float32)
    marker *= 0.03 / np.max(np.abs(marker))
    # Give a newly opened WASAPI output a silent lead-in so its initial driver
    # scheduling does not truncate the measurement marker. The known lead-in
    # is included in the DAC timestamp and is not counted as cable latency.
    marker_start = RATE // 10
    buffer[marker_start:marker_start + len(marker)] = marker
    cursor = 0
    sent = received = None

    def play(data, frames, timing, status):
        nonlocal cursor, sent
        data.fill(0)
        if sent is None:
            sent = monotonic() + timing.outputBufferDacTime - timing.currentTime + marker_start / RATE
        count = min(frames, len(buffer) - cursor)
        data[:count, :] = buffer[cursor:cursor + count, None]
        cursor += count

    recorded = CableCapture(capture, 2)

    def read(data, frames, timing, status):
        nonlocal received
        if received is None:
            received = monotonic() + timing.inputBufferAdcTime - timing.currentTime
        recorded.capture(data, frames, timing, status)

    with sd.InputStream(device=capture, samplerate=RATE, channels=1, dtype="float32", callback=read):
        sleep(0.2)
        with sd.OutputStream(device=output, samplerate=RATE, channels=2, dtype="float32", callback=play):
            sleep(0.7)
        sleep(0.1)
    samples = recorded.data[:recorded.used]
    offset = int(np.argmax(correlate(samples, marker, mode="valid", method="fft")))
    score = float(np.corrcoef(samples[offset:offset + len(marker)], marker)[0, 1])
    if score < 0.8 or sent is None or received is None or recorded.overflows:
        raise RuntimeError(f"VB-CABLE probe failed: correlation {score:.3f}")
    return {"correlation": round(score, 4), "latency_ms": round((received + offset / RATE - sent) * 1000, 2),
            "marker_lead_in_ms": marker_start / RATE * 1000, "capture_overflows": recorded.overflows,
            "scope": "Virtual cable only, WASAPI ADC/DAC estimates mapped to the host clock"}


def get_cable_capture():
    host = next(h for h in sd.query_hostapis() if "WASAPI" in h["name"])
    return next(i for i in host["devices"] if sd.query_devices(i)["name"].startswith("CABLE Output ("))


@contextmanager
def worker_connection(bundle, executable, sample=SAMPLE):
    pipe = rf"\\.\pipe\voxsolo-{uuid.uuid4().hex}"
    token = secrets.token_bytes(32)
    if executable:
        program = [str(bundle / "worker" / "VoxSoloWorker.exe")]
    else:
        program = [sys.executable, "-B", "-m", "voxsolo.backend.main"]
    env = dict(os.environ, VOXSOLO_PIPE_KEY=token.hex(), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
               HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="")
    env.pop("PYTHONPATH", None)
    if not executable:
        env["PYTHONPATH"] = str(ROOT / "src")
    process = subprocess.Popen(program + ["--root", str(bundle), "--pipe", pipe, "--test-input", str(sample)],
                               cwd=ROOT / ".work", env=env)
    connection = None
    try:
        deadline = monotonic() + 40
        while monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"Worker exited with {process.returncode}")
            try:
                connection = Client(pipe, family="AF_PIPE", authkey=token)
                break
            except OSError:
                sleep(0.1)
        if connection is None:
            raise TimeoutError("Worker did not open its control pipe")
        yield connection, process
    finally:
        if connection:
            connection.close()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=5)


def until(connection, predicate, timeout, update):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if not connection.poll(min(0.2, max(0, deadline - monotonic()))):
            continue
        event = receive_message(connection)
        update(event)
        if predicate(event):
            return event
    raise TimeoutError("Worker response timed out")


def working_set(pid):
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("page_faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("peak", "current", "quota_paged_peak", "quota_paged",
                                                "quota_nonpaged_peak", "quota_nonpaged", "pagefile", "peak_pagefile")]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x410, False, pid)
    if not handle:
        return None
    try:
        memory = ctypes.WinDLL("psapi").GetProcessMemoryInfo
        memory.argtypes = (wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD)
        counters = Counters()
        counters.size = ctypes.sizeof(counters)
        if memory(handle, ctypes.byref(counters), counters.size):
            return {"working_set_bytes": counters.current, "peak_working_set_bytes": counters.peak}
        return None
    finally:
        kernel.CloseHandle(handle)


def exercise(bundle, executable, lengths, seconds, output, sample=SAMPLE):
    output.mkdir(parents=True, exist_ok=True)

    def ignore(message):
        pass

    def expect_ok(connection, identifier, operation, args=None):
        send_message(connection, {"id": identifier, "op": operation, "args": args or {}})
        response = until(connection, lambda event: event.get("id") == identifier, 15, ignore)
        if not response.get("ok"):
            raise RuntimeError(response["error"])
        return response.get("result", {})

    def has_state(message, state):
        return message.get("event") == "status" and message["data"]["state"] == state

    with worker_connection(bundle, executable, sample) as (connection, process):
        identity = expect_ok(connection, 3, "hello")
        # Windows venv launchers can remain as a tiny forwarding process while
        # the real Python worker runs in a child. Measure the connected worker,
        # whose PID comes from its diagnostics, rather than the launcher PID.
        worker_diagnostics = expect_ok(connection, 4, "diagnostics")
        worker_pid = worker_diagnostics["worker_pid"]
        devices = expect_ok(connection, 1, "list_devices")
        capture_device = get_cable_capture()
        cable = devices["cable"]
        if cable is None:
            raise RuntimeError("CABLE Input not found")
        results = {"identity": identity, "cable_probe": cable_probe(cable, capture_device),
                   "worker_pid": worker_pid, "launcher_pid": process.pid,
                   "first_sound_definition": {"rms_threshold": SOUND_RMS_THRESHOLD,
                                              "window_ms": SOUND_WINDOW_MS,
                                              "consecutive_windows": SOUND_WINDOWS},
                   "runs": [], "executable": executable}
        send_message(connection, {"id": 2, "op": "start", "args": {"mode": "invalid", "output": cable}})
        fault = until(connection, lambda message: has_state(message, "error"), 10, ignore)
        results["invalid_start_rejected"] = fault["data"]["state"] == "error"
        for number, block in enumerate(lengths):
            stats = []

            def update(message):
                if message.get("event") == "error":
                    raise RuntimeError(message["data"]["message"])
                if message.get("event") == "stats":
                    stats.append(message["data"])

            capture = CableCapture(capture_device, seconds + 170)
            with capture.stream:
                started = monotonic()
                send_message(connection, {"id": 100 + number, "op": "start", "args": {
                    "mode": "cable", "input": devices["inputs"][0]["id"], "output": cable,
                    "monitor": None, "block_ms": block, "pitch": 0}})
                until(connection, lambda message: has_state(message, "running"), 150, update)
                startup = monotonic() - started
                until(connection, lambda message: (message.get("event") == "stats" and
                      message["data"]["blocks"] >= (seconds * 1000 + block - 1) // block), seconds + 15, update)
                memory = working_set(worker_pid)
                send_message(connection, {"id": 200 + number, "op": "stop", "args": {}})
                until(connection, lambda message: has_state(message, "idle"), 10, update)
                sleep(0.6)
            signal = capture.data[:capture.used]
            audible = np.flatnonzero(np.abs(signal) >= 0.01)
            if not len(audible) or capture.started_at is None:
                raise RuntimeError(f"No converted audio captured in the {block} ms run")
            sound_frame = first_sustained_sound(signal)
            first_sound = capture.started_at + sound_frame / RATE - started
            first_peak = capture.started_at + audible[0] / RATE - started
            analysis = signal[sound_frame:capture.used - int(0.7 * RATE)]
            if not len(analysis) or not np.isfinite(analysis).all() or np.max(np.abs(analysis)) < 0.01:
                raise RuntimeError(f"No converted audio captured in the {block} ms run")
            sf.write(output / f"cable-{block}ms.wav", signal, RATE, subtype="PCM_16")
            final = stats[-1]
            queues = [item["output_queue_frames"] for item in stats]
            quarter = max(1, len(queues) // 4)
            queue_growth = float(np.median(queues[-quarter:]) - np.median(queues[:quarter]))
            quiet_after_stop = float(np.max(np.abs(signal[-RATE // 4:]))) < 0.001
            dropouts = sum(final[key] for key in ("underrun_frames", "dropped_frames", "input_overflows", "output_underflows"))
            passed = (dropouts == 0 and capture.overflows == 0 and quiet_after_stop and
                      final["processing_p95_ms"] < block * 0.8 and queue_growth < RATE * block / 1000)
            row = {**final, "passed": passed, "startup_seconds": round(startup, 2), "worker_memory": memory,
                   "first_sound_seconds": round(float(first_sound), 2),
                   "first_peak_seconds": round(float(first_peak), 2),
                   "ready_to_first_sound_ms": round(float((first_sound - startup) * 1000), 2),
                   "first_sound_scope": "Start command to first three consecutive 10 ms windows with RMS >=0.005 at VB-CABLE capture; no real microphone/VRChat latency",
                   "session_order": number + 1, "worker_pid": worker_pid,
                   "seconds_requested": seconds, "capture_overflows": capture.overflows,
                   "capture_rms": round(float(np.sqrt(np.mean(analysis**2))), 5),
                   "output_queue_growth_frames": queue_growth, "silent_after_stop": quiet_after_stop}
            print(json.dumps(row, ensure_ascii=False), flush=True)
            results["runs"].append(row)
            (output / "live-report.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        expect_ok(connection, 999, "shutdown")
    passing = [row["block_ms"] for row in results["runs"] if row["passed"]]
    results["recommended_block_ms"] = min(passing) if passing else None
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=ROOT / "dist" / "VoxSoloCYF")
    parser.add_argument("--source", action="store_true")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--lengths", type=int, nargs="+", default=[250, 200, 160])
    parser.add_argument("--fixture", type=Path, default=SAMPLE)
    args = parser.parse_args()
    bundle = ROOT if args.source else args.bundle.resolve()
    output = bundle / "data" / "reports"
    output.mkdir(parents=True, exist_ok=True)
    sample = args.fixture.resolve()
    if not sample.is_file():
        parser.error(f"Speech fixture is missing: {sample}")
    results = exercise(bundle, not args.source, args.lengths, args.seconds, output, sample)
    (output / "live-report.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Recommended block size: {results['recommended_block_ms']} ms", flush=True)
    return 0 if results["recommended_block_ms"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
