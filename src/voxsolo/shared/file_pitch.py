"""Pitch settings for Seed-VC Base file conversion."""

from dataclasses import dataclass


@dataclass(frozen=True)
class FilePitch:
    mode: str = "auto"
    tenths: int = 0

    def __post_init__(self) -> None:
        if self.mode not in ("auto", "manual"):
            raise ValueError("请选择自动音高或手动音高。")
        if type(self.tenths) is not int or not -240 <= self.tenths <= 240:
            raise ValueError("手动音高须在 −24 到 +24 半音之间，精度为 0.1 半音。")

    @classmethod
    def from_args(cls, args: dict) -> "FilePitch":
        return cls(args.get("pitch_mode", "auto"), args.get("pitch_tenths", 0))
