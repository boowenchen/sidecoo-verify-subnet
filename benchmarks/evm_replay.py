"""Collect two public EVM views and/or verify the frozen, portable capture."""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import gzip
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidecoo_subnet.evm.replay import EVIDENCE, TRANSFER, canonical, digest, load_replays, read_gzip, replay_case
from sidecoo_subnet.evm.live import CHAINS, check_live


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def rpc(url, method, params, attempts):
    for attempt in range(5):
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        request = urllib.request.Request(url, canonical(body), {"Content-Type": "application/json", "User-Agent": "sidecoo-verify/1"})
        started = utc()
        try:
            with urllib.request.urlopen(request, timeout=18) as response:
                result = json.load(response)
            if "result" in result and result["result"] is not None:
                attempts.append({"host": url, "method": method, "params": params, "startUtc": started, "endUtc": utc(), "status": "ok"})
                return result
            error = str(result.get("error", {}).get("code", "null"))
        except (OSError, ValueError) as exc:
            error = str(getattr(exc, "code", type(exc).__name__))
        attempts.append({"host": url, "method": method, "params": params, "startUtc": started, "endUtc": utc(), "status": error})
        time.sleep(min(3, .35 * 2**attempt))
    raise RuntimeError(f"{url} {method} exhausted read attempts ({error})")


def collect(chain_id):
    name, token, endpoints = CHAINS[chain_id]
    attempts, sources = [], {}
    for provider, url in endpoints.items():
        sources[provider] = {"endpoint": url, "chainId": rpc(url, "eth_chainId", [], attempts),
            "finalized": rpc(url, "eth_getBlockByNumber", ["finalized", False], attempts), "headers": {}, "receipts": {}}
        if int(sources[provider]["chainId"]["result"], 16) != chain_id:
            raise RuntimeError("provider returned another chain")
    anchor = min(int(s["finalized"]["result"]["number"], 16) for s in sources.values())
    low = anchor - 15
    selector = {"fromBlock": hex(low), "toBlock": hex(anchor), "address": token, "topics": [TRANSFER]}
    selection = rpc(endpoints["PublicNode"], "eth_getLogs", [selector], attempts)
    by_height = {}
    for log in sorted(selection["result"], key=lambda row: (int(row["transactionIndex"], 16), int(row["logIndex"], 16))):
        if len(log["topics"]) == 3 and len(log["data"]) == 66 and not log.get("removed"):
            grouped = by_height.setdefault(int(log["blockNumber"], 16), {})
            grouped.setdefault(log["transactionHash"].lower(), log)
    chosen = []
    candidates = {h: iter(rows.values()) for h, rows in by_height.items()}
    while candidates and len(chosen) < 25:
        for height in sorted(list(candidates), reverse=True):
            log = next(candidates[height], None)
            if log is None:
                del candidates[height]
            else:
                chosen.append(log)
            if len(chosen) == 25:
                break
    if len(chosen) != 25:
        raise RuntimeError(f"{name} selection yielded {len(chosen)} unique transactions")
    cases = []
    for i, log in enumerate(chosen, start=1):
        cases.append({"kind":"real-evm", "caseId": f"{chain_id}-{i:03d}", "chainId": chain_id, "chain": name,
                      "blockHash": log["blockHash"].lower(), "blockNumber": int(log["blockNumber"], 16),
                      "txHash": log["transactionHash"].lower(), "logIndex": int(log["logIndex"], 16),
                      "asset": token, "assetLabel": "USDC" if chain_id == 8453 else "Binance-Peg BSC-USD"})
    tasks = []
    for provider, url in endpoints.items():
        for height in range(min(c["blockNumber"] for c in cases), anchor + 1):
            tasks.append((provider, "headers", str(height), url, "eth_getBlockByNumber", [hex(height), False]))
        for case in cases:
            tasks.append((provider, "receipts", case["txHash"], url, "eth_getTransactionReceipt", [case["txHash"]]))
    def fetch(task):
        p, table, key, url, method, params = task
        return p, table, key, rpc(url, method, params, attempts)
    with cf.ThreadPoolExecutor(max_workers=3) as pool:
        for provider, table, key, result in pool.map(fetch, tasks):
            sources[provider][table][key] = result
    anchors = {s["headers"][str(anchor)]["result"]["hash"].lower() for s in sources.values()}
    if len(anchors) != 1:
        raise RuntimeError("finalized anchor disagreement")
    bundle = {"chainId": chain_id, "chain": name, "collectedUtc": utc(), "anchorNumber": anchor,
              "anchorHash": anchors.pop(), "sources": sources, "selection": {"provider": "PublicNode", "params": [selector],
              "response": selection}, "requestLog": sorted(attempts, key=lambda x: x["startUtc"])}
    for case in cases:
        if replay_case(case, bundle=bundle)["status"] != "VERIFIED":
            raise RuntimeError("selected case did not verify across operators")
    (EVIDENCE / f"chain-{chain_id}.json.gz").write_bytes(gzip.compress(canonical(bundle), mtime=0))
    return cases


def run():
    cases = load_replays()
    if len({c["txHash"] for c in cases}) != 50 or any(sum(c["chainId"] == n for c in cases) != 25 for n in CHAINS):
        raise ValueError("frozen sample must have 25 distinct transactions per chain")
    passes = []
    for order in [cases, list(reversed(cases))]:
        fresh = {n: read_gzip(EVIDENCE / f"chain-{n}.json.gz") for n in CHAINS}
        rows = {c["caseId"]: replay_case(c, bundle=fresh[c["chainId"]]) for c in order}
        if any(row["status"] != "VERIFIED" for row in rows.values()):
            raise ValueError("unverified paired receipt")
        passes.append(rows)
    if passes[0] != passes[1]:
        raise ValueError("clean replay mismatch")
    faults = []
    for chain_id in CHAINS:
        case = next(c for c in cases if c["chainId"] == chain_id)
        for fault in ["429", "fork", "missing-log"]:
            verdict = replay_case(case, fault)
            faults.append({"caseId":case["caseId"], "injected":fault, **verdict})
            if verdict["status"] != "UNKNOWN" or verdict["facts"] or verdict["penalize"]:
                raise ValueError("source fault caused an incorrect classification")
    first = passes[0]
    stats = {}
    for n in CHAINS:
        bundle = read_gzip(EVIDENCE / f"chain-{n}.json.gz")
        counts = {}
        for attempt in bundle["requestLog"]:
            counts[attempt["status"]] = counts.get(attempt["status"], 0) + 1
        stats[str(n)] = {"providers": list(bundle["sources"]), "anchorNumber": bundle["anchorNumber"],
                         "anchorHash": bundle["anchorHash"], "capturedUtc": bundle["collectedUtc"],
                         "uniqueBlocks": len({c["blockHash"] for c in cases if c["chainId"] == n}),
                         "cases": 25, "readAttempts": counts}
    result = {"evidenceClass":"public EVM mainnet reads", "caseCount":len(cases), "verified":len(first),
              "comparedPasses":2, "identical":passes[0] == passes[1], "passDigests":[digest(p) for p in passes],
              "chains":stats, "faults":faults, "rows":first}
    save(EVIDENCE / "replay-results.json", result)
    print(f"PASS: {len(first)}/50 real transactions, two independent providers per chain, two clean passes, {len(faults)} UNKNOWN fault probes.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", action="store_true", help="replace frozen captures with newly finalized data")
    parser.add_argument("--live-case", help="requery both public RPCs for a case id in the frozen manifest")
    args = parser.parse_args()
    if args.live_case:
        case = next(c for c in load_replays() if c["caseId"] == args.live_case)
        fresh = check_live(case)
        raw = fresh.pop("raw")
        (EVIDENCE / f"live-{case['caseId']}.json.gz").write_bytes(gzip.compress(canonical({"case":case,"raw":raw,"result":fresh}),mtime=0))
        print(f"{case['caseId']}: {fresh['status']}; {fresh['rpcCalls']} public reads")
        sys.exit(0 if fresh["status"] == "VERIFIED" else 1)
    if args.capture:
        with cf.ThreadPoolExecutor(max_workers=2) as pool:
            groups = list(pool.map(collect, CHAINS))
        save(EVIDENCE / "cases.json", [case for group in groups for case in group])
    run()

