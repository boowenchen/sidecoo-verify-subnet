import copy
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import json

import pytest

from benchmarks.live_rounds import LookupTableMiner
from sidecoo_subnet.evm import live_selector as live
from sidecoo_subnet.evm.pool import discover_case
from sidecoo_subnet.evm.replay import EVIDENCE, load_replays, read_gzip
from sidecoo_subnet.incentive import recompute
from sidecoo_subnet.incentive import seal_round
from sidecoo_subnet.incentive.scoring import compute
from sidecoo_subnet.auth import Identity
from sidecoo_subnet.neurons.server import Node, cases


def test_lookup_table_miner_earns_exactly_zero_on_live_rounds():
    proof = json.loads((EVIDENCE.parent / "http/live-rounds.json").read_text())
    catalog = cases()
    lookup = object.__new__(LookupTableMiner)
    lookup.catalog = catalog
    # The exact 78-case control keeps all 50 receipts and all three historical
    # pools, then takes the first 25 synthetic case IDs in lexical order.
    archived = {k: v for k, v in catalog.items() if v["kind"] in {"real-evm", "pool-evm"}}
    synthetic = sorted(k for k, v in catalog.items() if v["kind"] == "synthetic-window")
    lookup78 = object.__new__(LookupTableMiner)
    lookup78.catalog = {**archived, **{k: catalog[k] for k in synthetic[:25]}}
    assert len(lookup78.catalog) == 78
    assert lookup.mine(catalog["8453-001"])["facts"]
    assert lookup78.mine(catalog["8453-001"]) == lookup.mine(catalog["8453-001"])
    rounds = proof["rounds"]
    assert len(set(r["caseId"] for r in rounds)) == len(rounds) >= 3
    assert {r["transcript"]["descriptor"]["chainId"] for r in rounds} == {56, 8453}
    for event in rounds:
        case = Node.case(None, event["caseId"])
        assert case["caseId"] not in catalog
        assert not any(c["blockHash"] == case["blockHash"] for c in catalog.values())
        assert lookup.mine(case) == {"status": "UNKNOWN", "facts": [], "rpcCalls": 0}
        transcript = event["transcript"]
        descriptor = transcript["descriptor"]
        reveal = next(e["packet"]["answer"] for e in transcript["events"] if e["kind"] == "reveal"
                      and e["reason"] == "accepted" and e["packet"]["hotkey"] == proof["roles"]["lookup"])
        answer78 = lookup78.mine(case)
        assert {k: answer78[k] for k in ("status", "facts")} == reveal == {"status": "UNKNOWN", "facts": []}
        assert descriptor["commitEndMs"] - descriptor["openedMs"] == 15000
        assert all(k not in descriptor for k in ("seed", "truth", "facts", "selection", "salt"))
        for ack in transcript["selection"]["seedWitnesses"].values():
            assert ack["receivedMs"] <= descriptor["openedMs"]
        receipt = recompute(transcript, trusted_validator=proof["roles"]["validator"])
        assert receipt == event["receipt"] and receipt["status"] == "SETTLED"
        score = receipt["scores"][proof["roles"]["lookup"]]
        assert score["reason"] == "miner-abstained" and score["QExact"] == score["credit"] == "0"
        assert format(score["Q"], ".2f") == "0.00" and Fraction(receipt["allocated"]) > 0
        # Even a table miner that guesses an archived answer and copies the new anchor earns zero.
        stale = lookup.mine(catalog["8453-001"])["facts"][0]
        owner = proof["roles"]["lookup"]
        wrong_answer = {"status": "VERIFIED", "facts": [{**stale, "chainId": case["chainId"], "blockHash": case["blockHash"]}]}
        wrong = compute(descriptor, {owner: (wrong_answer, descriptor["openedMs"])}, {}, transcript["truth"],
                        transcript["selection"], set())
        assert wrong["scores"][owner]["QExact"] == wrong["credits"][owner] == "0"
        for phase in ("beforeChallenge", "afterReveal"):
            assert live.replay_witnesses(case, event["validatorRPC"][phase]) == transcript["truth"]
        for role in ("state", "flow", "receipt"):
            meter = event["delivery"]["commit"][proof["roles"][role]]
            assert 0 < meter["networkRPC"] == meter["rpcCalls"] == meter["billedUnits"] <= meter["budget"]
        tampered = copy.deepcopy(transcript["selection"])
        tampered["draw"]["inspected"][-1]["height"] += 1
        with pytest.raises(ValueError):
            live.verify_selection(tampered)


def test_dynamic_transfer_meter_and_upstream_failure(monkeypatch):
    original = load_replays()[0]
    chain = original["chainId"]
    bundle = read_gzip(EVIDENCE / f"chain-{chain}.json.gz")
    source = next(iter(bundle["sources"].values()))
    raw_receipt = source["receipts"][original["txHash"]]["result"]
    height = original["blockNumber"]
    cid = (f"live-tx-{chain}-{height}-{original['blockHash'][2:]}-"
           f"{int(raw_receipt['transactionIndex'], 16)}-{original['logIndex']}-{original['asset'][2:]}")
    case = Node.case(None, cid)
    calls = []

    def read(url, method, params):
        calls.append((method, params))
        if method == "eth_chainId":
            return source["chainId"]
        if method == "eth_getBlockByNumber":
            return source["finalized"] if params[0] == "finalized" else source["headers"][str(height)]
        assert method == "eth_getTransactionReceipt" and params == [original["txHash"]]
        return {"result": raw_receipt}

    monkeypatch.setattr(live, "request_rpc", read)
    result = discover_case("ReceiptReplayMiner", case, budget=4)
    assert result["status"] == "VERIFIED" and result["facts"][0]["factType"] == "erc20.transfer"
    assert result["networkRPC"] == result["billedUnits"] == len(calls) == 4
    calls.clear()
    result = discover_case("ReceiptReplayMiner", case, budget=1)
    assert result["status"] == "UNKNOWN" and result["billedUnits"] == len(calls) == 1
    monkeypatch.setattr(live, "request_rpc", lambda *_: {"error": {"code": 429}})
    result = discover_case("ReceiptReplayMiner", case)
    assert result["status"] == "UNKNOWN" and not result["facts"] and not result["penalize"]
    assert result["networkRPC"] == result["billedUnits"] == 1 and result["calls"][0]["status"] == "429"
    assert live.paired_truth(case)[0]["status"] == "UNKNOWN"


@pytest.mark.parametrize("case_id", ["live-tx-8453-example", "live-pool-1-99-example", "live-tx-../../"])
def test_invalid_dynamic_scope_fails_locally(case_id):
    with pytest.raises(ValueError):
        Node.case(None, case_id)


def test_retried_challenge_bills_only_one_mining_pass(tmp_path, monkeypatch):
    from sidecoo_subnet.neurons.server import clock_ms

    validator, miner = Identity.generate(), Identity.generate()
    config = {"validator": validator.hotkey, "miners": {miner.hotkey: 1}, "autoReveal": False}
    node = Node("receipt", miner, config, tmp_path)
    block = "ab" * 32
    case = node.case(f"live-pool-56-100-{block}-1-1-{'cd' * 20}")
    now = clock_ms()
    desc = seal_round(validator, chain_id=56, round_id="retry", block_hash=case["blockHash"],
                      admission=config["miners"], opened_ms=now, commit_end_ms=now+15000,
                      reveal_end_ms=now+45000, salt="11"*32, selection={}, live_case_id=case["caseId"])
    attempts = []

    def mine(scope):
        attempts.append(scope["caseId"])
        return {"status": "UNKNOWN", "facts": [], "calls": [], "networkRPC": 1,
                "billedUnits": 1, "budget": 6, "rpcCalls": 1}

    monkeypatch.setattr(node, "mine", mine)
    monkeypatch.setattr(node, "submit", lambda *_: {"reason": "accepted"})
    with ThreadPoolExecutor(3) as workers:
        replies = list(workers.map(lambda _: node.commit(validator.hotkey, {"descriptor": desc, "caseId": case["caseId"]}), range(3)))
    assert attempts == [case["caseId"]] and all(r["billedUnits"] == 1 for r in replies)


def test_same_finalized_head_does_not_reissue_a_published_case(monkeypatch):
    seed, chain = "23"*32, 56
    monkeypatch.setattr(live.Reader, "get", lambda self, method, params: (
        {"number": "0x100", "hash": "0x" + "ab"*32} if method == "eth_getBlockByNumber" else []))
    monkeypatch.setattr(live, "candidate_ids", lambda chain, height, receipts, kind: [
        f"live-pool-{chain}-{height}-{'ab'*32}-0-0-{'cd'*20}"])
    first, _ = live.select_case(seed, chain_id=chain)
    second, draw = live.select_case(seed, chain_id=chain, prior_round=lambda case_id:
                                    "prior" if case_id == first["caseId"] else None)
    assert second["caseId"] != first["caseId"] and second["blockNumber"] != first["blockNumber"]
    assert draw["inspected"][0]["previouslyIssued"] == {first["caseId"]: "prior"}
    live.verify_selection({"seed": seed, "chainPolicy": chain, "draw": draw, "caseId": second["caseId"]})
