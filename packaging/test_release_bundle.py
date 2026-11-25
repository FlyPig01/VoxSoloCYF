"""Small filesystem transaction tests; no Qt, GPU, downloads, or application launch."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("release_bundle", Path(__file__).with_name("release_bundle.py"))
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTransactions(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="voxsolo-release-test-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def bundle(self, name: str, build_id: str, *, rvc: bool = False) -> Path:
        root = self.root / name
        root.mkdir()
        files = [
            ("VoxSoloCYF.exe", build_id + "-gui"),
            ("worker/VoxSoloWorker.exe", build_id + "-worker"),
        ]
        if rvc:
            files += [
                ("models/voices/p231/voice.pth", build_id + "-default-model"),
                ("models/voices/p231/voice.index", build_id + "-default-index"),
            ]
        else:
            files += [
                ("models/voices/ssb0009/reference.wav", build_id + "-default-reference"),
                ("models/voices/ssb0009/speaker.npy", build_id + "-default-speaker"),
            ]
        for relative, value in files:
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value)
        if rvc:
            release.write_json(root / "licenses/voice-assets.json", {"upstream_revision": "legacy-rvc-fixture"})
        context = dict(application="VoxSoloCYF", product_version="0.1.0", build_id=build_id,
                       protocol_version=1, source_revision="fixture", source_dirty=False)
        for component, path in (("frontend", "ui-runtime/build-info.json"), ("worker", "worker/runtime/build-info.json")):
            release.write_json(root / path, {**context, "component": component})
        release.finalize(root, context)
        return root

    def test_upgrade_preserves_data_and_customized_voices_without_backup(self):
        installed = self.bundle("VoxSoloCYF", "old", rvc=True)
        candidate = self.bundle("candidate", "new")
        release.write_json(installed / "data/settings.json", {"selected_input": "my-microphone"})
        (installed / "models/voices/p231/voice.pth").write_text("my-customized-default")
        imported = installed / "models/voices/my-own-voice"
        imported.mkdir()
        (imported / "voice.pth").write_text("imported")
        (self.root / ".rollback/old-release").mkdir(parents=True)
        (self.root / ".failed/failed-release").mkdir(parents=True)

        release.publish(candidate, installed, probe=lambda _: None)
        self.assertEqual((installed / "VoxSoloCYF.exe").read_text(), "new-gui")
        self.assertEqual((installed / "data/legacy-rvc-voices/p231/voice.pth").read_text(), "my-customized-default")
        # Whole-folder preservation keeps the user's model paired with its old index.
        self.assertEqual((installed / "data/legacy-rvc-voices/p231/voice.index").read_text(), "old-default-index")
        self.assertEqual((installed / "data/legacy-rvc-voices/my-own-voice/voice.pth").read_text(), "imported")
        self.assertEqual((installed / "models/voices/ssb0009/reference.wav").read_text(), "new-default-reference")
        self.assertFalse((installed / "models/voices/p231").exists())
        self.assertFalse((self.root / ".rollback").exists())
        self.assertFalse((self.root / ".failed").exists())
        self.assertFalse((self.root / ".voxsolo-release-state.json").exists())
        release.validate(installed)

    def test_failed_post_publish_probe_does_not_create_backup(self):
        installed = self.bundle("VoxSoloCYF", "old")
        candidate = self.bundle("candidate", "new")
        release.write_json(installed / "data/settings.json", {"keep": True})

        def fail(_):
            raise RuntimeError("fixture startup failure")

        with self.assertRaisesRegex(RuntimeError, "fixture startup"):
            release.publish(candidate, installed, probe=fail)
        self.assertEqual(release.validate(installed)["build_id"], "new")
        self.assertEqual(release.read_json(installed / "data/settings.json"), {"keep": True})
        self.assertFalse((self.root / ".rollback").exists())
        self.assertFalse((self.root / ".failed").exists())

    def test_upgrade_ignores_only_regenerated_worker_runtime_caches(self):
        installed = self.bundle("VoxSoloCYF", "old")
        candidate = self.bundle("candidate", "new")
        bytecode = installed / "worker/runtime/librosa/core/__pycache__/codec.cpython-312.pyc"
        numba_cache = installed / "worker/runtime/librosa/core/__pycache__/audio.1.nbc"
        bytecode.parent.mkdir(parents=True)
        bytecode.write_bytes(b"old bytecode")
        numba_cache.write_bytes(b"old numba cache")

        with self.assertRaisesRegex(ValueError, "worker/runtime/librosa"):
            release.validate(installed)
        release.publish(candidate, installed, probe=lambda _: None)
        self.assertEqual(release.validate(installed)["build_id"], "new")

    def test_upgrade_replaces_a_partially_removed_install_and_keeps_data(self):
        installed = self.bundle("VoxSoloCYF", "old")
        candidate = self.bundle("candidate", "new")
        release.write_json(installed / "data/settings.json", {"keep": "selected voice"})
        (installed / "licenses").mkdir()
        (installed / "licenses/old-license.txt").write_text("old")
        (installed / "licenses/old-license.txt").unlink()

        release.publish(candidate, installed, probe=lambda _: None)

        self.assertEqual(release.validate(installed)["build_id"], "new")
        self.assertEqual(release.read_json(installed / "data/settings.json"), {"keep": "selected voice"})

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

    def test_activation_rename_failure_does_not_create_backup(self):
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
        self.assertFalse(installed.exists())
        self.assertTrue(candidate.is_dir())
        self.assertFalse((self.root / ".rollback").exists())
        self.assertFalse((self.root / ".failed").exists())

    def test_unversioned_install_is_rejected_before_replacement(self):
        installed = self.bundle("VoxSoloCYF", "legacy")
        candidate = self.bundle("candidate", "new")
        (installed / "manifest.json").unlink()
        with self.assertRaises(OSError):
            release.publish(candidate, installed, probe=lambda _: None)
        self.assertEqual((installed / "VoxSoloCYF.exe").read_text(), "legacy-gui")
        self.assertTrue(candidate.is_dir())

    def test_unchanged_rvc_model_is_retired(self):
        installed = self.bundle("VoxSoloCYF", "old", rvc=True)
        candidate = self.bundle("candidate", "new")
        release.publish(candidate, installed, probe=lambda _: None)
        self.assertFalse((installed / "data/legacy-rvc-voices/p231").exists())
        self.assertFalse((installed / "models/voices/p231").exists())

    def test_stage_models_uses_complete_lock(self):
        repo = self.root / "repo"
        stage = self.root / "candidate"
        files = (
            "base/seed-vc-v1-base/DiT_seed_v2_uvit_whisper_base_f0_44k_bigvgan_pruned_ft_ema_v2.pth",
            "base/seed-vc-v1-base/rmvpe.pt",
            "base/meanvc2/preprocess/ckpts/fastu2pp_80ms.pt",
            "base/meanvc2/preprocess/ckpts/fastu2pp_160ms.pt",
        )
        assets = []
        for relative in files:
            source = repo / relative
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(relative)
            assets.append({"source": relative, "destination": relative, "sha256": release.digest(source)})
        for relative in (
            ".work/seed-vc-probe/upstream/LICENSE",
            ".work/meanvc2-probe/MeanVC2-mean-revision/README.md",
            ".work/voice-reference-probe/reference-manifest.json",
        ):
            source = repo / relative
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(relative)
        lock = repo / "voice-models.json"
        release.write_json(lock, {"upstream": {"meanvc2": "mean-revision"}, "mean_model": "120ms",
                                  "models": assets, "voices": []})

        release.stage_models(stage, repo, lock)

        for relative in files:
            self.assertEqual((stage / "models" / relative).read_text(), relative)
        manifest = release.read_json(stage / "licenses/voice-assets.json")
        self.assertEqual(manifest["mean_model"], "120ms")
        self.assertEqual(set(manifest["assets"]), set(files))

    def test_stage_models_reuses_only_matching_installed_assets(self):
        repo = self.root / "repo"
        stage = self.root / "candidate"
        installed = repo / "dist" / release.PRODUCT
        destination = "base/seed-vc-v1-base/campplus_cn_common.bin"
        legacy_destination = "base/seed-vc-v1-tiny/campplus_cn_common.bin"
        legacy = installed / "models" / legacy_destination
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"fixed speaker embedding")
        license_names = ("Seed-VC-LICENSE.txt", "MeanVC2-README.md", "AISHELL-3-sources.json")
        (installed / "licenses").mkdir()
        for name in license_names:
            (installed / "licenses" / name).write_text(name)
        lock = repo / "voice-models.json"
        release.write_json(lock, {"upstream": {"meanvc2": "mean-revision"}, "mean_model": "120ms",
                                  "voices": [], "models": [{
                                      "source": ".work/campplus_cn_common.bin",
                                      "destination": destination,
                                      "legacy_destination": legacy_destination,
                                      "sha256": release.digest(legacy),
                                  }]})

        release.stage_models(stage, repo, lock)
        self.assertEqual((stage / "models" / destination).read_bytes(), legacy.read_bytes())
        self.assertFalse((stage / "models" / legacy_destination).exists())
        self.assertIn(destination, release.read_json(stage / "licenses/voice-assets.json")["assets"])
        legacy.write_bytes(b"mismatched speaker embedding")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            release.stage_models(self.root / "rejected", repo, lock)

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

    def test_frozen_python_rejects_stale_code_from_same_snapshot_path(self):
        stage = self.root / "candidate"
        snapshot = self.root / "snapshot"
        module = "src/voxsolo/shared/example.py"
        files = ("src/voxsolo/frontend/main.py", "src/voxsolo/backend/main.py", module)
        old_source = "def enabled():\n    return False\n"
        for relative in files:
            path = snapshot / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(old_source, encoding="utf-8")

        def archived_sources(executable, entry_point):
            code = compile(old_source, "frozen.py", "exec", dont_inherit=True, optimize=0)
            yield entry_point, code
            if executable.name == "VoxSoloWorker.exe":
                yield module, code

        with mock.patch.object(release, "frozen_python_sources", archived_sources):
            self.assertEqual(release.verify_frozen_python(stage, snapshot),
                             {"VoxSoloCYF.exe": 1, "worker/VoxSoloWorker.exe": 2})
            (snapshot / module).write_text("def enabled():\n    return True\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"VoxSoloWorker\.exe: src/voxsolo/shared/example\.py"):
                release.verify_frozen_python(stage, snapshot)


if __name__ == "__main__":
    unittest.main()
