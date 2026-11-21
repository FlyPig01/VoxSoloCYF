"""Frontend state for the audio file currently selected for voice conversion."""

from dataclasses import dataclass
from pathlib import Path


FILE_OPERATIONS = frozenset({"convert_file", "play_file", "export_file"})


@dataclass
class FileConversion:
    source: Path | None = None
    voice_id: str = ""
    phase: str = "empty"
    operation: str = ""
    progress: float = 0.0
    playing: str = ""
    error: str = ""
    saved_name: str = ""
    stopping: bool = False

    def reset_result(self) -> None:
        self.phase = "selected" if self.source else "empty"
        self.progress = 0.0
        self.error = ""
        self.saved_name = ""

    def begin(self, operation: str, *, playing: str = "") -> None:
        self.operation = operation
        self.playing = playing
        self.error = ""
        if operation == "convert_file":
            self.reset_result()
            self.phase = "loading"

    def end(self) -> None:
        self.operation = ""
        self.playing = ""
        self.stopping = False

    def fail(self, error: str) -> None:
        if self.operation == "convert_file":
            self.phase = "error"
            self.progress = 0.0
        self.error = error
        self.end()

    def update_progress(self, progress: object) -> None:
        if type(progress) in (int, float) and 0 <= progress <= 1:
            self.progress = max(self.progress, float(progress))
