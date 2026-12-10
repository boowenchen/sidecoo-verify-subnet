"""Two isolated, team-operated reviewers lock their u16 rows before either opens."""

import json
import multiprocessing
import secrets
import time
from fractions import Fraction
from pathlib import Path

from sidecoo_subnet.auth import Identity
from sidecoo_subnet.incentive import (
    check_weight_row,
    quantize,
    recompute_series,
    seal_weight_row,
)

ROOT = Path(__file__).resolve().parents[1]


def integer_row(credits):
    top = max(credits.values(), default=0)
    if not top:
        return {}
    out = {}
    for hotkey, credit in credits.items():
        exact = credit * 65535 / top
        whole, remainder = divmod(exact.numerator, exact.denominator)
        out[hotkey] = whole + int(2 * remainder >= exact.denominator)
    return out


def worker(pipe, variant):
    identity = Identity.generate()
    with (ROOT / "evidence/http/rounds.jsonl").open() as source:
        transcripts = [json.loads(line)["transcript"] for line in source]
    receipts = recompute_series(transcripts)
    openings = []
    locks = []
    for epoch, (start, end) in enumerate(((0, 33), (33, 66), (66, 100)), 1):
        cohort = receipts[start:end]
        if len(cohort) != end - start:
            raise ValueError("incomplete epoch")
        resources = transcripts[start]["descriptor"]["admission"]
        totals = {
            k: sum((Fraction(x["credits"].get(k, "0")) for x in cohort), Fraction())
            for k in resources
        }
        vector = (quantize if variant == 0 else integer_row)(totals)
        salt = secrets.token_hex(32)
        lock = seal_weight_row(identity, f"local-comparison-{epoch}", vector, salt)
        locks.append(lock)
        openings.append(
            {
                "epoch": epoch,
                "rounds": [t["roundId"] for t in cohort],
                "credits": {k: str(v) for k, v in totals.items()},
                "row": vector,
                "salt": salt,
            }
        )
    pipe.send({"validator": identity.hotkey, "locks": locks})
    if pipe.recv() == "open":
        pipe.send(openings)
    pipe.close()


def main():
    ctx = multiprocessing.get_context("spawn")
    workers = []
    pipes = []
    try:
        for variant in range(2):
            parent, child = ctx.Pipe()
            proc = ctx.Process(target=worker, args=(child, variant))
            proc.start()
            child.close()
            workers.append(proc)
            pipes.append(parent)
        commitments = []
        for p in pipes:
            if not p.poll(150):
                raise RuntimeError("validator lock missing")
            commitments.append(p.recv())
        both_locked = time.time_ns()
        assert commitments[0]["validator"] != commitments[1]["validator"]
        for p in pipes:
            p.send("open")
        openings = [p.recv() for p in pipes]
        for i, validator in enumerate(commitments):
            for lock, opening in zip(validator["locks"], openings[i], strict=True):
                assert check_weight_row(
                    lock, opening["row"], opening["salt"], validator["validator"]
                )
        diffs = []
        for a, b in zip(*openings, strict=True):
            assert a["rounds"] == b["rounds"] and a["credits"] == b["credits"]
            raw_delta = max(
                abs(a["row"].get(k, 0) - b["row"].get(k, 0))
                for k in set(a["row"]) | set(b["row"])
            )
            assert raw_delta <= 1 and sum(v > 0 for v in a["row"].values()) >= 2
            diffs.append(raw_delta)
        evidence = {
            "mode": "local-rehearsal",
            "operatingParties": 1,
            "epochs": 3,
            "maxU16Difference": max(diffs),
            "bothLockedNs": both_locked,
            "netuid": None,
            "commitments": commitments,
            "openings": openings,
        }
        (ROOT / "evidence/http/dual-validator.json").write_text(
            json.dumps(evidence, indent=2) + "\n"
        )
        print(
            "2 independent processes, 1 operator, 3 local epochs; maximum u16 difference "
            + str(max(diffs))
        )
    finally:
        for p in pipes:
            p.close()
        for proc in workers:
            proc.join(5)
            if proc.is_alive():
                proc.terminate()
                proc.join()


if __name__ == "__main__":
    main()
