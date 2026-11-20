"""Read and atomically persist per-user application settings."""

from __future__ import annotations

import json
import os
from pathlib import Path


class SettingsStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def read(self) -> dict:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def write(self, settings: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(f".{os.getpid()}.part")
        try:
            temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def restore_device(devices: list[dict], name: str | None) -> int:
        if name:
            matches = [device["id"] for device in devices if device["name"] == name]
        elif len(devices) == 1:
            matches = [devices[0]["id"]]
        else:
            matches = [device["id"] for device in devices if "耳机" in device["name"]
                       or "AULA-G7" in device["name"]
                       or any(word in device["name"].lower() for word in ("headset", "headphones"))]
        return matches[0] if len(matches) == 1 else -1
