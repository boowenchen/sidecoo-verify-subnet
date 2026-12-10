from __future__ import annotations

import json

import pytest

from sidecoo_subnet.evm.live import check_live
from sidecoo_subnet.evm.replay import EVIDENCE, ROOT, load_replays, read_gzip, replay_case, verify_source
from sidecoo_subnet.neurons.strategies import (
    TRIO, discover_case, input_scope_digest, load_blind_cases, load_truth, public_baseline, verify_clear_case,
)


@pytest.fixture(scope="module")
def real():
    return {c["chainId"]:c for c in load_replays()}


@pytest.fixture(scope="module")
def blind():
    return load_blind_cases()


def test_independent_providers_decode_same_complete_event(real):
    for chain, case in real.items():
        bundle = read_gzip(EVIDENCE / f"chain-{chain}.json.gz")
        assert len({p["endpoint"] for p in bundle["sources"].values()}) == 2
        left,right = [verify_source(case,bundle,p) for p in bundle["sources"]]
        assert left == right
        fact = left[0]
        assert fact["factType"] == "erc20.transfer"
        assert len(fact["from"]) == len(fact["to"]) == 42
        assert int(fact["amountRaw"]) >= 0


@pytest.mark.parametrize("fault",["429","fork","missing-log"])
@pytest.mark.parametrize("chain",[56,8453])
def test_source_fault_freezes_without_miner_penalty(real, chain, fault):
    outcome = replay_case(real[chain],fault)
    assert (outcome["status"],outcome["facts"],outcome["penalize"]) == ("UNKNOWN",[],False)


def test_provider_identity_and_full_log_payload_must_match(real):
    c = real[8453]
    b = read_gzip(EVIDENCE / "chain-8453.json.gz")
    s = list(b["sources"].values())[1]
    for log in s["receipts"][c["txHash"]]["result"]["logs"]:
        if int(log["logIndex"], 16) == c["logIndex"]:
            log["data"] = "0x" + "ff" * 32
            break
    assert replay_case(c,bundle=b)["status"] == "UNKNOWN"
    s["chainId"]["result"] = "0x38"
    assert replay_case(c,bundle=b)["status"] == "UNKNOWN"


def test_live_transport_uses_only_bounded_reads_and_defers_on_429(real):
    c = real[56]
    b = read_gzip(EVIDENCE / "chain-56.json.gz")
    archived = {p["endpoint"]:p for p in b["sources"].values()}
    def rpc(url, method, params):
        src = archived[url]
        if method == "eth_chainId":
            return src["chainId"]
        if method == "eth_getBlockByNumber":
            return src["finalized"] if params[0] == "finalized" else src["headers"][str(c["blockNumber"])]
        assert method == "eth_getTransactionReceipt" and params == [c["txHash"]]
        return src["receipts"][c["txHash"]]
    ok = check_live(c,rpc)
    assert ok["status"] == "VERIFIED" and ok["rpcCalls"] == 8
    assert ok["facts"] == replay_case(c)["facts"]
    def limited(url, method, params):
        if "publicnode" in url and method == "eth_getTransactionReceipt":
            return {"error":{"code":429}}
        return rpc(url,method,params)
    failed = check_live(c,limited)
    assert failed["status"] == "UNKNOWN" and failed["penalize"] is False


def test_scope_of_real_transfer_is_narrow(real):
    result = discover_case("ReceiptReplayMiner",real[8453])
    assert result["facts"] == load_truth(real[8453])["facts"]
    for name in ["PoolFlowMiner","ContractStateMiner"]:
        assert discover_case(name,real[8453])["status"] == "UNKNOWN"


def test_clean_case_requires_all_reproducible_scopes(blind):
    example = json.loads((ROOT / "evidence" / "blind" / "clean-negative.json").read_text(encoding="utf-8"))
    c = next(c for c in blind if c["caseId"] == example["scopeProof"]["caseId"])
    assert verify_clear_case(c) == example
    truth = load_truth(c)
    assert truth["scopeDigest"] == input_scope_digest(c) and truth["scopeProof"] == example["scopeProof"]
    assert len(example["scopeProof"]["queries"]) == 6
    for name in TRIO:
        scoped = discover_case(name,c)
        assert scoped["status"] == "CLEAR" and scoped["scopeDigest"] != truth["scopeDigest"]
    unavailable = {**c, "unavailable":True}
    assert verify_clear_case(unavailable)["status"] == "UNKNOWN"
    assert load_truth(unavailable)["complete"] is False


def test_miner_strategies_find_distinct_valid_evidence(blind):
    observed = set()
    for c in blind:
        if c["unavailable"]:
            continue
        truth = load_truth(c)
        for n in TRIO:
            for f in discover_case(n,c)["facts"]:
                assert f in truth["facts"]
                observed.add(n)
        assert all(f in truth["facts"] for f in public_baseline(c))
        if len(observed) == len(TRIO):
            break
    assert observed == set(TRIO)

