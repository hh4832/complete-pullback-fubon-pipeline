"""Archive exactly two validated Fubon Actions workbooks per effective date."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile


def month_destination(remote_root: str, as_of: str) -> str:
    return remote_root.rstrip("/") + "/reports/" + date.fromisoformat(as_of).strftime("%Y-%m")


def discover_reports(root: Path, as_of: str):
    compact = date.fromisoformat(as_of).strftime("%Y%m%d")
    selector_name = f"pullback_macdonly_day35_exit15_daily_selector_{compact}.xlsx"
    selector = root / "output_selector" / selector_name
    integrated = sorted((root / "output_integrated_stock").glob(
        f"integrated_stock_report_{compact}_????????_??????.xlsx"
    ))
    if not selector.is_file() or len(integrated) != 1 or not integrated[0].is_file():
        raise RuntimeError(f"Expected exactly one selector and one integrated workbook for {as_of}")
    reports = [(selector, selector_name), (integrated[0], f"integrated_stock_report_{compact}.xlsx")]
    for path, _ in reports:
        with zipfile.ZipFile(path) as book:
            if not {"[Content_Types].xml", "xl/workbook.xml"}.issubset(book.namelist()) or book.testzip():
                raise RuntimeError(f"Invalid XLSX: {path.name}")
    return reports


def archive_reports(reports, destination: str, rclone):
    """Preflight both files; never overwrite a distinct pre-existing report."""
    expected = {name: hashlib.sha256(path.read_bytes()).digest() for path, name in reports}
    rclone("mkdir", destination)

    def remote_counts():
        files = json.loads(rclone("lsjson", destination, "--files-only", "--max-depth", "1"))
        return {name: sum(item["Name"] == name for item in files) for name in expected}

    def verify(name):
        actual = hashlib.sha256(rclone("cat", f"{destination}/{name}")).digest()
        if actual != expected[name]:
            raise RuntimeError(f"Different remote content for {name}; refusing to replace it")

    existing = remote_counts()
    for _, name in reports:
        if existing[name] > 1:
            raise RuntimeError(f"Duplicate remote name: {name}")
        if existing[name] == 1:
            verify(name)
    for path, name in reports:
        if existing[name] == 0:
            rclone("copyto", str(path), f"{destination}/{name}", "--immutable", "--checksum")

    counts = remote_counts()
    for name in expected:
        if counts[name] != 1:
            raise RuntimeError(f"Expected exactly one uploaded file: {name}")
        verify(name)
    print(f"Two verified workbooks in {destination}")


def main():
    as_of = os.environ["AS_OF_DATE"]
    destination = month_destination(os.environ["QUANT_RESEARCH_REMOTE_ROOT"], as_of)
    if sys.argv[1:] == ["--print-path"]:
        print(destination)
        return
    if sys.argv[1:] or destination != os.environ["RUN_REMOTE"]:
        raise RuntimeError("Unexpected archive destination or arguments")
    reports = discover_reports(Path("."), as_of)
    config = str(Path(os.environ["RUNNER_TEMP"]) / "rclone.conf")

    def rclone(*args):
        return subprocess.run(["rclone", "--config", config, *args], check=True,
                              stdout=subprocess.PIPE).stdout

    archive_reports(reports, destination, rclone)


if __name__ == "__main__":
    main()
