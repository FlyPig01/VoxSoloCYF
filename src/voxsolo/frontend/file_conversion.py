"""Frontend state for the audio file currently selected for voice conversion."""

from dataclasses import dataclass, field
from pathlib import Path

from voxsolo.shared.file_pitch import FilePitch


FILE_OPERATIONS = frozenset({"convert_file", "play_file", "export_file"})


@dataclass
class FileConversion:
    source: Path | None = None
    pitch: FilePitch = field(default_factory=FilePitch)
    phase: str = "empty"
    operation: str = ""
    progress: float = 0.0
    playing: str = ""
    error: str = ""
    saved_name: str = ""
    stopping: bool = False
    has_result: bool = False
    result_engine: str = ""
    result_voice: str = ""
    result_pitch: FilePitch | None = None
    result_auto_tenths: int | None = None

    def reset_result(self) -> None:
        self.phase = "selected" if self.source else "empty"
        self.progress = 0.0
        self.error = ""
        self.saved_name = ""
        self.has_result = False
        self.result_engine = self.result_voice = ""
        self.result_pitch = None
        self.result_auto_tenths = None

    def begin(self, operation: str, *, playing: str = "") -> None:
        self.operation = operation
        self.playing = playing
        self.error = ""
        if operation == "convert_file":
            self.progress = 0.0
            self.phase = "loading"

    def end(self) -> None:
        self.operation = ""
        self.playing = ""
        self.stopping = False

    def restore_phase(self, fallback: str = "selected") -> None:
        self.phase = "ready" if self.has_result else fallback
        self.progress = 1.0 if self.has_result else 0.0

    def fail(self, error: str) -> None:
        if self.operation == "convert_file":
            self.restore_phase("error")
        self.error = error
        self.end()

    def update_progress(self, progress: object) -> None:
        if type(progress) in (int, float) and 0 <= progress <= 1:
            self.progress = max(self.progress, float(progress))
