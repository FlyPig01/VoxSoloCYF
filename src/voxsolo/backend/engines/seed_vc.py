"""Local Seed-VC v2 file inference with caller-selected settings."""

from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from math import isfinite
from pathlib import Path
import sys
from threading import Event

import numpy as np


@dataclass(frozen=True)
class SeedVcConfig:
    steps: int
    intelligibility: float
    similarity: float
    seed: int = 42

    def __post_init__(self):
        if type(self.steps) is not int or self.steps < 1:
            raise ValueError("Seed-VC inference requires a positive step count")
        if any(not isfinite(value) or value < 0 for value in (self.intelligibility, self.similarity)):
            raise ValueError("Seed-VC guidance values must be finite and nonnegative")


@dataclass(frozen=True)
class SeedVcPaths:
    upstream: Path
    weights: Path

    @classmethod
    def for_app(cls, root: Path):
        if getattr(sys, "frozen", False):
            return cls(root / "worker/runtime/seed-vc", root / "models/base/seed-vc-v2")
        probe = root / ".work/seed-vc-probe"
        return cls(probe / "upstream", probe / "weights")

    def required_file(self, relative: str, *, upstream: bool = False) -> Path:
        path = (self.upstream if upstream else self.weights) / relative
        if not path.is_file():
            raise FileNotFoundError(f"Seed-VC v2 缺少文件 {relative}")
        return path


class _Cancelled(Exception):
    pass


def _wrapper_type(base):
    class PcmWrapper(base):
        def _stream_wave_chunks(self, wave, processed, mel, overlap, parts, previous, last, stream_output):
            if self.cancel.is_set():
                raise _Cancelled
            processed, previous, finished, _, waveform = super()._stream_wave_chunks(
                wave, processed, mel, overlap, parts, previous, last, False,
            )
            if self.progress is not None:
                frames = processed * self.hop_size
                self.progress(1.0 if finished else min(0.99, frames / self.input_frames))
            if waveform is None:
                return processed, previous, finished, None, None
            return processed, previous, finished, b"", waveform

    return PcmWrapper


class SeedVcEngine:
    """Convert files in one worker at a time, with audio held in memory."""

    def __init__(self, paths: SeedVcPaths, *, device: str = "cuda"):
        self.paths = paths
        self.device_name = device
        self.model = None

    def warmup(self, cancel: Event) -> bool:
        if cancel.is_set():
            return False
        if self.model is None:
            self.model = self._load()
        return not cancel.is_set()

    def unload(self):
        if self.model is None:
            return
        import torch

        self.model = None
        if torch.device(self.device_name).type == "cuda":
            torch.cuda.empty_cache()

    def _load(self):
        import hydra
        import torch
        import yaml

        paths = self.paths
        config_path = paths.required_file("configs/v2/vc_wrapper.yaml", upstream=True)
        cfm_path = paths.required_file("Plachta/Seed-VC/v2/cfm_small.pth")
        astral_path = paths.required_file("Plachta/ASTRAL-quantization/bsq2048/bsq2048_light.pth")
        campplus_path = paths.weights / "funasr/campplus/campplus_cn_common.bin"
        if not campplus_path.is_file():
            campplus_path = paths.required_file("campplus_cn_common.bin", upstream=True)
        hubert = paths.required_file("facebook/hubert-large-ll60k/pytorch_model.bin")
        tokenizer = paths.required_file("openai/whisper-small/tokenizer.json")
        vocoder = paths.required_file("nvidia/bigvgan_v2_22khz_80band_256x/bigvgan_generator.pt")

        device = torch.device(self.device_name)
        if device.type == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("当前运行环境无法使用 CUDA 进行 Seed-VC 变声。")

        upstream = str(paths.upstream.resolve())
        if upstream not in sys.path:
            sys.path.insert(0, upstream)
        from modules.v2.vc_wrapper import VoiceConversionWrapper

        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        config["ar"] = config["ar_length_regulator"] = config["content_extractor_narrow"] = None
        config["content_extractor_wide"]["ssl_model_name"] = str(hubert.parent.resolve())
        config["content_extractor_wide"]["tokenizer_name"] = str(tokenizer.parent.resolve())
        config["vocoder"]["pretrained_model_name_or_path"] = str(vocoder.parent.resolve())
        del config["_target_"]
        model = _wrapper_type(VoiceConversionWrapper)(**hydra.utils.instantiate(config))

        checkpoint = torch.load(cfm_path, map_location="cpu", weights_only=True)["net"]
        model.cfm.load_state_dict(model.strip_prefix(checkpoint["cfm"], "module."), strict=False)
        model.cfm_length_regulator.load_state_dict(
            model.strip_prefix(checkpoint["length_regulator"], "module."), strict=False,
        )
        del checkpoint
        model.content_extractor_wide.load_state_dict(
            torch.load(astral_path, map_location="cpu", weights_only=True), strict=False,
        )
        campplus = torch.load(campplus_path, map_location="cpu", weights_only=True)
        model.style_encoder.load_state_dict(campplus, strict=False)
        return model.to(device).eval()

    def convert(
        self, pcm: np.ndarray, sample_rate: int, reference: Path, config: SeedVcConfig,
        cancel: Event, progress: Callable[[float], None] | None = None,
    ) -> np.ndarray | None:
        import librosa
        import soundfile as sf
        import torch

        if cancel.is_set():
            return None
        if pcm.ndim != 1 or not len(pcm) or sample_rate <= 0 or not np.isfinite(pcm).all():
            raise ValueError("请输入有效的单声道音频。")
        reference = reference.resolve(strict=True)
        if not self.warmup(cancel):
            return None

        model = self.model
        device = torch.device(self.device_name)
        source = BytesIO()
        sf.write(source, pcm, sample_rate, format="WAV", subtype="FLOAT")
        source.seek(0)
        model.cancel = cancel
        model.progress = progress
        model.input_frames = len(pcm) * model.sr / sample_rate
        result = None
        devices = [device] if device.type == "cuda" else []
        try:
            with torch.random.fork_rng(devices=devices), torch.inference_mode():
                torch.manual_seed(config.seed)
                for _, waveform in model.convert_voice_with_streaming(
                    source_audio_path=source,
                    target_audio_path=str(reference),
                    diffusion_steps=config.steps,
                    length_adjust=1.0,
                    intelligebility_cfg_rate=config.intelligibility,
                    similarity_cfg_rate=config.similarity,
                    convert_style=False,
                    anonymization_only=False,
                    device=device,
                    dtype=torch.float16 if device.type == "cuda" else torch.float32,
                    stream_output=True,
                ):
                    result = waveform
        except _Cancelled:
            return None
        finally:
            model.progress = None
            model.cancel = None
        if cancel.is_set():
            return None
        if result is None or not len(result) or not np.isfinite(result).all():
            raise RuntimeError("Seed-VC 未生成有效音频。")
        if model.sr != sample_rate:
            result = librosa.resample(result, orig_sr=model.sr, target_sr=sample_rate)
        tolerance = (model.hop_size * sample_rate + model.sr - 1) // model.sr + 1
        if abs(len(result) - len(pcm)) > tolerance:
            raise RuntimeError("Seed-VC 返回的音频长度异常。")
        return librosa.util.fix_length(result, size=len(pcm)).astype(np.float32, copy=False)
