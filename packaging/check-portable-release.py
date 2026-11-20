"""Check a frozen release in a Chinese/space path without GPU or audio streams.

The original release is read-only. Only immutable runtime/model files in the
test copy may be hard-linked; every file intentionally edited is a real copy.
Windows Defender scanning is intentionally a separate, explicitly run action.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def clone_release(source: Path, target: Path, *, copy_all: bool = False) -> dict:
    if target.exists() or source == target or target.is_relative_to(source):
        raise ValueError("Test destination must be a new directory outside the original release")
    counts = {"hardlinked_files": 0, "copied_files": 0, "logical_bytes": 0}
    for base, directories, files in os.walk(source, followlinks=False):
        directories[:] = [name for name in directories if Path(base, name).relative_to(source).parts[0] != "data"]
        for name in directories + files:
            entry = Path(base, name)
            if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
                raise ValueError(f"Linked release entries are unsupported: {entry}")
        for name in files:
            path = Path(base, name)
            relative = path.relative_to(source)
            if relative.parts[0] == "data":
                continue
            output = target / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            # The test mutates neither runtime libraries nor model assets.
            # Keep all identity metadata and executable files independent.
            immutable = (relative.parts[0] in ("ui-runtime", "models") or relative.parts[:2] == ("worker", "runtime"))
            immutable = immutable and path.name != "build-info.json" and path.suffix.casefold() != ".exe"
            if immutable and not copy_all:
                try:
                    os.link(path, output)
                    counts["hardlinked_files"] += 1
                except OSError:
                    shutil.copy2(path, output)
                    counts["copied_files"] += 1
            else:
                shutil.copy2(path, output)
                counts["copied_files"] += 1
            counts["logical_bytes"] += path.stat().st_size
    return counts


def running_workers(root: Path) -> list[str]:
    if os.name != "nt":
        return []
    shell = shutil.which("pwsh") or shutil.which("powershell")
    script = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); @(Get-Process -Name VoxSoloWorker -ErrorAction SilentlyContinue | ForEach-Object {$_.Path}) | ConvertTo-Json -Compress"
    result = subprocess.run([shell, "-NoProfile", "-Command", script], capture_output=True,
                            text=True, encoding="utf-8", check=True)
    paths = json.loads(result.stdout or "[]")
    if isinstance(paths, str):
        paths = [paths]
    return [path for path in paths if path and Path(path).resolve().is_relative_to(root)]


def run_check(root: Path, cwd: Path, arguments: list[str], expected: int) -> dict:
    environment = dict(os.environ)
    for key in ("PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QML_IMPORT_PATH", "VOXSOLO_TEST_INPUT"):
        environment.pop(key, None)
    startup = None
    if os.name == "nt":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
    started = time.perf_counter()
    completed = subprocess.run([str(root / "VoxSoloCYF.exe"), "--root", str(root), *arguments],
                               cwd=cwd, env=environment, capture_output=True, timeout=75, startupinfo=startup)
    result = {
        "arguments": arguments, "cwd": str(cwd), "returncode": completed.returncode,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3), "expected": expected,
        "stdout": completed.stdout.decode("utf-8", "replace"),
        "stderr": completed.stderr.decode("utf-8", "replace"),
    }
    result["passed"] = completed.returncode == expected
    if not result["passed"]:
        raise RuntimeError("Portable check failed: " + json.dumps(result, ensure_ascii=False))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--work-root", type=Path)
    parser.add_argument("--copy-all", action="store_true", help="Use ordinary copies for all runtime/model files")
    args = parser.parse_args()
    source = args.source.resolve()
    repo = Path(__file__).resolve().parents[1]
    work = (args.work_root or repo / ".work/portable-check").resolve()
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8-sig"))
    if manifest.get("application") != "VoxSoloCYF" or not manifest.get("validation", {}).get("release_check", {}).get("passed"):
        raise ValueError("Use a complete release that passed the build's startup gate")
    protected = [source / name for name in (
        "manifest.json", "VoxSoloCYF.exe", "worker/VoxSoloWorker.exe",
        "ui-runtime/build-info.json", "worker/runtime/build-info.json",
    )]
    originals = {str(path): sha256(path) for path in protected}
    session = work / (manifest["build_id"] + "-" + uuid.uuid4().hex[:6])
    test_root = session / "中文 空格路径" / "VoxSoloCYF"
    cwd = session / "另一工作目录 unrelated cwd"
    cwd.mkdir(parents=True)
    report = {"build_id": manifest["build_id"], "source": str(source), "test_root": str(test_root),
              "audio_streams_opened": False, "gpu_inference_requested": False, "defender_scan": "not_run", "checks": []}
    report_path = session / "portable-check.json"
    try:
        report["copy"] = clone_release(source, test_root, copy_all=args.copy_all)
        if running_workers(test_root):
            raise RuntimeError("Test copy already has a running worker")
        screenshot = test_root / "data/reports/portable-preview.png"
        report["checks"].append(run_check(test_root, cwd, ["--smoke-ui", "--screenshot", str(screenshot)], 0))
        if not screenshot.is_file() or screenshot.stat().st_size == 0:
            raise RuntimeError("Frozen preview did not create its screenshot")
        report["checks"].append(run_check(test_root, cwd, ["--release-check"], 0))

        worker = test_root / "worker/VoxSoloWorker.exe"
        disabled = worker.with_suffix(".exe.disabled")
        worker.rename(disabled)
        try:
            report["checks"].append(run_check(test_root, cwd, ["--smoke-ui"], 0))
            if running_workers(test_root):
                raise RuntimeError("A worker was unexpectedly started by the no-worker preview")
        finally:
            disabled.rename(worker)

        identity_path = test_root / "worker/runtime/build-info.json"
        original_identity = identity_path.read_bytes()
        identity = json.loads(original_identity.decode("utf-8-sig"))
        identity["build_id"] = "deliberately-old-worker-identity"
        write_json(identity_path, identity)
        try:
            report["checks"].append(run_check(test_root, cwd, ["--release-check"], 7))
            if running_workers(test_root):
                raise RuntimeError("Identity mismatch left a worker running")
        finally:
            identity_path.write_bytes(original_identity)
        report["passed"] = True
    except BaseException as error:
        report["passed"] = False
        report["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        report["original_files_unchanged"] = all(sha256(Path(path)) == expected for path, expected in originals.items())
        if not report["original_files_unchanged"]:
            report["passed"] = False
        write_json(report_path, report)
        print(report_path)
    if not report["original_files_unchanged"]:
        raise RuntimeError("Original release identity files changed during the test")


if __name__ == "__main__":
    main()
