"""Run VoxSolo's technical audio checks and optional offline Chinese recognition."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxsolo.backend.voice_quality import evaluate_voice


def sha256(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def recognize(paths, executable, model_dir):
    model = model_dir / "model.int8.onnx"
    tokens = model_dir / "tokens.txt"
    started = perf_counter()
    with TemporaryDirectory(prefix="asr-check-", dir=model_dir) as temporary:
        working = Path(temporary)
        staged = []
        for index, original in enumerate(paths):
            destination = working / f"input-{index:03d}.wav"
            pcm, rate = sf.read(original, dtype="float32")
            if pcm.ndim != 1:
                raise ValueError("Voice quality input must be mono")
            sf.write(destination, pcm, rate, subtype="PCM_16")
            staged.append(destination.name)
        command = [str(executable.resolve()), "--provider=cpu", "--num-threads=2",
                   "--decoding-method=greedy_search", "--paraformer=../model.int8.onnx",
                   "--tokens=../tokens.txt", *staged]
        result = subprocess.run(command, cwd=working, capture_output=True, encoding="utf-8", timeout=300,
                                check=True)
        decoded = [json.loads(line)["text"] for line in result.stdout.splitlines() if line.startswith("{")]
        if len(decoded) != len(paths):
            raise RuntimeError(f"Recognizer returned {len(decoded)} rows for {len(paths)} files")
    detail = {"runtime_sha256": sha256(executable), "model_sha256": sha256(model),
              "tokens_sha256": sha256(tokens), "decode": "greedy_search", "threads": 2,
              "elapsed_seconds": round(perf_counter() - started, 3)}
    return dict(zip(paths, decoded, strict=True)), detail


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="Mono source audio")
    parser.add_argument("--report", required=True, type=Path, help="Numeric JSON report path")
    parser.add_argument("--reference-text", type=Path, help="UTF-8 file containing the known source script")
    parser.add_argument("--recognizer", type=Path, help="Path to the local sherpa-onnx-offline executable")
    parser.add_argument("--model-dir", type=Path, help="Directory containing model.int8.onnx and tokens.txt")
    parser.add_argument("--expected-lag-ms", type=float, help="Expected delay of candidate relative to source")
    parser.add_argument("candidates", nargs="+", type=Path, help="Candidate files or folders containing WAV files")
    args = parser.parse_args()
    if bool(args.recognizer) != bool(args.model_dir):
        parser.error("--recognizer and --model-dir must be supplied together")
    if args.reference_text and not args.recognizer:
        parser.error("--reference-text requires the local recognizer")
    paths = sorted({path.resolve() for candidate in args.candidates
                    for path in (candidate.rglob("*.wav") if candidate.is_dir() else [candidate])})
    source_path = args.source.resolve()
    paths = [path for path in paths if path != source_path]
    if not paths:
        parser.error("Provide at least one candidate other than the source")
    source, rate = sf.read(source_path, dtype="float32")
    conversions = {}
    for path in paths:
        candidate, candidate_rate = sf.read(path, dtype="float32")
        if candidate_rate != rate:
            parser.error(f"Sample rate differs from source for {path}")
        conversions[path] = candidate
    check = {path: evaluate_voice(source, signal, rate, expected_lag_ms=args.expected_lag_ms)
             for path, signal in conversions.items()}
    reference = args.reference_text.read_text(encoding="utf-8-sig") if args.reference_text else None
    recognized, recognition_run = {}, None
    if args.recognizer:
        eligible = [path for path, result in check.items() if result["status"] == "needs_listening"]
        recognized, recognition_run = recognize([source_path, *eligible], args.recognizer, args.model_dir)
    report = {"source": str(source_path), "source_sha256": sha256(source_path), "sample_rate": rate,
              "recognizer": recognition_run, "reference_sha256": sha256(args.reference_text) if reference else None,
              "candidates": []}
    for path, result in check.items():
        if path in recognized:
            result = evaluate_voice(source, conversions[path], rate, reference_text=reference,
                                    source_text=recognized[source_path], candidate_text=recognized[path],
                                    expected_lag_ms=args.expected_lag_ms)
            result["recognizer_returned_text"] = bool(recognized[path].strip())
        report["candidates"].append({"file": str(path), "sha256": sha256(path), **result})
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"Checked {len(paths)} candidates, report saved to {args.report}")


if __name__ == "__main__":
    main()
