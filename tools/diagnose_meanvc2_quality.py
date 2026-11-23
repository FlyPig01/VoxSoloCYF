"""Compare the MeanVC 2 CPU encoder and Vocos stages on recorded speech."""

from __future__ import annotations

import argparse
from hashlib import file_digest
from importlib import import_module
import json
from pathlib import Path
import sys
from threading import Event
from time import perf_counter

import numpy as np
from scipy.signal import lfilter, resample_poly
import soundfile as sf

from voxsolo.backend.engines.meanvc2 import (
    MeanVcEngine,
    MeanVcPaths,
    RATE,
    _RESAMPLE_FILTER,
    _SAMPLE_RATIO,
)


ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / ".work/meanvc2-probe"
BASELINE = ROOT / ".work/meanvc2-quality-dual-route/results.json"
DEFAULT_DEST = ROOT / ".work/meanvc2-b1"
EMBEDDING = PROBE / "embeddings/SSB0009-15s.npy"
ENCODER_MS = (160, 80)
SOURCE_RATE = RATE // _SAMPLE_RATIO
DISPATCH_MS = 40
SEED = 42


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def rms(signal: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(signal, dtype=np.float64))))


def resample_vocoder(signal: np.ndarray) -> np.ndarray:
    expanded = np.zeros(len(signal) * _SAMPLE_RATIO, dtype=np.float32)
    expanded[::_SAMPLE_RATIO] = signal
    return lfilter(_RESAMPLE_FILTER * _SAMPLE_RATIO, 1.0, expanded).astype(np.float32)


def set_encoder(engine: MeanVcEngine, encoder_ms: int) -> None:
    model = f"fastu2pp_{encoder_ms}ms.pt"
    runtime = engine.paths.load_runtime()
    path = engine.paths.checkpoint(f"preprocess/ckpts/{model}")
    native_model = {160: "120ms", 80: "40ms"}[encoder_ms]
    config = runtime.MODEL_PATHS[native_model]
    runner = engine.runner
    runner.asr = engine.torch.jit.load(str(path), map_location="cpu").eval()
    runner._bn_window = config["bn_window"]
    runner._bn_stride = config["bn_stride"]
    runner._required_cache_size = config["required_cache_size"]
    runner._asr_offset_init = config["asr_offset_init"]
    runner._asr_offset_step = config["asr_offset_step"]
    engine.reset()


def render(engine: MeanVcEngine, source: np.ndarray):
    runner = engine.runner
    original_decode = runner._decode_mel
    mel_parts, decoded_parts, producing_ms = [], [], []

    def record_mel(mel):
        mel_parts.append(mel.clone())
        decoded = original_decode(mel)
        decoded_parts.append(decoded)
        return decoded

    engine.reset()
    engine.torch.manual_seed(SEED)
    runner._decode_mel = record_mel
    frames = RATE * DISPATCH_MS // 1000
    padded = np.pad(source, (0, (-len(source)) % frames + RATE // 2))
    first_input_ms = None
    try:
        for index in range(0, len(padded), frames):
            started = perf_counter()
            generated = engine.process(padded[index:index + frames])
            if generated.size:
                if first_input_ms is None:
                    first_input_ms = (index + frames) * 1000 / RATE
                if index < len(source):
                    producing_ms.append((perf_counter() - started) * 1000)
    finally:
        del runner._decode_mel

    streaming = np.concatenate(decoded_parts)
    with engine.torch.inference_mode():
        mel = engine.torch.cat(mel_parts, dim=-1)
        continuous = runner.vocoder.decode((mel + 1) / 2).flatten().cpu().numpy()
    measurements = {
        "first_output_after_input_ms": first_input_ms,
        "instrumented_producing_call_p95_ms": float(np.quantile(producing_ms, 0.95)),
        "mel_frames": int(mel.shape[-1]),
        "mel_rms": float(mel.square().mean().sqrt()),
        "mel_finite": bool(engine.torch.isfinite(mel).all()),
        "streaming_frames_at_16khz": len(streaming),
        "continuous_frames_at_16khz": len(continuous),
    }
    return streaming, continuous, measurements


def natural_mel_control(engine: MeanVcEngine, source: np.ndarray) -> np.ndarray:
    # Use the pinned upstream training mel normalization, then the runtime decode scale.
    upstream_path = str(engine.paths.weights)
    if upstream_path not in sys.path:
        sys.path.append(upstream_path)
    preprocess = import_module("preprocess.audio")
    config = import_module("preprocess.config").preConfiged16K_10ms
    mono_16khz = resample_poly(source, 1, _SAMPLE_RATIO)
    normalized = preprocess.melspectrogram(mono_16khz, config).astype(np.float32)
    with engine.torch.inference_mode():
        mel = engine.torch.from_numpy(normalized).unsqueeze(0)
        return engine.runner.vocoder.decode((mel + 1) / 2).flatten().cpu().numpy()


def boundary_error(streaming: np.ndarray, continuous: np.ndarray, frames: int):
    stream = streaming[:frames]
    full = continuous[:frames]
    # The upstream vocoder emits 110 ms first, then 120 ms. The start of
    # each blended 10 ms segment is 10 ms before a nominal mel-block boundary.
    block = SOURCE_RATE * 120 // 1000
    crossfade = SOURCE_RATE // 100
    positions = np.arange(frames)
    near_boundary = ((positions + crossfade) % block < 2 * crossfade) & (positions >= block)
    away_from_boundary = ((positions + crossfade) % block >= 2 * crossfade) & (positions >= block)
    error = stream - full
    return {
        "error_rms_near_seams_relative_to_signal": rms(error[near_boundary]) / max(rms(full[near_boundary]), 1e-9),
        "error_rms_away_from_seams_relative_to_signal": rms(error[away_from_boundary])
        / max(rms(full[away_from_boundary]), 1e-9),
    }


def write_excerpt(destination: Path, candidate: str, audio: np.ndarray, sections: dict) -> dict:
    files = {}
    for name, (start, end) in sections.items():
        first, last = round(start * RATE), round(end * RATE)
        snippet = audio[first:last]
        if len(snippet) != last - first or not np.isfinite(snippet).all() or rms(snippet) < 0.001:
            raise RuntimeError(f"Incomplete or invalid output {name}/{candidate}")
        output = destination / name / f"{candidate}.wav"
        output.parent.mkdir(exist_ok=True, parents=True)
        sf.write(output, snippet, RATE, subtype="FLOAT")
        readback, rate = sf.read(output, dtype="float32")
        if rate != RATE or not np.array_equal(readback, snippet):
            raise RuntimeError(f"WAV round-trip failed {output}")
        files[name] = {"file": str(output), "sha256": sha256(output), "rms": rms(snippet)}
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=DEFAULT_DEST)
    args = parser.parse_args()
    destination = args.destination.resolve()
    report = {
        "device": "cpu",
        "converter_chunk_ms": 120,
        "converter_lookahead_ms": 40,
        "converter_steps": 2,
        "seed": SEED,
        "dispatch_ms": DISPATCH_MS,
        "sample_rate": RATE,
        "embedding": str(EMBEDDING),
        "embedding_sha256": sha256(EMBEDDING),
        "timing_note": "Offline instrumented CPU calls. No microphone, playback, or virtual-cable timing.",
        "wav_note": "Float output before level matching and per-chunk peak protection.",
        "sources": {},
    }
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    engine = MeanVcEngine(MeanVcPaths.for_app(ROOT, model="120ms"), EMBEDDING, device="cpu")
    try:
        if not engine.warmup(Event()):
            raise RuntimeError("MeanVC 2 warm-up was interrupted")
        for source_seconds, groups in [(22, ("01", "02")), (48, ("04", "05", "06"))]:
            path = PROBE / "inputs" / f"source-{source_seconds}.wav"
            source, rate = sf.read(path, dtype="float32")
            if rate != RATE or source.ndim != 1 or not np.isfinite(source).all():
                raise ValueError(f"Expected finite mono {RATE} Hz source audio")
            sections = {name: baseline["sections"][name]["section"] for name in groups}
            source_report = {"path": str(path), "sha256": sha256(path), "sections": sections, "candidates": {}}
            for encoder_ms in ENCODER_MS:
                if encoder_ms != 160 or source_seconds != 22:
                    set_encoder(engine, encoder_ms)
                streaming, continuous, metrics = render(engine, source)
                frame_count = len(source) // _SAMPLE_RATIO
                metrics.update(boundary_error(streaming, continuous, frame_count))
                source_report["candidates"][str(encoder_ms)] = metrics
                for kind, pcm in (("stream", streaming), ("continuous", continuous)):
                    metrics[kind] = write_excerpt(destination, f"mean{encoder_ms}-{kind}",
                                                  resample_vocoder(pcm), sections)
                print(f"source-{source_seconds}: {encoder_ms} ms encoder complete", flush=True)
            natural = resample_vocoder(natural_mel_control(engine, source))
            source_report["candidates"]["natural-vocos"] = write_excerpt(destination, "natural-vocos", natural, sections)
            report["sources"][source_seconds] = source_report
            (destination / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    finally:
        engine.restore_threads()


if __name__ == "__main__":
    main()
