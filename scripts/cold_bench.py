"""Time an offline judge workflow after a new dependency install in a fresh source copy."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def run():
    (ROOT / ".work").mkdir(exist_ok=True)
    output = ROOT / "evidence/runs"
    output.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    with tempfile.TemporaryDirectory(
        prefix="cold-review-", dir=ROOT / ".work"
    ) as scratch:
        tree = Path(scratch) / "verify"
        tree.mkdir()
        for f in ("pyproject.toml", "uv.lock", "README.md", "LICENSE"):
            shutil.copy2(ROOT / f, tree / f)
        for folder in ("sidecoo_subnet", "scripts", "schema"):
            shutil.copytree(
                ROOT / folder,
                tree / folder,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        (tree / "benchmarks").mkdir()
        for name in ("__init__.py", "live_rounds.py"):
            shutil.copy2(ROOT / "benchmarks" / name, tree / "benchmarks" / name)
        for folder in ("evm", "http", "testnet"):
            shutil.copytree(
                ROOT / "evidence" / folder,
                tree / "evidence" / folder,
                ignore=shutil.ignore_patterns("initial-short-window"),
            )
        copied = time.monotonic()
        env = dict(os.environ)
        env.update(
            UV_CACHE_DIR=str(Path(scratch) / "cache"),
            UV_PROJECT_ENVIRONMENT=str(tree / ".venv"),
            PYTHONDONTWRITEBYTECODE="1",
            UV_LINK_MODE="copy",
            UV_NO_CONFIG="1",
            UV_PYTHON_DOWNLOADS="never",
        )
        source_uv = shutil.which("uv") or str(ROOT / ".work/bin/uv")
        env["PATH"] = str(Path(source_uv).parent) + os.pathsep + env["PATH"]
        commands = [
            [
                "bash",
                "scripts/cold_review.sh",
                "--case-id",
                "8453-001",
                "--output",
                "review.json",
            ],
        ]
        steps = []
        with (output / "cold-review.log").open("w") as log:
            for cmd in commands:
                stamp = time.monotonic()
                result = subprocess.run(
                    cmd, cwd=tree, env=env, stdout=log, stderr=subprocess.STDOUT
                )
                steps.append(
                    {
                        "command": Path(cmd[0]).name + " " + " ".join(cmd[1:]),
                        "elapsedSeconds": round(time.monotonic() - stamp, 3),
                        "exitCode": result.returncode,
                    }
                )
                if result.returncode:
                    raise SystemExit(result.returncode)
        total = round(time.monotonic() - start, 3)
        review = json.loads((tree / "review.json").read_text())
        evidence = {
            "scope": "fresh source copy, new uv cache and virtual environment, locally automated reviewer",
            "prerequisites": "Linux Python 3.12 + installed uv, PyPI network",
            "totalSeconds": total,
            "copySeconds": round(copied - start, 3),
            "steps": steps,
            "within600Seconds": total < 600,
            "externalHumanReview": False,
            "review": review,
        }
        (output / "cold-review.json").write_text(json.dumps(evidence, indent=2) + "\n")
        print(f"Cold source + dependency install + replay: {total:.3f} s", flush=True)
        assert total < 600


if __name__ == "__main__":
    run()
