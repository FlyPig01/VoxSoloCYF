"""Fail when QML lint findings exceed the reviewed Qt version baseline."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import shutil
import subprocess
import sys

from PySide6 import __version__ as pyside_version


def load_findings(report_path: Path, repository_root: Path) -> Counter[tuple[str, str, str]]:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    findings: Counter[tuple[str, str, str]] = Counter()
    for source in report["files"]:
        path = Path(source["filename"]).resolve().relative_to(repository_root)
        for warning in source.get("warnings", []):
            findings[(path.as_posix(), warning["type"], warning["id"])] += 1
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    arguments = parser.parse_args()

    repository_root = Path(__file__).resolve().parents[1]
    baseline = json.loads(arguments.baseline.read_text(encoding="utf-8"))
    if pyside_version != baseline["pyside_version"]:
        print(f"QML baseline requires PySide6 {baseline['pyside_version']}, found {pyside_version}", file=sys.stderr)
        return 2

    bundled_command = Path(sys.executable).with_name("pyside6-qmllint.exe")
    qmllint = str(bundled_command) if bundled_command.is_file() else shutil.which("pyside6-qmllint")
    if qmllint is None:
        print("pyside6-qmllint is not installed", file=sys.stderr)
        return 2

    qml_files = sorted((repository_root / "ui").rglob("*.qml"))
    arguments.report.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        [qmllint, "--json", str(arguments.report.resolve()), *(str(path) for path in qml_files)],
        cwd=repository_root,
        check=False,
    )
    if completed.returncode:
        return completed.returncode

    actual = load_findings(arguments.report.resolve(), repository_root)
    expected = Counter({
        (path, severity, warning_id): count
        for path, categories in baseline["findings"].items()
        for warning_id, count in categories.items()
        for severity in ("warning",)
    })
    unexpected = actual - expected
    if unexpected:
        print("QML lint findings exceed the reviewed baseline:", file=sys.stderr)
        for (path, severity, warning_id), count in sorted(unexpected.items()):
            print(f"  {path}: {severity} {warning_id} (+{count})", file=sys.stderr)
        return 1

    print(f"QML lint passed against baseline with {sum(actual.values())} existing warnings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
