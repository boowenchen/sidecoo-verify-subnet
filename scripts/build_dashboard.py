"""Publish a read-only projection of actual measurements and paired source material."""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import subprocess
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVID = ROOT / "evidence"
TARGET = ROOT / "web/data"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, separators=(",", ":"), ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def raw_case(case, bundle, expected):
    sources = []
    for operator, src in bundle["sources"].items():

        def raw(h):
            return src["headers"][str(h)]["result"]

        header = raw(case["blockNumber"])
        final = src["finalized"]["result"]
        path = [
            dict(number=n, hash=raw(n)["hash"], parentHash=raw(n)["parentHash"])
            for n in range(bundle["anchorNumber"], case["blockNumber"] - 1, -1)
        ]
        sources.append(
            {
                "operator": operator,
                "chainId": int(src["chainId"]["result"], 16),
                "finalized": {
                    "number": int(final["number"], 16),
                    "hash": final["hash"],
                },
                "path": path,
                "transactions": header["transactions"],
                "receipt": src["receipts"][case["txHash"]]["result"],
            }
        )
    return {
        "case": case,
        "anchor": {"number": bundle["anchorNumber"], "hash": bundle["anchorHash"]},
        "sources": sources,
        "expected": {"digest": expected["digest"], "fact": expected["facts"][0]},
    }


def build(live_proof=None):
    captures = read(EVID / "evm/replay-results.json")
    cases = read(EVID / "evm/cases.json")
    blind = read(EVID / "blind/v2/results.json")
    gaming = read(EVID / "incentive/summary.json")
    http = read(EVID / "http/summary.json")
    chain = read(EVID / "testnet/public-head.json")
    bundles = {}
    for chain_id in captures["chains"]:
        with gzip.open(
            EVID / f"evm/chain-{chain_id}.json.gz", "rt", encoding="utf-8"
        ) as f:
            bundles[int(chain_id)] = json.load(f)
    indexed = []
    units = read(EVID / "evm/token-units.json")
    for case in cases:
        expected = captures["rows"][case["caseId"]]
        example = raw_case(case, bundles[case["chainId"]], expected)
        write(TARGET / "replays" / (case["caseId"] + ".json"), example)
        indexed.append(
            {
                **case,
                "amountRaw": expected["facts"][0]["amountRaw"],
                "decimals": units[str(case["chainId"])]["decimals"],
            }
        )
    rounds = []
    for line in (EVID / "http/rounds.jsonl").read_text().splitlines():
        event = json.loads(line)
        receipt = event["receipt"]
        write(TARGET / "rounds" / (event["roundId"] + ".json"), event["transcript"])
        rounds.append(
            {
                "roundId": event["roundId"],
                "caseId": event["caseId"],
                "budget": receipt["budget"],
                "allocated": receipt["allocated"],
                "status": receipt["status"],
            }
        )
    pools = []
    pool_manifest = {c["caseId"]: c for c in read(EVID / "evm/pool-cases.json")}
    for example in read(EVID / "evm/pool-results.json")["cases"]:
        cid = example["caseId"]
        folder = TARGET / "pools"
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(EVID / "evm" / example["raw"], folder / example["raw"])
        write(folder / (cid + ".json"), example)
        pools.append(
            {
                **pool_manifest[cid],
                "raw": example["raw"],
                "netOut": example["netOutToken0Human"],
                "scope": example["fullScope"],
                "facts": [f["factType"] for f in example["facts"]],
                "operators": list(example["actualCaptureCalls"]),
            }
        )
    rpc_count = sum(len(b["requestLog"]) for b in bundles.values())
    cost = {
        "rpcAttempts": rpc_count,
        "rpcChargeUsd": 0,
        "referenceCases": len(cases),
        "rpcAttemptsPerVerifiedCase": rpc_count / len(cases),
        "observedCpuSeconds": http["activeCpuSeconds"],
        "observedHostHours": http["elapsedSeconds"] / 3600,
        "verifiedAdoptions": 0,
        "adoptionEvidence": "No independently supplied adoption receipts in this release.",
        "hostRateUsdPerHour": None,
        "laborUsd": None,
        "retriesIncluded": True,
        "costPerAdoptedEvent": None,
        "formula": "(provider charges + host hours × host rate + incremental retry costs + necessary labor) / unique adopted events",
        "note": "RPC capture used public endpoints. Host and labor rates are unpriced. Cost per adoption requires a verified external decision.",
    }
    write(EVID / "unit-economics.json", cost)
    snapshot = {
        "mode": "local-rehearsal",
        "projectNetuid": None,
        "weightMode": "local epoch 1",
        "settlementState": "local weights",
        "capturedUtc": max(x["capturedUtc"] for x in captures["chains"].values()),
        "cases": indexed,
        "networks": captures["chains"],
        "uplift": blind["ensembleVsStrongest"],
        "blind": {
            "seal": blind["openedAfterPredictions"],
            "windows": blind["cases"],
            "overlap": blind["overlap"]["focusWindowsSolvedByMultipleMiners"],
            "sameSourceCentral": blind["methods"]["centralFault"]["verifiableRate"],
            "sameSourceNetwork": blind["methods"]["ensembleFault"]["verifiableRate"],
            "topology": blind["topology"],
        },
        "gaming": gaming,
        "http": http,
        "chain": chain,
        "rounds": rounds,
        "pools": pools,
        "cost": cost,
    }
    if live_proof:
        subprocess.run(
            ["bash", "scripts/deploy_testnet.sh", "verify-proof", str(live_proof)],
            cwd=ROOT,
            check=True,
        )
        proof = read(live_proof)
        if (proof["network"], proof["evidenceClass"], proof["weightStatus"]) != (
            "test",
            "testnet-live",
            "REVEALED",
        ):
            raise ValueError("public view requires a reconciled testnet weight row")
        snapshot.update(
            mode="testnet-live",
            projectNetuid=proof["netuid"],
            weightMode="finalized public row",
            settlementState="revealed on testnet",
            projectSettlement=proof,
        )
        snapshot["chain"] = {
            **chain,
            "blockNumber": proof["blockNumber"],
            "blockHash": proof["blockHash"],
            "ourFinalizedWeightRowsObserved": 1,
        }
    write(TARGET / "telemetry.json", snapshot)
    # A reviewer can double-click the package preview on a computer without an HTTP server.
    offline = {"data/telemetry.json": snapshot}
    for case in indexed:
        rel = "data/replays/" + case["caseId"] + ".json"
        offline[rel] = read(ROOT / "web" / rel)
    for pool in pools:
        rel = "data/pools/" + pool["raw"]
        offline[rel] = base64.b64encode((ROOT / "web" / rel).read_bytes()).decode(
            "ascii"
        )
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    html = html.replace(
        '<link rel="stylesheet" href="style.css">',
        "<style>" + (ROOT / "web/style.css").read_text(encoding="utf-8") + "</style>",
    )
    html = html.replace(
        '<script defer src="replay.js"></script><script defer src="app.js"></script>',
        "",
    )
    payload = json.dumps(offline, separators=(",", ":"), ensure_ascii=True).replace(
        "<", "\\u003c"
    )
    scripts = "<script>window.verifyOffline=" + payload + ";</script>"
    for js in ("replay.js", "app.js"):
        scripts += (
            "<script>" + (ROOT / "web" / js).read_text(encoding="utf-8") + "</script>"
        )
    (ROOT / "web/preview.html").write_text(
        html.replace("</body>", scripts + "</body>"), encoding="utf-8"
    )
    print(f"Published {len(indexed)} proof pairs and {len(rounds)} signed transcripts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live-proof", type=Path)
    build(parser.parse_args().live_proof)
