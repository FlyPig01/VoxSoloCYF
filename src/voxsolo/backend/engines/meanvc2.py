"""MeanVC 2 streaming conversion with the app's 48 kHz audio transport."""

from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
import sys
from threading import Event

import numpy as np
from scipy.signal import firwin, lfilter


UPSTREAM_REVISION = "13acf84c1bf135ea5edad9c245b345289b06b33e"
RATE = 48000
_SAMPLE_RATIO = 3
_RESAMPLE_FILTER = firwin(63, 1 / _SAMPLE_RATIO).astype(np.float32)


@dataclass(frozen=True)
class MeanVcPaths:
    runtime: Path
    weights: Path
    model: str = "40ms"
    fast_encoder: bool = False

    def __post_init__(self):
        if self.model not in ("40ms", "120ms"):
            raise ValueError("MeanVC 2 档位无效。")

    @classmethod
    def for_app(cls, root: Path, model: str = "40ms", *, fast_encoder: bool = False):
        if getattr(sys, "frozen", False):
            return cls(root / "worker/runtime/meanvc2", root / "models/base/meanvc2", model, fast_encoder)
        probe = root / ".work/meanvc2-probe"
        upstream = probe / f"MeanVC2-{UPSTREAM_REVISION}"
        return cls(upstream / "runtime", upstream, model, fast_encoder)

    def load_runtime(self):
        if not (self.runtime / "run_rt.py").is_file():
            raise FileNotFoundError("缺少 MeanVC 2 实时运行文件。")
        if not getattr(sys, "frozen", False):
            dependencies = str(self.runtime.parent.parent / "deps")
            if dependencies not in sys.path:
                sys.path.append(dependencies)
        runtime = self.runtime.resolve()
        search_path = sys.path.copy()
        sys.path.insert(0, str(runtime))
        try:
            return import_module("run_rt")
        finally:
            # Upstream also inserts runtime/src while loading. Its modules.py
            # would otherwise shadow Seed-VC's top-level modules package.
            sys.path[:] = search_path

    def checkpoint(self, relative: str) -> Path:
        path = self.weights / relative
        if not path.is_file():
            raise FileNotFoundError(f"缺少 MeanVC 2 模型文件 {path.name}。")
        return path


def prepare_speaker(paths: MeanVcPaths, reference: Path, output: Path) -> None:
    """Prepare optional MeanVC 2 speaker data when the local encoder is installed."""
    encoder = paths.checkpoint("preprocess/ckpts/wavlm_large_finetune.pth")
    configuration = paths.checkpoint("preprocess/ckpts/wavlm_large_cfg.pt")
    runtime = paths.load_runtime()
    speaker = runtime.init_speaker_model(str(encoder), "cpu", wavlm_config=str(configuration))
    embedding = runtime.extract_embedding(speaker, str(reference), device="cpu")
    with output.open("wb") as stream:
        np.save(stream, embedding.detach().cpu().numpy().astype(np.float32), allow_pickle=False)


def _runner_type(runtime):
    class StreamingRunner(runtime.VCRunner):
        def __init__(self, paths: MeanVcPaths, embedding, device: str):
            torch = runtime.torch
            self.device = device
            settings = runtime.MODEL_PATHS["40ms" if paths.fast_encoder else paths.model]
            self._bn_window = settings["bn_window"]
            self._bn_stride = settings["bn_stride"]
            self._required_cache_size = settings["required_cache_size"]
            self._asr_offset_init = settings["asr_offset_init"]
            self._asr_offset_step = settings["asr_offset_step"]

            asr_stride_ms = self._bn_stride * 10
            asr = paths.checkpoint(f"preprocess/ckpts/fastu2pp_{asr_stride_ms}ms.pt")
            checkpoint = paths.checkpoint(f"ckpts/pretrained_models/meanvc2_{paths.model}_40ms.safetensors")
            configuration = paths.checkpoint(f"src/config/config_{paths.model}_40ms.json")
            vocoder = paths.checkpoint("ckpts/vocos/vocos.pt")
            self.asr = torch.jit.load(str(asr), map_location="cpu").eval()
            self.vc = runtime._load_vc_model(str(configuration), str(checkpoint), device)
            self.vocoder = torch.jit.load(str(vocoder), map_location=device).eval()
            self.vc_spk_emb = torch.from_numpy(embedding).to(device)
            with torch.inference_mode():
                self.vc_gtm_kv = self.vc.gtm(self.vc_spk_emb)

            self.chunk_size = int(paths.model.removesuffix("ms")) // 10
            self.block_size = 4
            self.vocoder_overlap = 2
            self.upsample_factor = 160
            self.vocoder_wav_overlap = self.upsample_factor
            self.vocoder_wav_pad = 0
            self.down_linspace = torch.linspace(1, 0, steps=self.vocoder_wav_overlap)
            self.up_linspace = torch.linspace(0, 1, steps=self.vocoder_wav_overlap)
            self._init_cache()

        def _encode_chunk(self, samples):
            # Keep MeanVC2's fbank and Fast-U2++ state. Each BN frame represents
            # 40 ms. The terminal demo assumes a fixed 160 ms capture callback.
            torch = runtime.torch
            padded = np.concatenate((self.samples_cache, samples))
            if len(padded) < 400:
                self.samples_cache = padded
                return None
            fbanks = runtime.kaldi.fbank(
                torch.from_numpy(padded * (1 << 15)).unsqueeze(0),
                frame_length=25, frame_shift=10, snip_edges=True, num_mel_bins=80,
                energy_floor=0.0, dither=0.0, sample_frequency=16000,
            )
            self.samples_cache = padded[160 * len(fbanks):]
            if self.frame_cache is not None:
                fbanks = torch.cat([self.frame_cache, fbanks])

            features = []
            position = 0
            while position + self._bn_window <= len(fbanks):
                if self.asr_offset >= 4000:
                    self.asr_offset = max(self.asr_att_cache.size(2), self.asr_offset - 4000)
                window = fbanks[position:position + self._bn_window].unsqueeze(0)
                encoded, self.asr_att_cache, self.asr_cnn_cache = self.asr(
                    window, torch.tensor(self.asr_offset, dtype=torch.int64),
                    torch.tensor(self._required_cache_size, dtype=torch.int64),
                    self.asr_att_cache, self.asr_cnn_cache,
                )
                features.append(encoded)
                self.asr_offset += self._asr_offset_step
                position += self._bn_stride
            self.frame_cache = fbanks[position:]
            if not features:
                return None

            features = torch.cat(features, dim=1)
            previous = self.encoder_output_cache
            if previous is None:
                previous = features[:, :1, :]
            self.encoder_output_cache = features[:, -1:, :]
            frames = features.shape[1] * 4
            features = torch.cat((previous, features), dim=1).transpose(1, 2)
            return runtime.F.interpolate(features, size=frames + 1, mode="linear", align_corners=True).transpose(1, 2)[
                :, 1:, :
            ]

        def process_chunk(self, samples):
            features = self._encode_chunk(samples)
            if features is not None:
                features = features.to(self.device)
                self.bn_buffer = (
                    features if self.bn_buffer is None else runtime.torch.cat((self.bn_buffer, features), dim=1)
                )
            if self.bn_buffer is None or self.bn_buffer.shape[1] < self._min_bn_len:
                return None
            # Keep at most one synthesis step per capture period. Fast-U2++
            # can supply features for work in two consecutive callbacks.
            condition = self.bn_buffer[:, :self._min_bn_len, :]
            self.bn_buffer = self.bn_buffer[:, self.chunk_size:, :]
            return self._decode_mel(self._vc_step(condition))

    return StreamingRunner


class MeanVcEngine:
    """Return as many samples as the model can currently produce, including zero."""

    sample_rate = RATE
    variable_output = True
    block_ms = 40
    # The first short-model output excludes the vocoder's overlap. Start once
    # another output has arrived, leaving headroom for audio callback jitter.
    output_prime_ms = 50
    output_capacity_ms = 400

    def __init__(self, paths: MeanVcPaths, speaker: Path, *, device: str = "cpu",
                 output_prime_ms: int | None = None):
        if device not in ("cpu", "cuda"):
            raise ValueError("MeanVC 2 设备必须为 CPU 或 CUDA。")
        self.paths = paths
        self.block_ms = int(paths.model.removesuffix("ms"))
        self.output_hold_ms = 0
        if output_prime_ms is not None:
            self.output_prime_ms = output_prime_ms
        if paths.fast_encoder:
            self.block_ms = 20
            self.output_hold_ms = 70
        self.speaker = speaker
        self.device = device
        self.runner = None
        self.torch = None
        self._torch_threads = None
        self._warm = False
        self.reset()

    def warmup(self, cancel: Event) -> bool:
        if cancel.is_set():
            return False
        if self.runner is None:
            runtime = self.paths.load_runtime()
            torch = runtime.torch
            if self.device == "cuda" and not torch.cuda.is_available():
                raise RuntimeError("当前运行环境无法使用 CUDA 进行实时变声。")
            embedding = np.load(self.speaker, allow_pickle=False).astype(np.float32, copy=False)
            if embedding.shape != (1, 256) or not np.isfinite(embedding).all():
                raise ValueError("MeanVC 2 音色特征无效。")
            self.torch = torch
            self.runner = _runner_type(runtime)(self.paths, embedding, self.device)
        if not self._warm:
            self._torch_threads = self.torch.get_num_threads()
            self.torch.set_num_threads(1)
            if self.device == "cuda":
                self.torch.cuda.reset_peak_memory_stats()
            try:
                silence = np.zeros(self.sample_rate * self.block_ms // 1000, dtype=np.float32)
                for _ in range(12):
                    if cancel.is_set():
                        return False
                    self.process(silence)
                self._warm = True
            finally:
                self.reset()
                if not self._warm:
                    self.restore_threads()
        elif self._torch_threads is None:
            self._torch_threads = self.torch.get_num_threads()
            self.torch.set_num_threads(1)
        return not cancel.is_set()

    def restore_threads(self):
        if self._torch_threads is not None:
            self.torch.set_num_threads(self._torch_threads)
            self._torch_threads = None

    def unload(self):
        self.restore_threads()
        self.runner = self.torch = None
        self._warm = False
        self.reset()

    def reset(self):
        self._downstate = np.zeros(len(_RESAMPLE_FILTER) - 1, dtype=np.float32)
        self._upstate = self._downstate.copy()
        self._input_phase = 0
        if self.runner is not None:
            self.runner._init_cache()

    def process(self, samples: np.ndarray) -> np.ndarray:
        if self.runner is None:
            raise RuntimeError("MeanVC 2 尚未加载。")
        if samples.size == 0:
            return np.empty(0, dtype=np.float32)
        filtered, self._downstate = lfilter(_RESAMPLE_FILTER, 1.0, samples, zi=self._downstate)
        down = filtered[self._input_phase::_SAMPLE_RATIO].astype(np.float32, copy=False)
        self._input_phase = (self._input_phase - len(samples)) % _SAMPLE_RATIO
        with self.torch.inference_mode():
            result = self.runner.process_chunk(down)
        if result is None or not len(result):
            return np.empty(0, dtype=np.float32)
        up = np.zeros(len(result) * _SAMPLE_RATIO, dtype=np.float32)
        up[::_SAMPLE_RATIO] = result
        output, self._upstate = lfilter(_RESAMPLE_FILTER * _SAMPLE_RATIO, 1.0, up, zi=self._upstate)
        output = output.astype(np.float32, copy=False)
        peak = float(np.max(np.abs(output)))
        if peak > 0.99:
            output *= 0.99 / peak
        return output

    def memory_stats(self) -> dict[str, int]:
        if self.torch is None or self.device == "cpu":
            return {"cuda_allocated_bytes": 0, "cuda_reserved_bytes": 0, "cuda_peak_bytes": 0}
        cuda = self.torch.cuda
        return {"cuda_allocated_bytes": cuda.memory_allocated(), "cuda_reserved_bytes": cuda.memory_reserved(),
                "cuda_peak_bytes": cuda.max_memory_allocated()}
