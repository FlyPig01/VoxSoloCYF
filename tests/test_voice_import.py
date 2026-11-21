"""An invalid or cancelled import never becomes selectable."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from voxsolo.backend.voice_checkpoint import WeightsOnlyTorch
from voxsolo.backend.voice_import import install_voice
from voxsolo.shared.voices import voice_catalog


class VoiceImportTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="voxsolo-voice-import-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "models").mkdir()
        self.model = self.root / "Local voice.pth"
        self.model.write_bytes(b"model")
        self.index = self.root / "Local voice.index"
        self.index.write_bytes(b"index")
        self.cancelled = Event()

    def test_valid_import_registers_one_copy_and_preserves_both_inputs(self):
        with patch("voxsolo.backend.voice_import._verify_checkpoint") as checkpoint, \
                patch("voxsolo.backend.voice_import._verify_index") as index:
            imported = install_voice(self.root, str(self.model), str(self.index), self.cancelled)
            duplicate = install_voice(self.root, str(self.model), str(self.index), self.cancelled)
        self.assertEqual(imported, duplicate)
        checkpoint.assert_called_once()
        index.assert_called_once()
        voice = voice_catalog(self.root)[imported]
        self.assertEqual(voice.name, "Local voice")
        self.assertEqual(voice.files.voice.read_bytes(), self.model.read_bytes())
        self.assertEqual(voice.files.index.read_bytes(), self.index.read_bytes())
        self.assertEqual(list((self.root / "models/voices").iterdir()), [voice.files.voice.parent])

    def test_bad_index_does_not_leave_a_partial_voice(self):
        with patch("voxsolo.backend.voice_import._verify_checkpoint"), \
                patch("voxsolo.backend.voice_import._verify_index", side_effect=ValueError("bad index")):
            with self.assertRaisesRegex(ValueError, "bad index"):
                install_voice(self.root, str(self.model), str(self.index), self.cancelled)
        self.assertEqual(list((self.root / "models/voices").iterdir()), [])
        self.assertEqual(voice_catalog(self.root), {})

    def test_upstream_checkpoint_load_explicitly_enforces_weights_only(self):
        torch = Mock()
        WeightsOnlyTorch(torch).load("voice.pth", map_location="cpu", weights_only=False)
        torch.load.assert_called_once_with("voice.pth", map_location="cpu", weights_only=True)
