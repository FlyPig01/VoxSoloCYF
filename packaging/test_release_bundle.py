"""Small filesystem transaction tests; no Qt, GPU, downloads, or application launch."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

spec = importlib.util.spec_from_file_location("release_bundle", Path(__file__).with_name("release_bundle.py"))
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTransactions(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="voxsolo-release-test-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def bundle(self, name: str, build_id: str) -> Path:
        root = self.root / name
        root.mkdir()
        for relative, value in (
            ("VoxSoloCYF.exe", build_id + "-gui"),
            ("worker/VoxSoloWorker.exe", build_id + "-worker"),
            ("models/voices/p231/voice.pth", build_id + "-default-model"),
            ("models/voices/p231/voice.index", build_id + "-default-index"),
        ):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value)
        context = dict(application="VoxSoloCYF", product_version="0.1.0", build_id=build_id,
                       protocol_version=1, source_revision="fixture", source_dirty=False)
        for component, path in (("frontend", "ui-runtime/build-info.json"), ("worker", "worker/runtime/build-info.json")):
            release.write_json(root / path, {**context, "component": component})
        release.finalize(root, context)
        return root

    def test_upgrade_preserves_data_customized_default_and_imported_voice_then_rollback(self):
        installed = self.bundle("VoxSoloCYF", "old")
        candidate = self.bundle("candidate", "new")
        release.write_json(installed / "data/settings.json", {"selected_input": "my-microphone"})
        (installed / "models/voices/p231/voice.pth").write_text("my-customized-default")
        imported = installed / "models/voices/my-own-voice"
        imported.mkdir()
        (imported / "voice.pth").write_text("imported")

        release.publish(candidate, installed, probe=lambda _: None)
        self.assertEqual((installed / "VoxSoloCYF.exe").read_text(), "new-gui")
        self.assertEqual((installed / "models/voices/p231/voice.pth").read_text(), "my-customized-default")
        # Whole-folder preservation keeps the user's model paired with its old index.
        self.assertEqual((installed / "models/voices/p231/voice.index").read_text(), "old-default-index")
        self.assertEqual((installed / "models/voices/my-own-voice/voice.pth").read_text(), "imported")
        release.write_json(installed / "data/settings.json", {"selected_input": "changed-after-upgrade"})
        release.rollback(installed, probe=lambda _: None)
        self.assertEqual((installed / "VoxSoloCYF.exe").read_text(), "old-gui")
        self.assertEqual(release.read_json(installed / "data/settings.json")["selected_input"], "changed-after-upgrade")
        self.assertEqual((installed / "models/voices/p231/voice.pth").read_text(), "my-customized-default")
        release.validate(installed)

    def test_failed_new_startup_restores_previous_program_and_settings(self):
        installed = self.bundle("VoxSoloCYF", "old")
        candidate = self.bundle("candidate", "new")
        release.write_json(installed / "data/settings.json", {"keep": True})

        def fail(_):
            raise RuntimeError("fixture startup failure")

        with self.assertRaisesRegex(RuntimeError, "fixture startup"):
            release.publish(candidate, installed, probe=fail)
        self.assertEqual(release.validate(installed)["build_id"], "old")
        self.assertEqual(release.read_json(installed / "data/settings.json"), {"keep": True})
        self.assertEqual(release.read_json(self.root / ".voxsolo-release-state.json")["status"], "reverted_after_failure")

    def test_mismatched_worker_and_escaping_paths_are_rejected_before_publish(self):
        installed = self.bundle("VoxSoloCYF", "old")
        candidate = self.bundle("candidate", "new")
        (candidate / "worker/VoxSoloWorker.exe").write_text("wrong-worker")
        with self.assertRaisesRegex(ValueError, "verification"):
            release.publish(candidate, installed, probe=lambda _: None)
        self.assertEqual(release.validate(installed)["build_id"], "old")
        with self.assertRaises(ValueError):
            release.inside(candidate, "../outside.exe")
        with self.assertRaises(ValueError):
            release.inside(candidate, "C:/outside.exe")

    def test_activation_rename_failure_restores_previous_directory(self):
        installed = self.bundle("VoxSoloCYF", "old")
        candidate = self.bundle("candidate", "new")
        replace = release.os.replace

        def interrupted(source, target):
            if Path(source) == candidate and Path(target) == installed:
                raise OSError("fixture filesystem interruption")
            return replace(source, target)

        with mock.patch.object(release.os, "replace", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "filesystem interruption"):
                release.publish(candidate, installed, probe=lambda _: None)
        self.assertEqual(release.validate(installed)["build_id"], "old")
        self.assertTrue(candidate.is_dir())

    def test_unversioned_install_is_not_treated_as_automatic_rollback_generation(self):
        installed = self.bundle("VoxSoloCYF", "legacy")
        candidate = self.bundle("candidate", "new")
        (installed / "manifest.json").unlink()
        with self.assertRaises(OSError):
            release.publish(candidate, installed, probe=lambda _: None)
        self.assertEqual((installed / "VoxSoloCYF.exe").read_text(), "legacy-gui")
        self.assertTrue(candidate.is_dir())

    def test_clean_archive_excludes_settings_and_recordings(self):
        candidate = self.bundle("candidate", "new")
        release.candidate_check(candidate, probe=lambda _: None)
        release.write_json(candidate / "data/settings.json", {"private": True})
        recording = candidate / "data/recordings/my-voice.wav"
        recording.parent.mkdir()
        recording.write_bytes(b"private audio")
        output = self.root / "VoxSoloCYF.zip"
        measured = release.archive(candidate, output)
        with zipfile.ZipFile(output) as bundle:
            self.assertIn("VoxSoloCYF/VoxSoloCYF.exe", bundle.namelist())
            self.assertFalse(any("/data/" in name for name in bundle.namelist()))
        self.assertEqual(measured["bytes"], output.stat().st_size)

    def test_archive_is_blocked_until_real_release_check_passes(self):
        candidate = self.bundle("candidate", "new")
        output = self.root / "must-not-exist.zip"
        with self.assertRaisesRegex(RuntimeError, "must pass"):
            release.archive(candidate, output)
        self.assertFalse(output.exists())

        def failed_probe(_):
            raise RuntimeError("missing frozen dependency")

        with self.assertRaisesRegex(RuntimeError, "frozen dependency"):
            release.candidate_check(candidate, probe=failed_probe)
        with self.assertRaises(RuntimeError):
            release.archive(candidate, output)
        self.assertFalse(output.exists())

    def test_source_snapshot_captures_new_import_and_isolated_qml(self):
        repo = self.root / "repo"
        for relative, text in (
            ("src/voxsolo/backend/main.py", "import voxsolo.backend.secure_pipe\n"),
            ("src/voxsolo/backend/secure_pipe.py", "READY = True\n"),
            ("src/voxsolo/shared/protocol.py", "VERSION = 1\n"),
            ("ui/Main.qml", "import QtQuick\nItem {}\n"),
            ("packaging/hooks/hook-PySide6.QtQml.py", "datas = []\n"),
        ):
            path = repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        snapshot, entries = release.snapshot_sources(repo, self.root / "build")
        (repo / "src/voxsolo/backend/main.py").write_text("raise RuntimeError('later edit')\n")
        (repo / "ui/Main.qml").write_text("bad later QML\n")
        self.assertIn("secure_pipe", (snapshot / "src/voxsolo/backend/main.py").read_text())
        self.assertTrue((snapshot / "src/voxsolo/backend/secure_pipe.py").is_file())
        self.assertIn("Item {}", (snapshot / "ui/Main.qml").read_text())
        self.assertEqual(release.protocol_version(snapshot), 1)
        self.assertTrue(any(item["path"].endswith("secure_pipe.py") for item in entries))


if __name__ == "__main__":
    unittest.main()
