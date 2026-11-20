"""Settings persistence and device-name migration checks."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from voxsolo.frontend.settings_store import SettingsStore


class SettingsStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="voxsolo-settings-")
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "子目录" / "settings.json"
        self.store = SettingsStore(self.path)

    def test_missing_invalid_and_non_object_settings_read_as_empty(self):
        self.assertEqual(self.store.read(), {})
        self.path.parent.mkdir(parents=True)
        self.path.write_text("not json", encoding="utf-8")
        self.assertEqual(self.store.read(), {})
        self.path.write_text("[]", encoding="utf-8")
        self.assertEqual(self.store.read(), {})

    def test_write_atomically_round_trips_unicode_and_unknown_fields(self):
        settings = {"input_name": "麦克风（USB）", "future_option": {"value": 7}}
        self.store.write(settings)
        self.assertEqual(self.store.read(), settings)
        self.assertFalse(self.path.with_suffix(f".{os.getpid()}.part").exists())

    def test_restore_device_prefers_exact_names_and_requires_unambiguous_fallback(self):
        devices = [{"id": 1, "name": "Headphones USB"}, {"id": 2, "name": "AULA-G7 Headphones"}]
        self.assertEqual(SettingsStore.restore_device(devices, "AULA-G7 Headphones"), 2)
        self.assertEqual(SettingsStore.restore_device(devices, None), -1)
        self.assertEqual(SettingsStore.restore_device([{"id": 3, "name": "Only mic"}], None), 3)


if __name__ == "__main__":
    unittest.main()
