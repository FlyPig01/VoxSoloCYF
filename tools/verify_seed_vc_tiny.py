"""Measure Seed-VC v1 Tiny with the upstream real-time preset."""

import argparse
from importlib.util import module_from_spec, spec_from_file_location
import hashlib
import json
import os
from pathlib import Path
import sys
from time import perf_counter, process_time, sleep
from types import SimpleNamespace

import numpy as np
import soundfile as sf

from verify_realtime_path import CableRecording, distribution, run_case
from verify_voxsolo_live import RATE, working_set
from voxsolo.backend.audio.wasapi import WasapiAudio


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".work/seed-vc-v1-tiny"
PROBE = ROOT / ".work/seed-vc-probe"
UPSTREAM = PROBE / "upstream"
REVISION = "51383efd921027683c89e5348211d93ff12ac2a8"
REFERENCE = ROOT / ".work/voice-reference-probe/SSB0009-15s.wav"
SOURCES = ROOT / ".work/meanvc2-probe/inputs"
BLOCK_MS = 180
OVERLAP_MS = 40
SEARCH_MS = 20
RIGHT_MS = 20
ENCODER_HISTORY_MS = 2500
DIT_HISTORY_MS = 500
REFERENCE_S = 3
CFG = 0.7
WEIGHTS = {
    "DiT_uvit_tat_xlsr_ema.pth": (142112203, "c853ea578b409f625f961bcb15d5cff1f8ef9a75f3209ec21d9b7c73ab422e88"),
    "hift.pt": (81896716, "91e679b6ca1eff71187ffb4f3ab0444935594cdcc20a9bd12afad111ef8d6012"),
    "xlsr/pytorch_model.bin": (1269737156, "d5e490574712ad0a6736923b9ed11d4cd51c78609c36205f704fc4e87b11d2e0"),
}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checked_assets():
    records = {}
    for name, (size, expected_hash) in WEIGHTS.items():
        path = WORK / name
        if path.stat().st_size != size or sha256(path) != expected_hash:
            raise ValueError(f"Invalid Seed-VC Tiny checkpoint: {path}")
        records[name] = {"bytes": size, "sha256": expected_hash}
    campplus = UPSTREAM / "campplus_cn_common.bin"
    expected_hash = "3388cf5fd3493c9ac9c69851d8e7a8badcfb4f3dc631020c4961371646d5ada8"
    if sha256(campplus) != expected_hash:
        raise ValueError(f"Invalid CAMPPlus checkpoint: {campplus}")
    records["shared CAMPPlus"] = {"bytes": campplus.stat().st_size, "sha256": expected_hash}
    return records


def load_tiny():
    sys.path[:0] = [str(UPSTREAM), str(PROBE / "site-packages"), str(WORK / "deps")]
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    import torch
    import modules.flow_matching as flow_matching
    import transformers

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required for this test")
    spec = spec_from_file_location("seed_vc_tiny_upstream", UPSTREAM / "real-time-gui.py")
    implementation = module_from_spec(spec)
    spec.loader.exec_module(implementation)
    implementation.device = torch.device("cuda")
    implementation.print = lambda *args, **kwargs: None
    flow_matching.tqdm = lambda values: values
    local_downloads = {
        ("funasr/campplus", "campplus_cn_common.bin"): UPSTREAM / "campplus_cn_common.bin",
        ("FunAudioLLM/CosyVoice-300M", "hift.pt"): WORK / "hift.pt",
    }
    implementation.load_custom_model_from_hf = (
        lambda repo_id, model_filename, config_filename=None: str(local_downloads[repo_id, model_filename])
    )

    # The selected preset's content encoder is fixed to a single local directory.
    from unittest.mock import patch

    config = UPSTREAM / "configs/presets/config_dit_mel_seed_uvit_xlsr_tiny.yml"
    args = SimpleNamespace(fp16=True, checkpoint_path=str(WORK / "DiT_uvit_tat_xlsr_ema.pth"),
                           config_path=str(config))
    working_directory = Path.cwd()
    feature_loader = transformers.Wav2Vec2FeatureExtractor.from_pretrained
    model_loader = transformers.Wav2Vec2Model.from_pretrained
    try:
        os.chdir(UPSTREAM)
        with (patch.object(transformers.Wav2Vec2FeatureExtractor, "from_pretrained",
                           lambda _, **kwargs: feature_loader(WORK / "xlsr", local_files_only=True, **kwargs)),
              patch.object(transformers.Wav2Vec2Model, "from_pretrained",
                           lambda _, **kwargs: model_loader(WORK / "xlsr", local_files_only=True, **kwargs))):
            models = implementation.load_models(args)
    finally:
        os.chdir(working_directory)
    torch.set_num_threads(1)
    torch.cuda.synchronize()
    return implementation, models


class TinyStream:
    """Adapt fixed Seed-VC blocks and the upstream SOLA overlap to VoxSolo's PCM session."""

    variable_output = True  # Use the harness's configurable playback prime.
    overlap_frames = RATE * OVERLAP_MS // 1000
    search_frames = RATE * SEARCH_MS // 1000
    shift_frames = RATE * (OVERLAP_MS + SEARCH_MS + RIGHT_MS) // 1000

    def __init__(self, implementation, models, steps, block_ms):
        import torchaudio

        self.implementation = implementation
        self.models = models
        self.steps = steps
        self.block_ms = block_ms
        self.block_frames = RATE * block_ms // 1000
        self.output_capacity_ms = block_ms * 3
        self.torch = implementation.torch
        self.device = implementation.device
        rate = models[-1]["sampling_rate"]
        self.reference = implementation.librosa.load(REFERENCE, sr=rate)[0]
        self.resample_output = torchaudio.transforms.Resample(rate, RATE).to(self.device)
        self.input_16k = self.torch.zeros(
            16 * (ENCODER_HISTORY_MS + OVERLAP_MS + SEARCH_MS + block_ms + RIGHT_MS), device=self.device,
        )
        self.previous_input = np.zeros(RATE * 40 // 1000, dtype=np.float32)
        self.overlap = self.torch.zeros(self.overlap_frames, device=self.device)
        self.ones = self.torch.ones((1, 1, self.overlap_frames), device=self.device)
        self.fade_in = self.torch.sin(0.5 * np.pi * self.torch.linspace(
            0, 1, self.overlap_frames, device=self.device,
        )).square()
        self.fade_out = 1 - self.fade_in
        self.reset()

    def reset(self):
        self.input_16k.zero_()
        self.overlap.zero_()
        self.previous_input.fill(0)
        self.torch.manual_seed(42)

    def process(self, frame):
        if frame.shape != (self.block_frames,):
            raise ValueError(f"Expected {self.block_frames} frames, received {frame.shape}")
        torch = self.torch
        upstream = self.implementation
        with torch.inference_mode():
            # Resample one block plus two 20 ms frames, then discard the first 20 ms.
            tail = np.concatenate((self.previous_input, frame))
            self.previous_input[:] = frame[-len(self.previous_input):]
            tail = upstream.librosa.resample(tail, orig_sr=RATE, target_sr=16000)[320:]
            block16 = self.block_ms * 16
            self.input_16k[:-block16] = self.input_16k[block16:].clone()
            self.input_16k[-len(tail):] = torch.from_numpy(tail).to(self.device)
            result = upstream.custom_infer(
                self.models, self.reference, str(REFERENCE), self.input_16k, block16,
                ENCODER_HISTORY_MS // 20, RIGHT_MS // 20,
                (self.block_ms + OVERLAP_MS + SEARCH_MS) // 20, self.steps, CFG, REFERENCE_S,
                (ENCODER_HISTORY_MS - DIT_HISTORY_MS) / 1000,
            )
            result = self.resample_output(result.float())
            search = result[None, None, :self.overlap_frames + self.search_frames]
            similarity = torch.nn.functional.conv1d(search, self.overlap[None, None, :])
            energy = torch.nn.functional.conv1d(search.square(), self.ones)
            offset = int((similarity / torch.sqrt(energy + 1e-8)).argmax())
            result = result[offset:]
            result[:self.overlap_frames].mul_(self.fade_in).add_(self.overlap * self.fade_out)
            self.overlap.copy_(result[self.block_frames:self.block_frames + self.overlap_frames])
            return result[:self.block_frames].cpu().numpy()

    def memory_stats(self):
        return {"cuda_peak_bytes": self.torch.cuda.max_memory_allocated(),
                "cuda_peak_reserved_bytes": self.torch.cuda.max_memory_reserved()}

    def warmup(self):
        for _ in range(4):
            self.process(np.zeros(self.block_frames, dtype=np.float32))
        self.reset()
        self.torch.cuda.reset_peak_memory_stats()


def convert_recording(stream, source):
    samples, rate = sf.read(source, dtype="float32", always_2d=True)
    samples = samples.mean(axis=1)
    if rate != RATE:
        samples = stream.implementation.librosa.resample(samples, orig_sr=rate, target_sr=RATE)
    frame = stream.block_frames
    padded_size = ((len(samples) + stream.shift_frames + frame - 1) // frame) * frame
    padded = np.pad(samples, (0, padded_size - len(samples)))
    stream.reset()
    stream.torch.cuda.reset_peak_memory_stats()
    durations = []
    rendered = []
    slowest = 0
    start_cpu = process_time()
    start_wall = perf_counter()
    for offset in range(0, padded_size, frame):
        started = perf_counter()
        rendered.append(stream.process(padded[offset:offset + frame]))
        elapsed = (perf_counter() - started) * 1000
        durations.append(elapsed)
        slowest += int(elapsed >= stream.block_ms)
    elapsed = perf_counter() - start_wall
    cpu_core_pct = 100 * (process_time() - start_cpu) / elapsed
    aligned = np.concatenate(rendered)[stream.shift_frames:stream.shift_frames + len(samples)]
    rms = float(np.sqrt(np.mean(np.square(aligned, dtype=np.float64))))
    if not np.isfinite(aligned).all() or rms < 1e-4:
        raise ValueError(f"Invalid or silent output for {source}")
    suffix = "" if (stream.steps, stream.block_ms) == (10, BLOCK_MS) else f"-{stream.steps}-steps-{stream.block_ms}ms"
    out = WORK / f"{source.stem}{suffix}.wav"
    sf.write(out, aligned, RATE, subtype="FLOAT")
    return {"source": str(source), "source_sha256": sha256(source), "output": str(out), "output_sha256": sha256(out),
            "seconds": len(aligned) / RATE, "blocks": len(durations), "elapsed_s": elapsed,
            "processing_ms": distribution(durations), "processing_ms_by_block": durations,
            "blocks_at_or_above_realtime_deadline": slowest, "rms_dbfs": 20 * np.log10(rms),
            "peak": float(np.max(np.abs(aligned))), "audition_alignment_trim_ms": stream.shift_frames * 1000 / RATE,
            "cpu_percent_one_logical_core_average": cpu_core_pct, "memory": working_set(os.getpid()),
            **stream.memory_stats()}


def test_loopback(stream, source, seconds, primes):
    audio = WasapiAudio()
    devices = audio.devices()
    if devices["cable"] is None or devices["virtual_microphone"] is None:
        raise RuntimeError("VB-CABLE is unavailable")
    idle = CableRecording(2)
    with idle.stream(devices["virtual_microphone"]["id"]):
        sleep(0.6)
    if not idle.used or float(np.max(np.abs(idle.data[:idle.used]))) > 0.005:
        raise RuntimeError("VB-CABLE capture is unavailable or is carrying an existing signal")
    runs = []
    for prime in primes:
        stream.reset()
        stream.torch.cuda.reset_peak_memory_stats()
        run = run_case(audio, devices, source, stream, stream.block_ms, prime, seconds)
        run["nominal_model_lookback_from_pcm_ms"] = stream.shift_frames * 1000 / RATE
        # Correlation timestamps use the produced PCM timeline, then restore its known input offset.
        raw = run["matched_timing_ms"]
        run["playback_only_latency_pass"] = run.pop("latency_pass")
        run["input_aligned_matched_timing_ms"] = (
            {key: round(value + run["nominal_model_lookback_from_pcm_ms"], 2) for key, value in raw.items()}
            if raw is not None else None
        )
        aligned = run["input_aligned_matched_timing_ms"]
        run["latency_pass"] = bool(run["clean"] and aligned and aligned["p50"] <= 480 and aligned["p95"] <= 500)
        runs.append(run)
    return runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--steps", type=int, default=10)
    parser.add_argument("--block-ms", type=int, choices=(140, 160, 180), default=BLOCK_MS)
    parser.add_argument("--cable", action="store_true")
    parser.add_argument("--source", nargs="+", choices=("source-22", "source-48"), default=("source-22", "source-48"))
    parser.add_argument("--seconds", type=int, default=20)
    parser.add_argument("--prime-ms", nargs="+", type=int)
    parser.add_argument("--compare-steps", nargs="+", type=int, default=())
    args = parser.parse_args()
    assets = checked_assets()
    started = perf_counter()
    implementation, models = load_tiny()
    stream = TinyStream(implementation, models, args.steps, args.block_ms)
    load_s = perf_counter() - started
    stream.warmup()
    report = {
        "revision": REVISION, "device": stream.torch.cuda.get_device_name(0), "torch": stream.torch.__version__,
        "load_s": load_s, "audio_rate": RATE, "model_rate": models[-1]["sampling_rate"],
        "settings": {"block_ms": args.block_ms, "steps": args.steps, "cfg": CFG, "precision": "FP16 autocast",
                     "reference_seconds": REFERENCE_S, "encoder_history_ms": ENCODER_HISTORY_MS,
                     "dit_history_ms": DIT_HISTORY_MS, "overlap_ms": OVERLAP_MS, "sola_search_ms": SEARCH_MS,
                     "future_ms": RIGHT_MS, "vad": False},
        "reference": str(REFERENCE), "reference_sha256": sha256(REFERENCE), "assets": assets, "runs": [],
    }
    for steps in (args.steps, *args.compare_steps):
        stream.steps = report["settings"]["steps"] = steps
        report["runs"].clear()
        for name in args.source:
            source = SOURCES / (name + ".wav")
            if args.cable:
                primes = args.prime_ms or (args.block_ms,)
                report["runs"].extend(test_loopback(stream, source, args.seconds, primes))
            else:
                report["runs"].append(convert_recording(stream, source))
            suffix = "" if args.block_ms == BLOCK_MS else f"-{args.block_ms}ms"
            if args.cable:
                suffix += f"-cable-{args.seconds}s"
            path = WORK / f"report-{steps}-steps{suffix}.json"
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({key: value for key, value in report["runs"][-1].items()
                              if key not in ("processing_ms_by_block", "correlated_windows")}, ensure_ascii=False),
                  flush=True)


if __name__ == "__main__":
    main()
