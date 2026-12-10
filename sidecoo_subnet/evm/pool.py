"""Runtime discovery for real pool windows and the immutable Stage 2 benchmark tape."""
from __future__ import annotations

import json

from sidecoo_subnet.neurons import strategies as frozen
from .fixture import GET_RESERVES, SWAP, SYNC, TRANSFER, MeteredRPC, SourceUnavailable, topic_address, words
from .replay import EVIDENCE, canonical, digest, normalized_log, read_gzip


def load_pool_cases():
    return json.loads((EVIDENCE / "pool-cases.json").read_text(encoding="utf-8"))


def pool_specs():
    return json.loads((EVIDENCE / "pool-selection.json").read_text(encoding="utf-8"))["cases"]


def archive_name(spec):
    return spec.get("rawFile",f"pool-{int(spec['chainId'])}.json.gz")


def _view(bundle, source, oracle=True):
    spec, records = bundle["spec"], source["records"]
    def value(k):
        return records[k]["response"]["result"]
    chain, height = spec["chainId"],int(spec["height"],16)
    block, parent = value("block"),value("parent")
    if (int(value("chainId"),16) != chain or int(value("finalized")["number"],16) < height
            or int(block["number"],16) != height or int(parent["number"],16) != height - 1
            or block["parentHash"] != parent["hash"] or value("blockAfter")["hash"] != block["hash"]
            or value("parentAfter")["hash"] != parent["hash"]):
        raise ValueError("canonical parent/finalized block disagreement")
    pool, first, second = spec["pool"],spec["token0"],spec["token1"]
    expect = {"token0":first,"token1":second,"factory":spec["factory"],"registered":pool}
    for key, address in expect.items():
        if value(key).lower() != "0x"+address[2:].rjust(64,"0"):
            raise ValueError("factory registration or token identity mismatch")
    balance_data = "0x70a08231" + pool[2:].rjust(64,"0")
    pair_data = "0xe6a43905" + first[2:].rjust(64,"0") + second[2:].rjust(64,"0")
    reads = {"stateNow":(pool,GET_RESERVES),"stateBefore":(pool,GET_RESERVES),
             "balanceNow":(first,balance_data),"balanceBefore":(first,balance_data),"token0":(pool,"0x0dfe1681"),
             "token1":(pool,"0xd21220a7"),"factory":(pool,"0xc45a0155"),"registered":(spec["factory"],pair_data),
             "decimals":(first,"0x313ce567")}
    for key,(contract,selector) in reads.items():
        pin = parent if key.endswith("Before") else block
        call, tag = records[key]["params"]
        if (records[key]["method"] != "eth_call" or call != {"to":contract,"data":selector} or
                tag not in (pin["number"], {"blockHash":pin["hash"],"requireCanonical":True})):
            raise ValueError("unanchored state read")
    txs = [tx.lower() for tx in block["transactions"]]
    if len(txs) != len(set(txs)) or spec["txHash"] not in txs:
        raise ValueError("nominated transaction outside block")
    raw = value("receipts") if "receipts" in records else [value("receipt:"+tx) for tx in txs]
    if len(raw) != len(txs):
        raise ValueError("incomplete block receipts")
    raw = sorted(raw, key=lambda r:int(r["transactionIndex"],16))
    logs, receipts, receipt_ids = [], {}, []
    for index,(tx,r) in enumerate(zip(txs,raw)):
        if (r["transactionHash"].lower() != tx or r["blockHash"].lower() != block["hash"].lower()
                or int(r["blockNumber"],16) != height or int(r["transactionIndex"],16) != index):
            raise ValueError("receipt does not match a canonical block member")
        status = int(r["status"],16)
        if status not in [0,1] or status == 0 and r["logs"]:
            raise ValueError("inconsistent receipt status")
        tx_logs = []
        for l in r["logs"]:
            norm = normalized_log(l)
            if (norm["removed"] or norm["logIndex"] != len(logs) or norm["txHash"] != tx or norm["txIndex"] != index
                    or norm["blockNumber"] != height or norm["blockHash"] != block["hash"]):
                raise ValueError("incomplete or divergent block logs")
            item = {"address":norm["address"],"topics":norm["topics"],"data":norm["data"],"blockHash":norm["blockHash"],
                    "blockNumber":hex(height),"transactionHash":tx,"transactionIndex":hex(index),
                    "logIndex":hex(norm["logIndex"]),"removed":False}
            logs.append(item)
            tx_logs.append(item)
        receipt_ids.append([tx,status,tx_logs])
        receipts[tx] = {"transactionHash":tx,"status":hex(status),"blockHash":block["hash"],"logs":tx_logs}
    watch = {"pool":pool,"asset":first,"threshold":"1","txHash":spec["txHash"]}
    meta = {"kind":"pool-evm","chainId":chain,"caseId":f"pool-{chain}-{height}","blockHash":block["hash"],
            "parentHash":parent["hash"],"blockNumber":height,"txHash":spec["txHash"],"pool":pool,"asset":first,
            "otherAsset":second,"assetSymbol":spec["symbol"],"otherSymbol":spec["otherSymbol"],
            "token0Decimals":int(value("decimals"),16),"factory":spec["factory"],"threshold":"1"}
    tape = {**meta,"watches":[watch],"transactions":[spec["txHash"]],"unavailable":False,
            "observations":{"receipts":receipts,"logs":logs,"state":{pool:{"parent":value("stateBefore"),"current":value("stateNow")}}}}
    before, after = words(value("stateBefore")),words(value("stateNow"))
    balance_before, balance_after = int(value("balanceBefore"),16),int(value("balanceNow"),16)
    audit = {"completeBlockTransactions":len(txs),"completeBlockLogs":len(logs),"parentReserves":[str(x) for x in before[:2]],
             "finalReserves":[str(x) for x in after[:2]],"token0BalanceBefore":str(balance_before),
             "token0BalanceAfter":str(balance_after),"fullReceiptDigest":digest(receipt_ids)}
    if not oracle:
        return meta,tape,[],audit
    facts = []
    def at(row,kind):
        return {"chainId":chain,"blockHash":block["hash"],"txHash":row["transactionHash"],
                "logIndex":int(row["logIndex"],16),"factType":kind,"pool":pool}
    syncs, outgoing, gross_out, gross_in = [],[],0,0
    for item in logs:
        topics = item["topics"]
        if item["address"] == pool and topics == [SYNC]:
            syncs.append(item)
        if item["address"] == pool and len(topics) == 3 and topics[0] == SWAP and item["transactionHash"] == spec["txHash"]:
            in0, in1, out0, out1 = words(item["data"])
            if in1 and out0 and in0 == out1 == 0:
                facts.append({**at(item,"pool.swap_output"),"amountRaw":str(out0),"input1Raw":str(in1)})
        if item["address"] == first and len(topics) == 3 and topics[0] == TRANSFER:
            quantity = words(item["data"])[0]
            if topics[1] == topic_address(pool):
                gross_out += quantity
                outgoing.append(item)
            if topics[2] == topic_address(pool):
                gross_in += quantity
    if not syncs or words(syncs[-1]["data"]) != after[:2]:
        raise ValueError("last Sync and finalized getReserves disagree")
    if gross_out - gross_in != balance_before - balance_after:
        raise ValueError("complete transfer sum and historical balanceOf disagree")
    if before[0] > after[0]:
        facts.append({**at(syncs[-1],"pool.reserve_decrease"),"reserveBeforeRaw":str(before[0]),"reserveAfterRaw":str(after[0])})
    if balance_before > balance_after:
        facts.append({**at(outgoing[-1],"pool.net_outflow"),"asset":first,"amountRaw":str(balance_before-balance_after),
                      "grossOutRaw":str(gross_out),"grossInRaw":str(gross_in)})
    audit.update(grossInRaw=str(gross_in),grossOutRaw=str(gross_out))
    return meta,tape,sorted(facts,key=frozen.fact_key),audit


def paired_views(bundle, oracle=True):
    providers = bundle["sources"]
    if len(providers) != 2 or len({v["endpoint"] for v in providers.values()}) != 2:
        raise ValueError("independent RPC pair required")
    pair = [_view(bundle,s,oracle=oracle) for s in providers.values()]
    first,second = pair
    if first[0] != second[0] or first[2] != second[2] or first[3] != second[3]:
        raise ValueError("provider evidence disagreement")
    return pair


def _paired(case, oracle=True):
    spec = next((s for s in pool_specs() if s["chainId"] == case["chainId"] and int(s["height"],16) == case["blockNumber"]),None)
    if spec is None:
        raise ValueError("unknown pool capture")
    bundle = read_gzip(EVIDENCE / archive_name(spec))
    views = paired_views(bundle,oracle=oracle)
    if any(case.get(k) != v for k,v in views[0][0].items()):
        raise ValueError("case differs from verified pool manifest")
    return bundle,views


def discover_case(strategy_name, case, *, budget=None, outage=None):
    if case["kind"] in ("live-pool", "live-tx"):
        from .live_selector import discover
        return discover(strategy_name, case, budget=budget)
    if case["kind"] != "pool-evm":
        return frozen.discover_case(strategy_name,case,budget=budget,outage=outage)
    scope = {"caseId":case["caseId"],"blockHash":case["blockHash"],"kind":strategy_name}
    calls = []
    try:
        bundle, pair = _paired(case,oracle=False)
        miner = frozen.MINERS[strategy_name]
        legs = []
        limit = miner.default_budget if budget is None else budget
        for provider,(_,tape,_,_) in zip(bundle["sources"],pair):
            rpc = MeteredRPC(tape,limit,extra_outage=outage)
            try:
                leg = miner.search(tape, lambda m,*p: rpc.call(provider,m,*p),limit)
            finally:
                calls.extend(rpc.calls)
            legs.append(sorted(leg,key=frozen.fact_key))
        if legs[0] != legs[1]:
            raise ValueError("two independent miner replays disagree")
        return {"status":"VERIFIED" if legs[0] else "CLEAR","facts":legs[0],"scope":scope,"rpcCalls":len(calls),
                "calls":calls,"inputMode":"paired historical EVM pool witnesses","networkRPC":0,"scopeDigest":digest(scope)}
    except (SourceUnavailable,ValueError,KeyError,TypeError,IndexError,AttributeError,OSError) as exc:
        return {"status":"UNKNOWN","facts":[],"scope":scope,"reason":str(exc),"rpcCalls":len(calls),"calls":calls,"penalize":False}


def load_truth(case):
    if case["kind"] in ("live-pool", "live-tx"):
        from .live_selector import paired_truth
        return paired_truth(case)[0]
    if case["kind"] != "pool-evm":
        return frozen.load_truth(case)
    try:
        _,views = _paired(case)
        meta,_,facts,audit = views[0]
        return {"status":"VERIFIED","facts":facts,"complete":True,"scopeDigest":digest([meta,audit]),"audit":audit}
    except (ValueError,KeyError,TypeError,IndexError,AttributeError,OSError) as exc:
        return {"status":"UNKNOWN","reason":str(exc),"facts":[],"complete":False,"scopeDigest":None,"penalize":False}


def verify_clear_case(case):
    if case["kind"] == "synthetic-window":
        parts = [frozen.discover_case(name,case) for name in frozen.TRIO]
        count = sum(p["rpcCalls"] for p in parts)
        if any(p["status"] == "UNKNOWN" for p in parts):
            return {"status":"UNKNOWN","facts":[],"scopeDigest":None,"rpcCalls":count}
        facts = [f for p in parts for f in p["facts"] if f.get("pool") == case["pool"]]
        if facts:
            return {"status":"VERIFIED","facts":facts,"scopeDigest":None,"rpcCalls":count}
        full = frozen.input_scope_digest(case)
        return {"status":"CLEAR","facts":[],"scopeDigest":full,"rpcCalls":count,
                "scopeProof":{"coverage":"complete focus pool and announced swap transaction","caseId":case["caseId"],
                             "chainId":case["chainId"],"blockHash":case["blockHash"],"watch":case["watches"][0],
                             "source":"evidence/blind/cases.json.gz (lookup by caseId)","inputDigest":full,
                             "queries":[q for p in parts for q in p["calls"]]}}
    if case["kind"] == "pool-evm":
        truth = load_truth(case)
        return {**truth,"rpcCalls":0,"inputMode":"archived dual full-block view"}
    return {**frozen.verify_clear_case(case),"rpcCalls":0}


def public_baseline(case):
    if case["kind"] in ("live-pool", "live-tx"):
        return []
    if case["kind"] == "pool-evm":
        # A single announced Swap is public before the round. State and net
        # movement require a full-block and parent-state comparison.
        return discover_case("ReceiptReplayMiner",case)["facts"]
    return frozen.public_baseline(case)

