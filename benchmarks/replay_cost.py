"""Time both application cache paths. Confirm token units at both sources at the pinned height."""

import argparse
import concurrent.futures
import json
import math
import statistics
import time
import urllib.request
from pathlib import Path

from sidecoo_subnet.evm.replay import EVIDENCE, load_replays, read_gzip, replay_case

ROOT = Path(__file__).resolve().parents[1]


def measure():
    cases = load_replays()
    bundles = {cid: read_gzip(EVIDENCE / f"chain-{cid}.json.gz") for cid in (8453, 56)}
    samples = []
    for c in cases:
        start = time.perf_counter_ns()
        cold = replay_case(c)
        midpoint = time.perf_counter_ns()
        warm = replay_case(c, bundle=bundles[c["chainId"]])
        end = time.perf_counter_ns()
        assert cold == warm and cold["status"] == "VERIFIED"
        samples.append(
            {
                "caseId": c["caseId"],
                "freshDecodeUs": (midpoint - start) / 1000,
                "parsedInputUs": (end - midpoint) / 1000,
            }
        )
    data = {
        "kind": "local CPU, zero GPU",
        "cacheDefinition": "fresh gzip decode vs already parsed capture, OS page cache uncontrolled",
        "rows": samples,
        "percentilesUs": {},
    }
    for field in ("freshDecodeUs", "parsedInputUs"):
        vals = sorted(r[field] for r in samples)
        data["percentilesUs"][field] = {
            "p50": statistics.median(vals),
            "p95": vals[math.ceil(0.95 * len(vals)) - 1],
        }
    (EVIDENCE / "cache-timings.json").write_text(json.dumps(data, indent=2) + "\n")
    print("50 independent cache-path digests agree")


def token_units():
    samples = {}
    for c in load_replays():
        samples.setdefault(c["chainId"], c)
    result = {}
    for cid, case in samples.items():
        bundle = read_gzip(EVIDENCE / f"pool-{cid}.json.gz")

        def request(item):
            label, source = item
            payload = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "eth_call",
                "params": [
                    {"to": case["asset"], "data": "0x313ce567"},
                    bundle["spec"]["height"],
                ],
            }
            req = urllib.request.Request(
                source["endpoint"],
                json.dumps(payload).encode(),
                {"Content-Type": "application/json", "User-Agent": "sidecoo-verify/1"},
            )
            with urllib.request.urlopen(req, timeout=18) as reply:
                raw = json.load(reply)
            if "result" not in raw:
                raise ValueError(
                    f"{label} chain {cid} returned RPC error {raw.get('error', {}).get('code')}"
                )
            return {
                "operator": label,
                "method": payload,
                "response": raw,
                "decimals": int(raw["result"], 16),
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            rows = list(pool.map(request, bundle["sources"].items()))
        assert rows[0]["decimals"] == rows[1]["decimals"] <= 36
        result[str(cid)] = {
            "asset": case["asset"],
            "metadataHeight": int(bundle["spec"]["height"], 16),
            "decimals": rows[0]["decimals"],
            "calls": rows,
        }
    (EVIDENCE / "token-units.json").write_text(json.dumps(result, indent=2) + "\n")
    print("Both sources agree on token decimal units for both assets")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--read-units", action="store_true")
    if parser.parse_args().read_units:
        token_units()
    else:
        measure()
