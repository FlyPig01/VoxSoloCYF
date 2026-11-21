"""Catalog tests using local metadata and placeholder checkpoint files."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from voxsolo.shared.voices import voice_catalog


class VoiceCatalogTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="voxsolo-voice-catalog-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.models = self.root / "dist" / "VoxSoloCYF" / "models"

    def voice(self, directory_name, **overrides):
        directory = self.models / "voices" / directory_name
        directory.mkdir(parents=True)
        (directory / "voice.pth").touch()
        (directory / "voice.index").touch()
        metadata = {"id": directory_name, "name": "普通话女声", "description": "普通话 · RVC v2",
                    "source": "test source", "license": "test license", "model_sha256": "1" * 64,
                    "index_sha256": "2" * 64, "index_rate": 0, **overrides}
        (directory / "voice.json").write_text(json.dumps(metadata), encoding="utf-8")
        return directory

    def test_local_catalog_reads_voice_ids_and_preserves_baseline_preset(self):
        legacy = self.models / "voices" / "p231"
        legacy.mkdir(parents=True)
        (legacy / "voice.pth").touch()
        (legacy / "voice.index").touch()
        selected = self.voice("dafeiyu")

        catalog = voice_catalog(self.root)

        self.assertEqual(list(catalog), ["p231", "dafeiyu"])
        self.assertEqual(catalog["p231"].index_rate, 0.3)
        self.assertEqual(catalog["dafeiyu"].index_rate, 0)
        self.assertEqual(catalog["dafeiyu"].files.voice, selected / "voice.pth")
        self.assertEqual(catalog["dafeiyu"].public(), {
            "id": "dafeiyu", "name": "普通话女声", "description": "普通话 · RVC v2",
            "source": "test source", "license": "test license"})

    def test_malformed_or_missing_assets_are_omitted(self):
        self.voice("wrong-id", id="p231")
        self.voice("invalid-hash", model_sha256="bogus")
        self.voice("index-without-pin", index_sha256=None, index_rate=0.3)
        missing = self.voice("missing-index")
        (missing / "voice.index").unlink()

        with self.assertLogs("voxsolo.shared.voices", level="WARNING"):
            self.assertEqual(voice_catalog(self.root), {})


if __name__ == "__main__":
    unittest.main()
