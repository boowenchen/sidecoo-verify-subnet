"""CPU miners for bounded, auditable pool windows and finalized transfer receipts."""
from __future__ import annotations

from functools import lru_cache

from sidecoo_subnet.evm.fixture import GET_RESERVES, SWAP, SYNC, TRANSFER, MeteredRPC, SourceUnavailable, topic_address, words
from sidecoo_subnet.evm.live import check_live
from sidecoo_subnet.evm.replay import ROOT, digest, read_gzip, replay_case


def fact_key(fact):
    return tuple(fact[k] for k in ("chainId", "blockHash", "txHash", "logIndex", "factType"))


def anchor(case, log, name):
    if log["removed"] or log["blockHash"] != case["blockHash"] or int(log["blockNumber"], 16) != case["blockNumber"]:
        raise SourceUnavailable("log anchor mismatch")
    return {"chainId":case["chainId"],"blockHash":log["blockHash"],"txHash":log["transactionHash"],
            "logIndex":int(log["logIndex"], 16),"factType":name}


def log_query(case, address, topics):
    return {"blockHash":case["blockHash"], "address":address, "topics":topics}


def flow_fact(case, watch, outgoing, incoming):
    def total(rows):
        return sum(words(row["data"])[0] for row in rows)
    gross_out, gross_in = total(outgoing), total(incoming)
    net = gross_out - gross_in
    if net < int(watch["threshold"]):
        return []
    last = max(outgoing, key=lambda x: int(x["logIndex"], 16))
    return [{**anchor(case, last, "pool.net_outflow"),"pool":watch["pool"],"asset":watch["asset"],
             "amountRaw":str(net),"grossOutRaw":str(gross_out),"grossInRaw":str(gross_in)}]


def swaps(case, watch, logs):
    facts = []
    for row in logs:
        if (row["transactionHash"] != watch["txHash"] or row["address"] != watch["pool"]
                or len(row["topics"]) != 3 or row["topics"][0] != SWAP):
            continue
        in0, in1, out0, out1 = words(row["data"])
        if in0 == out1 == 0 and in1 > 0 and out0 >= int(watch["threshold"]):
            facts.append({**anchor(case, row, "pool.swap_output"),"pool":watch["pool"],
                          "amountRaw":str(out0),"input1Raw":str(in1)})
    return facts


class ContractStateMiner:
    default_budget = 3
    provider = "A"

    @staticmethod
    def search(case, call, budget):
        result = []
        for watch in case["watches"][:budget // 3]:
            pool = watch["pool"]
            method = {"to":pool,"data":GET_RESERVES}
            before = words(call("eth_call", method, {"blockHash":case["parentHash"],"requireCanonical":True}))[0]
            current = words(call("eth_call", method, {"blockHash":case["blockHash"],"requireCanonical":True}))
            if case.get("tapeVersion") == 2:
                events = call("eth_getLogs", log_query(case, pool, []))
                result.extend(swaps(case, watch, events))
                logs = [event for event in events if event["topics"] == [SYNC]]
            else:
                logs = call("eth_getLogs", log_query(case, pool, [SYNC]))
            if before - current[0] < int(watch["threshold"]):
                continue
            if not logs:
                raise SourceUnavailable("reserve movement has no Sync witness")
            last = max(logs, key=lambda x: int(x["logIndex"], 16))
            if words(last["data"]) != current[:2]:
                raise SourceUnavailable("Sync disagrees with pinned reserve state")
            result.append({**anchor(case, last, "pool.reserve_decrease"),"pool":pool,
                           "reserveBeforeRaw":str(before),"reserveAfterRaw":str(current[0])})
        return result


class PoolFlowMiner:
    default_budget = 2
    provider = "B"

    @staticmethod
    def search(case, call, budget):
        result = []
        for watch in case["watches"][:budget // 2]:
            address = topic_address(watch["pool"])
            out = call("eth_getLogs", log_query(case, watch["asset"], [TRANSFER, address]))
            inc = call("eth_getLogs", log_query(case, watch["asset"], [TRANSFER, None, address]))
            result.extend(flow_fact(case, watch, out, inc))
        return result


class ReceiptReplayMiner:
    default_budget = 1
    provider = "B"

    @staticmethod
    def search(case, call, budget):
        result = []
        for tx in case["transactions"][:budget]:
            receipt = call("eth_getTransactionReceipt", tx)
            if receipt["blockHash"] != case["blockHash"] or receipt["transactionHash"] != tx:
                raise SourceUnavailable("wrong receipt scope")
            if int(receipt["status"], 16) != 1:
                continue
            for watch in case["watches"]:
                result.extend(swaps(case, watch, receipt["logs"]))
        return result


class SingleScriptBaseline:
    """One indexed-log scanner decodes both wallet flow and swaps across the watchlist."""
    default_budget = 6
    provider = "A"

    @staticmethod
    def search(case, call, budget):
        result = []
        for watch in case["watches"][:budget // 2]:
            logs = call("eth_getLogs", log_query(case, watch["asset"], [TRANSFER]))
            party = topic_address(watch["pool"])
            out = [row for row in logs if len(row["topics"]) == 3 and row["topics"][1] == party]
            inc = [row for row in logs if len(row["topics"]) == 3 and row["topics"][2] == party]
            result.extend(flow_fact(case, watch, out, inc))
            events = call("eth_getLogs", log_query(case, watch["pool"], [SWAP]))
            result.extend(swaps(case, watch, events))
        return result


MINERS = {cls.__name__: cls for cls in (ContractStateMiner, PoolFlowMiner, ReceiptReplayMiner, SingleScriptBaseline)}
TRIO = ("ContractStateMiner", "PoolFlowMiner", "ReceiptReplayMiner")


def discover_case(strategy_name, case, *, budget=None, outage=None):
    cls = MINERS[strategy_name]
    if case["kind"] in ("real-evm","live-evm"):
        scope = {"kind":"single finalized ERC20 log","caseId":case["caseId"],"blockHash":case["blockHash"],
                 "txHash":case["txHash"],"logIndex":case["logIndex"]}
        if cls is ReceiptReplayMiner:
            if case["kind"] == "live-evm":
                outcome = check_live(case)
                outcome.pop("raw", None)
                return {**outcome, "scope":scope, "inputMode":"fresh paired public RPC"}
            outcome = replay_case(case)
            return {**outcome, "scope":scope,"rpcCalls":0,"calls":[],"inputMode":"two archived public receipts"}
        return {"status":"UNKNOWN", "reason":"capture covers one receipt, lacks the required full pool window",
                "facts":[],"scope":scope,"rpcCalls":0,"calls":[]}
    if case["kind"] != "synthetic-window":
        raise ValueError("unsupported challenge kind")
    budget = cls.default_budget if budget is None else budget
    rpc = MeteredRPC(case, budget, extra_outage=outage)
    scope = {"kind":strategy_name,"blockHash":case["blockHash"],"focusPool":case["pool"],
             "focusTx":case["txHash"],"budget":budget}
    try:
        facts = cls.search(case, lambda method, *params: rpc.call(cls.provider, method, *params), budget)
        status, reason = ("VERIFIED" if facts else "CLEAR"), "bounded strategy scope checked"
    except (SourceUnavailable, KeyError, IndexError, TypeError, ValueError) as exc:
        facts, status, reason = [], "UNKNOWN", str(exc)
    outcome = {"status":status,"facts":facts,"scope":scope,"reason":reason,"rpcCalls":len(rpc.calls),"calls":rpc.calls}
    if status == "CLEAR":
        proof = {"caseId":case["caseId"],"inputDigest":input_scope_digest(case),"scope":scope,"queries":rpc.calls,
                 "source":blind_source(case),"coverage":"named strategy only"}
        outcome.update(scopeProof=proof, scopeDigest=digest(proof))
    return outcome


def blind_source(case):
    path = "evidence/blind/v2" if case.get("tapeVersion") == 2 else "evidence/blind"
    return f"{path}/cases.json.gz (lookup by caseId)"


def input_scope_digest(case):
    return digest([case["chainId"],case["blockHash"],case["watches"][0],
                   case["observations"]["state"],case["observations"]["receipts"]])


def verify_clear_case(case):
    """Return a full negative only after all three bounded focus queries succeed."""
    if case["kind"] != "synthetic-window":
        return {"status":"UNKNOWN","scopeDigest":None,"facts":[],"reason":"requires complete bounded focus window"}
    parts = [discover_case(n, case) for n in TRIO]
    if any(p["status"] == "UNKNOWN" for p in parts):
        return {"status":"UNKNOWN","scopeDigest":None,"facts":[],"reason":"one or more source scopes unavailable"}
    facts = [f for part in parts for f in part["facts"] if f["pool"] == case["pool"]]
    if facts:
        return {"status":"VERIFIED","scopeDigest":None,"facts":facts}
    full = input_scope_digest(case)
    return {"status":"CLEAR","scopeDigest":full,"facts":[],"rpcCalls":sum(p["rpcCalls"] for p in parts),
            "scopeProof":{"coverage":"complete focus pool and announced swap transaction",
                          "caseId":case["caseId"],"chainId":case["chainId"],"blockHash":case["blockHash"],
                          "watch":case["watches"][0],"source":blind_source(case),
                          "inputDigest":full,"queries":[q for part in parts for q in part["calls"]]}}


def load_blind_cases():
    return read_gzip(ROOT / "evidence" / "blind" / "cases.json.gz")


@lru_cache(maxsize=1)
def _oracle():
    rows = read_gzip(ROOT / "evidence" / "blind" / "oracle-opening.json.gz")["labels"]
    return {row["caseId"]:row for row in rows}


def load_truth(case):
    if case["kind"] in ("real-evm","live-evm"):
        verdict = check_live(case) if case["kind"] == "live-evm" else replay_case(case)
        return {"status":verdict["status"],"facts":verdict["facts"],"complete":verdict["status"] == "VERIFIED",
                "scopeDigest":verdict["digest"]}
    label = _oracle()[case["caseId"]]
    if case["unavailable"]:
        return {"status":"UNKNOWN","facts":[],"complete":False,"scopeDigest":None}
    facts = [f for f in label["facts"] if f["pool"] == case["pool"]]
    if not facts:
        checked = verify_clear_case(case)
        if checked["status"] != "CLEAR" or checked["scopeDigest"] != label["scopeDigest"]:
            return {"status":"UNKNOWN","facts":[],"complete":False,"scopeDigest":None}
        return {"status":"VERIFIED","facts":[],"complete":True,"scopeDigest":label["scopeDigest"],
                "scopeProof":checked["scopeProof"], "scopeProofDigest":digest(checked["scopeProof"])}
    return {"status":"VERIFIED","facts":facts,"complete":True,"scopeDigest":label["scopeDigest"]}


def public_baseline(case):
    """Known legacy coverage: linked Stage 1 transfer, or a high-output swap on an announced transaction."""
    if case["kind"] in ("real-evm","live-evm"):
        if (case["chainId"],case["txHash"],case["logIndex"]) == (8453,"0xc71dc9312355fefe0ce8348139ac193634429d8896daa064f3dac8ee538eadc6",0):
            return replay_case(case)["facts"]
        return []
    watch = case["watches"][0]
    found = discover_case("ReceiptReplayMiner", case)
    return [f for f in found["facts"] if int(f["amountRaw"]) >= 2 * int(watch["threshold"])]

