"""Stage local RVC assets, validate them, then activate the complete voice."""

from hashlib import sha256
import json
from pathlib import Path
import pickle
from tempfile import TemporaryDirectory

from voxsolo.backend.engines.rvc import sha256 as asset_sha256
from voxsolo.shared.paths import packaged_model_root
from voxsolo.shared.voices import voice_catalog

from .voice_checkpoint import read_checkpoint


def _source(value, suffix):
    if not isinstance(value, str) or not value:
        raise ValueError("请选择要导入的音色文件。")
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != suffix or not path.is_file():
        raise ValueError(f"所选文件不可用，请重新选择 {suffix} 文件。")
    return path


def _copy(source, target, cancel):
    digest = sha256()
    with source.open("rb") as incoming, target.open("wb") as outgoing:
        while not cancel.is_set():
            chunk = incoming.read(4 * 1024 * 1024)
            if not chunk:
                return digest.hexdigest()
            outgoing.write(chunk)
            digest.update(chunk)
    return None


def _verify_checkpoint(path):
    import torch
    from infer.module.models import SynthesizerTrnMs768NSFsid

    error_message = "该文件不是可用的 RVC v2 音色。请选择启用了音高的推理权重。"
    try:
        checkpoint, _ = read_checkpoint(path, torch)
        model_config, weights = checkpoint["config"].copy(), checkpoint["weight"]
        model_config[-3] = weights["emb_g.weight"].shape[0]
        # Check architecture with shape-only parameters to avoid allocating a
        # second copy of the weights or using CUDA during import.
        if any(type(model_config[position]) is not int or not 1 <= model_config[position] <= 32
               for position in (5, 6)):
            raise ValueError(error_message)
        if any(not isinstance(model_config[position], (tuple, list)) or not 1 <= len(model_config[position]) <= 16
               for position in (10, 11, 12, 14)):
            raise ValueError(error_message)
        with torch.device("meta"):
            model = SynthesizerTrnMs768NSFsid(*model_config, is_half=False)
        del model.enc_q
        expected = model.state_dict()
        if expected.keys() != weights.keys() or any(
                not torch.is_tensor(weights[key]) or weights[key].shape != parameter.shape
                or weights[key].layout != torch.strided or not weights[key].is_floating_point()
                for key, parameter in expected.items()):
            raise ValueError(error_message)
    except (AttributeError, EOFError, IndexError, KeyError, OSError, OverflowError,
            pickle.UnpicklingError, RuntimeError, TypeError, ValueError) as error:
        raise ValueError(error_message) from error


def _verify_index(path):
    import faiss
    import numpy as np

    message = "该索引不可用。请选择与音色配套的 RVC v2 检索索引，或跳过索引。"
    try:
        index = faiss.read_index(str(path))
        if (not isinstance(index, (faiss.IndexFlat, faiss.IndexIVFFlat))
                or index.d != 768 or index.ntotal < 8 or not index.is_trained
                or index.metric_type != faiss.METRIC_L2):
            raise ValueError(message)
        if isinstance(index, faiss.IndexIVFFlat):
            index.nprobe = min(max(index.nprobe, 16), index.nlist)
        vector = index.reconstruct_n(0, 1)
        distances, ids = index.search(np.zeros_like(vector), 8)
        if (not np.isfinite(vector).all() or not np.isfinite(distances).all()
                or (distances <= 0).any() or (ids < 0).any() or (ids >= index.ntotal).any()):
            raise ValueError(message)
    except (RuntimeError, ValueError) as error:
        raise ValueError(message) from error


def install_voice(root, model_path, index_path, cancel):
    source = _source(model_path, ".pth")
    index = _source(index_path, ".index") if index_path else None
    voices = packaged_model_root(root) / "voices"
    voices.mkdir(parents=True, exist_ok=True)
    if voices.resolve() != voices:
        raise ValueError("音色库目录已被重定向，请使用本地软件目录。")
    with TemporaryDirectory(prefix=".import-", dir=voices) as directory:
        stage = Path(directory)
        model_hash = _copy(source, stage / "voice.pth", cancel)
        if model_hash is None:
            return None
        index_hash = _copy(index, stage / "voice.index", cancel) if index else None
        if cancel.is_set():
            return None
        known = voice_catalog(root)
        for voice in known.values():
            if (voice.model_sha256.lower() == model_hash
                    and (index is None or voice.index_sha256 == index_hash)
                    and asset_sha256(voice.files.voice) == model_hash
                    and (index is None or asset_sha256(voice.files.index) == index_hash)):
                return voice.id
        _verify_checkpoint(stage / "voice.pth")
        if index:
            _verify_index(stage / "voice.index")
        if cancel.is_set():
            return None

        token = sha256(f"{model_hash}:{index_hash}".encode("ascii")).hexdigest()[:24]
        voice_id = "import-" + token
        metadata = {
            "id": voice_id, "name": source.stem.strip()[:120] or "导入的音色", "description": "本地音色 · RVC v2",
            "source": "本地导入", "license": "以原音色授权为准", "model_sha256": model_hash,
            "index_sha256": index_hash, "index_rate": 0.3 if index_hash else 0,
        }
        (stage / "voice.json").write_text(json.dumps(metadata, ensure_ascii=False) + "\n", encoding="utf-8")
        target = voices / voice_id
        try:
            stage.rename(target)
        except OSError:
            # Another worker may have committed the same asset pair first.
            match = voice_catalog(root).get(voice_id)
            if match is None or match.model_sha256 != model_hash or match.index_sha256 != index_hash:
                raise
        return voice_id
