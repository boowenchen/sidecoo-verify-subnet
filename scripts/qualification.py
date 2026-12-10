"""Run acceptance commands, retain their actual exit codes and full process output."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evidence/runs"


def execute(label, argv):
    OUT.mkdir(parents=True, exist_ok=True)
    start = dt.datetime.now(dt.timezone.utc)
    t = time.monotonic()
    with (OUT / f"{label}.log").open("w", encoding="utf-8") as log:
        p = subprocess.run(
            argv, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=False
        )
    record = {
        "name": label,
        "argv": [str(a).replace(str(ROOT), ".") for a in argv],
        "startedUtc": start.isoformat(),
        "elapsedSeconds": round(time.monotonic() - t, 3),
        "exitCode": p.returncode,
        "log": f"{label}.log",
    }
    (OUT / f"{label}.json").write_text(json.dumps(record, indent=2) + "\n")
    print(f"{label}: exit {p.returncode} ({record['elapsedSeconds']:.2f}s)", flush=True)
    if p.returncode:
        raise SystemExit(p.returncode)


def verify_incentives(py):
    execute("incentive-recompute", [py, "-m", "benchmarks.anti_gaming_sim", "--verify-archive"])
    original = json.loads((ROOT / "evidence/incentive/source-verification.json").read_text())
    initial = original["sourceAndEvidenceSha256"]
    current = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in initial}
    changes = [name for name in initial if initial[name] != current[name]]
    assert not any(name.startswith("evidence/") for name in changes)
    proof = {
        "originalMeasurement": "evidence/incentive/source-verification.json",
        "currentReplay": "evidence/runs/incentive-recompute.json",
        "changedSourceFilesSinceOriginalRun": changes,
        "frozenEvidenceUnchanged": True,
        "releaseSha256": current,
    }
    (OUT / "incentive-release.json").write_text(json.dumps(proof, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument(
        "name",
        choices=["code", "benchmarks", "incentive", "http", "assess", "browser", "film", "units"],
    )
    name = p.parse_args().name
    py = sys.executable
    if name == "code":
        env_dict = dict(os.environ)
        os.environ["PYTHONPYCACHEPREFIX"] = str(ROOT / ".work/compiled")
        execute(
            "compile",
            [
                py,
                "-m",
                "compileall",
                "-q",
                "sidecoo_subnet",
                "scripts",
                "benchmarks",
                "tests",
            ],
        )
        os.environ.clear()
        os.environ.update(env_dict)
        execute(
            "build", ["uv", "build", "--wheel", "--out-dir", str(ROOT / ".work/dist")]
        )
        wheel = ROOT / ".work/dist/sidecoo_verify_subnet-0.2.0-py3-none-any.whl"
        with zipfile.ZipFile(wheel) as dist:
            assert dist.testzip() is None
            assert "sidecoo_subnet/neurons/server.py" in dist.namelist()
        built = ROOT / "evidence/build"
        built.mkdir(exist_ok=True)
        shipped = shutil.copyfile(wheel, built / wheel.name)
        (built / "SHA256SUMS").write_text(
            hashlib.sha256(shipped.read_bytes()).hexdigest() + "  " + wheel.name + "\n"
        )
        execute("shell-syntax", ["bash", "-n", "scripts/deploy_testnet.sh"])
        execute(
            "pytest",
            [
                py,
                "-m",
                "pytest",
                "-q",
                "--basetemp",
                str(ROOT / ".work/pytest-full"),
                "-p",
                "no:cacheprovider",
            ],
        )
    elif name == "benchmarks":
        execute("evm-50", [py, "-m", "benchmarks.evm_replay"])
        execute("blind-200", [py, "-m", "benchmarks.blind_suite", "--phase", "replay"])
        execute("blind-isolated", [py, "-m", "benchmarks.blind_suite_isolated"])
        verify_incentives(py)
        execute("cache-timing", [py, "-m", "benchmarks.replay_cost"])
    elif name == "incentive":
        verify_incentives(py)
    elif name == "assess":
        execute("telemetry-export", [py, "scripts/build_dashboard.py"])
        execute("dual-validator", [py, "-m", "benchmarks.dual_validator"])
        execute(
            "judge-replay",
            [py, "scripts/judge_replay.py", "--output", str(OUT / "judge-result.json")],
        )
        execute(
            "judge-pool-replay",
            [
                py,
                "scripts/judge_replay.py",
                "--case-id",
                "pool-8453-68212483",
                "--output",
                str(OUT / "judge-pool.json"),
            ],
        )
    elif name == "http":
        execute("signed-http", [py, "-um", "benchmarks.http_rehearsal"])
    elif name == "browser":
        execute("playwright", [py, "-B", "scripts/browser_acceptance.py"])
    elif name == "film":
        execute("recording", [
            "uv", "run", "--no-project", "--python", "3.12", "--with", "edge-tts",
            "--with", "playwright", "python", "-B", "scripts/record_demo.py",
        ])
    elif name == "units":
        execute(
            "token-decimals", [py, "-B", "-m", "benchmarks.replay_cost", "--read-units"]
        )
