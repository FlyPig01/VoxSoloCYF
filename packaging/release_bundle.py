"""Stage, verify, publish and roll back a complete portable VoxSoloCYF release.

Uses only the standard library. No dependency installation, model downloads,
registry changes, or audio-device access are performed here.
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import uuid
import zipfile

PRODUCT = "VoxSoloCYF"
UPSTREAM_REVISION = "8f2fdbf483955f924b4c87ab34919170d0b704ed"
MODEL_FILES = (
    ("hubert_base/config.json", "base/hubert_base/config.json", "0346950779dfb7f9316fa74ed846e2b8a22a08eedfdc5387b73f327cb1a4a7cf"),
    ("hubert_base/preprocessor_config.json", "base/hubert_base/preprocessor_config.json", "7c1976a680fb7acc757cd36fb08eef878fa36c70b4c9d2d595df9c608bbbbf0e"),
    ("hubert_base/pytorch_model.bin", "base/hubert_base/pytorch_model.bin", "cc8c20f4b90a520757260197a3ff2505705a7adbd20ad9eeaa4e1a9b38442ef5"),
    ("rmvpe/rmvpe.pt", "base/rmvpe/rmvpe.pt", "6d62215f4306e3ca278246188607209f09af3dc77ed4232efdd069798c4ec193"),
    ("weights/Fp231rmvpe.pth", "voices/p231/voice.pth", "12f819e129c6e48779439e491b85593b8819d094f751c3515ea13be6bd8b5a59"),
    ("indices/added_IVF1216_Flat_nprobe_1_Fp231rmvpe_v2.index", "voices/p231/voice.index", "14c3a6fb421ed0c77654bb9ed5778307ff0204d7b047b6bbe37922af42f601ab"),
)


def utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    return value


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def inside(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or "\\" in relative:
        raise ValueError(f"Invalid release path: {relative!r}")
    parsed = PurePosixPath(relative)
    if parsed.is_absolute() or not parsed.parts or any(part in (".", "..") or ":" in part for part in parsed.parts):
        raise ValueError(f"Unsafe release path: {relative!r}")
    target = root.joinpath(*parsed.parts).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError(f"Release path escapes root: {relative!r}")
    return target


def linked(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def files_in(root: Path):
    if not root.exists():
        return
    for base, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            entry = Path(base) / name
            if linked(entry):
                raise ValueError(f"Linked entries are not supported in portable releases: {entry}")
        for name in sorted(files):
            yield Path(base) / name


def protocol_version(repo: Path) -> int:
    tree = ast.parse((repo / "src/voxsolo/shared/protocol.py").read_text(encoding="utf-8-sig"))
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "VERSION" for t in statement.targets):
            value = ast.literal_eval(statement.value)
            if type(value) is int and value > 0:
                return value
    raise ValueError("Shared protocol VERSION must be a positive integer constant")


def source_files(repo: Path) -> dict[str, Path]:
    result = {}
    for directory in ("src", "ui", "packaging/hooks"):
        for path in files_in(repo / directory):
            relative = path.relative_to(repo).as_posix()
            if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo") or path.name == "app-icon-preview.png":
                continue
            result[relative] = path
    for name in ("voxsolo-worker.spec", "voxsolo-frontend.spec"):
        path = repo / "packaging" / name
        if path.is_file():
            result[path.relative_to(repo).as_posix()] = path
    return result


def snapshot_sources(repo: Path, build_root: Path) -> tuple[Path, list[dict]]:
    """Capture once, then freeze both Analysis and EXE input to that same copy."""
    snapshot = (build_root / "snapshot").resolve()
    if snapshot.parent != build_root.resolve() or linked(snapshot):
        raise ValueError("Unexpected build snapshot path")
    before = source_files(repo)
    expected = {name: digest(path) for name, path in before.items()}
    if snapshot.exists():
        shutil.rmtree(snapshot)
    for relative, source in before.items():
        target = inside(snapshot, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    after = source_files(repo)
    if set(after) != set(before) or any(digest(path) != expected[name] for name, path in after.items()):
        raise RuntimeError("Source files changed while taking the build snapshot; freeze edits and retry")
    entries = []
    for relative, expected_hash in sorted(expected.items()):
        path = inside(snapshot, relative)
        if digest(path) != expected_hash:
            raise RuntimeError(f"Snapshot copy failed checksum verification: {relative}")
        entries.append(dict(path=relative, bytes=path.stat().st_size, sha256=expected_hash))
    return snapshot, entries


def prepare(repo: Path, version: str, build_root: Path, dist: Path) -> dict:
    numbers = version.split(".")
    if len(numbers) != 3 or any(not n.isdigit() or not 0 <= int(n) <= 65535 for n in numbers):
        raise ValueError("Product version must be three numeric components, such as 0.1.0")
    revision = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True, check=True).stdout
    build_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + revision[:8] + "-" + uuid.uuid4().hex[:6]
    context = build_root / "context"
    snapshot, snapshot_files = snapshot_sources(repo, build_root)
    stage = dist / ".staging" / build_id / PRODUCT
    stage.mkdir(parents=True, exist_ok=False)
    snapshot_hash = hashlib.sha256(json.dumps(snapshot_files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    common = dict(application=PRODUCT, product_version=version, build_id=build_id,
                  protocol_version=protocol_version(snapshot), source_snapshot_sha256=snapshot_hash)
    for component in ("frontend", "worker"):
        write_json(context / component / "build-info.json", {**common, "component": component})
        original = "VoxSoloCYF.exe" if component == "frontend" else "VoxSoloWorker.exe"
        numeric = tuple(int(n) for n in numbers) + (0,)
        resource = f'''VSVersionInfo(
  ffi=FixedFileInfo(filevers={numeric!r}, prodvers={numeric!r}, mask=0x3f,
    flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('CompanyName', 'VoxSoloCYF'),
    StringStruct('FileDescription', 'VoxSoloCYF' + {' Audio Worker' if component == 'worker' else ''!r}),
    StringStruct('FileVersion', {version!r}),
    StringStruct('InternalName', {original[:-4]!r}),
    StringStruct('OriginalFilename', {original!r}),
    StringStruct('ProductName', 'VoxSoloCYF'),
    StringStruct('ProductVersion', {version!r})
  ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])
'''
        (context / component / "windows-version.txt").write_text(resource, encoding="utf-8")
    write_json(context / "source-snapshot.json", {"sha256": snapshot_hash, "files": snapshot_files})
    result = {**common, "stage": str(stage), "context": str(context), "snapshot": str(snapshot),
              "source_revision": revision, "source_dirty": bool(status), "snapshot_files": snapshot_files}
    write_json(build_root / "current-build.json", result)
    return result


def copy_tree(source: Path, destination: Path) -> None:
    list(files_in(source))  # Reject links before copying anything.
    shutil.copytree(source, destination, dirs_exist_ok=True)


def stage_models(stage: Path, assets: Path, upstream: Path) -> None:
    for source, _, expected in MODEL_FILES:
        if digest(assets / source) != expected:
            raise ValueError(f"Pinned asset checksum mismatch: {assets / source}")
    for source, destination, _ in MODEL_FILES:
        target = stage / "models" / destination
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(assets / source, target)
    voice = {
        "schema_version": 1, "id": "p231", "name": "VCTK p231", "version": "v2", "f0": True,
        "sample_rate": 40000, "model": "voice.pth", "index": "voice.index", "development_fixture": True,
        "sha256": {"model": MODEL_FILES[4][2], "index": MODEL_FILES[5][2]},
        "source": {"repository": "Nekochu/RVC-VCTK_Voice-sample", "revision": "005c2f948ee9dafd7e3aa7f261b4c3a24beebeef"},
        "license": "Apache-2.0 as declared in the supplied upstream model card; review source and dataset attribution before public distribution.",
    }
    write_json(stage / "models/voices/p231/manifest.json", voice)
    licenses = stage / "licenses"
    licenses.mkdir(exist_ok=True)
    if (assets / "licenses").is_dir():
        copy_tree(assets / "licenses", licenses)
    if (assets / "STAGING_REPORT.json").is_file():
        shutil.copy2(assets / "STAGING_REPORT.json", licenses / "ASSET_STAGING_REPORT.json")
    for entry in upstream.iterdir():
        if entry.is_file() and (entry.name == "LICENSE" or entry.name.startswith("MIT")):
            shutil.copy2(entry, licenses / ("RVC-" + entry.name))


def inventory(root: Path, preserved: set[str] | None = None) -> list[dict]:
    preserved = preserved or set()
    entries = []
    for path in sorted(files_in(root)):
        relative = path.relative_to(root).as_posix()
        if relative == "manifest.json" or relative.startswith("data/"):
            continue
        scope = "program"
        if relative.startswith("models/"):
            scope = "user_model" if any(relative.startswith("models/voices/" + voice + "/") for voice in preserved) else "managed_model"
        entries.append(dict(path=relative, bytes=path.stat().st_size, sha256=digest(path), scope=scope))
    return entries


def sizes(entries: list[dict]) -> dict:
    total = lambda predicate: sum(item["bytes"] for item in entries if predicate(item["path"]))
    return {
        "frontend_bytes": total(lambda p: p == "VoxSoloCYF.exe" or p.startswith(("ui/", "ui-runtime/"))),
        "worker_bytes": total(lambda p: p.startswith("worker/")),
        "models_bytes": total(lambda p: p.startswith("models/")),
        "licenses_bytes": total(lambda p: p.startswith("licenses/")),
        "total_payload_bytes": total(lambda p: True),
        "archive_bytes": None,
    }


def finalize(stage: Path, context: dict) -> dict:
    entries = inventory(stage)
    by_path = {item["path"]: item for item in entries}
    manifest = {key: context[key] for key in ("application", "product_version", "build_id", "protocol_version")}
    manifest.update(schema_version=1, built_utc=utc(),
                    source={"revision": context["source_revision"], "dirty": context["source_dirty"],
                            "snapshot_sha256": context.get("source_snapshot_sha256"),
                            "files": context.get("snapshot_files", [])},
                    components={}, assets={"upstream_revision": UPSTREAM_REVISION}, files=entries,
                    sizes=sizes(entries), security={"upx": False, "defender": {"status": "not_run"}})
    for component, relative in (("frontend", "VoxSoloCYF.exe"), ("worker", "worker/VoxSoloWorker.exe")):
        manifest["components"][component] = {"build_id": context["build_id"], "executable": relative, "sha256": by_path[relative]["sha256"]}
    write_json(stage / "manifest.json", manifest)
    validate(stage)
    return manifest


def validate(root: Path, *, allow_voice_edits: bool = False) -> dict:
    root = root.resolve()
    manifest = read_json(root / "manifest.json")
    if manifest.get("application") != PRODUCT or manifest.get("schema_version") != 1 or not manifest.get("build_id"):
        raise ValueError("Unrecognized VoxSoloCYF release manifest")
    required_exes = {"frontend": "VoxSoloCYF.exe", "worker": "worker/VoxSoloWorker.exe"}
    recorded = set()
    for item in manifest["files"]:
        path = inside(root, item["path"])
        case_key = item["path"].casefold()
        if case_key in recorded:
            raise ValueError(f"Duplicate manifest path: {item['path']}")
        recorded.add(case_key)
        if item.get("scope") == "user_model" or (allow_voice_edits and item["path"].startswith("models/voices/")):
            continue  # A user may edit an installed voice after publication.
        if not path.is_file() or path.stat().st_size != item["bytes"] or digest(path) != item["sha256"]:
            raise ValueError(f"Release file failed verification: {item['path']}")
    for component, relative in required_exes.items():
        value = manifest["components"][component]
        if value.get("build_id") != manifest["build_id"] or value.get("executable") != relative:
            raise ValueError(f"Mismatched release component: {component}")
        if digest(inside(root, relative)) != value["sha256"]:
            raise ValueError(f"Executable checksum mismatch: {component}")
        info_path = "ui-runtime/build-info.json" if component == "frontend" else "worker/runtime/build-info.json"
        info = read_json(inside(root, info_path))
        for key in ("application", "build_id", "product_version", "protocol_version"):
            if info.get(key) != manifest.get(key):
                raise ValueError(f"Mismatched {component} build-info field: {key}")
        if info.get("component") != component:
            raise ValueError(f"Incorrect component in {info_path}")
    # New user voice files and data are allowed; program files must be listed.
    for path in files_in(root):
        relative = path.relative_to(root).as_posix()
        if relative == "manifest.json" or relative.startswith(("data/", "models/voices/")):
            continue
        if relative.casefold() not in recorded:
            raise ValueError(f"Unlisted program file: {relative}")
        if relative.startswith("ui-runtime/") and any(token in relative.casefold() for token in ("torch", "cudnn", "cublas", "faiss")):
            raise ValueError(f"Inference dependency leaked into UI: {relative}")
        if relative.startswith("ui-runtime/") and "webengine" in relative.casefold():
            raise ValueError(f"Unrequested browser dependency leaked into UI: {relative}")
        if relative.startswith("worker/runtime/") and ("pyside" in relative.casefold() or "/qt6" in relative.casefold()):
            raise ValueError(f"Qt dependency leaked into worker: {relative}")
    return manifest


def assert_stopped(root: Path) -> None:
    if os.name != "nt" or not root.exists():
        return
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    script = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); $ErrorActionPreference='Stop'; @(Get-Process -Name VoxSoloCYF,VoxSoloWorker -ErrorAction SilentlyContinue | ForEach-Object { $_.Path }) | ConvertTo-Json -Compress"
    result = subprocess.run([powershell, "-NoProfile", "-Command", script], capture_output=True, text=True, encoding="utf-8", check=True)
    paths = json.loads(result.stdout or "[]")
    if isinstance(paths, str):
        paths = [paths]
    if any(path and Path(path).resolve().is_relative_to(root.resolve()) for path in paths):
        raise RuntimeError("Close VoxSoloCYF and its audio worker before publishing or rolling back")


def preserve_user_files(previous: Path, candidate: Path) -> list[str]:
    if (previous / "data").is_dir():
        if (candidate / "data").exists():
            shutil.rmtree(candidate / "data")
        copy_tree(previous / "data", candidate / "data")
    try:
        old_manifest = read_json(previous / "manifest.json")
        old_files = {item["path"]: item for item in old_manifest["files"] if item.get("scope") == "managed_model"}
    except (OSError, ValueError, KeyError):
        old_files = {}
    preserved = []
    voices = previous / "models/voices"
    if voices.is_dir():
        for voice in voices.iterdir():
            if not voice.is_dir() or linked(voice):
                if linked(voice):
                    raise ValueError(f"Linked voice directory is unsupported: {voice}")
                continue
            prefix = "models/voices/" + voice.name + "/"
            expected = {name: value for name, value in old_files.items() if name.startswith(prefix)}
            actual = {path.relative_to(previous).as_posix(): path for path in files_in(voice)}
            changed = not expected or set(actual) != set(expected)
            if not changed:
                changed = any(digest(actual[name]) != item["sha256"] for name, item in expected.items())
            if changed:
                target = candidate / "models/voices" / voice.name
                if target.exists():
                    shutil.rmtree(target)
                copy_tree(voice, target)
                preserved.append(voice.name)
    return preserved


def record_preserved(root: Path, voices: list[str]) -> None:
    manifest = read_json(root / "manifest.json")
    for voice in voices:
        prefix = "models/voices/" + voice + "/"
        manifest["files"] = [item for item in manifest["files"] if not item["path"].startswith(prefix)]
        for path in files_in(root / "models/voices" / voice):
            manifest["files"].append(dict(path=path.relative_to(root).as_posix(), bytes=path.stat().st_size, sha256=digest(path), scope="user_model"))
    manifest["preserved_voice_ids"] = sorted(set(manifest.get("preserved_voice_ids", [])) | set(voices))
    manifest["sizes"] = sizes(manifest["files"])
    write_json(root / "manifest.json", manifest)


def startup_probe(root: Path) -> None:
    result = subprocess.run([str(root / "VoxSoloCYF.exe"), "--root", str(root), "--release-check"],
                            cwd=root.parent, capture_output=True, timeout=70,
                            startupinfo=_hidden_startup_info())
    report = dict(utc=utc(), kind="ui_and_worker_handshake", returncode=result.returncode,
                  stdout=result.stdout.decode("utf-8", "replace"), stderr=result.stderr.decode("utf-8", "replace"))
    write_json(root / "data/reports/release-startup.json", report)
    if result.returncode:
        raise RuntimeError(f"Published UI failed startup probe: exit {result.returncode}")


def _hidden_startup_info():
    if os.name != "nt":
        return None
    value = subprocess.STARTUPINFO()
    value.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    value.wShowWindow = 0
    return value


def candidate_check(root: Path, *, probe=startup_probe) -> dict:
    manifest = validate(root)
    probe(root)
    result = {"passed": True, "build_id": manifest["build_id"], "kind": "ui_and_worker_handshake", "utc": utc()}
    manifest["validation"] = {"release_check": result}
    write_json(root / "manifest.json", manifest)
    return result


def publish(candidate: Path, target: Path, *, probe=startup_probe) -> dict:
    candidate, target = candidate.resolve(), target.resolve()
    if candidate == target or candidate.is_relative_to(target) or target.is_relative_to(candidate):
        raise ValueError("Candidate and installed release must be separate, non-nested directories")
    if candidate.drive.casefold() != target.drive.casefold():
        raise ValueError("Activation staging and installed release must be on the same volume")
    if linked(candidate) or linked(target):
        raise ValueError("Release directories cannot be links")
    manifest = validate(candidate)
    assert_stopped(target)
    backup = None
    if target.exists():
        validate(target, allow_voice_edits=True)
        preserved = preserve_user_files(target, candidate)
        record_preserved(candidate, preserved)
        validate(candidate)
        old_id = read_json(target / "manifest.json")["build_id"]
        backup = target.parent / ".rollback" / (PRODUCT + "-" + old_id + "-" + uuid.uuid4().hex[:6])
        backup.parent.mkdir(parents=True, exist_ok=True)
    state_path = target.parent / ".voxsolo-release-state.json"
    state = dict(schema_version=1, target=str(target), candidate=str(candidate), backup=str(backup) if backup else None,
                 build_id=manifest["build_id"], status="prepared", utc=utc())
    write_json(state_path, state)
    if backup:
        os.replace(target, backup)
    try:
        os.replace(candidate, target)
        state["status"] = "activated"
        write_json(state_path, state)
        probe(target)
    except BaseException:
        if target.exists():
            failed = target.parent / ".failed" / (manifest["build_id"] + "-" + uuid.uuid4().hex[:6])
            failed.parent.mkdir(parents=True, exist_ok=True)
            os.replace(target, failed)
            state["failed"] = str(failed)
        if backup and backup.exists():
            os.replace(backup, target)
        state["status"] = "reverted_after_failure"
        write_json(state_path, state)
        raise
    state["status"] = "verified"
    write_json(state_path, state)
    return state


def rollback(target: Path, *, probe=startup_probe) -> dict:
    target = target.resolve()
    assert_stopped(target)
    state_path = target.parent / ".voxsolo-release-state.json"
    state = read_json(state_path)
    backup = Path(state.get("backup") or "").resolve()
    allowed = (target.parent / ".rollback").resolve()
    if not backup.is_relative_to(allowed) or not backup.is_dir():
        raise RuntimeError("No previous program release is available for rollback")
    validate(backup, allow_voice_edits=True)
    if target.exists():
        voices = preserve_user_files(target, backup)
        record_preserved(backup, voices)
    validate(backup)
    failed = target.parent / ".failed" / (PRODUCT + "-" + uuid.uuid4().hex[:8])
    failed.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        os.replace(target, failed)
    try:
        os.replace(backup, target)
        probe(target)
    except BaseException:
        if target.exists():
            os.replace(target, backup)
        if failed.exists():
            os.replace(failed, target)
        raise
    state.update(status="rolled_back", backup=str(failed), utc=utc(), build_id=read_json(target / "manifest.json")["build_id"])
    write_json(state_path, state)
    return state


def archive(root: Path, output: Path) -> dict:
    manifest = validate(root)
    check = manifest.get("validation", {}).get("release_check", {})
    if check.get("passed") is not True or check.get("build_id") != manifest["build_id"]:
        raise RuntimeError("Release startup/worker check must pass before creating an archive")
    partial = output.with_suffix(output.suffix + ".partial")
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=3, allowZip64=True) as bundle:
        for path in files_in(root):
            if not path.relative_to(root).as_posix().startswith("data/"):
                bundle.write(path, PRODUCT + "/" + path.relative_to(root).as_posix())
    os.replace(partial, output)
    return dict(path=str(output), bytes=output.stat().st_size, sha256=digest(output))


def record_security(root: Path, *, scan_defender: bool = False) -> dict:
    manifest = read_json(root / "manifest.json")
    result = {"upx": False, "windows_signatures": {}, "defender": {"status": "not_run"}}
    if os.name != "nt":
        result["windows_signatures"]["status"] = "not_windows"
    else:
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        environment = dict(os.environ, VOXSOLO_SCAN_ROOT=str(root), VOXSOLO_RUN_DEFENDER="1" if scan_defender else "0")
        script = r'''
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'
$scanResult = [ordered]@{ windows_signatures=@{}; defender=@{ status='not_run' } }
foreach ($program in @('VoxSoloCYF.exe', 'worker/VoxSoloWorker.exe')) {
    try {
        $signature = Get-AuthenticodeSignature -LiteralPath (Join-Path $env:VOXSOLO_SCAN_ROOT $program)
        $scanResult.windows_signatures[$program] = [string]$signature.Status
    } catch { $scanResult.windows_signatures[$program] = 'unavailable: ' + $_.Exception.Message }
}
if ($env:VOXSOLO_RUN_DEFENDER -eq '1') {
    try {
        $started = Get-Date
        $status = Get-MpComputerStatus
        Start-MpScan -ScanType CustomScan -ScanPath $env:VOXSOLO_SCAN_ROOT
        $detections = @(Get-MpThreatDetection | Where-Object { $_.InitialDetectionTime -ge $started } | ForEach-Object {
            @{ ThreatID=$_.ThreatID; ActionSuccess=$_.ActionSuccess; Resources=$_.Resources }
        })
        $scanResult.defender = @{
            status='scan_command_completed'; started_utc=$started.ToUniversalTime().ToString('o');
            signature_version=$status.AntivirusSignatureVersion;
            realtime_enabled=$status.RealTimeProtectionEnabled; detections=$detections
        }
    } catch { $scanResult.defender = @{ status='unavailable_or_failed'; error=$_.Exception.Message } }
}
$scanResult | ConvertTo-Json -Depth 6 -Compress
'''
        completed = subprocess.run([powershell, "-NoProfile", "-Command", script], env=environment,
                                   capture_output=True, text=True, encoding="utf-8", timeout=1800 if scan_defender else 30)
        if completed.returncode:
            result["windows_signatures"]["status"] = "query_failed"
            result["defender"] = {"status": "query_failed", "detail": completed.stderr[-2000:]}
        else:
            result.update(json.loads(completed.stdout))
    manifest["security"] = result
    write_json(root / "manifest.json", manifest)
    validate(root)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "stage-models", "finalize", "validate", "publish", "update", "rollback", "archive", "security", "check"))
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--root", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--upstream", type=Path)
    parser.add_argument("--product-version", default="0.1.0")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--scan-defender", action="store_true")
    args = parser.parse_args()
    repo = args.repo.resolve()
    build_root = repo / "build/voxsolo-release"
    target = (args.root or repo / "dist" / PRODUCT).resolve()
    if args.action == "prepare":
        value = prepare(repo, args.product_version, build_root, repo / "dist")
    elif args.action == "stage-models":
        stage_models(args.candidate.resolve(), args.assets.resolve(), args.upstream.resolve())
        value = {"models_staged": str(args.candidate)}
    elif args.action == "finalize":
        value = finalize(args.candidate.resolve(), read_json(build_root / "current-build.json"))
    elif args.action == "validate":
        manifest = validate(args.candidate.resolve() if args.candidate else target)
        value = {"valid": True, "build_id": manifest["build_id"], "sizes": manifest["sizes"]}
    elif args.action == "check":
        value = candidate_check(args.candidate.resolve() if args.candidate else target)
    elif args.action in ("publish", "update"):
        if args.action == "update" and not target.exists():
            raise ValueError("Update requires an installed release")
        value = publish(args.candidate, target)
    elif args.action == "rollback":
        value = rollback(target)
    elif args.action == "security":
        value = record_security(args.candidate.resolve() if args.candidate else target, scan_defender=args.scan_defender)
    else:
        value = archive(args.candidate.resolve() if args.candidate else target, args.output.resolve())
    print(json.dumps(value, ensure_ascii=False))


if __name__ == "__main__":
    main()
