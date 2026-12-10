"""Install the official uv Linux x86_64 executable inside this checkout."""

import hashlib
import json
import os
import platform
import shutil
import urllib.request
import zipfile
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    dest = root / ".work/bin/uv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    arch = {"x86_64": "x86_64", "aarch64": "aarch64"}[platform.machine()]
    with urllib.request.urlopen(
        "https://pypi.org/pypi/uv/0.10.12/json", timeout=30
    ) as reply:
        release = json.load(reply)
    wheel = next(
        item
        for item in release["urls"]
        if "manylinux" in item["filename"] and arch in item["filename"]
    )
    archive = root / ".work" / wheel["filename"]
    with (
        urllib.request.urlopen(wheel["url"], timeout=60) as source,
        archive.open("wb") as target,
    ):
        shutil.copyfileobj(source, target)
    if (
        hashlib.file_digest(archive.open("rb"), "sha256").hexdigest()
        != wheel["digests"]["sha256"]
    ):
        raise ValueError("uv wheel checksum mismatch")
    with zipfile.ZipFile(archive) as files:
        executable = next(
            name for name in files.namelist() if name.endswith("/scripts/uv")
        )
        with files.open(executable) as source, dest.open("wb") as target:
            shutil.copyfileobj(source, target)
    os.chmod(dest, 0o755)
    print("Installed uv 0.10.12 in .work/bin")


if __name__ == "__main__":
    main()
