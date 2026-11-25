"""Seed-VC v1 Tiny streaming conversion on NVIDIA CUDA."""

from dataclasses import dataclass
from functools import partial
from math import ceil
from pathlib import Path
import sys
from threading import Event

import numpy as np

from .tiny_output_protection import TinyOutputProtection

RATE = 48000
FEATURE_RATE = 16000
FRAME_MS = 20
BLOCK_MS = 320
OVERLAP_MS = 40
SEARCH_MS = 20
RIGHT_MS = 80
ENCODER_HISTORY_MS = 2500
DIT_HISTORY_MS = 500
REFERENCE_SECONDS = 3
STEPS = 20
GUIDANCE = 0.7
SOURCE_NORMALIZATION_RMS_FLOOR = 0.003
WAV2VEC_NORMALIZATION_EPSILON = 1e-7


@dataclass(frozen=True)
class SeedVcTinyPaths:
    upstream: Path
    weights: Path

    @classmethod
    def for_app(cls, root: Path):
        if getattr(sys, "frozen", False) or (root / "worker/runtime/seed-vc").is_dir():
            return cls(root / "worker/runtime/seed-vc", root / "models/base/seed-vc-v1-tiny")
        upstream = root / ".work/seed-vc-probe/upstream"
        weights = root / ".work/seed-vc-v1-tiny"
        if upstream.is_dir() and weights.is_dir():
            return cls(upstream, weights)
        bundle = root / "dist/VoxSoloCYF"
        if (bundle / "models/base/seed-vc-v1-tiny").is_dir():
            return cls(bundle / "worker/runtime/seed-vc", bundle / "models/base/seed-vc-v1-tiny")
        return cls(upstream, weights)

    def required_file(self, relative: str, *, upstream: bool = False) -> Path:
        path = (self.upstream if upstream else self.weights) / relative
        if not path.is_file():
            raise FileNotFoundError(f"Seed-VC Tiny 缺少文件 {relative}")
        return path

    def speaker_checkpoint(self) -> Path:
        for path in (
            self.weights / "campplus_cn_common.bin",
            self.upstream / "campplus_cn_common.bin",
            # Older bundles kept this shared speaker encoder alongside v2.
            self.weights.parent / "seed-vc-v2/funasr/campplus/campplus_cn_common.bin",
        ):
            if path.is_file():
                return path
        raise FileNotFoundError("Seed-VC Tiny 缺少 CAMPPlus 音色模型。")


def _length_regulator(torch, config):
    """Use the continuous path of the pinned Seed-VC length regulator."""
    nn = torch.nn

    class ContinuousRegulator(nn.Module):
        def __init__(self):
            super().__init__()
            self.content_in_proj = nn.Linear(config.in_channels, config.channels)
            layers = []
            for _ in config.sampling_ratios:
                layers.extend((nn.Conv1d(config.channels, config.channels, 3, padding=1),
                               nn.GroupNorm(1, config.channels), nn.Mish()))
            layers.append(nn.Conv1d(config.channels, config.channels, 1))
            self.model = nn.Sequential(*layers)

        def forward(self, features, frames):
            samples = self.content_in_proj(features).transpose(1, 2).contiguous()
            samples = nn.functional.interpolate(samples, size=frames, mode="nearest")
            return self.model(samples).transpose(1, 2).contiguous()

    return ContinuousRegulator()


def _read_reference(path, sample_rate):
    import soundfile as sf
    import soxr

    with sf.SoundFile(path) as source:
        rate = source.samplerate
        samples = source.read(int((REFERENCE_SECONDS + 0.05) * rate), dtype="float32")
    if samples.ndim == 2:
        samples = samples.T.mean(axis=0)
    if rate != sample_rate and len(samples):
        length = ceil(len(samples) * sample_rate / rate)
        samples = soxr.resample(samples, rate, sample_rate, quality="HQ")
        # Preserve the previous loader's ceiling-length convention for short references.
        if len(samples) < length:
            samples = np.pad(samples, (0, length - len(samples)))
    return samples[:sample_rate * REFERENCE_SECONDS]


def _load_models(paths, torch, device):
    import yaml
    from transformers import Wav2Vec2FeatureExtractor, Wav2Vec2Model

    config_path = paths.required_file("configs/presets/config_dit_mel_seed_uvit_xlsr_tiny.yml", upstream=True)
    vocoder_path = paths.required_file("configs/hifigan.yml", upstream=True)
    seed_checkpoint = paths.required_file("DiT_uvit_tat_xlsr_ema.pth")
    vocoder_checkpoint = paths.required_file("hift.pt")
    speaker_checkpoint = paths.speaker_checkpoint()
    encoder = paths.required_file("xlsr/pytorch_model.bin").parent
    paths.required_file("xlsr/config.json")
    paths.required_file("xlsr/preprocessor_config.json")
    upstream = str(paths.upstream.resolve())
    if upstream not in sys.path:
        sys.path.insert(0, upstream)

    from modules.audio import mel_spectrogram
    from modules.campplus.DTDNN import CAMPPlus
    from modules.commons import recursive_munch
    from modules import flow_matching
    from modules.hifigan.f0_predictor import ConvRNNF0Predictor
    from modules.hifigan.generator import HiFTGenerator

    # Keep upstream progress output out of the worker's protocol channel.
    flow_matching.tqdm = lambda steps: steps
    config = recursive_munch(yaml.safe_load(config_path.read_text(encoding="utf-8")))
    regulator_config = config.model_params.length_regulator
    if regulator_config.is_discrete or regulator_config.vector_quantize or regulator_config.f0_condition:
        raise ValueError("Seed-VC Tiny 音频对齐配置无效。")
    regulator = _length_regulator(torch, regulator_config)
    cfm = flow_matching.CFM(config.model_params)
    state = torch.load(seed_checkpoint, weights_only=True, map_location="cpu")["net"]
    cfm_state = {key.removeprefix("module."): value for key, value in state["cfm"].items()}
    # These fixed buffers are generated by the pinned CFM implementation.
    derived = cfm.state_dict()
    for key in ("estimator.input_pos", "estimator.t_embedder.freqs"):
        cfm_state[key] = derived[key]
    cfm.load_state_dict(cfm_state)
    cfm.eval().to(device)
    cfm.estimator.setup_caches(max_batch_size=1, max_seq_length=8192)
    regulator_state = {key.removeprefix("module."): value for key, value in state["length_regulator"].items()}
    # These weights are only used by the discrete and quantized paths.
    ignored = ("mask_token", "embedding.weight", "extra_codebooks.0.weight", "extra_codebook_mask_tokens.0")
    regulator.load_state_dict({key: value for key, value in regulator_state.items() if key not in ignored})
    regulator.eval().to(device)
    del state, cfm_state, regulator_state

    hift = yaml.safe_load(vocoder_path.read_text(encoding="utf-8"))
    vocoder = HiFTGenerator(**hift["hift"], f0_predictor=ConvRNNF0Predictor(**hift["f0_predictor"]))
    vocoder.load_state_dict(torch.load(vocoder_checkpoint, weights_only=True, map_location="cpu"))
    vocoder.eval().to(device)
    speaker = CAMPPlus(feat_dim=80, embedding_size=192)
    speaker.load_state_dict(torch.load(speaker_checkpoint, weights_only=True, map_location="cpu"))
    speaker.eval().to(device)
    feature_extractor = Wav2Vec2FeatureExtractor.from_pretrained(encoder, local_files_only=True)
    content_encoder = Wav2Vec2Model.from_pretrained(encoder, local_files_only=True)
    content_encoder.encoder.layers = content_encoder.encoder.layers[:config.model_params.speech_tokenizer.output_layer]
    content_encoder.eval().half().to(device)

    params = config.preprocess_params
    spect = params.spect_params
    mel = partial(mel_spectrogram, n_fft=spect.n_fft, win_size=spect.win_length, hop_size=spect.hop_length,
                  num_mels=spect.n_mels, sampling_rate=params.sr, fmin=spect.fmin, fmax=spect.fmax, center=False)
    return params.sr, spect.hop_length, mel, feature_extractor, content_encoder, speaker, regulator, cfm, vocoder


class SeedVcTinyEngine:
    """Load the voice reference once, then convert fixed chunks with rolling context."""

    sample_rate = RATE
    block_ms = BLOCK_MS
    variable_output = True
    fallback_on_block_overrun = True
    output_prime_ms = BLOCK_MS
    output_capacity_ms = BLOCK_MS * 3
    output_hold_ms = 340
    frames = RATE * BLOCK_MS // 1000
    overlap_frames = RATE * OVERLAP_MS // 1000
    search_frames = RATE * SEARCH_MS // 1000

    def __init__(self, paths: SeedVcTinyPaths, reference: Path, *, right_ms: int = RIGHT_MS,
                 steps: int = STEPS, protection_preroll_ms: int = 120):
        if type(right_ms) is not int or right_ms not in (20, 40, 60, 80) or type(steps) is not int or steps not in (10, 12, 16, 20):
            raise ValueError("Seed-VC Tiny 实时配置无效。")
        self.paths = paths
        self.reference = reference
        self.right_ms = right_ms
        self.steps = steps
        self.protection_preroll_ms = protection_preroll_ms
        self.torch = None
        self._torch_threads = None
        self._stream = None
        self._warm = False

    def warmup(self, cancel: Event) -> bool:
        if cancel.is_set():
            return False
        import torch

        if not torch.cuda.is_available():
            raise RuntimeError("当前运行环境无法使用 NVIDIA CUDA 进行实时变声。")
        self.torch = torch
        if self._torch_threads is None:
            self._torch_threads = torch.get_num_threads()
            torch.set_num_threads(1)
        try:
            if self._stream is None:
                self._stream = _TinyStream(self.paths, self.reference, torch, right_ms=self.right_ms,
                                           steps=self.steps, protection_preroll_ms=self.protection_preroll_ms)
            torch.cuda.reset_peak_memory_stats()
            if not self._warm:
                silence = np.zeros(self.frames, dtype=np.float32)
                for _ in range(4):
                    if cancel.is_set():
                        return False
                    self.process(silence)
                self._warm = True
            return not cancel.is_set()
        finally:
            self.reset()
            if not self._warm or cancel.is_set():
                self.restore_threads()

    def process(self, samples: np.ndarray) -> np.ndarray:
        if self._stream is None:
            raise RuntimeError("Seed-VC Tiny 尚未加载。")
        if samples.shape != (self.frames,):
            raise ValueError(f"Seed-VC Tiny 需要 {self.frames} 帧输入。")
        with self.torch.inference_mode():
            return self._stream.process(samples)

    def reset(self):
        if self._stream is not None:
            self._stream.reset()

    def memory_stats(self):
        if self._stream is None:
            return {"cuda_allocated_bytes": 0, "cuda_reserved_bytes": 0, "cuda_peak_bytes": 0}
        cuda = self.torch.cuda
        return {"cuda_allocated_bytes": cuda.memory_allocated(), "cuda_reserved_bytes": cuda.memory_reserved(),
                "cuda_peak_bytes": cuda.max_memory_allocated()}

    def restore_threads(self):
        if self._torch_threads is not None:
            self.torch.set_num_threads(self._torch_threads)
            self._torch_threads = None

    def unload(self):
        self.restore_threads()
        self._stream = None
        self._warm = False
        if self.torch is not None and self.torch.cuda.is_initialized():
            self.torch.cuda.empty_cache()


class _TinyStream:
    def __init__(self, paths, reference, torch, *, right_ms, steps, protection_preroll_ms):
        import soxr
        import torchaudio

        self.torch = torch
        self.resample_input = partial(soxr.resample, in_rate=RATE, out_rate=FEATURE_RATE, quality="HQ")
        self.device = torch.device("cuda")
        self.right_ms = right_ms
        self.steps = steps
        self.frames = SeedVcTinyEngine.frames
        self.overlap_frames = SeedVcTinyEngine.overlap_frames
        self.search_frames = SeedVcTinyEngine.search_frames
        (self.rate, self.hop, self.mel, self.feature_extractor, self.content_encoder, self.speaker,
         self.regulator, self.cfm, self.vocoder) = _load_models(paths, torch, self.device)
        self.resample_output = torchaudio.transforms.Resample(self.rate, RATE).to(self.device)
        self.source_window = np.zeros(FEATURE_RATE * (ENCODER_HISTORY_MS + OVERLAP_MS + SEARCH_MS + BLOCK_MS
                                                     + right_ms) // 1000, dtype=np.float32)
        self.previous_input = np.zeros(RATE * 2 * FRAME_MS // 1000, dtype=np.float32)
        self.source_history = np.zeros(RATE * (OVERLAP_MS + SEARCH_MS + right_ms) // 1000, dtype=np.float32)
        self.output_protection = TinyOutputProtection(RATE, pre_roll_ms=protection_preroll_ms)
        self.source_offset_frames = len(self.source_history)
        self.previous_output = torch.zeros(self.overlap_frames, device=self.device)
        self.overlap_weights = torch.ones((1, 1, self.overlap_frames), device=self.device)
        self.fade_in = torch.sin(0.5 * np.pi * torch.linspace(0, 1, self.overlap_frames, device=self.device)).square()
        self.fade_out = 1 - self.fade_in

        reference = _read_reference(reference, self.rate)
        if len(reference) < self.rate // 5 or not np.isfinite(reference).all() or np.max(np.abs(reference)) < 1e-4:
            raise ValueError("Seed-VC Tiny 需要有效的音色参考录音。")
        with torch.inference_mode():
            voice = torch.from_numpy(reference).to(self.device)
            voice16 = torchaudio.functional.resample(voice, self.rate, FEATURE_RATE)
            self.prompt_mel = self.mel(voice[None])
            features = torchaudio.compliance.kaldi.fbank(voice16[None], num_mel_bins=80, dither=0,
                                                       sample_frequency=FEATURE_RATE)
            self.style = self.speaker((features - features.mean(dim=0, keepdim=True))[None])
            content = self._encode(voice16.cpu().numpy())
            self.prompt_condition = self.regulator(content, self.prompt_mel.shape[-1])

    def _encode(self, samples, *, limit_source_gain=False):
        batch = self.feature_extractor([samples], return_tensors="pt", return_attention_mask=True,
                                       padding=True, sampling_rate=FEATURE_RATE)
        if limit_source_gain:
            variance = float(samples.var())
            floor_variance = SOURCE_NORMALIZATION_RMS_FLOOR ** 2
            if variance < floor_variance:
                # Undo excessive unit-variance gain on near-silent source windows.
                gain = np.sqrt((variance + WAV2VEC_NORMALIZATION_EPSILON)
                               / (floor_variance + WAV2VEC_NORMALIZATION_EPSILON))
                batch.input_values.mul_(float(gain))
        batch = batch.to(self.device)
        return self.content_encoder(batch.input_values.half()).last_hidden_state.float()

    def reset(self):
        self.source_window.fill(0)
        self.previous_input.fill(0)
        self.source_history.fill(0)
        self.output_protection.reset()
        self.previous_output.zero_()
        self.source_offset_frames = len(self.source_history)

    def process(self, samples):
        torch = self.torch
        # Preserve 20 ms of resampler overlap and the encoder's rolling context.
        buffered = np.concatenate((self.previous_input, samples))
        self.previous_input[:] = samples[-len(self.previous_input):]
        converted = self.resample_input(buffered)
        tail = converted[FEATURE_RATE * FRAME_MS // 1000:]
        block16 = FEATURE_RATE * BLOCK_MS // 1000
        self.source_window[:-block16] = self.source_window[block16:]
        self.source_window[-len(tail):] = tail

        content = self._encode(self.source_window, limit_source_gain=True)[
            :, (ENCODER_HISTORY_MS - DIT_HISTORY_MS) // FRAME_MS:]
        output_ms = BLOCK_MS + OVERLAP_MS + SEARCH_MS
        target_frames = (DIT_HISTORY_MS + output_ms + self.right_ms) * self.rate // (1000 * self.hop)
        source_condition = self.regulator(content, target_frames)
        condition = torch.cat((self.prompt_condition, source_condition), dim=1)
        lengths = torch.tensor([condition.shape[1]], device=self.device)
        with torch.autocast(device_type="cuda", dtype=torch.float16):
            mel = self.cfm.inference(condition, lengths, self.prompt_mel, self.style, None,
                                     n_timesteps=self.steps, inference_cfg_rate=GUIDANCE)
            waveform = self.vocoder(mel[:, :, self.prompt_mel.shape[-1]:]).squeeze()
        output_frames = output_ms * self.rate // 1000
        right_frames = self.right_ms * self.rate // 1000
        output = self.resample_output(waveform[-output_frames - right_frames:-right_frames].float())

        # SOLA finds the best aligned overlap before blending consecutive chunks.
        search = output[None, None, :self.overlap_frames + self.search_frames]
        similarity = torch.nn.functional.conv1d(search, self.previous_output[None, None, :])
        energy = torch.nn.functional.conv1d(search.square(), self.overlap_weights)
        offset = int((similarity / torch.sqrt(energy + 1e-8)).argmax())
        output = output[offset:]
        output[:self.overlap_frames].mul_(self.fade_in).add_(self.previous_output * self.fade_out)
        self.previous_output.copy_(output[self.frames:self.frames + self.overlap_frames])

        # The synthesized window starts in the preceding input block. Align
        # the speech detector to the samples selected by the same SOLA offset.
        source = np.concatenate((self.source_history, samples))
        self.source_history[:] = source[-len(self.source_history):]
        self.source_offset_frames = len(self.source_history) - offset
        return self.output_protection.process(source[offset:offset + self.frames], output[:self.frames].cpu().numpy())
