"""CPU file conversion using MeanVC 2's offline inference stages."""

from collections.abc import Callable
from math import gcd
from pathlib import Path
from threading import Event

import numpy as np
from scipy.signal import resample_poly

from .meanvc2 import MeanVcPaths, load_speaker_embedding


MODEL_RATE = 16_000
FRAME_SAMPLES = 160
ANALYSIS_WINDOW_SAMPLES = 400
FRAMES_PER_BN = 4
VOCOS_TAIL_FRAMES = 16
SYNTHESIS_FRAMES = 12
LOOKAHEAD_FRAMES = 4
STEPS = 3
SEED = 42
CPU_THREADS = 2


def _fit_source(pcm: np.ndarray, sample_rate: int, asr_window: int, asr_stride: int, lookahead: int):
    divisor = gcd(MODEL_RATE, sample_rate)
    samples = resample_poly(pcm, MODEL_RATE // divisor, sample_rate // divisor)
    output_frames = (len(samples) + FRAME_SAMPLES - 1) // FRAME_SAMPLES + VOCOS_TAIL_FRAMES
    # Pad the analysis input through the last complete ASR window, including the
    # synthesis lookahead and enough generated mel frames to decode the file tail.
    window_count = (output_frames + lookahead + asr_stride - 1) // asr_stride
    required = ((window_count - 1) * asr_stride + asr_window - 1) * FRAME_SAMPLES + ANALYSIS_WINDOW_SAMPLES
    return np.pad(samples, (0, max(0, required - len(samples)))), output_frames


class MeanVcFileEngine:
    """Encode the full source, synthesize with lookahead, then decode the mel in one pass."""

    def __init__(self, paths: MeanVcPaths, *, fricative_repair: bool = False, steps: int = STEPS):
        if paths.model != "120ms":
            raise ValueError("MeanVC 2 文件变声需要 120 ms 模型。")
        if type(steps) is not int or steps not in (3, 4):
            raise ValueError("MeanVC 2 文件变声步数必须为 3 或 4。")
        self.paths = paths
        self.fricative_repair = fricative_repair
        self.steps = steps
        self._models = None

    def warmup(self, cancel: Event) -> bool:
        if cancel.is_set():
            return False
        if self._models is not None:
            return True
        paths = self.paths
        asr_path = paths.checkpoint("preprocess/ckpts/fastu2pp_160ms.pt")
        vc_path = paths.checkpoint("ckpts/pretrained_models/meanvc2_120ms_40ms.safetensors")
        config = paths.checkpoint("src/config/config_120ms_40ms.json")
        vocoder_path = paths.checkpoint("ckpts/vocos/vocos.pt")
        runtime = paths.load_runtime()
        asr = runtime.torch.jit.load(str(asr_path), map_location="cpu").eval()
        if cancel.is_set():
            return False
        converter = runtime._load_vc_model(str(config), str(vc_path), "cpu")
        if cancel.is_set():
            return False
        vocoder = runtime.torch.jit.load(str(vocoder_path), map_location="cpu").eval()
        if cancel.is_set():
            return False
        self._models = runtime, asr, converter, vocoder
        return True

    def unload(self) -> None:
        self._models = None

    def convert(
        self, pcm: np.ndarray, sample_rate: int, speaker: Path, cancelled: Event,
        progress: Callable[[float], None] | None = None,
    ) -> np.ndarray | None:
        if cancelled.is_set():
            return None
        if pcm.ndim != 1 or not len(pcm) or sample_rate <= 0 or not np.isfinite(pcm).all():
            raise ValueError("请输入有效的单声道音频。")
        embedding = load_speaker_embedding(speaker)
        if not self.warmup(cancelled):
            return None

        torch = self._models[0].torch
        threads = torch.get_num_threads()
        torch.set_num_threads(min(CPU_THREADS, threads))
        report = progress if progress is not None else lambda fraction: None
        try:
            with torch.inference_mode():
                result = self._render(pcm.astype(np.float32, copy=False), sample_rate, embedding, cancelled, report)
        finally:
            torch.set_num_threads(threads)
        if result is None or cancelled.is_set():
            return None
        report(1.0)
        return result

    def _render(self, pcm, sample_rate, embedding, cancel, report):
        runtime, asr, converter, vocoder = self._models
        torch = runtime.torch
        preset = runtime.MODEL_PATHS[self.paths.model]
        chunk_size, lookahead = SYNTHESIS_FRAMES, LOOKAHEAD_FRAMES
        padded, output_frames = _fit_source(pcm, sample_rate, preset["bn_window"], preset["bn_stride"], lookahead)
        features = self._encode(runtime, asr, padded, preset, cancel, report)
        if features is None:
            return None

        # Match the pinned offline script's single interpolation over the full BN sequence.
        condition = runtime.F.interpolate(features.transpose(1, 2), size=features.shape[1] * FRAMES_PER_BN,
                                          mode="linear", align_corners=True).transpose(1, 2)
        if condition.shape[1] < output_frames + lookahead:
            raise RuntimeError("MeanVC 2 未生成完整的原声特征。")
        speaker = torch.from_numpy(embedding)
        memory = converter.gtm(speaker)
        generator = torch.Generator(device="cpu").manual_seed(SEED)
        noise = torch.randn(1, output_frames + lookahead, 80, generator=generator, dtype=condition.dtype)
        mel = torch.empty(1, output_frames, 80, dtype=condition.dtype)
        times = torch.linspace(1.0, 0.0, self.steps + 1, dtype=condition.dtype)
        kv_cache = None
        for start in range(0, output_frames, chunk_size):
            if cancel.is_set():
                return None
            stop = min(start + chunk_size, output_frames)
            end = stop + lookahead
            block = noise[:, start:end, :]
            # The pinned runtime caches unrotated keys and uses relative positions
            # without XPos. Size rotary positions by retained history on long files.
            offset = 0 if kv_cache is None else kv_cache[0][0].size(2)
            for time, next_time in zip(times, times[1:]):
                velocity, next_cache = converter(
                    block, time.unsqueeze(0), next_time.unsqueeze(0), cache=None,
                    cond=condition[:, start:end, :], spks=speaker, offset=offset, is_inference=True,
                    kv_cache=kv_cache, gtm_kv=memory,
                )
                block = block - (time - next_time) * velocity
            kv_cache = next_cache
            mel[:, start:stop, :] = block[:, :stop - start, :]
            if start % (25 * chunk_size) == 0:
                report(0.25 + 0.65 * stop / output_frames)

        if cancel.is_set():
            return None
        if self.fricative_repair:
            from .meanvc2_fricatives import restore_fricatives

            source_frames = output_frames - VOCOS_TAIL_FRAMES
            frames = mel[0].numpy()
            for start in range(0, source_frames, 256):
                if cancel.is_set():
                    return None
                restore_fricatives(frames[start:min(start + 256, source_frames)], padded, start)
        report(0.92)
        waveform = vocoder.decode((mel.transpose(1, 2) + 1) / 2).detach().cpu().numpy().reshape(-1)
        if cancel.is_set():
            return None
        required = (len(pcm) * MODEL_RATE + sample_rate - 1) // sample_rate
        if not np.isfinite(waveform).all() or not required <= len(waveform) <= output_frames * FRAME_SAMPLES:
            raise RuntimeError("MeanVC 2 返回的音频长度或采样数据异常。")
        divisor = gcd(sample_rate, MODEL_RATE)
        output = resample_poly(waveform, sample_rate // divisor, MODEL_RATE // divisor)
        return output[:len(pcm)].astype(np.float32, copy=False)

    @staticmethod
    def _encode(runtime, asr, samples, preset, cancel, report):
        torch = runtime.torch
        frames = runtime.kaldi.fbank(
            torch.from_numpy(samples * (1 << 15)).unsqueeze(0), frame_length=25, frame_shift=10,
            snip_edges=True, num_mel_bins=80, energy_floor=0.0, dither=0.0, sample_frequency=MODEL_RATE,
        )
        window, stride = preset["bn_window"], preset["bn_stride"]
        cache_size = preset["required_cache_size"]
        required = torch.tensor(cache_size, dtype=torch.int64)
        attention = torch.zeros(6, 4, cache_size, 128)
        convolution = torch.zeros(6, 1, 256, 8)
        offset = preset["asr_offset_init"]
        features = []
        for start in range(0, len(frames) - window + 1, stride):
            if cancel.is_set():
                return None
            if offset >= 4000:
                offset = max(attention.size(2), offset - 4000)
            encoded, attention, convolution = asr(frames[start:start + window].unsqueeze(0),
                                                  torch.tensor(offset, dtype=torch.int64), required,
                                                  attention, convolution)
            features.append(encoded)
            offset += preset["asr_offset_step"]
            if start % (25 * stride) == 0:
                report(0.25 * start / len(frames))
        return torch.cat(features, dim=1)
