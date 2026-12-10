"""Reconstruct two complete finalized pool windows, then compare each miner to a separate full-block oracle."""
from __future__ import annotations

import argparse
import copy
import gzip
import json
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sidecoo_subnet.evm.pool import EVIDENCE, archive_name, discover_case, load_truth, paired_views, pool_specs, public_baseline, read_gzip
from sidecoo_subnet.evm.pool_capture import capture_pool
from sidecoo_subnet.evm.replay import canonical, digest
from sidecoo_subnet.neurons.strategies import TRIO


def save(name, obj):
    (EVIDENCE / name).write_text(json.dumps(obj,indent=2)+"\n",encoding="utf-8")


def run(refetch):
    specs = pool_specs()
    manifests,rows = [],[]
    for spec in specs:
        chain = spec["chainId"]
        raw = read_gzip(EVIDENCE / archive_name(spec))
        pair = paired_views(raw)
        case,_,truth,audit = pair[0]
        if not truth or case["kind"] != "pool-evm":
            raise ValueError("unverified example")
        manifests.append(case)
        arms = {n:discover_case(n,case) for n in TRIO}
        actual = {canonical(f) for v in arms.values() for f in v["facts"]}
        if any(p["status"] == "UNKNOWN" for p in arms.values()) or actual != {canonical(f) for f in truth}:
            raise ValueError("independent full-block oracle and miners disagree")
        if load_truth(case)["facts"] != truth:
            raise ValueError("runtime truth differs from raw oracle")
        # Removing any unrelated receipt also invalidates the scope of a clean block-level net sum.
        corrupted = copy.deepcopy(raw)
        records = next(v["records"] for v in corrupted["sources"].values() if "receipts" in v["records"])
        records["receipts"]["response"]["result"].pop()
        try:
            paired_views(corrupted)
        except ValueError:
            fault = "UNKNOWN"
        else:
            raise ValueError("incomplete block accepted")
        delta = Decimal(int(audit["token0BalanceBefore"])-int(audit["token0BalanceAfter"])) / Decimal(10)**case["token0Decimals"]
        captures = {name:len(s["records"]) for name,s in raw["sources"].items()}
        row = {"caseId":case["caseId"],"capturedUtc":raw["capturedUtc"],"actualCaptureCalls":captures,
               "raw":archive_name(spec),"kind":"finalized pool window","facts":truth,
               "fullScope":audit,"fullScopeDigest":load_truth(case)["scopeDigest"],"operatorViews":len(pair),
               "logicalReadsByMiner":{n:p["rpcCalls"] for n,p in arms.items()},
               "publicBeforeRound":public_baseline(case),"netOutToken0Human":str(delta),"unit":case["assetSymbol"],
               "incompleteBlockProbe":fault,"minerStatus":{n:p["status"] for n,p in arms.items()}}
        if refetch:
            fresh = capture_pool(spec)
            reopen = paired_views(fresh)[0]
            if (case,truth,audit) != (reopen[0],reopen[2],reopen[3]):
                raise ValueError("fresh operators disagree with published snapshot")
            (EVIDENCE / f"live-{case['caseId']}.json.gz").write_bytes(gzip.compress(canonical(fresh),mtime=0))
            row["liveRecheckDigest"] = digest([reopen[0],reopen[2],reopen[3]])
        rows.append(row)
        print(f"{case['caseId']} | {len(truth)} facts | {len(audit['parentReserves'])} reserves | {delta} {case['assetSymbol']} net out | {captures}")
    full = {m["chainId"] for m,r in zip(manifests,rows) if len(r["facts"]) >= 3}
    if full != {56,8453} or not any(Decimal(r["netOutToken0Human"]) < 0 for r in rows):
        raise ValueError("expected both positive chain examples and an inflow counterexample")
    if not refetch:
        save("pool-cases.json",manifests)
        save("pool-results.json",{"selection":"purposive showcase; distinct from the 50-transfer and 200-window samples","cases":rows})
    else:
        save("pool-live-recheck.json",{"cases":rows})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refetch",action="store_true", help="query both operator views again and compare to the frozen capture")
    run(parser.parse_args().refetch)

