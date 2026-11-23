"""Check that the upstream MeanVC 2 loader leaves Seed-VC importable."""

from importlib.machinery import PathFinder
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from voxsolo.backend.engines.meanvc2 import MeanVcPaths


class MeanVcRuntimeTests(unittest.TestCase):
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
