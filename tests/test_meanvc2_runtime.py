"""Check that the upstream MeanVC 2 loader leaves Seed-VC importable."""

from importlib.machinery import PathFinder
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from voxsolo.backend.engines.meanvc2 import MeanVcEngine, MeanVcPaths


class MeanVcRuntimeTests(unittest.TestCase):
    def test_live_waveform_suppression_holds_one_block_and_clears_queued_audio(self):
        paths = MeanVcPaths(Path("runtime"), Path("weights"), "120ms")
        engine = MeanVcEngine(paths, Path("speaker.npy"), steps=3, waveform_suppression=True)
        engine.runner = SimpleNamespace(_init_cache=lambda: None)
        first = np.full(5_760, 0.25, dtype=np.float32)
        second = np.full(5_760, 0.5, dtype=np.float32)

        with patch.object(engine, "_convert", side_effect=[first, second, second, first, first, second]):
            self.assertEqual(engine.process(first).size, 0)
            np.testing.assert_array_equal(engine.process(second), first)
            engine.reset()
            self.assertEqual(engine.process(second).size, 0)
            np.testing.assert_array_equal(engine.process(first), second)
            engine.unload()
            engine.runner = SimpleNamespace(_init_cache=lambda: None)
            self.assertEqual(engine.process(first).size, 0)
            np.testing.assert_array_equal(engine.process(second), first)

    def test_upstream_search_paths_are_scoped_to_runtime_import(self):
        with TemporaryDirectory() as folder, patch.object(sys, "frozen", True, create=True):
            root = Path(folder).resolve()
            runtime = root / "meanvc2"
            source = runtime / "src"
            source.mkdir(parents=True)
            (runtime / "run_rt.py").touch()
            (source / "modules.py").touch()
            seed = root / "seed-vc"
            (seed / "modules").mkdir(parents=True)
            module = SimpleNamespace()

            def import_runtime(name):
                self.assertEqual(name, "run_rt")
                self.assertEqual(sys.path[0], str(runtime))
                sys.path.insert(0, str(source))
                return module

            initial_paths = [str(seed), *sys.path]
            with patch.object(sys, "path", initial_paths.copy()), patch(
                "voxsolo.backend.engines.meanvc2.import_module", side_effect=import_runtime,
            ):
                self.assertIs(MeanVcPaths(runtime, root).load_runtime(), module)
                self.assertEqual(sys.path, initial_paths)
                spec = PathFinder.find_spec("modules", [path for path in sys.path if path.startswith(str(root))])
                self.assertEqual(list(spec.submodule_search_locations), [str(seed / "modules")])
