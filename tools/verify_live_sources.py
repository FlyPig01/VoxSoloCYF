"""Measure in-place raw and RVC switching through one open WASAPI receiver."""

import argparse
from itertools import count
import json
import os
from pathlib import Path
import signal
from time import monotonic, sleep

import numpy as np
from scipy.signal import correlate, resample_poly
import soundfile as sf

from verify_voxsolo_live import (
    ROOT, RATE, CableCapture, get_cable_capture, send_message, until, worker_connection,
)
from voxsolo.backend.audio.windows_endpoints import default_capture_endpoints


def analyze(samples, fixture):
    """Compare voiced capture windows with every possible offset in the looped fixture."""
    window = RATE // 8
    reference = np.concatenate((fixture, fixture[:window])).astype(np.float64)
    energy = np.r_[0.0, np.cumsum(reference ** 2)]
    energy = energy[window:] - energy[:-window]
    matches = []
    for offset in range(0, len(samples) - window, window):
        chunk = samples[offset:offset + window].astype(np.float64)
        chunk_energy = np.dot(chunk, chunk)
        if chunk_energy < window * 0.007 ** 2:
            continue
        norm = np.sqrt(np.maximum(energy * chunk_energy, 1e-12))
        matches.append(float(np.max(correlate(reference, chunk, mode="valid", method="fft") / norm)))
    if not matches:
        raise RuntimeError("No audible fixture speech in the selected receiver window")
    return {"audible_windows": len(matches), "median_raw_correlation": round(float(np.median(matches)), 4),
            "matching_raw_windows": int(np.count_nonzero(np.array(matches) > 0.9))}


class WorkerChecks:
    def __init__(self, connection, capture):
        self.connection = connection
        self.capture = capture
        self.identifiers = count(1)
        self.routes = []

    def observe(self, message):
        if message.get("event") == "error":
            raise RuntimeError(message["data"]["message"])
        if message.get("event") == "route":
            self.routes.append((message["data"], monotonic(), self.capture.used))

    def command(self, operation, args=None):
        identifier = next(self.identifiers)
        send_message(self.connection, {"id": identifier, "op": operation, "args": args or {}})
        response = until(self.connection, lambda message: message.get("id") == identifier, 12, self.observe)
        if not response["ok"]:
            raise RuntimeError(response["error"])
        return response.get("result", {})

    def route(self, operation, source, phase, args=None, timeout=120):
        index = len(self.routes)
        requested_at, requested_frame = monotonic(), self.capture.used
        self.command(operation, args)

        def match():
            return next((event for event in self.routes[index:] if event[0] == {"source": source, "phase": phase}),
                        None)

        if match() is None:
            until(self.connection, lambda _: match() is not None, timeout, self.observe)
        _, active_at, active_frame = match()
        return {"command_to_route_ms": round((active_at - requested_at) * 1000, 2),
                "request_frame": requested_frame, "route_frame": active_frame}


def peak_after(capture, start, duration=1):
    sleep(duration)
    ending = capture.used
    tail = capture.data[max(start, ending - RATE // 3):ending]
    if len(tail) < RATE // 5:
        raise RuntimeError("Receiver stopped before the release check completed")
    value = float(np.max(np.abs(tail)))
    if value > 0.0005:
        raise RuntimeError(f"Receiver did not become silent, peak {value:.5f}")
    return round(value, 7)


def default_capture_ids():
    return {role: device["endpoint_id"] if device else None
            for role, device in default_capture_endpoints().items()}


def check(bundle, executable, path):
    samples, input_rate = sf.read(path, dtype="float32", always_2d=True)
    fixture = resample_poly(samples.mean(axis=1), RATE, input_rate)
    if len(fixture) < RATE:
        raise ValueError("Use a public speech fixture of at least one second")
    capture = CableCapture(get_cable_capture(), 220)
    report = {"scope": "Synthetic input fixture and one continuously open CABLE Output capture"}
    default_capture_before = default_capture_ids()
    with capture.stream:
        with worker_connection(bundle, executable, path) as (connection, process):
            worker = WorkerChecks(connection, capture)
            identity = worker.command("hello")
            if not identity.get("capabilities", {}).get("live_sources"):
                raise RuntimeError("This worker does not support in-place source switching")
            report["build_id"] = identity["build_id"]
            devices = worker.command("list_devices")
            preferred = next((device for device in devices["inputs"] if "AULA" in device["name"]), None)
            microphone = preferred or devices["inputs"][0]
            args = {"input": microphone["id"], "output": devices["cable"], "mode": "cable",
                    "source": "raw", "block_ms": 160, "pitch": 5, "monitor": None}
            report["endpoint"] = devices["virtual_microphone"]["name"]
            raw = worker.route("start", "raw", "active", args)
            assert default_capture_ids() == default_capture_before, "Raw mode changed a Windows default input"
            sleep(4)
            raw.update(analyze(capture.data[raw["route_frame"] + RATE // 4:capture.used], fixture))
            raw["effective_voice_settings"] = worker.command("diagnostics")["effective_voice_settings"]
            converted = worker.route("switch_source", "converted", "active", {"source": "converted"})
            assert default_capture_ids() == default_capture_before, "Converted mode changed a Windows default input"
            warm = capture.data[converted["request_frame"] + RATE // 2:converted["route_frame"]]
            if len(warm) >= RATE // 5:
                converted["warmup_peak"] = round(float(np.max(np.abs(warm))), 7)
                if converted["warmup_peak"] > 0.0005:
                    raise RuntimeError("Audio leaked to the receiver during RVC warmup")
            sleep(5)
            converted.update(analyze(capture.data[converted["route_frame"] + RATE // 4:capture.used], fixture))
            converted["effective_voice_settings"] = worker.command("diagnostics")["effective_voice_settings"]
            raw_restored = worker.route("switch_source", "raw", "active", {"source": "raw"})
            sleep(4)
            raw_restored.update(analyze(capture.data[raw_restored["route_frame"] + RATE // 4:capture.used], fixture))
            raw_restored["effective_voice_settings"] = worker.command("diagnostics")["effective_voice_settings"]
            for item in (raw, raw_restored):
                if item["median_raw_correlation"] < 0.9 or item["effective_voice_settings"] is not None:
                    raise RuntimeError("Raw route lost fixture fidelity or retained its active RVC engine")
            if converted["matching_raw_windows"] or not converted["effective_voice_settings"]:
                raise RuntimeError("Receiver still captured raw speech during converted output")
            report.update(raw=raw, converted=converted, raw_restored=raw_restored)
            stopped = worker.route("stop", "stopped", "stopped")
            stopped["receiver_peak_after_stop"] = peak_after(capture, stopped["route_frame"])
            report["stop"] = stopped
            worker.route("start", "raw", "active", args)
            worker.command("shutdown")
            process.wait(timeout=15)
            report["receiver_peak_after_worker_exit"] = peak_after(capture, capture.used)

        with worker_connection(bundle, executable, path) as (connection, process):
            worker = WorkerChecks(connection, capture)
            worker.command("hello")
            worker.route("start", "raw", "active", args)
            sleep(1)
            pid = worker.command("diagnostics")["worker_pid"]
            os.kill(pid, signal.SIGTERM)
            process.wait(timeout=15)
            report["receiver_peak_after_forced_worker_exit"] = peak_after(capture, capture.used)
    if capture.overflows or capture.used == len(capture.data):
        raise RuntimeError("Receiver buffer overflow invalidates continuity check")
    assert default_capture_ids() == default_capture_before, "Windows default inputs changed after exit"
    report["default_capture_roles_preserved"] = True
    report["capture_overflows"] = capture.overflows
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true")
    parser.add_argument("--bundle", type=Path, default=ROOT / "dist/VoxSoloCYF")
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--report", type=Path, default=ROOT / ".work/voice-quality/live-sources.json")
    args = parser.parse_args()
    bundle = ROOT if args.source else args.bundle.resolve()
    result = check(bundle, not args.source, args.fixture.resolve(strict=True))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
