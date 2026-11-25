"""Measure fixture submission to VB-CABLE capture through a production live engine."""

import argparse
from bisect import bisect_right
from contextlib import contextmanager
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import numpy as np
from scipy.signal import correlate
import soundfile as sf

from verify_voxsolo_live import CableCapture, RATE
from voxsolo.backend.audio.fixture import FixtureAudio
from voxsolo.backend.audio.wasapi import WasapiAudio
from voxsolo.backend.reference_voices import voice_catalog
from voxsolo.backend.session.file_conversion import read_source_audio
from voxsolo.backend.session.live import LiveSession


ROOT = Path(__file__).resolve().parents[1]
CLOCK_FRAMES = RATE // 100
TAIL_SECONDS = 2.5
MIN_MATCHES = 6
LATENCY_LIMIT_MS = {"cpu": 1_000, "gpu": 1_500}


class TimedCapture(CableCapture):
    def __init__(self, device, seconds):
        self.clock = []
        super().__init__(device, seconds)

    def capture(self, samples, frames, timing, status):
        self.clock.append((self.used, monotonic() + timing.inputBufferAdcTime - timing.currentTime))
        super().capture(samples, frames, timing, status)

    def time_at(self, sample):
        index = bisect_right(self.clock, (sample, float("inf"))) - 1
        position, timestamp = self.clock[index]
        return timestamp + (sample - position) / RATE


class TimedFixture(FixtureAudio):
    def __init__(self, physical, samples, stop):
        self.physical, self.samples, self.stop = physical, samples, stop
        self.active = False
        self.clock = []

    @contextmanager
    def capture(self, device, consume):
        def timed_consume(samples, overflow):
            if len(self.clock) * CLOCK_FRAMES >= len(self.samples):
                self.stop.set()
                return
            self.clock.append(monotonic())
            consume(samples, overflow)

        with super().capture(device, timed_consume) as stream:
            yield stream

    def time_at(self, sample):
        frame, remainder = divmod(sample, CLOCK_FRAMES)
        return self.clock[frame] + remainder / RATE


class MeasuredEngine:
    def __init__(self, engine):
        self.engine = engine
        self.parts = []
        self.source_offsets = []
        self.first_output_input_samples = None
        self.input_samples = 0

    def __getattr__(self, name):
        return getattr(self.engine, name)

    def process(self, block):
        result = self.engine.process(block)
        self.input_samples += len(block)
        if len(result):
            if self.first_output_input_samples is None:
                self.first_output_input_samples = self.input_samples
            self.parts.append(np.clip(result, -1, 1))
            stream = getattr(self.engine, "_stream", None)
            self.source_offsets.append(getattr(stream, "source_offset_frames", 0))
        return result

    def source_sample(self, position):
        stream = getattr(self.engine, "_stream", None)
        if stream is None:
            return position
        position -= stream.output_protection.delay_frames
        if position < 0:
            return position
        block = position // self.engine.frames
        return position - self.source_offsets[block]


def distribution(values):
    if not values:
        return None
    return {name: round(float(np.percentile(values, p)), 2)
            for name, p in (("p50", 50), ("p95", 95), ("max", 100))}


def best_match(query, target):
    """Return the strongest local, zero-mean normalized correlation."""
    if len(target) < len(query):
        return None
    query = np.asarray(query, dtype=np.float64)
    target = np.asarray(target, dtype=np.float64)
    query = query - query.mean()
    energy = np.dot(query, query)
    if energy < 1e-12:
        return None
    sums, squares = (np.r_[0, np.cumsum(array)] for array in (target, target ** 2))
    width = len(query)
    window_energy = squares[width:] - squares[:-width]
    window_sum = sums[width:] - sums[:-width]
    window_energy -= window_sum ** 2 / width
    denominator = np.sqrt(energy * np.maximum(window_energy, 1e-12))
    scores = correlate(target, query, mode="valid", method="fft") / denominator
    index = int(np.argmax(scores))
    return index, min(1.0, float(scores[index]))


def envelope(samples):
    blocks = samples[:len(samples) // CLOCK_FRAMES * CLOCK_FRAMES].reshape(-1, CLOCK_FRAMES)
    rms = np.sqrt(np.mean(np.square(blocks, dtype=np.float64), axis=1))
    return np.maximum(-65.0, 20 * np.log10(np.maximum(rms, 1e-8)))


def measure(samples, fixture, capture, measured, seconds):
    generated = np.concatenate(measured.parts)
    recorded = capture.data[:capture.used]
    source_levels, capture_levels = envelope(samples), envelope(recorded)
    lead = round((fixture.clock[0] - capture.clock[0][1]) * RATE)
    width = RATE // 5
    minimum_rms = 0.005
    first = RATE
    finish = min(len(generated) - width, int((seconds - 0.7) * RATE))
    rows, eligible = [], 0

    for start in range(first, finish, RATE // 2):
        reference = generated[start:start + width]
        if np.std(reference) < minimum_rms:
            continue
        eligible += 1
        center = start + width // 2
        search_first = max(0, start + lead - RATE // 5)
        search_last = min(capture.used, start + lead + RATE * 2 + width)
        match = best_match(reference, recorded[search_first:search_last])
        if match is None or match[1] < 0.85:
            continue
        captured = search_first + match[0] + width // 2
        source = measured.source_sample(center)
        cable_time = capture.time_at(captured)
        if not 0 <= source < len(fixture.clock) * CLOCK_FRAMES:
            continue
        delay = (cable_time - fixture.time_at(source)) * 1000

        # Source and capture have different pitch and timbre. Independently
        # compare nearby speech envelopes, without using model output PCM.
        center_frame = round(captured / CLOCK_FRAMES)
        nominal_frame = round(source / CLOCK_FRAMES)
        half_window, search = 30, 28
        candidate_first = max(0, nominal_frame - half_window - search)
        candidate_last = nominal_frame + half_window + search
        frame_match = best_match(
            capture_levels[center_frame - half_window:center_frame + half_window],
            source_levels[candidate_first:candidate_last],
        )
        envelope_ms = envelope_score = None
        if frame_match is not None and frame_match[1] >= 0.55:
            aligned_source = (candidate_first + frame_match[0] + half_window) * CLOCK_FRAMES
            envelope_ms = round((cable_time - fixture.time_at(aligned_source)) * 1000, 2)
            envelope_score = round(frame_match[1], 3)
        rows.append({"source_s": round(source / RATE, 3), "delay_ms": round(delay, 2),
                     "pcm_correlation": round(match[1], 4), "envelope_ms": envelope_ms,
                     "envelope_correlation": envelope_score})

    nominal = [row["delay_ms"] for row in rows]
    independent = [row["envelope_ms"] for row in rows if row["envelope_ms"] is not None]
    deltas = [abs(row["delay_ms"] - row["envelope_ms"]) for row in rows if row["envelope_ms"] is not None]
    return {"eligible_pcm_windows": eligible, "matched_pcm_windows": len(nominal),
            "matched_envelope_windows": len(independent), "pcm_aligned_latency_ms": distribution(nominal),
            "envelope_aligned_latency_ms": distribution(independent), "agreement_absolute_ms": distribution(deltas),
            "windows": rows}, recorded


def live_engine(bundle, voice, args):
    if args.route == "gpu":
        from voxsolo.backend.engines.seed_vc_tiny import SeedVcTinyEngine, SeedVcTinyPaths

        return SeedVcTinyEngine(SeedVcTinyPaths.for_app(bundle), voice.reference, right_ms=args.right_ms,
                                steps=args.steps or 10, protection_preroll_ms=args.preroll_ms)
    from voxsolo.backend.engines.meanvc2 import MeanVcEngine, MeanVcPaths

    paths = MeanVcPaths(bundle / "worker/runtime/meanvc2", bundle / "models/base/meanvc2", model="120ms")
    if voice.speaker is None:
        raise RuntimeError("Selected voice has no MeanVC 2 speaker data")
    return MeanVcEngine(paths, voice.speaker, steps=args.steps or 2, fricative_repair=args.fricative_repair,
                        output_prime_ms=150)


def run(args, bundle, voice, samples):
    latency_limit_ms = LATENCY_LIMIT_MS[args.route]
    device = WasapiAudio()
    devices = device.devices()
    if devices["cable"] is None:
        raise RuntimeError("VB-CABLE is unavailable")
    capture_id = devices["virtual_microphone"]["id"]
    idle = CableCapture(capture_id, 1)
    with idle.stream:
        sleep(0.45)
    if not idle.used or np.max(np.abs(idle.data[:idle.used])) > 0.005:
        raise RuntimeError("VB-CABLE capture is unavailable or already active")

    stop = Event()
    engine = live_engine(bundle, voice, args)
    if args.prime_ms is not None:
        engine.output_prime_ms = args.prime_ms
    if args.hold_ms is not None:
        engine.output_hold_ms = args.hold_ms
    measured = MeasuredEngine(engine)
    start = monotonic()
    try:
        if not engine.warmup(stop):
            raise RuntimeError("Engine warmup did not complete")
        engine.torch.manual_seed(args.seed)
        engine.reset()
        warmup_seconds = monotonic() - start

        paced_samples = np.pad(samples, (0, round(TAIL_SECONDS * RATE)))
        if len(paced_samples) % CLOCK_FRAMES:
            paced_samples = np.pad(paced_samples, (0, -len(paced_samples) % CLOCK_FRAMES))
        fixture = TimedFixture(device, paced_samples, stop)
        recording = TimedCapture(capture_id, args.seconds + 6)
        history, stages = [], {}
        run_start = monotonic()

        def emit(kind, value):
            if kind == "stats":
                history.append({"time_s": round(monotonic() - run_start, 3), **value})
            elif kind == "stage":
                stages[value["stage"]] = value

        session = LiveSession(fixture, measured, engine.block_ms, stop, emit)
        with recording.stream:
            sleep(0.2)
            session.run(None, devices["cable"], None, lambda: None)
            sleep(0.4)
        if not measured.parts or not recording.used or not history:
            raise RuntimeError("No audio or statistics were captured")
        metrics, recorded = measure(samples, fixture, recording, measured, args.seconds)
        final = history[-1]
        no_drops = not any(final[name] for name in
                           ("dropped_frames", "underrun_frames", "input_overflows", "output_underflows"))
        covered = metrics["matched_pcm_windows"] >= max(MIN_MATCHES, metrics["eligible_pcm_windows"] / 2)
        envelopes_covered = metrics["matched_envelope_windows"] >= max(MIN_MATCHES, metrics["matched_pcm_windows"] / 2)
        valid_latency = covered and no_drops and not recording.overflows
        quiet_after_stop = np.max(np.abs(recorded[-RATE // 5:])) < 0.005
        latency_pass = (valid_latency and envelopes_covered and quiet_after_stop
                        and metrics["pcm_aligned_latency_ms"]["p95"] <= latency_limit_ms
                        and metrics["envelope_aligned_latency_ms"]["p95"] <= latency_limit_ms)
        protection = getattr(getattr(engine, "_stream", None), "output_protection", None)
        result = {"route": args.route, "voice_id": voice.id, "voice": voice.name,
                  "source": str(args.source), "start_s": args.start, "fixture_seconds": args.seconds,
                  "seed": args.seed, "steps": args.steps or (10 if args.route == "gpu" else 2),
                  "right_ms": args.right_ms if args.route == "gpu" else None,
                  "fricative_repair": args.fricative_repair, "warmup_s": round(warmup_seconds, 3),
                  "output_protection_ms": protection.delay_frames * 1000 / RATE if protection else 0,
                  "output_prime_ms": engine.output_prime_ms, "output_hold_ms": getattr(engine, "output_hold_ms", 0),
                  "first_audio_stage": stages.get("first_audio"),
                  "submitted_audio_at_first_output_ms": measured.first_output_input_samples * 1000 / RATE,
                  "capture_overflows": recording.overflows, "capture_peak": float(np.max(np.abs(recorded))),
                  "quiet_after_stop": bool(quiet_after_stop), "valid_pcm_latency_estimate": valid_latency,
                  "valid_envelope_latency_estimate": valid_latency and envelopes_covered,
                  "latency_limit_ms": latency_limit_ms, "short_latency_pass": bool(latency_pass),
                  "stats": final, "periodic_stats": history, "latency": metrics}
        if args.capture:
            sf.write(args.capture, recorded, RATE, subtype="FLOAT")
        return result
    finally:
        engine.unload()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--seconds", type=int, choices=range(5, 63), default=12, metavar="5..62")
    parser.add_argument("--bundle", type=Path, default=ROOT / "dist/VoxSoloCYF")
    parser.add_argument("--voice")
    parser.add_argument("--route", choices=("cpu", "gpu"), required=True)
    parser.add_argument("--right-ms", type=int, choices=(20, 40, 60, 80), default=20)
    parser.add_argument("--preroll-ms", type=int, choices=(80, 120), default=120)
    parser.add_argument("--prime-ms", type=int)
    parser.add_argument("--hold-ms", type=int)
    parser.add_argument("--steps", type=int)
    parser.add_argument("--fricative-repair", action="store_true")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--capture", type=Path)
    args = parser.parse_args()
    if args.start < 0:
        parser.error("--start must be nonnegative")
    if any(value is not None and value < 0 for value in (args.prime_ms, args.hold_ms)):
        parser.error("--prime-ms and --hold-ms must be nonnegative")
    bundle = args.bundle.resolve()
    for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        os.environ[name] = "1"
    settings = json.loads((bundle / "data/settings.json").read_text(encoding="utf-8-sig"))
    voice = voice_catalog(bundle)[args.voice or settings["voice_id"]]
    source = read_source_audio(args.source, RATE, Event())
    first = round(args.start * RATE)
    samples = source.pcm[first:first + args.seconds * RATE]
    if len(samples) != args.seconds * RATE:
        parser.error("Source is shorter than the requested fixture period")
    result = run(args, bundle, voice, samples)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key not in ("periodic_stats", "latency")},
                     ensure_ascii=False), flush=True)
    print(json.dumps({key: value for key, value in result["latency"].items() if key != "windows"},
                     ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()

