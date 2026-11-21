"""Exercise the one-click RVC search with pre-recorded Mandarin fixtures."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
from threading import Event
from time import perf_counter

from scipy.signal import resample_poly
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxsolo.backend.calibration import CalibrationClip, run_calibration
from voxsolo.backend.engines.rvc import RvcEngine, sha256
from voxsolo.backend.recognition import open_recognizer
from voxsolo.shared.voices import voice_catalog


def read_clips(manifest):
    rows = json.loads(manifest.read_text(encoding="utf-8"))["items"]
    clips, details = {}, {}
    # Two by-split clips exercise both speech variety and the independent check.
    for split in ("dev", "holdout"):
        selected = [row for row in rows if row["split"] == split and row["fleurs_recording_gender_label"] == "MALE"][:2]
        clips[split], details[split] = [], []
        for row in selected:
            file = manifest.parent / row["path"]
            if sha256(file) != row["sha256"]:
                raise ValueError(f"Fixture checksum mismatch: {file}")
            pcm, sample_rate = sf.read(file, dtype="float32")
            if sample_rate != 16000 or pcm.ndim != 1:
                raise ValueError(f"Expected mono 16 kHz fixture: {file}")
            clips[split].append(CalibrationClip(resample_poly(pcm, 3, 1), row["transcript"]))
            details[split].append(row["fleurs_sentence_id"])
    return clips, details


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=ROOT / ".work/voice-quality/fixtures/manifest.json")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--previews", type=Path)
    parser.add_argument("--voice", default="p231")
    parser.add_argument("--pitch", type=int, default=5)
    parser.add_argument("--index-rate", type=float)
    parser.add_argument("--block-ms", type=int, default=160)
    parser.add_argument("--quick", action="store_true", help="Use the shorter interactive search")
    args = parser.parse_args()
    started = perf_counter()
    voices = voice_catalog(ROOT)
    if args.voice not in voices:
        parser.error(f"Unknown installed voice {args.voice}")
    voice = voices[args.voice]
    index_rate = voice.index_rate if args.index_rate is None else args.index_rate
    if not 0 <= index_rate <= 1 or (index_rate and voice.files.index is None):
        parser.error("Requested index rate needs an installed matching index")
    clips, details = read_clips(args.fixtures)
    if args.quick:
        clips = {split: group[:1] for split, group in clips.items()}
        details = {split: numbers[:1] for split, numbers in details.items()}
    recognize = open_recognizer(ROOT)

    def make_engine(config):
        files = voice.files
        engine = RvcEngine(files.base, files.voice, files.index if config.index_rate else None,
                           block_ms=args.block_ms, expected_model_sha256=voice.model_sha256,
                           expected_index_sha256=voice.index_sha256, **asdict(config))
        engine.warmup()
        return engine

    result = run_calibration(clips["dev"], clips["holdout"], make_engine, pitch=args.pitch, index_rate=index_rate,
                             cancel=Event(), recognize=recognize, quick=args.quick,
                             progress=lambda done, total: print(f"{done}/{total}", flush=True))
    report = {"status": result.status, "reasons": result.reasons, "voice": voice.id, "block_ms": args.block_ms,
              "installed_model_sha256": voice.model_sha256, "installed_index_sha256": voice.index_sha256,
              "fixture_manifest_sha256": sha256(args.fixtures), "fixtures": details,
              "recognition": recognize is not None, "elapsed_seconds": round(perf_counter() - started, 2),
              "trials": [{**row, "config": asdict(row["config"])} for row in result.trials],
              "candidates": [{"id": candidate.id, "config": asdict(candidate.config)} for candidate in result.candidates]}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    if args.previews and result.candidates:
        args.previews.mkdir(parents=True, exist_ok=True)
        for candidate in result.candidates:
            sf.write(args.previews / f"{voice.id}-{candidate.id}.wav", candidate.preview, 48000)
    print(f"{voice.id}: {result.status}, {len(result.trials)} trials, {len(result.candidates)} listening candidates, "
          f"{report['elapsed_seconds']} s", flush=True)


if __name__ == "__main__":
    main()
