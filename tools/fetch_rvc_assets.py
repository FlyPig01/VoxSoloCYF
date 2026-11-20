"""Stage checksum-pinned phase-one RVC assets using only Python's standard library.

Run from any directory with: python -B tools/fetch_rvc_assets.py
Downloads use TLS verification, an immutable HF revision and SHA-256 validation.
Interrupted downloads stay in sibling .part files and can be resumed on rerun.
No model is deserialized by this script. hf-mirror is an optional transport only.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


PRINT_LOCK = threading.Lock()
CHUNK_SIZE = 1024 * 1024


def log(message: str) -> None:
    with PRINT_LOCK:
        print(message, flush=True)


def inside(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError(f"Path leaves project directory: {relative}")
    return path


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK_SIZE), b""):
            sha.update(block)
    return sha.hexdigest()


def valid(path: Path, asset: dict) -> bool:
    return (
        path.is_file()
        and path.stat().st_size == asset["size"]
        and digest(path) == asset["sha256"]
    )


def urls_for(asset: dict, transport: str) -> list[str]:
    if "urls" in asset:
        return asset["urls"]
    path = quote(asset["source_path"], safe="/")
    suffix = (
        f"/{asset['repository']}/{asset.get('endpoint', 'resolve')}/"
        f"{asset['revision']}/{path}"
    )
    hosts = ["https://huggingface.co", "https://hf-mirror.com"]
    if transport == "mirror-first":
        hosts.reverse()
    elif transport == "official-only":
        hosts = hosts[:1]
    return [host + suffix for host in hosts]


def download_once(url: str, partial: Path, expected_size: int, timeout: float,
                  asset_id: str) -> None:
    offset = partial.stat().st_size if partial.exists() else 0
    headers = {"User-Agent": "VoxSoloCYF-phase1-asset-stager/1.0", "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    with urlopen(Request(url, headers=headers), timeout=timeout) as response:
        resumed = response.status == 206
        if resumed:
            content_range = response.headers.get("Content-Range", "")
            if not content_range.startswith(f"bytes {offset}-"):
                raise ValueError(f"Unexpected Content-Range: {content_range}")
        elif response.status != 200:
            raise ValueError(f"Unexpected HTTP status: {response.status}")
        else:
            offset = 0  # A server may ignore Range. Restart rather than append.
        content_length = response.headers.get("Content-Length")
        if content_length and int(content_length) != expected_size - offset:
            raise ValueError(
                f"Unexpected Content-Length {content_length}; expected {expected_size - offset}"
            )
        received = offset
        next_progress = time.monotonic() + 10
        with partial.open("ab" if resumed else "wb") as stream:
            while True:
                block = response.read(CHUNK_SIZE)
                if not block:
                    break
                stream.write(block)
                received += len(block)
                if received > expected_size:
                    raise ValueError("Downloaded data exceeds pinned length")
                if time.monotonic() >= next_progress:
                    log(f"[{asset_id}] {received:,}/{expected_size:,} bytes")
                    next_progress = time.monotonic() + 10
            stream.flush()
        if received != expected_size:
            raise OSError(f"Incomplete response: {received:,}/{expected_size:,} bytes")


def fetch(asset: dict, root: Path, args: argparse.Namespace) -> dict:
    # Paths are validated in the main thread before directory creation/downloads.
    destination = asset["_resolved_destination"]
    result = {
        "id": asset["id"], "destination": asset["destination"],
        "expected_size": asset["size"], "sha256": asset["sha256"],
    }
    if valid(destination, asset):
        log(f"[{asset['id']}] verified existing file")
        return {**result, "status": "verified"}
    if args.verify_only:
        return {**result, "status": "missing_or_invalid"}
    partial = destination.with_name(destination.name + ".part")
    if partial.exists() and partial.stat().st_size >= asset["size"]:
        if valid(partial, asset):
            os.replace(partial, destination)
            return {**result, "status": "downloaded"}
        partial.unlink()  # Only the known staging file is removed.
    errors: list[str] = []
    for attempt in range(args.attempts):
        for url in urls_for(asset, args.transport):
            try:
                log(f"[{asset['id']}] attempt {attempt + 1}: {url}")
                download_once(url, partial, asset["size"], args.timeout, asset["id"])
                if not valid(partial, asset):
                    actual = digest(partial)
                    partial.unlink()
                    raise ValueError(f"SHA-256 mismatch: {actual}")
                if asset.get("git_blob_sha1"):
                    raw = partial.read_bytes()
                    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
                    if blob != asset["git_blob_sha1"]:
                        partial.unlink()
                        raise ValueError("Git blob SHA-1 mismatch")
                os.replace(partial, destination)
                log(f"[{asset['id']}] ready: {asset['size']:,} bytes, SHA-256 verified")
                return {**result, "status": "downloaded", "transport_url": url}
            except (HTTPError, URLError, HTTPException, OSError, ValueError) as error:
                message = f"{type(error).__name__}: {error}"
                errors.append(message)
                log(f"[{asset['id']}] {message}")
        if attempt + 1 < args.attempts:
            time.sleep(min(attempt + 1, 3))
    return {
        **result, "status": "failed", "errors": errors,
        "recoverable_partial_bytes": partial.stat().st_size if partial.exists() else 0,
    }


def make_wav(root: Path, args: argparse.Namespace, results: list[dict]) -> dict:
    source = inside(root, ".work/phase1/samples/5703-47212-0000.hq.ogg")
    destination = source.with_name("5703-47212-0000.wav")
    if not any(r["id"] == "speech_sample" and r["status"] in ("verified", "downloaded") for r in results):
        return {"status": "not_requested_or_source_unavailable"}
    if args.verify_only:
        return {"status": "exists" if destination.is_file() else "not_converted"}
    if not args.wav:
        return {"status": "not_requested", "note": "Verified original OGG is staged; conversion can use the phase-one environment later."}
    ffmpeg = args.ffmpeg or shutil.which("ffmpeg")
    if ffmpeg:
        temporary = destination.with_name(destination.stem + ".part.wav")
        command = [str(ffmpeg), "-nostdin", "-v", "error", "-y", "-i", str(source),
                   "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(temporary)]
        subprocess.run(command, check=True)
        os.replace(temporary, destination)
        return {"status": "converted", "tool": "ffmpeg", "destination": str(destination.relative_to(root)),
                "size": destination.stat().st_size, "sha256": digest(destination),
                "note": "Derived mono 16 kHz PCM16 WAV; attribution remains with original sample."}
    try:
        import soundfile  # Optional; no package installation or network fallback.
    except ImportError:
        return {"status": "not_converted", "note": "No ffmpeg or soundfile available; use the verified OGG directly or convert later."}
    audio, sample_rate = soundfile.read(str(source), dtype="float32", always_2d=True)
    temporary = destination.with_name(destination.stem + ".part.wav")
    soundfile.write(str(temporary), audio.mean(axis=1), sample_rate, subtype="PCM_16")
    os.replace(temporary, destination)
    return {"status": "converted", "tool": "soundfile", "destination": str(destination.relative_to(root)),
            "size": destination.stat().st_size, "sha256": digest(destination),
            "sample_rate": sample_rate, "note": "Derived mono PCM16 WAV at original sample rate; attribution retained."}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--manifest", type=Path, default=Path(__file__).with_name("rvc-assets.json"))
    parser.add_argument("--transport", choices=("official-first", "mirror-first", "official-only"), default="official-first")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=25)
    parser.add_argument("--asset", action="append", help="Only stage the named asset; may be repeated")
    parser.add_argument("--verify-only", action="store_true", help="Read and verify files without creating or changing any file")
    parser.add_argument("--wav", action="store_true", help="Also derive WAV using an available ffmpeg or soundfile")
    parser.add_argument("--ffmpeg", type=Path, help="Optional existing ffmpeg executable; never downloaded")
    args = parser.parse_args()
    if args.workers < 1 or args.attempts < 1 or args.timeout <= 0:
        parser.error("workers, attempts and timeout must be positive")
    root = args.root.resolve()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    checkout = inside(root, manifest["upstream_checkout"])
    if not (checkout / ".git").exists():
        parser.error(f"Upstream checkout must exist first: {checkout / '.git'}")
    commit = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
    if commit != manifest["upstream_commit"]:
        parser.error(f"Upstream commit mismatch: {commit}")
    assets = manifest["assets"]
    ids = [a["id"] for a in assets]
    if len(ids) != len(set(ids)):
        parser.error("Manifest asset IDs must be unique")
    if args.asset:
        unknown = set(args.asset) - set(ids)
        if unknown:
            parser.error(f"Unknown asset IDs: {', '.join(sorted(unknown))}")
        assets = [a for a in assets if a["id"] in args.asset]
    staging_root = inside(root, ".work/phase1")
    for asset in assets:
        destination = inside(root, asset["destination"])
        if not destination.is_relative_to(staging_root):
            parser.error(f"Asset leaves phase-one staging directory: {destination}")
        if not re.fullmatch(r"[0-9a-f]{64}", asset["sha256"]) or asset["size"] <= 0:
            parser.error(f"Invalid size or SHA-256 for {asset['id']}")
        if "repository" in asset and not re.fullmatch(r"[0-9a-f]{40}", asset["revision"]):
            parser.error(f"Hugging Face revision must be an immutable commit: {asset['id']}")
        asset["_resolved_destination"] = destination
    if not args.verify_only:
        for asset in assets:
            asset["_resolved_destination"].parent.mkdir(parents=True, exist_ok=True)
    log(f"Pinned upstream: {commit}; checking {len(assets)} assets")
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda asset: fetch(asset, root, args), assets))
    conversion = make_wav(root, args, results)
    report = {
        "schema_version": 1, "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "upstream_commit": commit, "manifest_sha256": digest(args.manifest),
        "source_notes": manifest["source_notes"], "assets": results, "derived_wav": conversion,
    }
    if not args.verify_only:
        report_path = inside(root, manifest["report"])
        report_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = report_path.with_suffix(".json.part")
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, report_path)
    successful = sum(r["status"] in ("verified", "downloaded") for r in results)
    log(f"Assets ready: {successful}/{len(results)}; WAV: {conversion['status']}")
    return 0 if successful == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
