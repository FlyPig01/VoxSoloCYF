"""Seed-VC v1.0 98M small model for the GPU real-time PTT path."""

from dataclasses import dataclass
from pathlib import Path
import sys
from threading import Event
import types

import numpy as np


_MODEL_RATE = 22050
_STEPS = 25
_CFG_RATE = 0.7


@dataclass(frozen=True)
class SeedVcSmallPaths:
    upstream: Path
    model_dir: Path
    checkpoint: Path
    config: Path
    bigvgan: Path
    whisper: Path
    campplus: Path

    @classmethod
    def for_app(cls, root: Path):
        packaged = root / "models/base/seed-vc-v1-small"
        if packaged.is_dir():
            weights = packaged
            checkpoint = packaged / "DiT_seed_v2_uvit_whisper_small_wavenet_bigvgan_pruned.pth"
            config = packaged / "config_dit_mel_seed_uvit_whisper_small_wavenet.yml"
        else:
            weights = root / ".work/seed-v1-small"
            checkpoint = weights / "checkpoints/DiT_seed_v2_uvit_whisper_small_wavenet_bigvgan_pruned.pth"
            config = weights / "repo/configs/presets/config_dit_mel_seed_uvit_whisper_small_wavenet.yml"
        upstream = root / "worker/runtime/seed-vc"
        if not (upstream / "modules/flow_matching.py").is_file():
            upstream = root / ".work/seed-v1-small/repo"
        base = root / "models/base/seed-vc-v1-base"
        whisper = base / "whisper-small"
        campplus = base / "campplus_cn_common.bin"
        if not whisper.is_dir():
            whisper = root / ".work/seed-v1-small/whisper-small"
        if not campplus.is_file():
            campplus = root / ".work/seed-v1-small/campplus_cn_common.bin"
        return cls(upstream, weights, checkpoint, config, weights / "bigvgan", whisper, campplus)


class _Cancelled(Exception):
    pass


def _check(cancel):
    if cancel.is_set():
        raise _Cancelled


class _InterpolateRegulator:
    """The official v1 small length regulator without the optional DAC import."""

    @staticmethod
    def build(torch):
        nn = torch.nn
        F = torch.nn.functional

        class InterpolateRegulator(nn.Module):
            def __init__(self, channels, sampling_ratios, is_discrete=False, in_channels=None,
                         vector_quantize=False, codebook_size=1024, out_channels=None, groups=1,
                         n_codebooks=1, quantizer_dropout=0.0, f0_condition=False, n_f0_bins=512):
                super().__init__()
                if vector_quantize:
                    raise RuntimeError("v1 small 不支持向量量化分支。")
                self.sampling_ratios = sampling_ratios
                out_channels = out_channels or channels
                model = nn.ModuleList([])
                if len(sampling_ratios) > 0:
                    self.interpolate = True
                    for _ in sampling_ratios:
                        model.extend((nn.Conv1d(channels, channels, 3, 1, 1), nn.GroupNorm(groups, channels), nn.Mish()))
                else:
                    self.interpolate = False
                model.append(nn.Conv1d(channels, out_channels, 1, 1))
                self.model = nn.Sequential(*model)
                self.embedding = nn.Embedding(codebook_size, channels)
                self.is_discrete = is_discrete
                self.mask_token = nn.Parameter(torch.zeros(1, channels))
                self.n_codebooks = n_codebooks
                if n_codebooks > 1:
                    self.extra_codebooks = nn.ModuleList([nn.Embedding(codebook_size, channels) for _ in range(n_codebooks - 1)])
                    self.extra_codebook_mask_tokens = nn.ParameterList([
                        nn.Parameter(torch.zeros(1, channels)) for _ in range(n_codebooks - 1)
                    ])
                self.quantizer_dropout = quantizer_dropout
                if f0_condition:
                    self.f0_embedding = nn.Embedding(n_f0_bins, channels)
                    self.f0_condition = f0_condition
                    self.n_f0_bins = n_f0_bins
                    self.f0_bins = torch.arange(2, 1024, 1024 // n_f0_bins)
                    self.f0_mask = nn.Parameter(torch.zeros(1, channels))
                else:
                    self.f0_condition = False
                if not is_discrete:
                    self.content_in_proj = nn.Linear(in_channels, channels)

            def forward(self, x, ylens=None, n_quantizers=None, f0=None):
                if self.training:
                    n_quantizers = torch.ones((x.shape[0],)) * self.n_codebooks
                    dropout = torch.randint(1, self.n_codebooks + 1, (x.shape[0],))
                    n_dropout = int(x.shape[0] * self.quantizer_dropout)
                    n_quantizers[:n_dropout] = dropout[:n_dropout]
                    n_quantizers = n_quantizers.to(x.device)
                else:
                    n_quantizers = torch.ones((x.shape[0],), device=x.device) * (self.n_codebooks if n_quantizers is None else n_quantizers)
                if self.is_discrete:
                    if self.n_codebooks > 1:
                        x_emb = self.embedding(x[:, 0])
                        for i, emb in enumerate(self.extra_codebooks):
                            x_emb = x_emb + (n_quantizers > i + 1)[..., None, None] * emb(x[:, i + 1])
                        x = x_emb
                    else:
                        x = self.embedding(x[:, 0] if len(x.size()) > 2 else x)
                else:
                    x = self.content_in_proj(x)
                from modules.commons import sequence_mask
                mask = sequence_mask(ylens).unsqueeze(-1)
                if self.interpolate:
                    x = F.interpolate(x.transpose(1, 2).contiguous(), size=int(ylens.max()), mode="nearest")
                else:
                    x = x.transpose(1, 2).contiguous()
                    mask = mask[:, :x.size(2), :]
                    ylens = ylens.clamp(max=x.size(2)).long()
                out = self.model(x).transpose(1, 2).contiguous()
                return out * mask, ylens, None, None, None

        return InterpolateRegulator


class SeedVcSmallEngine:
    """Official v1.0 98M / 22.05 kHz model with the app's file/PTT interface."""

    def __init__(self, paths: SeedVcSmallPaths):
        self.paths = paths
        self._models = None

    @property
    def steps(self):
        return _STEPS

    def warmup(self, cancel: Event) -> bool:
        if cancel.is_set():
            return False
        if self._models is None:
            try:
                self._models = self._load(cancel)
            except _Cancelled:
                return False
        return not cancel.is_set()

    def _load(self, cancel):
        import torch
        from transformers import AutoFeatureExtractor, WhisperModel

        upstream = str(self.paths.upstream.resolve())
        if upstream not in sys.path:
            sys.path.insert(0, upstream)
        module = types.ModuleType("modules.length_regulator")
        module.InterpolateRegulator = _InterpolateRegulator.build(torch)
        sys.modules["modules.length_regulator"] = module
        from modules.audio import mel_spectrogram
        from modules.bigvgan import bigvgan
        from modules.campplus.DTDNN import CAMPPlus
        from modules.commons import build_model, load_checkpoint, recursive_munch

        import yaml
        config = yaml.safe_load(self.paths.config.read_text(encoding="utf-8"))
        model_params = recursive_munch(config["model_params"])
        model_params.dit_type = "DiT"
        model = build_model(model_params, stage="DiT")
        model, _, _, _ = load_checkpoint(
            model, None, str(self.paths.checkpoint), load_only_params=True, ignore_modules=[], is_distributed=False,
        )
        for key in model:
            model[key].eval()
            model[key].to("cuda")
        model.cfm.estimator.setup_caches(max_batch_size=1, max_seq_length=8192)
        _check(cancel)

        whisper = WhisperModel.from_pretrained(str(self.paths.whisper), torch_dtype=torch.float16).to("cuda")
        del whisper.decoder
        feature_extractor = AutoFeatureExtractor.from_pretrained(str(self.paths.whisper))
        _check(cancel)
        campplus = CAMPPlus(feat_dim=80, embedding_size=192)
        campplus.load_state_dict(torch.load(str(self.paths.campplus), map_location="cpu"))
        campplus.eval().to("cuda")
        _check(cancel)
        vocoder = bigvgan.BigVGAN.from_pretrained(str(self.paths.bigvgan), use_cuda_kernel=False)
        vocoder.remove_weight_norm()
        vocoder = vocoder.eval().to("cuda")
        _check(cancel)
        spectral = config["preprocess_params"]["spect_params"]
        fmax_raw = spectral.get("fmax", None)
        fmax = None if fmax_raw is None or str(fmax_raw).casefold() == "none" else float(fmax_raw)
        def mel_fn(x):
            return mel_spectrogram(
                x, n_fft=spectral["n_fft"], win_size=spectral["win_length"],
                hop_size=spectral["hop_length"], num_mels=spectral["n_mels"],
                sampling_rate=config["preprocess_params"]["sr"],
                fmin=spectral.get("fmin", 0), fmax=fmax, center=False,
            )
        return {"model": model, "whisper": whisper, "feature": feature_extractor,
                "campplus": campplus, "vocoder": vocoder, "mel": mel_fn, "config": config}

    def _semantic(self, torch, waves_16k):
        models = self._models
        inputs = models["feature"](
            [waves_16k.squeeze(0).cpu().numpy()], return_tensors="pt",
            return_attention_mask=True, sampling_rate=16000,
        )
        features = models["whisper"]._mask_input_features(
            inputs.input_features, attention_mask=inputs.attention_mask,
        ).to("cuda")
        with torch.no_grad():
            outputs = models["whisper"].encoder(
                features.to(models["whisper"].encoder.dtype), head_mask=None,
                output_attentions=False, output_hidden_states=False, return_dict=True,
            )
        return outputs.last_hidden_state.to(torch.float32)[:, :waves_16k.size(-1) // 320 + 1]

    def convert(self, pcm, sample_rate, reference, cancel, progress=None, pitch=None):
        if pcm.ndim != 1 or not len(pcm) or sample_rate <= 0 or not np.isfinite(pcm).all():
            raise ValueError("请输入有效的单声道音频。")
        if not self.warmup(cancel):
            return None
        import librosa
        import torch
        import torchaudio

        report = progress if progress is not None else lambda _fraction: None
        target, _ = librosa.load(str(Path(reference).resolve()), sr=_MODEL_RATE, duration=25)
        if cancel.is_set():
            return None
        if len(target) < _MODEL_RATE // 5 or not np.isfinite(target).all() or np.max(np.abs(target)) < 1e-4:
            raise ValueError("Seed-VC 小模型需要有效的音色参考录音。")
        model_pcm = librosa.resample(pcm.astype(np.float32, copy=False), orig_sr=sample_rate, target_sr=_MODEL_RATE)
        if len(model_pcm) < _MODEL_RATE // 10:
            model_pcm = np.pad(model_pcm, (0, _MODEL_RATE // 10 - len(model_pcm)))

        models = self._models
        config = models["config"]
        sr = config["preprocess_params"]["sr"]
        hop_length = config["preprocess_params"]["spect_params"]["hop_length"]
        threads = torch.get_num_threads()
        torch.set_num_threads(1)
        try:
            with torch.random.fork_rng(devices=[torch.cuda.current_device()]), torch.inference_mode():
                source = torch.tensor(model_pcm, device="cuda")[None]
                ref = torch.tensor(target, device="cuda")[None]
                source16 = torchaudio.functional.resample(source, sr, 16000)
                ref16 = torchaudio.functional.resample(ref, sr, 16000)
                _check(cancel)
                source_alt = self._semantic(torch, source16)
                source_ref = self._semantic(torch, ref16)
                _check(cancel)
                mel = models["mel"](source)
                mel2 = models["mel"](ref)
                target_lengths = torch.LongTensor([int(mel.size(2))]).to("cuda")
                target_ref_lengths = torch.LongTensor([mel2.size(2)]).to("cuda")
                fbank = torchaudio.compliance.kaldi.fbank(
                    ref16, num_mel_bins=80, dither=0, sample_frequency=16000,
                )
                fbank = fbank - fbank.mean(dim=0, keepdim=True)
                style = models["campplus"](fbank.unsqueeze(0))
                cond, _, _, _, _ = models["model"].length_regulator(
                    source_alt, ylens=target_lengths, n_quantizers=3, f0=None,
                )
                prompt, _, _, _, _ = models["model"].length_regulator(
                    source_ref, ylens=target_ref_lengths, n_quantizers=3, f0=None,
                )
                _check(cancel)
                max_context_window = sr // hop_length * 30
                overlap_frames = 16
                overlap_wave = overlap_frames * hop_length
                max_source_window = max_context_window - mel2.size(2)
                if max_source_window <= 0:
                    raise RuntimeError("参考录音过长，无法启动 Seed-VC 小模型。")
                processed = 0
                chunks = []
                while processed < cond.size(1):
                    chunk = cond[:, processed:processed + max_source_window]
                    last = processed + max_source_window >= cond.size(1)
                    cat_condition = torch.cat([prompt, chunk], dim=1)
                    with torch.autocast(device_type="cuda", dtype=torch.float16):
                        vc_target = models["model"].cfm.inference(
                            cat_condition, torch.LongTensor([cat_condition.size(1)]).to("cuda"),
                            mel2, style, None, _STEPS, inference_cfg_rate=_CFG_RATE,
                        )
                        vc_target = vc_target[:, :, mel2.size(-1):]
                    wave = models["vocoder"](vc_target.float()).squeeze()[None, :]
                    if processed == 0:
                        if last:
                            chunks.append(wave[0].cpu().numpy())
                            break
                        chunks.append(wave[0, :-overlap_wave].cpu().numpy())
                        previous = wave[0, -overlap_wave:]
                        processed += vc_target.size(2) - overlap_frames
                    elif last:
                        chunks.append(_crossfade(previous.cpu().numpy(), wave[0].cpu().numpy(), overlap_wave))
                        break
                    else:
                        chunks.append(_crossfade(previous.cpu().numpy(), wave[0, :-overlap_wave].cpu().numpy(), overlap_wave))
                        previous = wave[0, -overlap_wave:]
                        processed += vc_target.size(2) - overlap_frames
                    report(0.25 + 0.7 * min(processed, cond.size(1)) / cond.size(1))
                    _check(cancel)
                result = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        except _Cancelled:
            return None
        finally:
            torch.set_num_threads(threads)

        if cancel.is_set():
            return None
        output = librosa.resample(result.astype(np.float32), orig_sr=sr, target_sr=sample_rate)
        output = librosa.util.fix_length(output, size=len(pcm)).astype(np.float32, copy=False)
        report(1.0)
        return output

    def unload(self):
        self._models = None
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:
            pass

    def restore_threads(self):
        return None


def _crossfade(a, b, overlap):
    if overlap <= 0:
        return np.concatenate([a, b])
    a = np.asarray(a, dtype=np.float32)
    b = np.asarray(b, dtype=np.float32)
    count = min(overlap, len(a), len(b))
    fade_out = np.cos(np.linspace(0, np.pi / 2, count)) ** 2
    fade_in = np.cos(np.linspace(np.pi / 2, 0, count)) ** 2
    b[:count] = b[:count] * fade_in + a[-count:] * fade_out
    return np.concatenate([a[:-count], b])
