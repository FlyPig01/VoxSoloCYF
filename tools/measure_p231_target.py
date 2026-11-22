"""Build a pitch reference from official VCTK 0.92 p231 mic1 recordings.

Pass the extracted wav48_silence_trimmed/p231 directory or the official
VCTK-Corpus-0.92.zip. Pass --reference with the published JSON when using
only the files listed there. The archive inputs are read one clip at a time.
"""

import argparse
from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile

import numpy as np
import parselmouth
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxsolo.shared.voices import P231_INDEX_SHA256, P231_MODEL_SHA256

COUNT = 48
PERCENTILES = (10, 50, 90)
PATTERN = re.compile(r"p231_\d+_mic1\.flac")


def select_members(members, reference):
    if reference:
        files = json.loads(reference.read_text(encoding="utf-8"))["samples"]
        if len(files) != COUNT or len({row["file"] for row in files}) != COUNT:
            raise ValueError("Expected 48 distinct sample IDs")
        return [(row["file"], members[row["file"]], row["sha256"]) for row in files]
    names = sorted(members)
    if len(names) < COUNT:
        raise ValueError("Too few VCTK p231 recordings. Use --reference for the published subset.")
    chosen = [names[round(index * (len(names) - 1) / (COUNT - 1))] for index in range(COUNT)]
    return [(name, members[name], None) for name in chosen]


def measure(paths, read):
    rows, frame_pitches, sentence_pitches = [], [], []
    for name, path, expected_hash in paths:
        raw = read(path)
        digest = sha256(raw).hexdigest()
        if expected_hash and digest != expected_hash:
            raise ValueError(f"Source checksum mismatch for {name}")
        signal, rate = sf.read(BytesIO(raw), dtype="float64")
        if rate != 48000 or signal.ndim != 1:
            raise ValueError(f"Expected a 48 kHz mono original FLAC for {name}")
        pitch = parselmouth.Sound(signal, sampling_frequency=rate).to_pitch_ac(
            time_step=0.01, pitch_floor=65, pitch_ceiling=550, silence_threshold=0.03, voicing_threshold=0.45,
        ).selected_array["frequency"]
        voiced = np.log2(pitch[pitch > 0])
        if len(voiced) < 30:
            raise ValueError(f"Fewer than 30 voiced frames in {name}")
        quantiles = np.percentile(voiced, PERCENTILES)
        sentence_pitches.append(quantiles)
        frame_pitches.extend(voiced)
        rows.append({"file": name, "sha256": digest, "frames": len(signal), "voiced_frames": len(voiced),
                     "pitch_hz": rounded_hz(quantiles)})
    return rows, np.array(frame_pitches), np.array(sentence_pitches)


def rounded_hz(log_hz):
    return np.round(np.exp2(log_hz), 2).tolist()


def summarize(rows, frame_pitches, sentence_pitches):
    rng = np.random.default_rng(231092)
    bootstrap = rng.integers(0, COUNT, size=(10000, COUNT))
    ci95 = np.percentile(np.median(sentence_pitches[bootstrap], axis=1), (2.5, 97.5), axis=0).T
    listing = "".join(f"{row['sha256']}  {row['file']}\n" for row in rows)
    return {
        "schema": 1,
        "profile_id": "vctk-0.92-p231-mic1-utterance-pitch-v1",
        "voice_id": "p231",
        "model_sha256": P231_MODEL_SHA256,
        "index_sha256": P231_INDEX_SHA256,
        "model_source": "https://huggingface.co/Nekochu/RVC-VCTK_Voice-sample/tree/cf622ed/F/p231/rmvpe",
        "provenance": {
            "corpus": "CSTR VCTK Corpus, version 0.92",
            "creators": ["Junichi Yamagishi", "Christophe Veaux", "Kirsten MacDonald"],
            "publisher": "University of Edinburgh, Centre for Speech Technology Research",
            "year": 2019,
            "source": "https://doi.org/10.7488/ds/2645",
            "license": "CC-BY-4.0",
            "archive": "https://datashare.ed.ac.uk/bitstreams/535f4286-e54c-4038-838c-a02285e32cb2/download",
            "archive_catalog_md5": "8a6ba2946b36fcbef0212cad601f4bfa",
            "speaker": "p231",
            "channel": "mic1",
            "language": "en",
            "selection": "48 positions evenly spaced by nearest index across sorted p231 mic1 FLACs",
            "modification": "Pitch statistics derived from original archive FLACs. No audio is included.",
        },
        "sample_rate_hz": 48000,
        "utterance_count": len(rows),
        "voiced_frame_count": len(frame_pitches),
        "sample_seconds": round(sum(row["frames"] for row in rows) / 48000, 3),
        "sample_sha256": sha256(listing.encode("ascii")).hexdigest(),
        "sample_sha256_method": "SHA-256 of each '<FLAC SHA-256>  <filename>\\n' row, concatenated in sample order",
        "pitch": {
            "method": "Praat autocorrelation, 10 ms step, 65–550 Hz, silence threshold 0.03, voicing threshold 0.45",
            "parselmouth_version": parselmouth.VERSION,
            "praat_version": parselmouth.PRAAT_VERSION,
            "percentiles": PERCENTILES,
            "utterance_balanced_hz": rounded_hz(np.median(sentence_pitches, axis=0)),
            "utterance_bootstrap_ci95_hz": rounded_hz(ci95),
            "utterance_center_hz": rounded_hz(np.percentile(sentence_pitches[:, 1], PERCENTILES)),
            "frame_weighted_hz": rounded_hz(np.percentile(frame_pitches, PERCENTILES)),
            "summary_method": "Median across utterances of each utterance's voiced-frame percentile in log2 Hz",
            "utterance_center_method": "Percentiles across utterances of each utterance's median voiced pitch",
            "bootstrap_method": "10,000 bootstrap resamples by utterance, NumPy PCG64 seed 231092",
        },
        "vowel_formants_hz": None,
        "timbre_evidence": "The selected utterances have no verified vowel alignment. No acoustic timbre target is inferred.",
        "model_bounds": None,
        "verified_modes": [],
        "samples": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    archive = args.source.is_file()
    with ZipFile(args.source) if archive else nullcontext() as corpus:
        if archive:
            members = {Path(entry).name: entry for entry in corpus.namelist()
                       if "/wav48_silence_trimmed/p231/" in "/" + entry and PATTERN.fullmatch(Path(entry).name)}
            read = corpus.read
        else:
            members = {path.name: path for path in args.source.iterdir() if PATTERN.fullmatch(path.name)}
            read = Path.read_bytes
        result = summarize(*measure(select_members(members, args.reference), read))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
