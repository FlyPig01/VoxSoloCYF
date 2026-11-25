"""Stage, verify and publish a complete VoxSoloCYF release.

Uses the standard library except when checking Python archives from PyInstaller.
This helper does not install dependencies or download models.
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import marshal
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
from time import sleep
import uuid

PRODUCT = "VoxSoloCYF"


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
    for directory in ("src", "ui", "packaging/hooks", "locks"):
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


def frozen_python_sources(executable: Path, entry_point: str):
    from PyInstaller.archive.readers import CArchiveReader, PKG_ITEM_PYSOURCE, PKG_ITEM_PYZ
    from PyInstaller.loader.pyimod01_archive import PYZ_ITEM_MODULE, PYZ_ITEM_PKG

    archive = CArchiveReader(str(executable))
    if archive.toc.get("main", (None,))[-1] != PKG_ITEM_PYSOURCE:
        raise ValueError(f"Missing frozen Python entry point: {executable}")
    yield entry_point, marshal.loads(archive.extract("main"))

    pyz_names = [name for name, entry in archive.toc.items() if entry[-1] == PKG_ITEM_PYZ]
    if len(pyz_names) != 1:
        raise ValueError(f"Expected one frozen Python module archive: {executable}")
    pyz = archive.open_embedded_archive(pyz_names[0])
    if pyz.toc.get("voxsolo", (None,))[0] != PYZ_ITEM_PKG:
        raise ValueError(f"Missing frozen voxsolo package: {executable}")
    for module, (kind, *_) in pyz.toc.items():
        if module != "voxsolo" and not module.startswith("voxsolo."):
            continue
        if kind not in (PYZ_ITEM_MODULE, PYZ_ITEM_PKG):
            continue
        path = module.replace(".", "/")
        suffix = "/__init__.py" if kind == PYZ_ITEM_PKG else ".py"
        yield f"src/{path}{suffix}", pyz.extract(module)


def verify_frozen_python(stage: Path, snapshot: Path) -> dict[str, int]:
    verified = {}
    for name, entry_point in (
        ("VoxSoloCYF.exe", "src/voxsolo/frontend/main.py"),
        ("worker/VoxSoloWorker.exe", "src/voxsolo/backend/main.py"),
    ):
        verified[name] = 0
        for relative, frozen_code in frozen_python_sources(stage / name, entry_point):
            source = inside(snapshot, relative)
            if not source.is_file():
                raise ValueError(f"Frozen Python missing from source snapshot: {name}: {relative}")
            expected_code = compile(source.read_bytes(), relative, "exec", dont_inherit=True, optimize=0)
            # Code object equality includes nested code and ignores the embedded source filename.
            if frozen_code != expected_code:
                raise ValueError(f"Frozen Python differs from source snapshot: {name}: {relative}")
            verified[name] += 1
    return verified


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


def stage_models(stage: Path, repo: Path, lock_path: Path) -> None:
    lock = read_json(lock_path)
    installed = repo / "dist" / PRODUCT
    files = [(entry["destination"], entry) for entry in lock["models"]]
    for voice in lock["voices"]:
        files += [(f"voices/{voice['id']}/{name}", entry) for name, entry in voice["files"].items()]
    for destination, entry in files:
        source = inside(repo, entry["source"])
        if not source.is_file():
            installed_path = entry.get("legacy_destination", destination)
            current = inside(installed / "models", destination)
            source = current if current.is_file() else inside(installed / "models", installed_path)
        if not source.is_file() or digest(source) != entry["sha256"]:
            raise ValueError(f"Pinned asset missing or checksum mismatch: {source}")
        target = inside(stage / "models", destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    for voice in lock["voices"]:
        manifest = {key: value for key, value in voice.items() if key != "files"}
        write_json(stage / "models/voices" / voice["id"] / "voice.json", manifest)
    sources = {name: {k: v for k, v in entry.items() if k not in ("source", "destination", "legacy_destination")}
               for name, entry in files}
    write_json(stage / "licenses/voice-assets.json",
               {"upstream": lock["upstream"], "mean_model": lock["mean_model"], "assets": sources})
    seed_root = repo / ".work/seed-vc-probe/upstream"
    mean_root = repo / ".work/meanvc2-probe" / ("MeanVC2-" + lock["upstream"]["meanvc2"])
    notices = {entry["license_file"] for _, entry in files if "license_file" in entry}
    if "s3prl" in lock["upstream"]:
        notices.add("S3PRL-LICENSE.txt")
    for source, name in (
        (seed_root / "LICENSE", "Seed-VC-LICENSE.txt"),
        (mean_root / "README.md", "MeanVC2-README.md"),
        (repo / ".work/voice-reference-probe/reference-manifest.json", "AISHELL-3-sources.json"),
        *((inside(repo / ".work/meanvc2-speaker-assets", name), name) for name in sorted(notices)),
    ):
        if not source.is_file():
            source = inside(installed / "licenses", name)
        shutil.copy2(source, inside(stage / "licenses", name))


def inventory(root: Path) -> list[dict]:
    entries = []
    for path in sorted(files_in(root)):
        relative = path.relative_to(root).as_posix()
        if relative == "manifest.json" or relative.startswith("data/"):
            continue
        scope = "managed_model" if relative.startswith("models/") else "program"
        entries.append(dict(path=relative, bytes=path.stat().st_size, sha256=digest(path), scope=scope))
    return entries


def sizes(entries: list[dict]) -> dict:
    def total(predicate):
        return sum(item["bytes"] for item in entries if predicate(item["path"]))

    return {
        "frontend_bytes": total(lambda p: p == "VoxSoloCYF.exe" or p.startswith(("ui/", "ui-runtime/"))),
        "worker_bytes": total(lambda p: p.startswith("worker/")),
        "models_bytes": total(lambda p: p.startswith("models/")),
        "licenses_bytes": total(lambda p: p.startswith("licenses/")),
        "total_payload_bytes": total(lambda p: True),
    }


def finalize(stage: Path, context: dict) -> dict:
    entries = inventory(stage)
    by_path = {item["path"]: item for item in entries}
    manifest = {key: context[key] for key in ("application", "product_version", "build_id", "protocol_version")}
    asset_sources = stage / "licenses/voice-assets.json"
    manifest.update(schema_version=1, built_utc=utc(),
                    source={"revision": context["source_revision"], "dirty": context["source_dirty"],
                            "snapshot_sha256": context.get("source_snapshot_sha256"),
                            "files": context.get("snapshot_files", [])},
                    components={}, assets=read_json(asset_sources) if asset_sources.is_file() else {}, files=entries,
                    sizes=sizes(entries), security={"upx": False, "defender": {"status": "not_run"}})
    for component, relative in (("frontend", "VoxSoloCYF.exe"), ("worker", "worker/VoxSoloWorker.exe")):
        manifest["components"][component] = {"build_id": context["build_id"], "executable": relative, "sha256": by_path[relative]["sha256"]}
    write_json(stage / "manifest.json", manifest)
    validate(stage)
    return manifest


def _runtime_cache(relative: str) -> bool:
    path = PurePosixPath(relative)
    return (relative.startswith("worker/runtime/") and
            ("__pycache__" in path.parts or path.suffix.casefold() in (".pyc", ".pyo", ".nbc", ".nbi")))


def validate(root: Path, *, allow_voice_edits: bool = False, allow_runtime_caches: bool = False) -> dict:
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
        if allow_runtime_caches and _runtime_cache(item["path"]):
            continue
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
    legacy = "upstream_revision" in manifest.get("assets", {})
    for path in files_in(root):
        relative = path.relative_to(root).as_posix()
        if relative == "manifest.json" or relative.startswith("data/"):
            continue
        if allow_runtime_caches and _runtime_cache(relative):
            continue
        if (legacy or allow_voice_edits) and relative.startswith("models/voices/"):
            continue
        if relative.casefold() not in recorded:
            raise ValueError(f"Unlisted program file: {relative}")
        if relative.startswith("ui-runtime/") and any(token in relative.casefold() for token in ("torch", "cudnn", "cublas", "faiss")):
            raise ValueError(f"Inference dependency leaked into UI: {relative}")
        if relative.startswith("ui-runtime/") and "webengine" in relative.casefold():
            raise ValueError(f"Unrequested browser dependency leaked into UI: {relative}")
        if relative.startswith("worker/runtime/") and ("pyside" in relative.casefold() or "/qt6" in relative.casefold()):
            raise ValueError(f"Qt dependency leaked into worker: {relative}")
        if not legacy and (relative.startswith(("models/base/rmvpe/", "models/base/hubert_base/", "models/calibration/"))
                           or relative.endswith(".index") or "worker/runtime/faiss" in relative.casefold()):
            raise ValueError(f"Legacy RVC component leaked into current payload: {relative}")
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
        raise RuntimeError("Close VoxSoloCYF and its audio worker before publishing")


def preserve_user_files(previous: Path, candidate: Path) -> list[str]:
    if (previous / "data").is_dir():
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
                # RVC checkpoint data is retained outside the active voice catalog.
                target = candidate / "data/legacy-rvc-voices" / voice.name
                suffix = 2
                while target.exists():
                    target = target.with_name(f"{voice.name}-{suffix}")
                    suffix += 1
                copy_tree(voice, target)
                preserved.append(target.name)
    return preserved


def record_preserved(root: Path, voices: list[str]) -> None:
    manifest = read_json(root / "manifest.json")
    manifest["legacy_rvc_voice_ids"] = sorted(set(voices) | {
        path.name for path in (root / "data/legacy-rvc-voices").glob("*") if path.is_dir()
    })
    write_json(root / "manifest.json", manifest)


def startup_probe(root: Path) -> None:
    command = [str(root / "VoxSoloCYF.exe"), "--root", str(root), "--release-check"]
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["NUMBA_CACHE_DIR"] = str(root / "data/cache/worker/numba")
    try:
        result = subprocess.run(command, cwd=root.parent, env=environment, capture_output=True, timeout=70,
                                startupinfo=_hidden_startup_info())
    except subprocess.TimeoutExpired as error:
        report = dict(utc=utc(), kind="ui_and_worker_handshake", returncode=None,
                      timeout_seconds=error.timeout, stdout=(error.stdout or b"").decode("utf-8", "replace"),
                      stderr=(error.stderr or b"").decode("utf-8", "replace"))
    else:
        report = dict(utc=utc(), kind="ui_and_worker_handshake", returncode=result.returncode,
                      stdout=result.stdout.decode("utf-8", "replace"), stderr=result.stderr.decode("utf-8", "replace"))
    write_json(root / "data/reports/release-startup.json", report)
    if report["returncode"] != 0:
        detail = [f"Release startup probe failed: {report}"]
        for name in ("frontend.log", "worker.log"):
            log_path = root / "data/logs" / name
            if log_path.is_file():
                with log_path.open("rb") as stream:
                    stream.seek(max(0, log_path.stat().st_size - 6000))
                    detail.append(f"{name}:\n{stream.read().decode('utf-8', 'replace')}")
            else:
                detail.append(f"{name} was not created")
        raise RuntimeError("\n".join(detail))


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
    if linked(candidate) or linked(target):
        raise ValueError("Release directories cannot be links")
    candidate, target = candidate.resolve(), target.resolve()
    if candidate == target or candidate.is_relative_to(target) or target.is_relative_to(candidate):
        raise ValueError("Candidate and installed release must be separate, non-nested directories")
    if candidate.drive.casefold() != target.drive.casefold():
        raise ValueError("Activation staging and installed release must be on the same volume")
    manifest = validate(candidate)
    assert_stopped(target)
    if target.exists():
        installed_manifest = read_json(target / "manifest.json")
        if (installed_manifest.get("application") != PRODUCT or installed_manifest.get("schema_version") != 1
                or not installed_manifest.get("build_id")):
            raise ValueError("Installed VoxSoloCYF manifest is not recognized")
        preserved = preserve_user_files(target, candidate)
        record_preserved(candidate, preserved)
        validate(candidate)
    for old_release in (target.parent / ".rollback", target.parent / ".failed"):
        if old_release.exists() and not linked(old_release) and old_release.resolve().parent == target.parent:
            shutil.rmtree(old_release)
    (target.parent / ".voxsolo-release-state.json").unlink(missing_ok=True)
    if target.exists():
        def remove_entry(function, name, error):
            if not isinstance(error, PermissionError):
                raise error
            try:
                os.chmod(name, 0o700)
            except OSError:
                pass
            for attempt in range(5):
                try:
                    function(name)
                    return
                except PermissionError:
                    if attempt == 4:
                        raise
                    sleep(0.5)

        shutil.rmtree(target, onexc=remove_entry)
    os.replace(candidate, target)
    probe(target)
    return dict(target=str(target), build_id=manifest["build_id"], status="verified", utc=utc())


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
    parser.add_argument("action", choices=("prepare", "check-frozen-python", "stage-models", "finalize", "validate",
                                           "publish", "update", "security", "check"))
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--root", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--asset-lock", type=Path)
    parser.add_argument("--product-version", default="0.1.0")
    parser.add_argument("--scan-defender", action="store_true")
    args = parser.parse_args()
    repo = args.repo.resolve()
    build_root = repo / "build/voxsolo-release"
    target = (args.root or repo / "dist" / PRODUCT).resolve()
    if args.action == "prepare":
        value = prepare(repo, args.product_version, build_root, repo / "dist")
    elif args.action == "check-frozen-python":
        verified = verify_frozen_python(args.candidate.resolve() if args.candidate else target,
                                         build_root / "snapshot")
        value = {"frozen_python_verified": verified}
    elif args.action == "stage-models":
        stage_models(args.candidate.resolve(), repo, args.asset_lock or repo / "locks/voice-models.json")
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
    elif args.action == "security":
        value = record_security(args.candidate.resolve() if args.candidate else target, scan_defender=args.scan_defender)
    print(json.dumps(value, ensure_ascii=False))


if __name__ == "__main__":
    main()
