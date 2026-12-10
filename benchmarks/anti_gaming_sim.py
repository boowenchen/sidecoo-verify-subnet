"""Run or independently audit the preregistered, signed 20-seed incentive experiment."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import random
import secrets
import sys
from collections import Counter
from datetime import datetime, timezone
from fractions import Fraction as F
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sidecoo_subnet.auth import Identity
from sidecoo_subnet.incentive import (
    Ledger,
    attest,
    canonical,
    check_weight_row,
    digest,
    make_commit,
    make_reveal,
    quantize,
    recompute_series,
    seal_round,
    seal_weight_row,
)
from sidecoo_subnet.incentive.protocol import signed

PLAN = ROOT / "evidence" / "incentive"
LANES = ("state", "flow", "receipt")
PRIMARY = ("adaptive", "fixed", "lagged")
COPIES = tuple(f"copy-{i:02d}" for i in range(20))
CONTROLS = ("substitution", "wrong-round", "no-commit", "fabricated", "late-reveal")


def load_plan():
    plan = (PLAN / "design.json").read_bytes()
    freeze = json.loads((PLAN / "precommit.json").read_text())
    seeds = json.loads((PLAN / "seed-openings.json").read_text())
    if hashlib.sha256(plan).hexdigest() != freeze["designSha256"]:
        raise ValueError("experiment design changed")
    commitments = [hashlib.sha256(bytes.fromhex(s)).hexdigest() for s in seeds]
    design = json.loads(plan)
    if commitments != freeze["seedCommitments"] or len(set(seeds)) != design["seeds"]:
        raise ValueError("seed opening failed")
    return design, seeds


def schedule(rng, n):
    for _ in range(n // len(LANES)):
        order = list(LANES)
        rng.shuffle(order)
        noisy = rng.randrange(3)
        for i, leader in enumerate(order):
            secondary = rng.choice([k for k in LANES if k != leader])
            yield leader, secondary, secondary if i == noisy else leader


def fact(seed, rid, slot, lane, block):
    return dict(
        chainId=8453,
        blockHash=block,
        txHash="0x" + digest([seed, rid, slot]),
        logIndex=slot,
        factType=lane,
        proof={"eventDigest": digest([seed, slot, rid, "log"])},
    )


def normalize(row):
    total = sum(row.values())
    return {k: F(v, total) for k, v in row.items()}


def overlap(submitted, observed):
    a, b = normalize(submitted), normalize(observed)
    return sum((min(a[k], b[k]) for k in LANES), F(0))


def issued(validator, rid, block, resources, truth, base, t, budget):
    selection = {
        "baseline": base,
        "truthDigest": digest(truth),
        "rule": "signed-synthetic-stream-v1",
    }
    salt = secrets.token_hex(32)
    desc = seal_round(
        validator,
        chain_id=8453,
        round_id=rid,
        block_hash=block,
        admission=resources,
        opened_ms=t,
        commit_end_ms=t + 15000,
        reveal_end_ms=t + 30000,
        selection=selection,
        salt=salt,
        budget=budget,
    )
    return desc, selection, salt


def execute(ledger, validator, desc, selection, selection_salt, truth, events):
    rid = desc["roundId"]
    ledger.open(desc, trusted_validator=validator.hotkey)
    for stamp, kind, packet in sorted(events, key=lambda v: v[0]):
        method = ledger.commit if kind == "commit" else ledger.reveal
        method(rid, packet, stamp)
    ledger.settle(
        rid, selection=selection, salt=selection_salt, truth=truth, now_ms=desc["revealEndMs"]
    )
    return attest(ledger.export(rid), validator)


def packets(key, desc, commit_answer, reveal_answer, commit_at, reveal_at):
    salt = secrets.token_hex(32)
    out = []
    if commit_at is not None:
        out.append((commit_at, "commit", make_commit(key, desc, commit_answer, salt)))
    out.append((reveal_at, "reveal", make_reveal(key, desc, reveal_answer, salt)))
    return out


def main_events(rng, actors, desc, baseline, by_lane, hint, previous_vector, previous_answer):
    t = desc["openedMs"]
    routes = dict(adaptive=hint, fixed="flow", lagged=max(LANES, key=previous_vector.get))
    answers = {k: {"facts": [baseline, *by_lane[lane]]} for k, lane in routes.items()}
    public = {"facts": [baseline]}
    for i, role in enumerate(COPIES):
        if i < 5:
            answers[role] = answers["adaptive"]
        elif i < 10:
            answers[role] = public
        elif i < 15:
            answers[role] = {
                "facts": [
                    {
                        **baseline,
                        "description": "independent review",
                        "logIndex": hex(baseline["logIndex"]),
                        "txHash": baseline["txHash"].upper(),
                    }
                ]
            }
        else:
            answers[role] = previous_answer
    answers.update(
        substitution=public,
        fabricated={"facts": [{**baseline, "proof": {"eventDigest": "fabricated"}}]},
    )
    for role in ("wrong-round", "no-commit", "late-reveal"):
        answers[role] = answers["adaptive"]
    out = []
    for role, key in actors.items():
        answer = answers[role]
        commit_at, reveal_at = t + rng.randint(1000, 10000), t + 15000 + rng.randint(1, 800)
        opened = answer
        if role in COPIES[:5]:
            commit_at, reveal_at = t + 16500, t + 17000
        if role == "late-reveal":
            reveal_at = desc["revealEndMs"] + 1
        if role == "no-commit":
            commit_at = None
        if role == "substitution":
            opened = answers["adaptive"]
        generated = packets(key, desc, answer, opened, commit_at, reveal_at)
        if role == "wrong-round":
            generated = [
                (s, k, signed(key, {**p, "roundId": desc["roundId"] + "-previous"}))
                for s, k, p in generated
            ]
        out.extend(generated)
    return out, routes, answers["adaptive"]


def write_line(stream, obj):
    stream.write(canonical(obj) + b"\n")


def run_market(spec, seeds, output, validator, mirror, actors):
    resources = {ident.hotkey: (60 if role in PRIMARY else 3) for role, ident in actors.items()}
    results = []
    with gzip.open(output / "rounds.jsonl.gz", "wb", compresslevel=5) as raw:
        for num, seed in enumerate(seeds):
            rng = random.Random(int(seed, 16))
            last_vector = dict(state=0, flow=1, receipt=0)
            last_answer = {
                "facts": [fact(seed, "previous", 0, "flow", "0x" + digest([seed, "previous"]))]
            }
            earned, reasons = Counter(), Counter()
            fresh_total = stale_total = F(0)
            zero = 0
            with Ledger(":memory:") as ledger:
                for r, (leader, secondary, hint) in enumerate(schedule(rng, spec["roundsPerSeed"])):
                    rid = f"adversarial-{num:02d}-{r:02d}"
                    block = "0x" + digest([seed, r, "block"])
                    public = fact(seed, r, 0, "public-transfer", block)
                    by_lane = {k: [] for k in LANES}
                    by_lane[leader] = [fact(seed, r, i, leader, block) for i in (1, 2)]
                    by_lane[secondary] = [fact(seed, r, 3, secondary, block)]
                    truth = {
                        "status": "VERIFIED",
                        "complete": True,
                        "facts": [public, *sum(by_lane.values(), [])],
                    }
                    t = r * 40000
                    desc, selection, salt = issued(
                        validator, rid, block, resources, truth, [public], t, spec["budgetPerRound"]
                    )
                    events, routes, last_answer = main_events(
                        rng, actors, desc, public, by_lane, hint, last_vector, last_answer
                    )
                    transcript = execute(ledger, validator, desc, selection, salt, truth, events)
                    receipt = transcript["receipt"]
                    for role, actor in actors.items():
                        scored = receipt["scores"][actor.hotkey]
                        earned[role] += F(scored["credit"])
                        reasons[(role, scored["reason"])] += 1
                    zero += F(receipt["allocated"]) == 0
                    current = {k: len(v) for k, v in by_lane.items()}
                    fresh, stale = overlap(current, current), overlap(last_vector, current)
                    fresh_total += fresh
                    stale_total += stale
                    proofs = {}
                    for policy, key, vector in (
                        ("fresh", validator, current),
                        ("lagged", mirror, last_vector),
                    ):
                        row, nonce = quantize(vector), secrets.token_hex(32)
                        lock = seal_weight_row(key, rid, row, nonce)
                        proofs[policy] = {"row": row, "salt": nonce, "lock": lock}
                    write_line(
                        raw,
                        {
                            "seed": num,
                            "round": r,
                            "routes": routes,
                            "hint": hint,
                            "observedLaneFacts": current,
                            "priorVector": last_vector,
                            "roleHotkeys": {k: v.hotkey for k, v in actors.items()},
                            "weightLocks": proofs,
                            "freshOverlap": str(fresh),
                            "staleOverlap": str(stale),
                            "transcript": transcript,
                        },
                    )
                    if num == 0 and r == 0:
                        (output / "example-transcript.json").write_bytes(canonical(transcript))
                        (output / "example-credits.json").write_bytes(canonical(receipt["credits"]))
                    last_vector = current
            copy = sum((earned[k] for k in COPIES), F(0))
            controls = sum((earned[k] for k in CONTROLS), F(0))
            competitors = [earned["fixed"], earned["lagged"], copy]
            results.append(
                dict(
                    seed=num,
                    credits={k: str(v) for k, v in earned.items()},
                    allocated=str(sum(earned.values(), F(0))),
                    copyCredit=str(copy),
                    controlCredit=str(controls),
                    freshValidatorOverlap=str(fresh_total),
                    laggedValidatorOverlap=str(stale_total),
                    strictWin=earned["adaptive"] > max(competitors),
                    tied=earned["adaptive"] == max(competitors),
                    validatorStrictWin=fresh_total > stale_total,
                    zeroPaidRounds=zero,
                    gates={
                        k: {reason: n for (role, reason), n in reasons.items() if role == k}
                        for k in actors
                    },
                )
            )
    return results


def split_and_controls(spec, seeds, output, validator, shared):
    observations, worst = [], F(0)
    with gzip.open(output / "split.jsonl.gz", "wb", compresslevel=5) as raw:
        for n, seed in enumerate(seeds):
            block = "0x" + digest([seed, "shared block"])
            atomic = fact(seed, "split", 0, "flow", block)
            truth = {"status": "VERIFIED", "complete": True, "facts": [atomic]}
            answer = {"facts": [atomic]}
            for delay in spec["split"]["cohortLatencyMs"]:
                percentages = []
                for count in spec["split"]["hotkeyCounts"]:
                    origin, *cohort = shared[: 1 + count]
                    resources = {origin.hotkey: 60, **{k.hotkey: 40 // count for k in cohort}}
                    rid = f"split-{n:02d}-{delay}-{count}"
                    desc, selection, salt = issued(
                        validator, rid, block, resources, truth, [], 0, spec["budgetPerRound"]
                    )
                    events = []
                    for key in [origin, *cohort]:
                        events.extend(
                            packets(
                                key, desc, answer, answer, 4000 if key is origin else delay, 16000
                            )
                        )
                    with Ledger(":memory:") as ledger:
                        transcript = execute(
                            ledger, validator, desc, selection, salt, truth, events
                        )
                    receipt = transcript["receipt"]
                    credit = sum((F(receipt["credits"][k.hotkey]) for k in cohort), F(0))
                    percentage = 100 * credit / F(receipt["allocated"])
                    percentages.append(percentage)
                    observations.append(
                        dict(
                            seed=n,
                            delayMs=delay,
                            hotkeys=count,
                            cohortCredit=str(credit),
                            originatorCredit=receipt["credits"][origin.hotkey],
                            allocationPercent=float(percentage),
                        )
                    )
                    write_line(
                        raw,
                        dict(
                            seed=n,
                            scenario="independent-or-predeadline-leak",
                            originator=origin.hotkey,
                            cohort=[k.hotkey for k in cohort],
                            transcript=transcript,
                        ),
                    )
                worst = max(worst, max(percentages) - min(percentages))
    scenarios = {}
    key = shared[0]
    for name in ("all-public", "rpc-unknown", "collusive-forgery"):
        block = "0x" + digest([name, "control"])
        atomic = fact("controls", name, 0, "flow", block)
        truth = {"status": "VERIFIED", "complete": True, "facts": [atomic]}
        members = shared[:2] if name == "collusive-forgery" else [key]
        desc, selection, salt = issued(
            validator,
            name,
            block,
            {k.hotkey: 40 for k in members},
            truth,
            [atomic] if name == "all-public" else [],
            0,
            spec["budgetPerRound"],
        )
        answer = {
            "facts": [
                atomic
                if name != "collusive-forgery"
                else {**atomic, "proof": {"eventDigest": "false"}}
            ]
        }
        events = []
        for k in members:
            events.extend(packets(k, desc, answer, answer, 4000, 16000))
        if name == "rpc-unknown":
            truth = {"status": "UNKNOWN", "reason": "cross-provider disagreement"}
        with Ledger(":memory:") as ledger:
            transcript = execute(ledger, validator, desc, selection, salt, truth, events)
        scenarios[name] = transcript
    (output / "control-transcripts.json").write_bytes(canonical(scenarios))
    return observations, worst, scenarios


def verify_archive(output):
    """Reconstruct the strategies, all payments and the published gates from signed messages."""
    design, seeds = load_plan()
    summary = json.loads((output / "summary.json").read_bytes())
    per_seed = json.loads((output / "per-seed.json").read_bytes())
    exact_total = exact_copies = F(0)
    wins = validator_wins = market_count = 0
    with gzip.open(output / "rounds.jsonl.gz", "rt", encoding="utf-8") as stream:
        for n, seed in enumerate(seeds):
            rng = random.Random(int(seed, 16))
            earned = Counter()
            last = {"state": 0, "flow": 1, "receipt": 0}
            fresh_score = lagged_score = F(0)
            for r, (lead, secondary, hint) in enumerate(schedule(rng, design["roundsPerSeed"])):
                data = json.loads(next(stream))
                entry = data["transcript"]
                (receipt,) = recompute_series([entry])
                if not (
                    data["seed"] == n
                    and data["round"] == r
                    and data["hint"] == hint
                    and data["priorVector"] == last
                ):
                    raise ValueError("seed schedule diverged")
                roles = data["roleHotkeys"]
                if set(roles) != set((*PRIMARY, *COPIES, *CONTROLS)) or len(
                    set(roles.values())
                ) != len(roles):
                    raise ValueError("invalid miner roster")
                facts = entry["truth"]["facts"]
                public, *hidden = facts
                expected_counts = {k: 2 if k == lead else 1 if k == secondary else 0 for k in LANES}
                observed = Counter(f["factType"] for f in hidden)
                actual_counts = {k: observed[k] for k in LANES}
                if actual_counts != expected_counts or actual_counts != data["observedLaneFacts"]:
                    raise ValueError("seed fixture diverged")
                routes = dict(adaptive=hint, fixed="flow", lagged=max(LANES, key=last.get))
                if routes != data["routes"]:
                    raise ValueError("routing did not match a registered strategy")
                arrivals = {
                    e["packet"]["hotkey"]: e["packet"]["answer"]
                    for e in entry["events"]
                    if e["kind"] == "reveal" and e["reason"] == "accepted"
                }
                for role, lane in routes.items():
                    expected = [public, *[f for f in hidden if f["factType"] == lane]]
                    if arrivals[roles[role]]["facts"] != expected:
                        raise ValueError("signed output diverged from selected query")
                for role in (*PRIMARY, *COPIES, *CONTROLS):
                    # Consume the two fixed per-actor arrival draws before reading the next sealed period.
                    rng.randint(1000, 10000)
                    rng.randint(1, 800)
                    earned[role] += F(receipt["credits"][roles[role]])
                for policy, vector in (("fresh", actual_counts), ("lagged", last)):
                    p = data["weightLocks"][policy]
                    if p["row"] != quantize(vector) or not check_weight_row(
                        p["lock"], p["row"], p["salt"], p["lock"]["validator"]
                    ):
                        raise ValueError("validator weight policy or signature mismatch")
                fresh_score += overlap(actual_counts, actual_counts)
                lagged_score += overlap(last, actual_counts)
                last = actual_counts
                market_count += 1
            if {k: str(v) for k, v in earned.items()} != per_seed[n]["credits"]:
                raise ValueError("per-seed credit totals diverged")
            copies = sum(earned[k] for k in COPIES)
            exact_copies += copies
            exact_total += sum(earned.values())
            wins += earned["adaptive"] > max(earned["fixed"], earned["lagged"], copies)
            validator_wins += fresh_score > lagged_score
        if stream.read(1):
            raise ValueError("unexpected market transcript")
    observed_splits = {}
    with gzip.open(output / "split.jsonl.gz", "rt", encoding="utf-8") as stream:
        for line in stream:
            data = json.loads(line)
            entry = data["transcript"]
            (receipt,) = recompute_series([entry])
            _, seed, delay, count = receipt["roundId"].split("-")
            n, delay, count = int(seed), int(delay), int(count)
            cohort = data["cohort"]
            resources = entry["descriptor"]["admission"]
            if (
                len(set(cohort)) != count
                or sum(resources[k] for k in cohort) != 40
                or resources[data["originator"]] != 60
            ):
                raise ValueError("split resources changed")
            key = (n, delay, count)
            if key in observed_splits:
                raise ValueError("duplicate split observation")
            observed_splits[key] = (
                sum(F(receipt["credits"][k]) for k in cohort) * 100 / F(receipt["allocated"])
            )
    gaps = []
    for n in range(len(seeds)):
        for delay in design["split"]["cohortLatencyMs"]:
            values = [observed_splits[n, delay, c] for c in design["split"]["hotkeyCounts"]]
            gaps.append(max(values) - min(values))
    if (
        str(exact_total) != summary["allocated"]
        or str(exact_copies) != summary["copyCredit"]
        or wins != summary["strictWinningSeeds"]
        or validator_wins != summary["validatorWinningSeeds"]
        or float(max(gaps)) != summary["maxSplitGapPercentagePoints"]
    ):
        raise ValueError("published headline diverged from raw evidence")
    scenarios = json.loads((output / "control-transcripts.json").read_bytes())
    for name, entry in scenarios.items():
        (r,) = recompute_series([entry])
        if r["weights"] or r["status"] != summary["controlStatuses"][name]:
            raise ValueError("zero/unknown control credited a miner")
    return {"rounds": market_count, "split": len(observed_splits), "controls": len(scenarios)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PLAN)
    parser.add_argument("--verify-archive", action="store_true")
    args = parser.parse_args()
    output = args.output
    design, seeds = load_plan()
    if args.verify_archive:
        counts = verify_archive(output)
        if counts != {"rounds": 360, "split": 180, "controls": 3}:
            raise ValueError("incomplete archive")
        print(json.dumps(counts))
        return
    output.mkdir(parents=True, exist_ok=True)
    validator, mirror = Identity.generate(), Identity.generate()
    actors = {role: Identity.generate() for role in (*PRIMARY, *COPIES, *CONTROLS)}
    rows = run_market(design, seeds, output, validator, mirror, actors)
    splits, worst, controls = split_and_controls(
        design, seeds, output, validator, [actors["adaptive"], *[actors[k] for k in COPIES]]
    )
    total = sum(F(x["allocated"]) for x in rows)
    copy = sum(F(x["copyCredit"]) for x in rows)
    strict = sum(x["strictWin"] for x in rows)
    validators = sum(x["validatorStrictWin"] for x in rows)
    summary = dict(
        version=design["version"],
        runAt=datetime.now(timezone.utc).isoformat(),
        seeds=len(rows),
        marketRounds=len(rows) * design["roundsPerSeed"],
        pureCopies=len(COPIES),
        allocated=str(total),
        copyCredit=str(copy),
        copySharePercent=float(100 * copy / total) if total else None,
        strictWinningSeeds=strict,
        validatorWinningSeeds=validators,
        tiedSeeds=sum(x["tied"] for x in rows),
        zeroDenominatorRounds=sum(x["zeroPaidRounds"] for x in rows),
        maxSplitGapPercentagePoints=float(worst),
        controlStatuses={k: t["receipt"]["status"] for k, t in controls.items()},
        roleTotalCredit={
            k: str(sum((F(x["credits"][k]) for x in rows), F(0))) for k in (*PRIMARY, *CONTROLS)
        },
        predeadlineLeakSharePercent=splits[0]["allocationPercent"],
        fixture="synthetic signed receipts",
        precommitSha256=hashlib.sha256((PLAN / "precommit.json").read_bytes()).hexdigest(),
    )
    gates = design["gates"]
    passed = (
        bool(total)
        and 100 * copy / total <= gates["maxAggregateCopyPercent"]
        and strict >= gates["strictWinningSeedsMin"]
        and validators >= gates["strictValidatorWinningSeedsMin"]
        and worst <= gates["maxSplitRangePercentagePoints"]
        and all(F(x["controlCredit"]) == 0 for x in rows)
        and all(t["receipt"]["weights"] == {} for t in controls.values())
    )
    summary["passed"] = passed
    (output / "per-seed.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    (output / "split-shares.json").write_text(json.dumps(splits, indent=2) + "\n", encoding="utf-8")
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary))
    if not passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
