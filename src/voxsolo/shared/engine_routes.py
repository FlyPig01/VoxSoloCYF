"""Voice conversion engine names shared by the worker and the interface."""

ENGINE_NAMES = {
    "live": {"cpu": "MeanVC 2", "gpu": "Seed-VC v1 Small"},
    "file": {"cpu": "MeanVC 2", "gpu": "Seed-VC v1 Base"},
}


def route_name(mode: str, device: str) -> str:
    return f"{device.upper()} · {ENGINE_NAMES[mode][device]}"
