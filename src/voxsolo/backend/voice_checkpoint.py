"""Validate the checkpoint schema shared by importing and live conversion."""

from collections.abc import Mapping


class WeightsOnlyTorch:
    """Keep the pinned upstream converter's checkpoint load weights-only."""

    def __init__(self, torch):
        self._torch = torch

    def __getattr__(self, name):
        return getattr(self._torch, name)

    def load(self, *args, **kwargs):
        kwargs["weights_only"] = True
        return self._torch.load(*args, **kwargs)


def read_checkpoint(path, torch, *, allow_no_f0=False):
    checkpoint = torch.load(str(path), map_location="cpu", weights_only=True)
    if not isinstance(checkpoint, dict):
        raise ValueError("Expected an exported RVC inference model.")
    weights, config = checkpoint.get("weight"), checkpoint.get("config")
    if not isinstance(weights, Mapping) or not isinstance(config, list) or len(config) != 18:
        raise ValueError("Expected an exported RVC inference model.")
    phone = weights.get("enc_p.emb_phone.weight")
    version, f0, rate = checkpoint.get("version", "v1"), checkpoint.get("f0", 1), config[-1]
    shape = list(phone.shape) if torch.is_tensor(phone) else []
    if version != "v2" or len(shape) != 2 or shape[1] != 768:
        raise ValueError(f"Expected standard RVC v2 / 768 features, got {version}, {shape}.")
    if f0 not in (0, 1) or (not f0 and not allow_no_f0):
        raise ValueError("An F0-guided model is required unless allow_no_f0 is explicit.")
    if type(rate) is not int or rate not in (32000, 40000, 48000):
        raise ValueError(f"Unsupported standard model sample rate: {rate}.")
    return checkpoint, {"version": version, "f0": bool(f0), "feature_shape": shape, "sample_rate": rate}
