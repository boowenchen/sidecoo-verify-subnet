"""Linux/WSL independent replay with the miner OS-denied access to every file."""
from __future__ import annotations

import ctypes
import errno
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmarks.blind_suite import BLIND, MINERS, evaluate, filehash, load_blind_cases, write_json
from sidecoo_subnet.evm.replay import canonical, digest, read_gzip


def isolated_worker():
    # All Python imports are finished. An empty Landlock ruleset denies reads globally.
    libc = ctypes.CDLL(None, use_errno=True)
    abi = libc.syscall(444, 0, 0, 1)
    if abi < 1:
        raise RuntimeError("Linux Landlock is required for the filesystem isolation proof")
    handled = ctypes.c_uint64((1 << 2) | (1 << 3))
    fd = libc.syscall(444, ctypes.byref(handled), ctypes.sizeof(handled), 0)
    if fd < 0 or libc.prctl(38, 1, 0, 0, 0) or libc.syscall(446, fd, 0):
        raise OSError(ctypes.get_errno(), "unable to restrict worker file reads")
    os.close(fd)
    path = BLIND / "oracle-opening.json.gz"
    try:
        with open(path, "rb"):
            pass
    except PermissionError as exc:
        if exc.errno != errno.EACCES:
            raise
    else:
        raise RuntimeError("worker could open the label file")
    cases = json.load(sys.stdin)
    rows = {c["caseId"]:evaluate(c) for c in cases}
    print(json.dumps({"landlockABI":abi,"oracleOpen":"EACCES","input":"stdin public challenge observations",
                      "predictions":digest(rows),"cases":len(rows)}))


def run():
    if sys.platform != "linux":
        print(f"SKIPPED Landlock on {sys.platform}. Filesystem isolation is proven only on Linux; "
              "use the Linux container to reproduce the proof.")
        return
    cases = load_blind_cases()
    done = subprocess.run([sys.executable, "-B", __file__, "--worker"], input=canonical(cases),
                          capture_output=True, check=True)
    result = json.loads(done.stdout)
    frozen = json.loads((BLIND / "prediction-commitment.json").read_text(encoding="utf-8"))
    path = BLIND / "predictions.json.gz"
    if filehash(path) != frozen["sha256"]:
        raise ValueError("prediction artifact differs from seal")
    predictions = read_gzip(path)
    if digest(predictions) != result["predictions"]:
        raise ValueError("input-only replay disagrees with frozen predictions")
    labels = {r["caseId"]:r for r in read_gzip(BLIND / "oracle-opening.json.gz")["labels"]}
    healthy = [c for c in cases if not c["unavailable"]]
    comparison = {}
    for name in ["ensemble",*MINERS,"central"]:
        calls = 0
        verified = set()
        for case in healthy:
            cid = case["caseId"]
            arm = predictions[cid][name]
            if len(arm["calls"]) != 6:
                raise ValueError("unequal realized calls in healthy paired comparison")
            calls += len(arm["calls"])
            truth = {canonical(f) for f in labels[cid]["facts"]}
            verified.update(canonical(f) for f in arm["facts"] if canonical(f) in truth)
        comparison[name] = {"spentRPC":calls,"validUniqueFacts":len(verified),"per1000RPC":1000*len(verified)/calls}
    result["predictionFileSha256"] = frozen["sha256"]
    strongest = max(MINERS, key=lambda n:comparison[n]["validUniqueFacts"])
    result["healthyEqualSpend"] = {"sample":len(healthy),"arms":comparison, "strongestSingle":strongest,
        "ensembleVsSingle":comparison["ensemble"]["validUniqueFacts"]/comparison[strongest]["validUniqueFacts"]}
    write_json(BLIND / "isolated-replay.json",result)
    print(f"{len(cases)} label-inaccessible predictions match. {len(healthy)} healthy rows, six actual RPCs per arm.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"] and sys.platform == "linux":
        isolated_worker()
    else:
        run()

