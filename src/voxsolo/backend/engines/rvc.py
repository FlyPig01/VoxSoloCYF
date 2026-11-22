"""Persistent chunk runner around the pinned upstream RVC v2 implementation.

Only constructing RvcEngine imports Torch or initializes CUDA. Each worker owns
one engine and serializes process/set_pitch calls. Audio devices belong to the
session layer; this module performs no recording, playback or network download.
"""

from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import math
from numbers import Real
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
from types import SimpleNamespace
from typing import Any, Callable

from voxsolo.backend.engines.pitch import (
    DriftSettings, PitchDrift, PitchMapping, RMVPE_HOP, map_rmvpe_pitch, rmvpe_pitch_with_salience,
)
from voxsolo.backend.voice_checkpoint import WeightsOnlyTorch, read_checkpoint


UPSTREAM_REVISION = "8f2fdbf483955f924b4c87ab34919170d0b704ed"
UPSTREAM_TAG = "2.3.260718"
P231_MODEL_SHA256 = "12f819e129c6e48779439e491b85593b8819d094f751c3515ea13be6bd8b5a59"
P231_INDEX_SHA256 = "14c3a6fb421ed0c77654bb9ed5778307ff0204d7b047b6bbe37922af42f601ab"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class TracebackAudit:
    """Expose exceptions swallowed by the upstream RVC implementation."""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def print_exc(self, *args: Any, **kwargs: Any) -> None:
        self.errors.append(traceback.format_exc())
        traceback.print_exc(*args, **kwargs)

    def format_exc(self, *args: Any, **kwargs: Any) -> str:
        value = traceback.format_exc(*args, **kwargs)
        self.errors.append(value)
        return value


class IndexAudit:
    """Delegate to a real FAISS index and reject incomplete/unsafe results."""

    def __init__(self, index: Any, np: Any) -> None:
        self.index, self.np = index, np
        self.attempts = self.successes = self.rows = 0
        self.errors: list[str] = []
        self.set_geometry_diagnostics(False)

    def set_geometry_diagnostics(self, enabled):
        self.measure_geometry = enabled
        self.geometry_rows = self.near_ties = 0
        self.distance_ratio_sum = 0.0

    def geometry_diagnostics(self):
        return {
            "query_rows": self.geometry_rows, "near_ties": self.near_ties,
            "mean_distance_ratio": self.distance_ratio_sum / self.geometry_rows if self.geometry_rows else None,
        }

    def __getattr__(self, name: str) -> Any:
        return getattr(self.index, name)

    def search(self, vectors: Any, k: int, *args: Any, **kwargs: Any) -> Any:
        self.attempts += 1
        try:
            if vectors.ndim != 2 or vectors.shape[0] == 0 or not self.np.isfinite(vectors).all():
                raise RuntimeError("FAISS received empty or non-finite feature vectors.")
            distances, ids = self.index.search(vectors, k, *args, **kwargs)
            if ids.shape != (vectors.shape[0], k) or distances.shape != ids.shape:
                raise RuntimeError("Unexpected FAISS search result shape.")
            if not self.np.isfinite(distances).all() or (distances <= 0).any():
                raise RuntimeError("FAISS returned distances unsafe for upstream inverse-square weighting.")
            if (ids < 0).any() or (ids >= self.index.ntotal).any():
                raise RuntimeError("FAISS returned invalid/missing neighbours; retrieval did not succeed.")
            self.successes += 1
            self.rows += int(vectors.shape[0])
            if self.measure_geometry:
                ratios = distances.min(axis=1) / distances.max(axis=1)
                self.geometry_rows += len(ratios)
                self.near_ties += int(self.np.count_nonzero(ratios >= 0.8))
                self.distance_ratio_sum += float(ratios.sum(dtype=self.np.float64))
            return distances, ids
        except Exception as error:
            self.errors.append(f"{type(error).__name__}: {error}")
            raise


class RvcEngine:
    """CUDA-only RVC with persistent 48 kHz input/output and upstream SOLA.

    process accepts exactly block_frames mono float32 samples and returns an
    equally sized float32 array. It preserves history, pitch and overlap state.
    Formant is a fixed shift in semitones using upstream RVC's compensation.
    io_sample_rate=None is reserved for the original model-rate file smoke tool.
    The default public stream rate is 48000; no device negotiation occurs here.
    """

    def __init__(
        self, assets_root: Path, model: Path, index: Path | None, *, block_ms: int,
        pitch: int = 0, formant: float = 0.0, index_rate: float = 0.3, context_ms: int = 1000,
        crossfade_ms: int = 40, device: int = 0, fp32: bool = False,
        cuda_graph: bool = False, upstream_root: Path | None = None,
        allow_no_f0: bool = False, io_sample_rate: int | None = 48000,
        expected_model_sha256: str | None = None, expected_index_sha256: str | None = None,
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        self.assets_root = Path(assets_root).expanduser().resolve()
        self.model_path = Path(model).expanduser().resolve()
        self.index_path = Path(index).expanduser().resolve() if index is not None else None
        self.block_ms, self.context_ms, self.crossfade_ms = block_ms, context_ms, crossfade_ms
        self.index_rate, self.pitch, self.fp32 = index_rate, pitch, fp32
        self._pitch_mapping: PitchMapping | None = None
        self._pitch_drift: PitchDrift | None = None
        self._pitch_frame = 0
        self.diagnostics = diagnostics if diagnostics is not None else {}
        self.diagnostics.setdefault("setup_ms", {})
        if isinstance(formant, bool) or not isinstance(formant, Real) or not -2 <= formant <= 2:
            raise ValueError("Formant must be a finite number within [-2, 2] semitones.")
        self.formant = float(formant)
        self.diagnostics["formant"] = self.formant
        self.exception_audit = TracebackAudit()
        self.index_audit: IndexAudit | None = None
        for name, value, lower, upper in (("block_ms", block_ms, 20, 1000),
                                          ("context_ms", context_ms, 100, 5000),
                                          ("crossfade_ms", crossfade_ms, 10, 40)):
            if not isinstance(value, int) or value % 10 or not lower <= value <= upper:
                raise ValueError(f"{name} must be a multiple of 10 within [{lower}, {upper}].")
        if crossfade_ms > block_ms:
            raise ValueError("Crossfade must not exceed the input block.")
        if not math.isfinite(index_rate) or not 0 <= index_rate <= 1:
            raise ValueError("index_rate must be between 0 and 1.")
        if index_rate > 0 and self.index_path is None:
            raise ValueError("Positive index_rate requires a matching retrieval index.")
        for path in (self.model_path, self.index_path):
            if path is not None and not path.is_file():
                raise FileNotFoundError(path)
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        os.environ["RVC_CUDA_GRAPH"] = "1" if cuda_graph else "0"
        self.code_root = self._source_root(upstream_root)

        def import_libraries() -> None:
            import numpy as np
            import soundfile as sf
            import torch
            import torchaudio
            self.np, self.sf, self.torch, self.torchaudio = np, sf, torch, torchaudio

        self._measure("library_import", import_libraries)
        torch = self.torch
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA is required; this engine never falls back to CPU inference.")
        if not 0 <= device < torch.cuda.device_count():
            raise ValueError(f"Invalid CUDA ordinal {device}.")
        self.device = torch.device(f"cuda:{device}")
        self._measure("cuda_initialization", lambda: torch.cuda.set_device(self.device), synchronize=True)
        properties = torch.cuda.get_device_properties(self.device)
        self.diagnostics["environment"] = {
            "python": sys.version, "torch": torch.__version__, "torchaudio": self.torchaudio.__version__,
            "numpy": self.np.__version__, "cuda_runtime": torch.version.cuda,
            "device": str(self.device), "gpu": properties.name, "gpu_total_bytes": properties.total_memory,
            "precision": "float32" if fp32 else "float16", "cuda_graph_requested": "on" if cuda_graph else "off",
        }
        torch.cuda.reset_peak_memory_stats(self.device)
        self.model_info = self._measure("checkpoint_inspection", lambda: self._inspect_model(expected_model_sha256, allow_no_f0))
        self.diagnostics["model"] = self.model_info
        self.retrieval_info: dict[str, Any] = {
            "requested": index_rate > 0, "rate": index_rate, "successes": 0, "attempts": 0, "errors": [],
        }
        self.diagnostics["retrieval"] = self.retrieval_info
        if index_rate > 0:
            digest = self._measure("index_checksum", lambda: sha256(self.index_path))
            expected = expected_index_sha256
            if expected is None and self.index_path.name == "added_IVF1216_Flat_nprobe_1_Fp231rmvpe_v2.index":
                expected = P231_INDEX_SHA256
            if expected and digest.lower() != expected.lower():
                raise RuntimeError("Index SHA256 does not match the expected matching index.")
            self.retrieval_info.update({"sha256": digest, "bytes": self.index_path.stat().st_size,
                                        "checksum_pinned": bool(expected)})
        for relative in ("hubert_base/config.json", "hubert_base/preprocessor_config.json", "hubert_base/pytorch_model.bin"):
            if not (self.assets_root / relative).is_file():
                raise FileNotFoundError(self.assets_root / relative)
        if self.model_info["f0"] and not (self.assets_root / "rmvpe/rmvpe.pt").is_file():
            raise FileNotFoundError(self.assets_root / "rmvpe/rmvpe.pt")
        engine = self._measure("engine_import", self._import_upstream)
        self.diagnostics["upstream_swallowed_exceptions"] = self.exception_audit.errors
        self.diagnostics["environment"]["faiss"] = getattr(engine.faiss, "__version__", "unknown")
        self.converter = self._measure(
            "model_load", lambda: engine.RVC(pitch, self.formant, str(self.model_path), str(self.index_path or ""),
                                             index_rate, SimpleNamespace(device=self.device, is_half=not fp32)),
            synchronize=True,
        )
        if self.exception_audit.errors or getattr(self.converter, "net_g", None) is None or not hasattr(self.converter, "model"):
            raise RuntimeError("Upstream model construction failed; inspect captured exceptions.")
        for name, module in (("voice model", self.converter.net_g), ("HuBERT", self.converter.model)):
            if next(module.parameters()).device != self.device:
                raise RuntimeError(f"{name} was not loaded onto the requested CUDA device.")
        if index_rate > 0:
            raw_index = getattr(self.converter, "index", None)
            if raw_index is None or raw_index.d != 768 or raw_index.ntotal < 8 or not raw_index.is_trained:
                raise ValueError("Expected a populated matching 768-dimensional added index with >=8 vectors.")
            if hasattr(raw_index, "nlist"):
                ivf = engine.faiss.extract_index_ivf(raw_index)
                self.retrieval_info["original_nprobe"] = int(ivf.nprobe)
                ivf.nprobe = min(max(ivf.nprobe, 16), ivf.nlist)
                self.retrieval_info.update({"nprobe": int(ivf.nprobe), "nlist": int(ivf.nlist), "max_codes": int(ivf.max_codes)})
            self.index_audit = IndexAudit(raw_index, self.np)
            self.converter.index = self.index_audit
            self.retrieval_info.update({"dimensions": int(raw_index.d), "vectors": int(raw_index.ntotal),
                                        "errors": self.index_audit.errors})
        if self.model_info["f0"]:
            self._measure("rmvpe_load", self._load_rmvpe, synchronize=True)
        self.sample_rate = int(io_sample_rate or self.converter.tgt_sr)
        if self.sample_rate not in (32000, 40000, 48000):
            raise ValueError("Stream sample rate must be 32000, 40000 or 48000.")
        self._prepare_stream()
        self.set_pitch(pitch)

    def _measure(self, name: str, action: Callable[[], Any], synchronize: bool = False) -> Any:
        self.diagnostics["stage"] = name
        if synchronize:
            self.synchronize()
        started = time.perf_counter()
        try:
            return action()
        finally:
            if synchronize:
                self.synchronize()
            self.diagnostics["setup_ms"][name] = round((time.perf_counter() - started) * 1000, 3)

    def _source_root(self, requested: Path | None) -> Path:
        frozen = bool(getattr(sys, "frozen", False))
        if frozen:
            if requested is not None:
                raise ValueError("Frozen engines use their bundled upstream modules.")
            root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)).resolve()
        else:
            root = Path(requested).resolve() if requested is not None else Path(__file__).resolve().parents[4] / ".work/phase1/rvc"
            revision = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                      capture_output=True, text=True, check=True).stdout.strip()
            if revision != UPSTREAM_REVISION:
                raise RuntimeError(f"Expected upstream {UPSTREAM_REVISION}, got {revision}.")
            sys.path.insert(0, str(root))
        self.diagnostics["upstream"] = {"tag": UPSTREAM_TAG, "expected_revision": UPSTREAM_REVISION, "frozen": frozen}
        return root

    def _inspect_model(self, expected: str | None, allow_no_f0: bool) -> dict[str, Any]:
        digest = sha256(self.model_path)
        if expected is None and self.model_path.name == "Fp231rmvpe.pth":
            expected = P231_MODEL_SHA256
        if expected and digest.lower() != expected.lower():
            raise RuntimeError("Model SHA256 does not match the trusted checkpoint.")
        _, metadata = read_checkpoint(self.model_path, self.torch, allow_no_f0=allow_no_f0)
        return {"sha256": digest, "bytes": self.model_path.stat().st_size,
                **metadata, "checksum_pinned": bool(expected)}

    def _import_upstream(self) -> Any:
        from i18n import i18n as language

        def load_language(name: str) -> dict[str, str]:
            path = self.code_root / "i18n" / "locale" / f"{name}.json"
            if not path.is_file():
                path = self.code_root / "i18n" / "locale/en_US.json"
            return json.loads(path.read_text(encoding="utf-8"))

        language.load_language_list = load_language
        from infer import hubert, rmvpe
        from tools import cuda_graph
        hubert.HUBERT_MODEL_PATH = self.assets_root / "hubert_base"
        from infer import rtrvc
        rtrvc.torch = WeightsOnlyTorch(self.torch)
        rtrvc.traceback = self.exception_audit
        self.graph, self.rmvpe_module = cuda_graph, rmvpe
        return rtrvc

    def _load_rmvpe(self) -> None:
        model = self.rmvpe_module.RMVPE(str(self.assets_root / "rmvpe/rmvpe.pt"),
                                       is_half=not self.fp32, device=self.device)
        if self.fp32:
            model.is_half = False
            model.mel_extractor.is_half = False
            model.mel_extractor.float()
            model.model.float()
        if self.torch.device(model.device) != self.device:
            raise RuntimeError("RMVPE was not instantiated on the requested CUDA device.")
        self.converter.model_rmvpe = model

    def _prepare_stream(self) -> None:
        torch = self.torch
        unit = self.sample_rate // 100
        self.block_frames = self.block_ms // 10 * unit
        self.block16 = self.block_ms // 10 * 160
        self.overlap = self.crossfade_ms // 10 * unit
        self.search = unit
        context = self.context_ms // 10 * unit
        self.history = torch.zeros(context + self.overlap + self.search + self.block_frames, device=self.device)
        self.history16 = torch.zeros(self.history.numel() // unit * 160, device=self.device)
        self.previous = torch.zeros(self.overlap, device=self.device)
        self.kernel = torch.ones((1, 1, self.overlap), device=self.device)
        self.fade_in = torch.sin(torch.linspace(0, 0.5 * math.pi, self.overlap, device=self.device)).square()
        self.fade_out = 1 - self.fade_in
        self.input_resampler = self.torchaudio.transforms.Resample(self.sample_rate, 16000).to(self.device)
        self.output_resampler = None
        if self.converter.tgt_sr != self.sample_rate:
            self.output_resampler = self.torchaudio.transforms.Resample(self.converter.tgt_sr, self.sample_rate).to(self.device)
        self.skip_head = context // unit
        self.return_length = (self.block_frames + self.overlap + self.search) // unit
        self.algorithm_hold_frames = self.overlap + self.search

    def process(self, samples: Any) -> Any:
        """Convert one exact block; keep resampling and SOLA history for the next."""
        np, torch = self.np, self.torch
        if not isinstance(samples, np.ndarray) or samples.dtype != np.float32 or samples.shape != (self.block_frames,):
            raise ValueError(f"Expected mono float32 ndarray of {self.block_frames} samples at {self.sample_rate} Hz.")
        if not np.isfinite(samples).all():
            raise ValueError("Input block contains non-finite samples.")
        before_errors = len(self.exception_audit.errors)
        before_search = self.index_audit.successes if self.index_audit is not None else 0
        with torch.inference_mode():
            self.history[:-self.block_frames] = self.history[self.block_frames:].clone()
            self.history[-self.block_frames:] = torch.from_numpy(np.ascontiguousarray(samples)).to(self.device)
            self.history16[:-self.block16] = self.history16[self.block16:].clone()
            # Reuse 20 ms of actual past input; only the unavailable future edge
            # is padded by the sinc kernel. This is the upstream GUI's update.
            unit = self.sample_rate // 100
            resampled = self.input_resampler(self.history[-self.block_frames - 2 * unit:])
            self.history16[-self.block16 - 160:] = resampled[160:]
            self._pitch_frame += self.block16 // RMVPE_HOP
            converted = self.converter.infer(self.history16, self.block16, self.skip_head, self.return_length, "rmvpe")
            if len(self.exception_audit.errors) != before_errors:
                raise RuntimeError("Upstream swallowed a conversion exception; inspect the audit.")
            if self.index_rate > 0 and self.index_audit.successes != before_search + 1:
                raise RuntimeError("Retrieval did not perform exactly one successful real FAISS query.")
            if not torch.is_tensor(converted) or converted.device != self.device:
                raise RuntimeError("Upstream inference did not return a CUDA tensor.")
            # Resample the entire model window, including the overlap/search
            # tail. That tail is held back, so emitted block ends never use a
            # newly zero-padded right filter edge. SOLA fades the left edges.
            if self.output_resampler is not None:
                converted = self.output_resampler(converted)
            if converted.numel() < self.block_frames + self.overlap + self.search or not torch.isfinite(converted).all().item():
                raise RuntimeError("Upstream inference returned a short or non-finite block.")
            window = converted[None, None, :self.overlap + self.search]
            numerator = torch.nn.functional.conv1d(window, self.previous[None, None, :])
            denominator = torch.sqrt(torch.nn.functional.conv1d(window.square(), self.kernel) + 1e-8)
            offset = int(torch.argmax(numerator / denominator).item())
            aligned = converted[offset:].clone()
            aligned[:self.overlap] = aligned[:self.overlap] * self.fade_in + self.previous * self.fade_out
            self.previous.copy_(aligned[self.block_frames:self.block_frames + self.overlap])
            return aligned[:self.block_frames].detach().float().cpu().numpy().copy()

    def set_pitch(self, pitch: int) -> None:
        if not isinstance(pitch, int) or not -48 <= pitch <= 48:
            raise ValueError("Pitch must be an integer within [-48, 48] semitones.")
        self.pitch = pitch
        self.converter.change_key(0 if self._pitch_mapping is not None else pitch)

    def set_pitch_mapping(self, mapping: PitchMapping | None, *, drift: DriftSettings | None = None) -> None:
        """Set an absolute map between sessions or calibration renders, before reset."""
        if mapping is None:
            if drift is not None:
                raise ValueError("Pitch drift needs a calibrated pitch mapping.")
            self.converter.__dict__.pop("get_f0_rmvpe", None)
            controller = None
        else:
            if not self.model_info["f0"]:
                raise ValueError("Pitch mapping requires a model with F0 conditioning.")
            controller = PitchDrift(mapping, drift) if drift is not None else None
            # Replace this instance's F0 hook only. The pinned extractor call,
            # coarse quantizer and decoder cache paths stay in upstream RVC.
            self.converter.get_f0_rmvpe = self._get_mapped_rmvpe
        self._pitch_mapping = mapping
        self._pitch_drift = controller
        self.set_pitch(self.pitch)

    def _get_mapped_rmvpe(self, audio, formant_compensation):
        controller = self._pitch_drift
        model = self.converter.model_rmvpe
        if controller is None:
            raw_f0 = model.infer_from_audio(audio, thred=0.03)
            correction = None
        else:
            raw_f0, salience = rmvpe_pitch_with_salience(model, audio)
            first_frame = self._pitch_frame - len(audio) // RMVPE_HOP
            correction = controller.corrections(raw_f0, salience, first_frame)
        mapped = map_rmvpe_pitch(raw_f0, self._pitch_mapping, formant_compensation, correction)
        return self.converter.get_f0_post(mapped)

    def limit_pitch_drift(self) -> None:
        if self._pitch_drift is not None:
            self._pitch_drift.retreat()

    @property
    def pitch_drift_active(self) -> bool:
        return self._pitch_drift is not None and not self._pitch_drift.budget_limited

    def pitch_diagnostics(self) -> dict[str, Any]:
        return {
            "mapping": asdict(self._pitch_mapping) if self._pitch_mapping is not None else None,
            "drift": self._pitch_drift.diagnostics() if self._pitch_drift is not None else None,
        }

    def set_retrieval_diagnostics(self, enabled: bool) -> None:
        if self.index_audit is not None:
            self.index_audit.set_geometry_diagnostics(enabled)

    def retrieval_diagnostics(self) -> dict[str, Any]:
        if self.index_audit is not None:
            return self.index_audit.geometry_diagnostics()
        return {"query_rows": 0, "near_ties": 0, "mean_distance_ratio": None}

    def configure_calibration(self, *, pitch, index_rate, formant, context_ms):
        """Change trial parameters while keeping the verified model and index loaded."""
        self.set_pitch(pitch)
        if index_rate and self.index_audit is None:
            raise ValueError("Calibration retrieval requires a loaded index")
        # The upstream setter reloads the index when turning retrieval back on.
        # Our checked IndexAudit wrapper and reconstructed vectors stay available.
        self.index_rate = self.converter.index_rate = index_rate
        self.formant = formant
        self.converter.change_formant(formant)
        if context_ms != self.context_ms:
            self.context_ms = context_ms
            self._prepare_stream()

    def synchronize(self) -> None:
        self.torch.cuda.synchronize(self.device)

    def reset(self) -> None:
        """Clear DSP history without unloading models or captured CUDA graphs."""
        for buffer in (self.history, self.history16, self.previous,
                       self.converter.cache_pitch, self.converter.cache_pitchf):
            buffer.zero_()
        self._pitch_frame = 0
        if self._pitch_drift is not None:
            self._pitch_drift.reset()
        self.synchronize()

    def warmup(self, samples: Any = None, *, chunks: int = 3) -> None:
        if not 1 <= chunks <= 50:
            raise ValueError("Warmup chunks must be between 1 and 50.")
        if samples is None:
            positions = self.np.arange(self.block_frames, dtype=self.np.float32)
            samples = (0.05 * self.np.sin(2 * self.np.pi * 220 * positions / self.sample_rate)).astype(self.np.float32)
        try:
            self._measure("warmup", lambda: [self.process(samples) for _ in range(chunks)], synchronize=True)
        finally:
            self.reset()

    def memory_stats(self) -> dict[str, int]:
        torch = self.torch
        return {"allocated_bytes": torch.cuda.memory_allocated(self.device),
                "reserved_bytes": torch.cuda.memory_reserved(self.device),
                "peak_allocated_bytes": torch.cuda.max_memory_allocated(self.device),
                "peak_reserved_bytes": torch.cuda.max_memory_reserved(self.device)}

    def update_diagnostics(self) -> dict[str, Any]:
        self.diagnostics["upstream_swallowed_exceptions"] = self.exception_audit.errors
        if self.index_audit is not None:
            self.retrieval_info.update({"attempts": self.index_audit.attempts, "successes": self.index_audit.successes,
                                        "query_rows": self.index_audit.rows, "errors": self.index_audit.errors,
                                        "swallowed_exception_count": len(self.exception_audit.errors)})
        self.diagnostics["cuda_memory"] = self.memory_stats()
        self.diagnostics["pitch_control"] = self.pitch_diagnostics()
        self.diagnostics["cuda_graph"] = {"hubert": self.graph.get_cuda_graph_stats(self.converter.model),
                                          "voice_model": self.graph.get_cuda_graph_stats(self.converter.net_g)}
        return self.diagnostics
