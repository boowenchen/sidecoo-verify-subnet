"""Four real CPU processes, signed TCP requests, restart and independent weight replay."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import multiprocessing
import os
import random
import statistics
import tempfile
import time
import urllib.request
from collections import Counter
from fractions import Fraction
from pathlib import Path

import psutil

from sidecoo_subnet.auth import Identity
from sidecoo_subnet.evm.replay import EVIDENCE, load_replays, read_gzip, replay_case
from sidecoo_subnet.evm.pool import load_pool_cases
from sidecoo_subnet.incentive import (
    check_weight_row,
    quantize,
    recompute,
    recompute_series,
    seal_weight_row,
)
from sidecoo_subnet.neurons.server import HttpServer, Node
from sidecoo_subnet.neurons.strategies import load_blind_cases
from sidecoo_subnet.neurons.wire import signed_post

ROOT = Path(__file__).resolve().parents[1]
ROLES = ["validator", "state", "flow", "receipt"]


def write(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def percentile(values, rank):
    return sorted(values)[max(0, math.ceil(rank * len(values)) - 1)] if values else None


def serve(role, identity, state, pipe, port):
    # Each process serves exactly one distinct ephemeral hotkey.
    with HttpServer(("127.0.0.1", port), None) as server:
        pipe.send((identity.hotkey, server.server_port))
        config = pipe.recv()
        server.node = Node(role, identity, config, state)
        server.node.case(
            config["warmCatalogCase"]
        )  # catalog is immutable, answers are always computed afresh
        pipe.send(True)
        server.serve_forever()


def start(ctx, role, state, identity=None, port=0):
    pipe, child_pipe = ctx.Pipe()
    p = ctx.Process(target=serve, args=(role, identity, state, child_pipe, port))
    p.start()
    child_pipe.close()
    if not pipe.poll(120):
        p.terminate()
        raise RuntimeError(f"{role} startup timed out")
    return p, pipe, *pipe.recv()


def disk_usage(state):
    return sum(p.stat().st_size for p in state.rglob("*") if p.is_file())


def metrics(children):
    stats = [psutil.Process(node[0].pid) for node in children.values()]
    return {
        "rssBytes": sum(proc.memory_info().rss for proc in stats),
        "cpuSeconds": sum(
            t.user + t.system for t in (proc.cpu_times() for proc in stats)
        ),
    }


def collect(args, state):
    real, blind = load_replays(), load_blind_cases()
    rng = random.Random(20261209)
    shuffled_real, shuffled_blind = list(real), list(blind)
    rng.shuffle(shuffled_real)
    rng.shuffle(shuffled_blind)
    tasks = []
    for i in range(args.count):
        if i % 4 == 3:
            tasks.append(shuffled_blind[(i // 4) % len(blind)])
        else:
            tasks.append(shuffled_real[(i - i // 4) % len(real)])
    if args.count >= 72:
        pool_cases = load_pool_cases()[:3]
        tasks[68 : 68 + len(pool_cases)] = pool_cases
    first_id = tasks[0]["caseId"]
    ctx, validator = multiprocessing.get_context("fork"), Identity.generate()
    children = {}
    try:
        for role in ROLES:
            children[role] = start(
                ctx,
                role,
                state,
                validator if role == "validator" else Identity.generate(),
            )
        urls = {k: f"http://127.0.0.1:{v[3]}" for k, v in children.items()}
        keys = {k: v[2] for k, v in children.items()}
        assert len(set(keys.values())) == 4, (
            "every validator and miner must have its own identity"
        )
        config = {
            "validator": validator.hotkey,
            "validatorUrl": urls["validator"],
            "warmCatalogCase": first_id,
            "miners": {keys[k]: 100 for k in ROLES[1:]},
            "peers": {keys[k]: urls[k] for k in ROLES[1:]},
            "commitMs": args.commit_ms,
            "revealMs": args.reveal_ms,
        }
        for _, pipe, *_ in children.values():
            pipe.send(config)
        for _, pipe, *_ in children.values():
            if not pipe.poll(120) or not pipe.recv():
                raise RuntimeError("node did not become ready")
        before = metrics(children)
        start_disk = disk_usage(state)
        started = time.monotonic()

        def run(index_case):
            i, case = index_case
            # Pace dispatch; commitment and reveal deadlines remain identical for every miner in a round.
            time.sleep(max(0, started + i * args.spacing_ms / 1000 - time.monotonic()))
            data = {"roundId": f"round-{i + 1:03d}", "caseId": case["caseId"]}
            result = signed_post(
                validator,
                urls["validator"],
                validator.hotkey,
                "/v1/run",
                data,
                timeout=90,
            )
            if (
                "attestation" not in result["transcript"]
                or recompute(result["transcript"]) != result["receipt"]
            ):
                raise AssertionError("receipt failed independent replay")
            return result

        with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrent) as pool:
            results = []
            for result in pool.map(run, enumerate(tasks)):
                results.append(result)
                if len(results) % 20 == 0:
                    print(
                        f"{len(results)} signed rounds independently replayed",
                        flush=True,
                    )
        elapsed = time.monotonic() - started
        after = metrics(children)
        paid = [f for r in results for f in r["receipt"]["paidFacts"]]
        assert len(paid) == len(set(paid))
        recompute_series([r["transcript"] for r in results])
        # Recreate the validator process against its existing SQLite journal and repeat a closed round.
        prior = results[0]
        proc, pipe, _, port = children["validator"]
        proc.terminate()
        proc.join(10)
        pipe.close()
        children["validator"] = start(ctx, "validator", state, validator, port)
        children["validator"][1].send(config)
        assert children["validator"][1].poll(120) and children["validator"][1].recv()
        repeated = run((0, tasks[0]))
        assert (
            prior["receipt"] == repeated["receipt"]
            and not repeated["delivery"]["commit"]
        )
        with urllib.request.urlopen(
            urls["validator"] + "/v1/evidence/" + first_id, timeout=30
        ) as response:
            consumer = {
                "httpStatus": response.status,
                "observedUtc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "route": "/v1/evidence/" + first_id,
                "caller": "team-operated local monitor",
                "body": json.load(response),
            }
        assert consumer["body"]["verification"]["status"] == "VERIFIED"
        # Exchange which saved RPC is primary and re-check identical pinned data after restarting.
        probe = real[0]
        bundle = read_gzip(EVIDENCE / f"chain-{probe['chainId']}.json.gz")
        original = replay_case(probe, bundle=bundle)
        bundle["sources"] = dict(reversed(list(bundle["sources"].items())))
        swapped = replay_case(probe, bundle=bundle)
        assert original == swapped and swapped["status"] == "VERIFIED"
        totals = {
            k: sum((Fraction(r["credits"].get(k, "0")) for r in results), Fraction())
            for k in config["miners"]
        }
        vector = quantize(totals)
        import secrets

        salt = secrets.token_hex(32)
        weight_seal = seal_weight_row(validator, "local-epoch-1", vector, salt)
        assert check_weight_row(weight_seal, vector, salt, validator.hotkey)
        commits, full = [], []
        valid = 0
        for r in results:
            roll = r["delivery"]
            successful = [
                d["receivedMs"] - roll["openMs"]
                for d in r["transcript"]["events"]
                if d["reason"] == "accepted" and d["kind"] == "commit"
            ]
            revealed = [
                d["receivedMs"] - roll["openMs"]
                for d in r["transcript"]["events"]
                if d["reason"] == "accepted" and d["kind"] == "reveal"
            ]
            commits.extend(successful)
            full.extend(revealed)
            has_usable = any(s["G"] for s in r["receipt"]["scores"].values())
            valid += bool(len(successful) == 3 and len(revealed) == 3 and has_usable)
        opened = [r["delivery"]["openMs"] for r in results]
        peak = max(
            sum(
                a["delivery"]["openMs"] <= t < a["delivery"]["closedMs"]
                for a in results
            )
            for t in opened
        )
        assert peak >= min(2, args.count, args.concurrent)
        summary = {
            "mode": "local-rehearsal",
            "operatingParties": 1,
            "netuid": None,
            "roles": keys,
            "processCount": len(children),
            "rounds": len(results),
            "concurrency": args.concurrent,
            "observedPeakConcurrentRounds": peak,
            "scheduledSpacingMs": args.spacing_ms,
            "realReceiptChallenges": sum(t.get("kind") == "real-evm" for t in tasks),
            "realPoolChallenges": sum(t.get("kind") == "pool-evm" for t in tasks),
            "blindChallenges": sum(t.get("kind") == "synthetic-window" for t in tasks),
            "admission": config["miners"],
            "acceptedCommits": len(commits),
            "acceptedReveals": len(full),
            "validRounds": valid,
            "uniqueCases": len({r["caseId"] for r in results}),
            "uniquePaidFacts": len(paid),
            "commitP50Ms": percentile(commits, 0.5),
            "commitP95Ms": percentile(commits, 0.95),
            "revealP50Ms": percentile(full, 0.5),
            "revealP95Ms": percentile(full, 0.95),
            "commitWindowMs": args.commit_ms,
            "revealWindowMs": args.reveal_ms,
            "elapsedSeconds": elapsed,
            "activeCpuSeconds": round(after["cpuSeconds"] - before["cpuSeconds"], 3),
            "rssBeforeBytes": before["rssBytes"],
            "rssAfterBytes": after["rssBytes"],
            "stateGrowthBytes": disk_usage(state) - start_disk,
            "gpuCountUsed": 0,
            "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "restart": {
                "caseId": first_id,
                "roundId": prior["roundId"],
                "sameReceipt": True,
                "duplicatePaidFacts": 0,
                "swappedProviderOrder": list(bundle["sources"]),
                "swappedCaseDigest": swapped["digest"],
                "mode": "archived independent RPC responses",
            },
            "credits": {k: str(v) for k, v in totals.items()},
            "weights": vector,
            "weightCommitment": weight_seal,
            "weightOpening": salt,
            "weightDenominator": sum(vector.values()),
            "runtime": {
                "python": os.sys.version.split()[0],
                "platform": os.uname().sysname,
                "machine": os.uname().machine,
            },
            "answerCache": "disabled; immutable catalog loaded once",
        }
        args.output.mkdir(parents=True, exist_ok=True)
        with (args.output / "rounds.jsonl").open("w") as handle:
            for r in results:
                handle.write(json.dumps(r, separators=(",", ":")) + "\n")
        write(args.output / "summary.json", summary)
        write(args.output / "restart.json", repeated)
        write(args.output / "consumer-request.json", consumer)
        print(
            f"{len(results)} rounds, {valid} valid, {len(commits)} commits, p95 {summary['commitP95Ms']} ms"
        )
        assert len(commits) >= 0.95 * 3 * len(results) and valid >= 0.95 * len(results)
        assert summary["commitP95Ms"] <= 15000 and len(
            [v for v in vector.values() if v]
        ) >= min(2, args.count)
    finally:
        for proc, pipe, *_ in children.values():
            if proc.is_alive():
                proc.terminate()
            proc.join(5)
            pipe.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--concurrent", type=int, default=14)
    parser.add_argument("--spacing-ms", type=int, default=3500)
    parser.add_argument("--commit-ms", type=int, default=15000)
    parser.add_argument("--reveal-ms", type=int, default=30000)
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/http")
    args = parser.parse_args()
    (ROOT / ".work/tmp").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".work/tmp") as scratch:
        collect(args, Path(scratch))


if __name__ == "__main__":
    main()
