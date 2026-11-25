"""Seed-VC v1 Base 44.1 kHz file and sentence conversion on NVIDIA CUDA."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
import math
from pathlib import Path
import sys
from threading import Event

import numpy as np

from voxsolo.shared.file_pitch import FilePitch


_MODEL_RATE = 44_100
_FEATURE_RATE = 16_000
_MEL_HOP = 512
_CONTEXT_SECONDS = 30
_ENCODER_OVERLAP_SECONDS = 5
_SYNTHESIS_OVERLAP_FRAMES = 16
_REFERENCE_SECONDS = 25
_FILE_STEPS = 50
_SENTENCE_STEPS = 30
_GUIDANCE = 0.7
_SEED = 42
_F0_THRESHOLD = 0.03
_F0_FULL_SECONDS = 60
_F0_WINDOW_SECONDS = 20
_F0_HOP = 160
_WHISPER_HOP = 320
_CONFIG_NAME = "config_dit_mel_seed_uvit_whisper_base_f0_44k.yml"
_CHECKPOINT_NAME = "DiT_seed_v2_uvit_whisper_base_f0_44k_bigvgan_pruned_ft_ema_v2.pth"


@dataclass(frozen=True)
class SeedVcPaths:
    upstream: Path
    weights: Path
    whisper: Path
    speaker: Path

    @classmethod
    def for_app(cls, root: Path):
        packaged = root / "models/base"
        weights = packaged / "seed-vc-v1-base"
        speaker = packaged / "seed-vc-v1-base/campplus_cn_common.bin"
        upstream = root / "worker/runtime/seed-vc"
        if getattr(sys, "frozen", False) or weights.is_dir():
            return cls(upstream, weights, weights / "whisper-small", speaker)

        built = root / "dist/VoxSoloCYF"
        weights = root / ".work/seed-vc-v1-base"
        whisper = weights / "whisper-small"
        if not whisper.is_dir():
            whisper = root / ".work/seed-vc-v1-offline/whisper-small"
        upstream = root / ".work/seed-vc-probe/upstream"
        if not (upstream / "modules/rmvpe.py").is_file():
            upstream = built / "worker/runtime/seed-vc"
        speaker = root / ".work/seed-vc-v1-base/campplus_cn_common.bin"
        if not speaker.is_file():
            speaker = root / ".work/seed-vc-probe/upstream/campplus_cn_common.bin"
        if not speaker.is_file():
            speaker = built / "models/base/seed-vc-v1-base/campplus_cn_common.bin"
        if not speaker.is_file():
            speaker = built / "models/base/seed-vc-v2/funasr/campplus/campplus_cn_common.bin"
        return cls(upstream, weights, whisper, speaker)


@dataclass(frozen=True)
class _BaseModels:
    mel: Callable
    feature_extractor: object
    whisper: object
    rmvpe: object
    speaker: object
    regulator: object
    cfm: object
    vocoder: object


@dataclass(frozen=True)
class _BaseReference:
    mel: object
    f0: object
    style: object
    condition: object


class _Cancelled(Exception):
    pass


def _check_cancel(cancel: Event):
    if cancel.is_set():
        raise _Cancelled


def _pitch_regulator(torch, config):
    nn = torch.nn
    interpolate = nn.functional.interpolate
    mel_min = 1127 * np.log(1 + 50 / 700)
    mel_max = 1127 * np.log(1 + 1100 / 700)
    pitch_scale = (config.n_f0_bins - 2) / (mel_max - mel_min)

    class PitchRegulator(nn.Module):
        """Continuous input with the upstream quantized F0 embedding."""

        def __init__(self):
            super().__init__()
            channels = config.channels
            self.content_in_proj = nn.Linear(config.in_channels, channels)
            self.f0_embedding = nn.Embedding(config.n_f0_bins, channels)
            layers = []
            for _ in config.sampling_ratios:
                layers.extend((nn.Conv1d(channels, channels, 3, padding=1), nn.GroupNorm(1, channels), nn.Mish()))
            self.model = nn.Sequential(*layers, nn.Conv1d(channels, channels, 1))

        def forward(self, content, frames, f0):
            def resize(values):
                return interpolate(values.transpose(1, 2).contiguous(), size=frames, mode="nearest")

            f0_mel = 1127 * (1 + f0 / 700).log()
            coarse = torch.where(f0_mel > 0, f0_mel * pitch_scale - (mel_min * pitch_scale - 1), f0_mel)
            bins = coarse.round().long().clamp_(1, config.n_f0_bins - 1)
            aligned = resize(self.content_in_proj(content)) + resize(self.f0_embedding(bins))
            return self.model(aligned).transpose(1, 2).contiguous()

    return PitchRegulator()


def _load_weights(model, state, *, derived=()):
    expected = model.state_dict()
    compatible = {
        key: value
        for name, value in state.items()
        if (key := name.removeprefix("module.")) in expected and value.shape == expected[key].shape
    }
    missing = set(expected) - compatible.keys() - set(derived)
    if missing:
        raise RuntimeError(f"Seed-VC v1 Base 权重缺少 {', '.join(sorted(missing))}。")
    model.load_state_dict(compatible, strict=not derived)


def _align_pitch(source_f0, reference_f0, pitch: FilePitch):
    voiced_source = source_f0 > 1
    if pitch.mode == "manual":
        if pitch.tenths == 0:
            return source_f0
        shifted = source_f0.clone()
        shifted[voiced_source] *= 2 ** (pitch.tenths / 120)
        return shifted

    voiced_reference = reference_f0 > 1
    shifted = (source_f0 + 1e-5).log()
    if voiced_source.any() and voiced_reference.any():
        target = (reference_f0[voiced_reference] + 1e-5).log().median()
        shifted[voiced_source] += target - shifted[voiced_source].median()
    return shifted.exp()


def _auto_pitch_tenths(source_f0, reference_f0) -> int | None:
    voiced_source = source_f0 > 1
    voiced_reference = reference_f0 > 1
    if not (bool(voiced_source.any()) and bool(voiced_reference.any())):
        return None
    source_center = (source_f0[voiced_source] + 1e-5).log().median()
    target_center = (reference_f0[voiced_reference] + 1e-5).log().median()
    return round(float(target_center - source_center) * 120 / math.log(2))


def _infer_f0(torch, model, wave, cancel):
    _check_cancel(cancel)
    if wave.numel() <= _F0_FULL_SECONDS * _FEATURE_RATE:
        return torch.from_numpy(model.infer_from_audio(wave, thred=_F0_THRESHOLD)).to(wave.device)[None]

    # Keep pitch extraction bounded on long files. One second of context on
    # either side of each section keeps its retained frames away from the seam.
    stride = _F0_WINDOW_SECONDS * _FEATURE_RATE
    pieces = []
    for start in range(0, wave.numel(), stride):
        _check_cancel(cancel)
        end = min(start + stride, wave.numel())
        left = max(0, start - _FEATURE_RATE)
        right = min(end + _FEATURE_RATE, wave.numel())
        f0 = model.infer_from_audio(wave[left:right], thred=_F0_THRESHOLD)
        first = (start - left) // _F0_HOP
        kept = (end - start) // _F0_HOP + (end == wave.numel())
        pieces.append(f0[first:first + kept])
    return torch.from_numpy(np.concatenate(pieces)).to(wave.device)[None]


class SeedVcEngine:
    """Run Base conversion with automatic pitch alignment by default."""

    def __init__(self, paths: SeedVcPaths, *, sentence_mode: bool = False):
        self.paths = paths
        self.sentence_mode = sentence_mode
        self._models: _BaseModels | None = None
        self._reference_cache: tuple[tuple[Path, int, int], _BaseReference] | None = None
        self.last_pitch_tenths: int | None = None

    @property
    def steps(self) -> int:
        return _SENTENCE_STEPS if self.sentence_mode else _FILE_STEPS

    def warmup(self, cancel: Event) -> bool:
        if cancel.is_set():
            return False
        if self._models is None:
            try:
                self._models = self._load(cancel)
            except _Cancelled:
                return False
        return not cancel.is_set()

    def reset(self):
        self._reference_cache = None

    def restore_threads(self):
        """Base conversion restores its own torch thread count."""

    def unload(self):
        self.reset()
        if self._models is not None:
            import torch

            self._models = None
            torch.cuda.empty_cache()

    def _load(self, cancel: Event) -> _BaseModels:
        import torch
        import yaml

        if not torch.cuda.is_available():
            raise RuntimeError("当前运行环境无法使用 CUDA 进行 Seed-VC 变声。")
        paths = self.paths
        weights = paths.weights
        for path in (
            weights / _CONFIG_NAME, weights / _CHECKPOINT_NAME, weights / "rmvpe.pt",
            weights / "bigvgan/config.json", weights / "bigvgan/bigvgan_generator.pt",
            paths.whisper / "config.json", paths.whisper / "preprocessor_config.json",
            paths.whisper / "model.safetensors", paths.speaker,
        ):
            if not path.is_file():
                raise FileNotFoundError(f"Seed-VC v1 Base 缺少 {path.name}。")

        upstream = str(paths.upstream.resolve())
        if upstream not in sys.path:
            sys.path.insert(0, upstream)
        from modules import flow_matching
        from modules.audio import mel_spectrogram
        from modules.bigvgan.bigvgan import BigVGAN
        from modules.campplus.DTDNN import CAMPPlus
        from modules.commons import recursive_munch
        from modules.rmvpe import RMVPE
        from transformers import WhisperFeatureExtractor, WhisperModel

        config = recursive_munch(yaml.safe_load((weights / _CONFIG_NAME).read_text(encoding="utf-8")))
        settings = config.model_params
        spect = config.preprocess_params.spect_params
        regulator_config = settings.length_regulator
        if (
            config.preprocess_params.sr != _MODEL_RATE or spect.hop_length != _MEL_HOP or spect.n_mels != 128
            or not regulator_config.f0_condition or regulator_config.is_discrete or regulator_config.vector_quantize
        ):
            raise ValueError("Seed-VC v1 Base 推理配置无效。")

        flow_matching.tqdm = lambda steps: steps
        cfm = flow_matching.CFM(settings)
        regulator = _pitch_regulator(torch, regulator_config)
        checkpoint = torch.load(weights / _CHECKPOINT_NAME, weights_only=True, map_location="cpu")["net"]
        _load_weights(cfm, checkpoint["cfm"], derived=("estimator.input_pos", "estimator.t_embedder.freqs"))
        _load_weights(regulator, checkpoint["length_regulator"])
        del checkpoint
        cfm.eval().cuda()
        cfm.estimator.setup_caches(max_batch_size=1, max_seq_length=8192)
        regulator.eval().cuda()
        _check_cancel(cancel)

        speaker = CAMPPlus(feat_dim=80, embedding_size=192)
        speaker.load_state_dict(torch.load(paths.speaker, weights_only=True, map_location="cpu"))
        speaker.eval().cuda()

        vocoder = BigVGAN.from_pretrained(
            str(weights / "bigvgan"), local_files_only=True, use_cuda_kernel=False,
        )
        vocoder.remove_weight_norm()
        vocoder.eval().cuda()
        _check_cancel(cancel)

        rmvpe = RMVPE(str(weights / "rmvpe.pt"), is_half=False, device="cuda")
        processor = WhisperFeatureExtractor.from_pretrained(paths.whisper, local_files_only=True)
        whisper = WhisperModel.from_pretrained(paths.whisper, local_files_only=True, torch_dtype=torch.float16)
        del whisper.decoder
        whisper.eval().cuda()

        mel = partial(
            mel_spectrogram, n_fft=spect.n_fft, win_size=spect.win_length, hop_size=spect.hop_length,
            num_mels=spect.n_mels, sampling_rate=_MODEL_RATE, fmin=spect.fmin, fmax=None, center=False,
        )
        _check_cancel(cancel)
        return _BaseModels(mel, processor, whisper, rmvpe, speaker, regulator, cfm, vocoder)

    def convert(
        self, pcm: np.ndarray, sample_rate: int, reference: Path, cancel: Event,
        progress: Callable[[float], None] | None = None, *, pitch: FilePitch = FilePitch(),
    ) -> np.ndarray | None:
        self.last_pitch_tenths = None
        if cancel.is_set():
            return None
        if pcm.ndim != 1 or not len(pcm) or sample_rate <= 0 or not np.isfinite(pcm).all():
            raise ValueError("请输入有效的单声道音频。")
        reference = reference.resolve(strict=True)
        if not self.warmup(cancel):
            return None

        import librosa
        import torch

        model_pcm = librosa.resample(pcm.astype(np.float32, copy=False), orig_sr=sample_rate, target_sr=_MODEL_RATE)
        if len(model_pcm) < _MODEL_RATE // 10:
            model_pcm = np.pad(model_pcm, (0, _MODEL_RATE // 10 - len(model_pcm)))

        report = progress if progress is not None else lambda fraction: None
        threads = torch.get_num_threads()
        torch.set_num_threads(1)
        try:
            with torch.random.fork_rng(devices=[torch.cuda.current_device()]), torch.inference_mode():
                result = self._render(torch, model_pcm, reference, pitch, cancel, report)
        except _Cancelled:
            # Cancellation can skip the CPU copy that normally waits for CUDA work.
            torch.cuda.current_stream().synchronize()
            return None
        finally:
            torch.set_num_threads(threads)

        if cancel.is_set():
            return None
        output = librosa.resample(result, orig_sr=_MODEL_RATE, target_sr=sample_rate)
        tolerance = (_MEL_HOP * sample_rate + _MODEL_RATE - 1) // _MODEL_RATE + 1
        if not np.isfinite(output).all() or len(output) + tolerance < len(pcm):
            raise RuntimeError("Seed-VC v1 Base 返回的音频长度或采样数据异常。")
        output = librosa.util.fix_length(output, size=len(pcm)).astype(np.float32, copy=False)
        if cancel.is_set():
            return None
        report(1.0)
        return output

    def _encode(self, waveform):
        models = self._models
        batch = models.feature_extractor(
            [waveform.cpu().numpy()], return_tensors="pt", return_attention_mask=True, sampling_rate=_FEATURE_RATE,
        )
        features = models.whisper._mask_input_features(batch.input_features, attention_mask=batch.attention_mask)
        encoded = models.whisper.encoder(
            features.to(device=waveform.device, dtype=models.whisper.encoder.dtype),
            output_attentions=False, output_hidden_states=False,
        )
        return encoded.last_hidden_state[:, :waveform.numel() // _WHISPER_HOP + 1].float()

    def _render(self, torch, model_pcm, reference, pitch, cancel, report):
        import torchaudio

        models = self._models
        _check_cancel(cancel)
        # The input may be a read-only buffer owned by the file decoding session.
        audio = torch.tensor(model_pcm, device="cuda")
        source16 = torchaudio.functional.resample(audio, _MODEL_RATE, _FEATURE_RATE)
        overlap = _ENCODER_OVERLAP_SECONDS * _FEATURE_RATE
        window = _CONTEXT_SECONDS * _FEATURE_RATE
        encoded = []
        for start in range(0, source16.numel(), window - overlap):
            _check_cancel(cancel)
            if start and start + overlap >= source16.numel():
                break
            content = self._encode(source16[start:start + window])
            encoded.append(content[:, overlap // _WHISPER_HOP if start else 0:])
            report(0.15 * min(start + window, source16.numel()) / source16.numel())
        prompt = self._reference_features(torch, reference, cancel)
        source_f0 = _infer_f0(torch, models.rmvpe, source16, cancel)
        _check_cancel(cancel)
        shifted_f0 = _align_pitch(source_f0, prompt.f0, pitch)
        self.last_pitch_tenths = (
            _auto_pitch_tenths(source_f0, prompt.f0) if pitch.mode == "auto" else None
        )
        # The official reflected STFT yields one mel frame per full hop in the source.
        condition = models.regulator(torch.cat(encoded, dim=1), audio.numel() // _MEL_HOP, shifted_f0)
        report(0.25)
        return self._synthesize(torch, condition, prompt.condition, prompt.mel, prompt.style, cancel, report)

    def _reference_features(self, torch, reference: Path, cancel: Event) -> _BaseReference:
        _check_cancel(cancel)
        key = None
        if self.sentence_mode:
            stat = reference.stat()
            key = (reference, stat.st_mtime_ns, stat.st_size)
            if self._reference_cache is not None and self._reference_cache[0] == key:
                return self._reference_cache[1]
        features = self._prepare_reference(torch, reference, cancel)
        _check_cancel(cancel)
        if key is not None:
            self._reference_cache = (key, features)
        return features

    def _prepare_reference(self, torch, reference: Path, cancel: Event) -> _BaseReference:
        import librosa
        import torchaudio

        samples, _ = librosa.load(reference, sr=_MODEL_RATE, duration=_REFERENCE_SECONDS)
        _check_cancel(cancel)
        if len(samples) < _MODEL_RATE // 5 or not np.isfinite(samples).all() or np.max(np.abs(samples)) < 1e-4:
            raise ValueError("Seed-VC v1 Base 需要有效的音色参考录音。")
        models = self._models
        prompt = torch.from_numpy(samples).cuda()
        prompt16 = torchaudio.functional.resample(prompt, _MODEL_RATE, _FEATURE_RATE)
        content = self._encode(prompt16)
        mel = models.mel(prompt[None])
        fbank = torchaudio.compliance.kaldi.fbank(
            prompt16[None], num_mel_bins=80, dither=0, sample_frequency=_FEATURE_RATE,
        )
        style = models.speaker((fbank - fbank.mean(dim=0, keepdim=True))[None])
        f0 = _infer_f0(torch, models.rmvpe, prompt16, cancel)
        condition = models.regulator(content, mel.shape[-1], f0)
        return _BaseReference(mel, f0, style, condition)

    def _synthesize(self, torch, condition, prompt_condition, prompt_mel, style, cancel, report):
        models = self._models
        prompt_frames = prompt_mel.shape[-1]
        source_frames = condition.shape[1]
        window = _MODEL_RATE // _MEL_HOP * _CONTEXT_SECONDS - prompt_frames
        stride = window - _SYNTHESIS_OVERLAP_FRAMES
        overlap = _SYNTHESIS_OVERLAP_FRAMES * _MEL_HOP
        fade_in = np.sin(np.linspace(0, np.pi / 2, overlap)) ** 2
        output = np.empty(source_frames * _MEL_HOP, dtype=np.float32)
        torch.cuda.manual_seed(_SEED)
        for start in range(0, source_frames, stride):
            _check_cancel(cancel)
            stop = min(start + window, source_frames)
            context = torch.cat((prompt_condition, condition[:, start:stop]), dim=1)
            lengths = torch.tensor([context.shape[1]], device="cuda")
            with torch.autocast(device_type="cuda", dtype=torch.float16):
                mel = models.cfm.inference(
                    context, lengths, prompt_mel, style, None, n_timesteps=self.steps, inference_cfg_rate=_GUIDANCE,
                )
            _check_cancel(cancel)
            wave = models.vocoder(mel[:, :, prompt_frames:].float()).reshape(-1).float().cpu().numpy()
            if len(wave) != (stop - start) * _MEL_HOP or not np.isfinite(wave).all():
                raise RuntimeError("Seed-VC v1 Base 返回的音频长度或采样数据异常。")
            offset = start * _MEL_HOP
            count = min(overlap, len(wave))
            if start:
                wave[:count] = wave[:count] * fade_in[:count] + output[offset:offset + count] * (1 - fade_in[:count])
            output[offset:offset + len(wave)] = wave
            report(0.25 + 0.73 * stop / source_frames)
            if stop == source_frames:
                break
        return output
