"""Run the pinned RVC realtime engine on a file, without opening audio devices.

This is a CUDA smoke/measurement tool, not a microphone-to-speaker latency test.
It imports the upstream engine; it does not download models or dependencies.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
from typing import Any, Callable


UPSTREAM_REVISION = "8f2fdbf483955f924b4c87ab34919170d0b704ed"
UPSTREAM_TAG = "2.3.260718"
P231_MODEL_SHA256 = "12f819e129c6e48779439e491b85593b8819d094f751c3515ea13be6bd8b5a59"
P231_INDEX_SHA256 = "14c3a6fb421ed0c77654bb9ed5778307ff0204d7b047b6bbe37922af42f601ab"


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="An existing audio file.")
    parser.add_argument("--output", required=True, type=Path, help="Converted mono PCM WAV.")
    parser.add_argument("--model", required=True, type=Path, help="A trusted standard RVC v2 inference .pth.")
    parser.add_argument("--index", type=Path, help="Matching added_*.index; required when index-rate is positive.")
    parser.add_argument("--index-rate", type=float, default=0.0)
    parser.add_argument("--report", required=True, type=Path, help="JSON result, also written on failure.")
    parser.add_argument("--upstream-root", type=Path, help="Pinned source checkout; source mode only.")
    parser.add_argument("--assets-root", type=Path, help="Directory containing hubert_base/ and rmvpe/.")
    parser.add_argument("--cache-root", type=Path, help="Local runtime cache directory.")
    parser.add_argument("--device", type=int, default=0, help="CUDA device ordinal; CPU fallback is forbidden.")
    parser.add_argument("--fp32", action="store_true", help="Use FP32 instead of the default FP16.")
    parser.add_argument("--pitch", type=int, default=0, help="Pitch shift in semitones for F0-guided models.")
    parser.add_argument("--chunk-ms", type=int, default=250, help="Input block, a multiple of 10 ms.")
    parser.add_argument("--context-ms", type=int, default=1000, help="Past context, a multiple of 10 ms.")
    parser.add_argument("--crossfade-ms", type=int, default=40, help="SOLA overlap, 10 to 40 ms.")
    parser.add_argument("--warmup-chunks", type=int, default=3, help="Separate warmup calls, not timed as steady processing.")
    parser.add_argument("--cuda-graph", choices=("off", "on"), default="off")
    parser.add_argument("--max-seconds", type=float, help="Optionally limit the input duration.")
    parser.add_argument("--allow-no-f0", action="store_true", help="Allow a partial smoke test that does not cover RMVPE.")
    parser.add_argument("--expected-model-sha256", help="Optional expected digest; p231's original filename is pinned automatically.")
    parser.add_argument("--expected-index-sha256", help="Optional expected digest; p231's original filename is pinned automatically.")
    return parser.parse_args()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _measure(report: dict[str, Any], name: str, action: Callable[[], Any], sync: Callable[[], None] | None = None) -> Any:
    report["stage"] = name
    if sync is not None:
        sync()
    started = time.perf_counter()
    try:
        return action()
    finally:
        if sync is not None:
            sync()
        report["setup_ms"][name] = round((time.perf_counter() - started) * 1000.0, 3)


def _paths(args: argparse.Namespace, report: dict[str, Any]) -> tuple[Path, Path]:
    frozen = bool(getattr(sys, "frozen", False))
    project_root = Path(sys.executable).resolve().parent if frozen else Path(__file__).resolve().parents[1]
    for field in ("input", "output", "model", "index", "report", "upstream_root", "assets_root", "cache_root"):
        value = getattr(args, field)
        if value is not None:
            setattr(args, field, value.expanduser().resolve())
    if frozen:
        if args.upstream_root is not None:
            raise ValueError("Frozen builds use their bundled upstream modules; do not pass --upstream-root.")
        code_root = Path(getattr(sys, "_MEIPASS", project_root)).resolve()
    else:
        code_root = args.upstream_root or project_root / ".work" / "phase1" / "rvc"
    assets_root = args.assets_root or (project_root / "assets" if frozen else code_root / "assets")
    args.cache_root = args.cache_root or project_root / ("data/cache" if frozen else ".work/phase1/cache")
    report["paths"] = {
        "code_root": str(code_root), "assets_root": str(assets_root), "cache_root": str(args.cache_root),
        **{field: str(getattr(args, field)) if getattr(args, field) is not None else None
           for field in ("input", "output", "model", "index", "report")},
    }
    if args.output == args.report:
        raise ValueError("--output and --report must be different paths.")
    protected = {args.input, args.model}
    if args.index is not None:
        protected.add(args.index)
    if args.output in protected or args.report in protected:
        raise ValueError("Output/report paths must not overwrite input or model files.")
    for path in protected:
        if not path.is_file():
            raise FileNotFoundError(path)
    if not 0.0 <= args.index_rate <= 1.0 or not math.isfinite(args.index_rate):
        raise ValueError("--index-rate must be between 0 and 1.")
    if args.index_rate > 0 and args.index is None:
        raise ValueError("Positive --index-rate requires a matching --index.")
    for name, value, minimum, maximum in (
        ("chunk-ms", args.chunk_ms, 20, 1000),
        ("context-ms", args.context_ms, 100, 5000),
        ("crossfade-ms", args.crossfade_ms, 10, 40),
    ):
        if not minimum <= value <= maximum or value % 10:
            raise ValueError(f"--{name} must be a multiple of 10 in [{minimum}, {maximum}].")
    if args.crossfade_ms > args.chunk_ms:
        raise ValueError("Crossfade must not exceed the input chunk.")
    if not 1 <= args.warmup_chunks <= 50:
        raise ValueError("--warmup-chunks must be between 1 and 50.")
    if args.max_seconds is not None and (not math.isfinite(args.max_seconds) or args.max_seconds <= 0):
        raise ValueError("--max-seconds must be finite and positive.")
    if not frozen:
        revision = subprocess.run(
            ["git", "-C", str(code_root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True,
        ).stdout.strip()
        if revision != UPSTREAM_REVISION:
            raise RuntimeError(f"Upstream HEAD is {revision}; required {UPSTREAM_REVISION}.")
        sys.path.insert(0, str(code_root))
    report["upstream"] = {"tag": UPSTREAM_TAG, "expected_revision": UPSTREAM_REVISION, "frozen": frozen}
    # Keep model-loading local and route library caches into the application tree.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["RVC_CUDA_GRAPH"] = "1" if args.cuda_graph == "on" else "0"
    for key, suffix in (("HF_HOME", "huggingface"), ("TORCH_HOME", "torch"),
                        ("NUMBA_CACHE_DIR", "numba"), ("XDG_CACHE_HOME", "xdg"),
                        ("TEMP", "tmp"), ("TMP", "tmp")):
        target = args.cache_root / suffix
        target.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(target)
    return code_root, assets_root



def _run(args: argparse.Namespace, report: dict[str, Any]) -> None:
    code_root, assets_root = _measure(report, "paths", lambda: _paths(args, report))
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from voxsolo.backend.engines.rvc import RvcEngine

    runner = RvcEngine(
        assets_root, args.model, args.index, block_ms=args.chunk_ms, pitch=args.pitch,
        index_rate=args.index_rate, context_ms=args.context_ms, crossfade_ms=args.crossfade_ms,
        device=args.device, fp32=args.fp32, cuda_graph=args.cuda_graph == "on",
        upstream_root=None if getattr(sys, "frozen", False) else code_root,
        allow_no_f0=args.allow_no_f0, io_sample_rate=None,
        expected_model_sha256=args.expected_model_sha256,
        expected_index_sha256=args.expected_index_sha256, diagnostics=report,
    )
    np, sf, torch = runner.np, runner.sf, runner.torch

    def load_audio() -> tuple[Any, int]:
        audio, rate = sf.read(str(args.input), dtype="float32", always_2d=True)
        if args.max_seconds is not None:
            audio = audio[:int(args.max_seconds * rate)]
        audio = audio.mean(axis=1)
        if audio.size == 0 or not np.isfinite(audio).all() or float(np.max(np.abs(audio))) < 1e-5:
            raise ValueError("Input must contain finite, non-silent audio.")
        return audio, int(rate)

    try:
        input_audio, input_rate = _measure(report, "input_decode", load_audio)
        input_duration = len(input_audio) / input_rate
        report["input"] = {
            "sample_rate": input_rate, "frames": len(input_audio), "duration_seconds": input_duration,
            "rms": float(np.sqrt(np.mean(input_audio.astype(np.float64) ** 2))),
        }
        target_rate = runner.sample_rate

        def resample_audio() -> Any:
            waveform = torch.from_numpy(input_audio).to(runner.device)
            if input_rate != target_rate:
                waveform = runner.torchaudio.functional.resample(waveform, input_rate, target_rate)
            return waveform.detach().float().cpu().numpy().copy()

        waveform = _measure(report, "input_resample", resample_audio, runner.synchronize)
        block = runner.block_frames
        report["settings"] = {
            "chunk_ms": args.chunk_ms, "context_ms": args.context_ms,
            "crossfade_ms": args.crossfade_ms, "pitch": args.pitch, "f0_method": "rmvpe",
            "warmup_chunks": args.warmup_chunks, "rms_mixing": False,
            "denoising": False, "file_chunk_simulation": True,
        }
        first = waveform[:block]
        if len(first) < block:
            first = np.pad(first, (0, block - len(first)))
        runner.warmup(first, chunks=args.warmup_chunks)
        report["stage"] = "chunk_conversion"
        timings: list[float] = []
        outputs: list[Any] = []
        measured_search_start = runner.index_audit.successes if runner.index_audit is not None else 0
        # Flush one block to retain the overlap-delayed tail of the recording.
        chunks = math.ceil(len(waveform) / block) + 1
        for number in range(chunks):
            chunk = waveform[number * block:(number + 1) * block]
            if len(chunk) < block:
                chunk = np.pad(chunk, (0, block - len(chunk)))
            runner.synchronize()
            started = time.perf_counter()
            output = runner.process(chunk)
            runner.synchronize()
            timings.append((time.perf_counter() - started) * 1000.0)
            outputs.append(output)
        output_audio = np.concatenate(outputs)
        expected_frames = round(input_duration * target_rate)
        hold = runner.algorithm_hold_frames
        output_audio = output_audio[hold:hold + expected_frames]
        if len(output_audio) != expected_frames or not np.isfinite(output_audio).all():
            raise RuntimeError("Converted audio has the wrong duration or contains non-finite samples.")
        rms = float(np.sqrt(np.mean(output_audio.astype(np.float64) ** 2)))
        peak = float(np.max(np.abs(output_audio)))
        if rms < 1e-5 or peak < 1e-4:
            raise RuntimeError("Converted audio is effectively silent.")
        report["chunks"] = {
            "count": len(timings), "processing_ms": [round(value, 3) for value in timings],
            "p50_ms": float(np.percentile(timings, 50)), "p95_ms": float(np.percentile(timings, 95)),
            "max_ms": max(timings), "total_processing_ms": sum(timings),
            "over_budget_count": sum(value > args.chunk_ms for value in timings),
            "processing_rtf": sum(timings) / (input_duration * 1000.0),
            "includes_tail_flush": True, "synchronized_cuda": True,
            "measurement_scope": "in-memory input block to CPU output block; no device/VRChat/network latency",
        }
        if runner.index_audit is not None:
            report["retrieval"]["measured_successes"] = runner.index_audit.successes - measured_search_start
        report["output"] = {
            "sample_rate": target_rate, "frames": len(output_audio),
            "duration_seconds": len(output_audio) / target_rate, "rms_before_pcm": rms,
            "peak_before_pcm": peak, "clipped_samples_before_pcm": int((np.abs(output_audio) >= 1).sum()),
        }
        report["stage"] = "output_write"
        args.output.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(args.output), output_audio, target_rate, subtype="PCM_16", format="WAV")
        stored, stored_rate = sf.read(str(args.output), dtype="float32")
        if stored_rate != target_rate or len(stored) != expected_frames or not np.isfinite(stored).all():
            raise RuntimeError("Written WAV failed read-back verification.")
        stored_rms = float(np.sqrt(np.mean(stored.astype(np.float64) ** 2)))
        if stored_rms < 1e-5:
            raise RuntimeError("Written PCM WAV is effectively silent.")
        report["output"].update({
            "stored_rms": stored_rms, "bytes": args.output.stat().st_size,
            "sha256": _sha256(args.output), "read_back_verified": True,
        })
        report["coverage"] = {
            "rvc_v2_cuda": True, "hubert_cuda": True, "rmvpe_cuda": bool(report["model"]["f0"]),
            "faiss_retrieval": runner.index_audit is not None,
            "live_audio_devices": False, "vrchat": False,
        }
    finally:
        runner.update_diagnostics()


def main() -> int:
    args = _arguments()
    # Resolve the report before any operation that can fail, including path validation.
    report_path = args.report.expanduser().resolve()
    report: dict[str, Any] = {"schema_version": 1, "status": "running", "stage": "startup", "setup_ms": {}}
    started = time.perf_counter()
    exit_code = 0
    try:
        _run(args, report)
        report["status"] = "passed"
        report["stage"] = "complete"
    except Exception as error:
        report["status"] = "failed"
        report["error"] = {"type": type(error).__name__, "message": str(error), "traceback": traceback.format_exc()}
        print(f"RVC smoke failed at {report['stage']}: {error}", file=sys.stderr)
        exit_code = 1
    report["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    try:
        # Never replace source material with an error report after failed path validation.
        protected = {value.expanduser().resolve() for value in (args.input, args.model, args.index) if value is not None}
        if report_path in protected or report_path == args.output.expanduser().resolve():
            raise ValueError("Unsafe report path collides with input, model, index, or output.")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        print(f"RVC smoke {report['status']}; report: {report_path}")
    except Exception as error:
        print(f"Could not write report: {error}", file=sys.stderr)
        exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
