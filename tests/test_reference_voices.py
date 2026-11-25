"""Manage imported references without changing built-in voices or source recordings."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from voxsolo.backend.reference_voices import (
    _next_import_name, delete_reference, install_reference, rename_reference, voice_catalog,
)


class ReferenceVoiceTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="voxsolo-reference-voices-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def create_voice(self, voice_id, library="data/voices", *, speaker=True, name="原音色"):
        directory = self.root / library / voice_id
        directory.mkdir(parents=True)
        (directory / "reference.wav").write_bytes(b"reference audio")
        if speaker:
            (directory / "speaker.npy").write_bytes(b"speaker embedding")
        metadata = {"id": voice_id, "name": name, "description": "参考录音", "source": "本机导入",
                    "license": "由导入者提供授权", "extra": {"preserve": True}}
        (directory / "voice.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8-sig")
        return directory

    def test_rename_preserves_imported_voice_id_and_reference_files(self):
        directory = self.create_voice("voice-example")
        manifest = directory / "voice.json"
        original = json.loads(manifest.read_text(encoding="utf-8-sig"))

        rename_reference(self.root, "voice-example", "  新音色  ")

        voice = voice_catalog(self.root)["voice-example"]
        self.assertEqual(voice.name, "新音色")
        self.assertTrue(voice.public()["imported"])
        self.assertEqual(voice.reference.read_bytes(), b"reference audio")
        self.assertEqual(voice.speaker.read_bytes(), b"speaker embedding")
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8")), {**original, "name": "新音色"})
        self.assertEqual({entry.name for entry in directory.iterdir()}, {"reference.wav", "speaker.npy", "voice.json"})

    def test_delete_removes_imported_copy_and_preserves_source(self):
        directory = self.create_voice("voice-example", speaker=False)
        source = self.root / "source.wav"
        source.write_bytes(b"reference audio")

        delete_reference(self.root, "voice-example")

        self.assertNotIn("voice-example", voice_catalog(self.root))
        self.assertEqual(list(directory.parent.iterdir()), [])
        self.assertEqual(source.read_bytes(), b"reference audio")

    def test_builtin_voices_and_invalid_ids_cannot_be_changed(self):
        packaged = self.create_voice("packaged", "models/voices")
        local_duplicate = self.create_voice("packaged")
        reserved = self.create_voice("ssb0009")
        catalog = voice_catalog(self.root)
        self.assertFalse(catalog["packaged"].public()["imported"])
        self.assertFalse(catalog["ssb0009"].public()["imported"])

        for voice_id in ("packaged", "ssb0009", "../voices/packaged", "missing"):
            with self.subTest(voice_id=voice_id):
                with self.assertRaises(ValueError):
                    rename_reference(self.root, voice_id, "新音色")
                with self.assertRaises(ValueError):
                    delete_reference(self.root, voice_id)
        for directory in (packaged, local_duplicate, reserved):
            self.assertTrue((directory / "reference.wav").is_file())
            self.assertEqual(json.loads((directory / "voice.json").read_text(encoding="utf-8-sig"))["name"], "原音色")

    def test_invalid_name_or_failed_replace_keeps_original_manifest(self):
        directory = self.create_voice("voice-example")
        manifest = directory / "voice.json"
        original = manifest.read_bytes()

        for name in ("   ", "名" * 97):
            with self.subTest(name=name), self.assertRaises(ValueError):
                rename_reference(self.root, "voice-example", name)
        with patch.object(Path, "replace", side_effect=OSError("write failed")), self.assertRaises(OSError):
            rename_reference(self.root, "voice-example", "新音色")

        self.assertEqual(manifest.read_bytes(), original)
        self.assertEqual({entry.name for entry in directory.iterdir()}, {"reference.wav", "speaker.npy", "voice.json"})

    def test_next_import_name_uses_the_smallest_free_number(self):
        self.assertEqual(_next_import_name(self.root), "我的录音 01")
        self.create_voice("voice-a", name="我的录音 01")
        self.assertEqual(_next_import_name(self.root), "我的录音 02")
        self.create_voice("voice-b", name="我的录音 03")
        self.assertEqual(_next_import_name(self.root), "我的录音 02")
        self.create_voice("packaged-name", "models/voices", name="我的录音 09")
        self.assertEqual(_next_import_name(self.root), "我的录音 02")

    def test_install_reference_uses_friendly_default_name(self):
        import numpy as np

        source = self.root / "BV1Bq4y1Y7GC-P1-00m22.1s-00m37.3s.wav"
        audio = SimpleNamespace(pcm=np.full(22_050 * 3, 0.1, dtype=np.float32),
                                sample_rate=22_050, duration_seconds=3.0)

        def fake_write(path, pcm, sample_rate, subtype=None):
            Path(path).write_bytes(b"reference audio")

        with patch("voxsolo.backend.session.file_conversion.read_source_audio", return_value=audio), \
                patch("soundfile.write", side_effect=fake_write):
            first = install_reference(self.root, source, Event())
            second = install_reference(self.root, source, Event())

        catalog = voice_catalog(self.root)
        self.assertEqual(catalog[first].name, "我的录音 01")
        self.assertEqual(catalog[second].name, "我的录音 02")
        self.assertTrue(catalog[first].imported)
        self.assertTrue(catalog[second].imported)
