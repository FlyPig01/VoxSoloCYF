"""Read a frozen component's embedded identity and check its release pairing."""

import hashlib
import json
from pathlib import Path
import sys

from .protocol import VERSION

PRODUCT_VERSION = "0.1.0"
EXECUTABLES = {"frontend": "VoxSoloCYF.exe", "worker": "worker/VoxSoloWorker.exe"}


def runtime_identity(root: Path) -> dict:
    if not getattr(sys, "frozen", False):
        return {"build_id": "source", "protocol_version": VERSION, "product_version": PRODUCT_VERSION}
    try:
        embedded = json.loads((Path(sys._MEIPASS) / "build-info.json").read_text(encoding="utf-8-sig"))
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8-sig"))
        component = embedded["component"]
        expected = manifest["components"][component]
        executable = (root / EXECUTABLES[component]).resolve()
        if (embedded["application"] != "VoxSoloCYF" or manifest["application"] != "VoxSoloCYF"
                or executable != Path(sys.executable).resolve()
                or expected["executable"] != EXECUTABLES[component]
                or not embedded["build_id"]
                or embedded["build_id"] != manifest["build_id"]
                or expected["build_id"] != embedded["build_id"]
                or embedded["product_version"] != manifest["product_version"]
                or embedded["protocol_version"] != VERSION or manifest["protocol_version"] != VERSION):
            raise ValueError("release identifiers do not match")
        with executable.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected["sha256"].lower():
                raise ValueError("component checksum does not match")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise RuntimeError("程序文件版本不一致或不完整，请恢复整套 VoxSoloCYF 程序。") from error
    return embedded
