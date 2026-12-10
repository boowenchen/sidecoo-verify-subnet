#!/usr/bin/env python
"""A credential-free judge path: an EVM receipt, a signed score and a pinned public chain row."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidecoo_subnet.evm.replay import load_replays, replay_case
from sidecoo_subnet.incentive import quantize, recompute

ROOT = Path(__file__).resolve().parents[1]


def review(case_id=None, round_id=None):
    started = time.monotonic()
    from sidecoo_subnet.evm.pool import load_pool_cases, load_truth, paired_views
    from sidecoo_subnet.evm.replay import EVIDENCE, read_gzip
    from benchmarks.live_rounds import review_published

    catalog = {c["caseId"]: c for c in [*load_replays(), *load_pool_cases()]}
    catalog.update({"live-" + c["caseId"]: c for c in load_replays()})
    with (ROOT / "evidence/http/rounds.jsonl").open() as source:
        forward = json.loads((ROOT / "evidence/http/forward-rpc.json").read_text())
        records = forward["rounds"] + [json.loads(item) for item in source]
    eligible = [
        r
        for r in records
        if r["caseId"] in catalog
        and (case_id is None or r["caseId"] == case_id)
        and (round_id is None or r["roundId"] == round_id)
    ]
    if not eligible:
        raise ValueError(
            "No signed real-event round matches the selected case and round"
        )
    chosen = next(
        (r for r in eligible if r["receipt"]["status"] == "SETTLED"), eligible[0]
    )
    case = catalog[chosen["caseId"]]
    if case["kind"] == "pool-evm":
        truth = load_truth(case)
        source = next(
            c
            for c in json.loads((EVIDENCE / "pool-results.json").read_text())["cases"]
            if c["caseId"] == case["caseId"]
        )
        bundle = read_gzip(EVIDENCE / source["raw"])
        raw = next(
            v["records"]
            for v in bundle["sources"].values()
            if "receipts" in v["records"]
        )
        raw["receipts"]["response"]["result"].pop()
        try:
            paired_views(bundle)
        except ValueError:
            fault = "UNKNOWN"
        else:
            raise ValueError("Incomplete block passed verification")
        digest = truth["scopeDigest"]
    else:
        event, missing = replay_case(case), replay_case(case, fault="missing-log")
        assert (
            event["status"] == "VERIFIED"
            and missing["status"] == "UNKNOWN"
            and not missing["penalize"]
        )
        digest, fault = event["digest"], missing["status"]
        truth = {"facts": event["facts"]}
    assert "attestation" in chosen["transcript"]
    receipt = recompute(chosen["transcript"])
    assert receipt == chosen["receipt"] and receipt["weights"] == quantize(
        receipt["credits"]
    )
    assert (
        receipt["blockHash"] == case["blockHash"]
        and chosen["transcript"]["truth"]["facts"] == truth["facts"]
    )
    # Select the original Subtensor storage keys at this precise finalized block.
    from sidecoo_subnet.chain.observer import key

    raw = json.loads((ROOT / "evidence/testnet/reference-rows-rpc.json").read_text())
    reference = json.loads((ROOT / "evidence/testnet/reference-rows.json").read_text())
    focus = reference["subnets"]["CycleTithe"]
    rows = [n for n in focus["neurons"] if n["u16"]]
    assert len(rows) >= 2 and rows[0]["u16"] == rows[1]["u16"]
    assert any(
        e["request"]["method"] == "chain_getBlockHash"
        and e["request"]["params"] == [reference["blockNumber"]]
        and e["response"]["result"] == reference["blockHash"]
        for e in raw
    )
    stored = {}
    for entry in raw:
        req = entry["request"]
        if (
            req["method"] == "state_queryStorageAt"
            and req["params"][1] == reference["blockHash"]
        ):
            changes = entry["response"]["result"][0]
            assert changes["block"] == reference["blockHash"]
            stored.update(changes["changes"])
    import struct

    for row in rows:
        data = bytes.fromhex(stored[key("Weights", focus["netuid"], row["uid"])][2:])
        # The small reference vector uses SCALE's one-byte compact count.
        assert data[0] & 3 == 0 and data[0] >> 2 == (len(data) - 1) // 4
        decoded = {str(k): v for k, v in struct.iter_unpack("<HH", data[1:])}
        assert decoded == row["u16"]
    return {
        "caseId": case["caseId"],
        "digest": digest,
        "fault": fault,
        "roundId": chosen["roundId"],
        "localWeights": receipt["weights"],
        "liveEvmRounds": review_published(),
        "rawWeightDifference": 0,
        "publicReference": {
            "project": "CycleTithe",
            "netuid": focus["netuid"],
            "blockHash": reference["blockHash"],
            "validatorUids": [r["uid"] for r in rows],
            "u16": rows[0]["u16"],
        },
        "ownNetuid": None,
        "elapsedSeconds": round(time.monotonic() - started, 3),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--case-id")
    p.add_argument("--round-id")
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    result = review(args.case_id, args.round_id)
    if args.output:
        args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
