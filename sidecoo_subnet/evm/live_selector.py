"""Seeded, finalized challenges. Only registry-owned endpoints receive RPC requests."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from urllib.error import HTTPError

from .fixture import GET_RESERVES, SWAP, SYNC, TRANSFER, words
from .live import CHAINS, request_rpc
from .replay import digest, hexbytes, normalized_log


VERSION = "seeded-finalized-v1"
LIVE_ID = re.compile(
    r"live-(pool|tx)-(56|8453)-([1-9][0-9]{0,12})-([0-9a-f]{64})-"
    r"(0|[1-9][0-9]{0,6})-(0|[1-9][0-9]{0,7})-([0-9a-f]{40})\Z"
)
# The default BNB dataseed prunes historical state during a 45-second round.
# BlockMachine and PublicNode both serve post-reveal historical eth_call.
PROVIDERS = {
    56: {"BlockMachine": "https://rpc-bnb.blockmachine.io", "PublicNode": CHAINS[56][2]["PublicNode"]},
    8453: CHAINS[8453][2],
}
LOOKBACK = 16
READ_ERRORS = (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError, HTTPException)


def parse_case(case_id):
    match = LIVE_ID.fullmatch(case_id)
    if not match:
        raise ValueError("invalid live case identifier")
    kind, chain, height, block, tx_index, log_index, address = match.groups()
    return {"caseId": case_id, "kind": "live-" + kind, "chainId": int(chain),
            "blockNumber": int(height), "blockHash": "0x" + block,
            "txIndex": int(tx_index), "logIndex": int(log_index),
            ("pool" if kind == "pool" else "asset"): "0x" + address}


def seed_commitment(round_id, seed, chain_policy):
    if not re.fullmatch(r"[0-9a-f]{64}", seed):
        raise ValueError("invalid selection seed")
    if chain_policy not in ("auto", 56, 8453):
        raise ValueError("invalid live chain policy")
    return digest([VERSION, round_id, chain_policy, seed])


class Reader:
    """One unit per attempted HTTP POST, including upstream errors. No paid keys."""
    def __init__(self, chain_id, provider, budget, *, record_results=False):
        self.provider = provider
        self.url = PROVIDERS[chain_id][provider]
        self.budget = budget
        self.calls = []
        self.record_results = record_results

    def get(self, method, params):
        if len(self.calls) >= self.budget:
            raise ValueError("RPC budget exhausted")
        entry = {"provider": self.provider, "method": method, "params": params, "status": "ERROR"}
        self.calls.append(entry)
        try:
            packet = request_rpc(self.url, method, params)
        except HTTPError as exc:
            entry["status"] = str(exc.code)
            raise
        if packet.get("error") or packet.get("result") is None:
            entry["status"] = str(packet.get("error", {}).get("code", "missing"))
            raise ValueError("provider returned an error or missing result")
        entry["status"] = "OK"
        if self.record_results:
            entry["result"] = packet["result"]
            if method == "eth_getBlockByNumber":
                fields = ("number", "hash") if params[0] == "finalized" else ("number", "hash", "transactions")
                entry["result"] = {k: packet["result"][k] for k in fields}
        return packet["result"]


def candidate_ids(chain, height, receipts, kind):
    ids = set()
    for receipt in receipts:
        if int(receipt["status"], 16) != 1:
            continue
        syncs = set()
        for raw in receipt["logs"]:
            row = normalized_log(raw)
            if row["removed"] or row["blockNumber"] != height:
                raise ValueError("selection receipt anchor mismatch")
            topics, data, address = row["topics"], row["data"], row["address"]
            if topics == [SYNC] and len(data) == 130:
                syncs.add(address)
            if len(topics) != 3:
                continue
            if kind == "pool":
                if topics[0] != SWAP or address not in syncs or len(data) != 258:
                    continue
            elif topics[0] != TRANSFER or address != CHAINS[chain][1] or len(data) != 66:
                continue
            ids.add(f"live-{kind}-{chain}-{height}-{row['blockHash'][2:]}-"
                    f"{row['txIndex']}-{row['logIndex']}-{address[2:]}")
    return sorted(ids)


def select_case(seed, *, chain_id=None, kind="pool", prior_round=None):
    """Walk a seeded permutation of the most recent mutually finalized heights."""
    chain = chain_id or (56, 8453)[int(digest([VERSION, seed, "chain"]), 16) % 2]
    providers = list(PROVIDERS[chain])
    readers = [Reader(chain, name, 1 + LOOKBACK) for name in providers]
    with ThreadPoolExecutor(2) as workers:
        heads = list(workers.map(lambda r: r.get("eth_getBlockByNumber", ["finalized", False]), readers))
    anchor = min(int(h["number"], 16) for h in heads)
    heights = sorted(range(anchor - LOOKBACK + 1, anchor + 1),
                     key=lambda n: digest([VERSION, seed, anchor, n]))
    inspected = []
    for height in heights:
        receipts = readers[0].get("eth_getBlockReceipts", [hex(height)])
        ids = candidate_ids(chain, height, receipts, kind)
        item = {"height": height, "candidates": ids}
        inspected.append(item)
        for chosen in sorted(ids, key=lambda i: digest([VERSION, seed, i])):
            owner = prior_round(chosen) if prior_round else None
            if owner is not None:
                item.setdefault("previouslyIssued", {})[chosen] = owner
                continue
            return parse_case(chosen), {
                "chainId": chain, "kind": kind, "heads": {
                    p: {"number": int(h["number"], 16), "hash": h["hash"]}
                    for p, h in zip(providers, heads)
                }, "inspected": inspected,
            }
    raise ValueError("no eligible event in the finalized selection window")


def verify_selection(selection):
    """Replay the published search order and choice after the opening."""
    seed, draw = selection["seed"], selection["draw"]
    policy = selection["chainPolicy"]
    expected = (56, 8453)[int(digest([VERSION, seed, "chain"]), 16) % 2] if policy == "auto" else policy
    if draw["chainId"] != expected:
        raise ValueError("unexpected chain for seeded draw")
    heads = draw["heads"]
    if set(heads) != set(PROVIDERS[draw["chainId"]]):
        raise ValueError("missing finalized head")
    anchor = min(h["number"] for h in heads.values())
    heights = sorted(range(anchor - LOOKBACK + 1, anchor + 1),
                     key=lambda n: digest([VERSION, seed, anchor, n]))
    inspected = draw["inspected"]
    if not inspected or [x["height"] for x in inspected] != heights[:len(inspected)]:
        raise ValueError("unexpected selection order")
    def available(item):
        seen = item.get("previouslyIssued", {})
        if not set(seen) <= set(item["candidates"]) or any(not isinstance(v, str) or not v for v in seen.values()):
            raise ValueError("invalid previous-round reference")
        return [case_id for case_id in item["candidates"] if case_id not in seen]

    if any(available(x) for x in inspected[:-1]):
        raise ValueError("earlier eligible event skipped")
    chosen = min(available(inspected[-1]), key=lambda i: digest([VERSION, seed, i]))
    case = parse_case(chosen)
    if (chosen != selection["caseId"] or case["blockNumber"] != inspected[-1]["height"]
            or case["chainId"] != draw["chainId"] or case["kind"] != "live-" + draw["kind"]):
        raise ValueError("live case differs from seed opening")


def observe(case, reader, *, whole_block=False):
    """A single selected event. A V2 pool must emit Sync and expose pinned reserves."""
    chain, height, block = case["chainId"], case["blockNumber"], case["blockHash"]
    if int(reader.get("eth_chainId", []), 16) != chain:
        raise ValueError("wrong chain")
    final = reader.get("eth_getBlockByNumber", ["finalized", False])
    if int(final["number"], 16) < height or (int(final["number"], 16) == height and final["hash"] != block):
        raise ValueError("unfinalized block or fork")
    header = reader.get("eth_getBlockByNumber", [hex(height), False])
    if header["hash"] != block or int(header["number"], 16) != height:
        raise ValueError("wrong canonical header")
    index = case["txIndex"]
    tx = hexbytes(header["transactions"][index], 32)
    if whole_block:
        receipts = reader.get("eth_getBlockReceipts", [hex(height)])
        receipt = next((r for r in receipts if r["transactionHash"] == tx), None)
    else:
        receipt = reader.get("eth_getTransactionReceipt", [tx])
    if (not receipt or receipt["blockHash"] != block or int(receipt["blockNumber"], 16) != height
            or receipt["transactionHash"] != tx or int(receipt["transactionIndex"], 16) != index
            or int(receipt["status"], 16) != 1):
        raise ValueError("invalid canonical receipt")
    logs = [normalized_log(row) for row in receipt["logs"]]
    if any(row["removed"] or row["blockHash"] != block or row["blockNumber"] != height
           or row["txHash"] != tx or row["txIndex"] != index for row in logs):
        raise ValueError("inconsistent receipt logs")
    indices = [row["logIndex"] for row in logs]
    if not indices or indices != list(range(indices[0], indices[0] + len(indices))):
        raise ValueError("incomplete receipt")
    row = next((r for r in logs if r["logIndex"] == case["logIndex"]), None)
    if not row or len(row["topics"]) != 3 or any(t[2:26] != "0"*24 for t in row["topics"][1:]):
        raise ValueError("selected event missing or malformed")
    fact = {"chainId": chain, "blockHash": block, "txHash": tx, "logIndex": row["logIndex"]}
    if case["kind"] == "live-tx":
        if row["topics"][0] != TRANSFER or row["address"] != case["asset"] or len(row["data"]) != 66:
            raise ValueError("selected transfer mismatch")
        fact.update({"factType": "erc20.transfer", "asset": row["address"],
                     "from": "0x" + row["topics"][1][-40:], "to": "0x" + row["topics"][2][-40:],
                     "amountRaw": str(int(row["data"], 16))})
    else:
        pool = case["pool"]
        if (row["topics"][0] != SWAP or row["address"] != pool or len(row["data"]) != 258
                or not any(r["address"] == pool and r["topics"] == [SYNC] and len(r["data"]) == 130
                           and r["logIndex"] < row["logIndex"] for r in logs)):
            raise ValueError("selected V2 swap or reserve witness missing")
        state = reader.get("eth_call", [{"to": pool, "data": GET_RESERVES}, hex(height)])
        reserves = words(state)
        fence = reader.get("eth_getBlockByNumber", [hex(height), False])
        if len(reserves) != 3 or fence["hash"] != block:
            raise ValueError("pool interface or canonical state mismatch")
        fact.update(factType="pool.v2_swap", pool=pool,
                    amountsRaw=list(map(str, words(row["data"]))), finalReservesRaw=list(map(str, reserves[:2])))
    return fact, digest([tx, logs])


def discover(strategy, case, *, budget=None):
    providers = list(PROVIDERS[case["chainId"]])
    provider = providers[1 if strategy == "PoolFlowMiner" else 0]
    limit = 6 if case["kind"] == "live-pool" else 4
    reader = Reader(case["chainId"], provider, limit if budget is None else min(budget, limit))
    try:
        fact, _ = observe(case, reader, whole_block=strategy == "PoolFlowMiner")
        result = {"status": "VERIFIED", "facts": [fact]}
    except READ_ERRORS as exc:
        result = {"status": "UNKNOWN", "facts": [], "reason": type(exc).__name__, "penalize": False}
    return {**result, "calls": reader.calls, "rpcCalls": len(reader.calls),
            "networkRPC": len(reader.calls), "billedUnits": len(reader.calls),
            "budget": reader.budget, "inputMode": "public finalized RPC"}


def paired_truth(case):
    readers = [Reader(case["chainId"], provider, 6, record_results=True) for provider in PROVIDERS[case["chainId"]]]
    try:
        with ThreadPoolExecutor(2) as workers:
            views = list(workers.map(lambda r: observe(case, r), readers))
        if len(views) != 2 or views[0] != views[1]:
            raise ValueError("two independent sources disagree")
        fact, scope_digest = views[0]
        truth = {"status": "VERIFIED", "facts": [fact], "complete": True, "scopeDigest": scope_digest}
    except READ_ERRORS as exc:
        truth = {"status": "UNKNOWN", "facts": [], "complete": False, "reason": type(exc).__name__}
    return truth, {r.provider: r.calls for r in readers}


def replay_witnesses(case, records):
    if set(records) != set(PROVIDERS[case["chainId"]]):
        raise ValueError("expected two operator witnesses")

    class Tape:
        def __init__(self, name):
            self.name = name
            self.calls = iter(records[name])

        def get(self, method, params):
            row = next(self.calls, None)
            if not row or (row["provider"], row["method"], row["params"], row["status"]) != (self.name, method, params, "OK"):
                raise ValueError("missing or unexpected witness call")
            return row["result"]

    facts = []
    for name in records:
        tape = Tape(name)
        facts.append(observe(case, tape))
        if next(tape.calls, None) is not None:
            raise ValueError("unexpected witness tail")
    if facts[0] != facts[1]:
        raise ValueError("witness pair disagrees")
    return {"status": "VERIFIED", "facts": [facts[0][0]], "complete": True, "scopeDigest": facts[0][1]}
