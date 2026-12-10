from decimal import Decimal

import pytest

from sidecoo_subnet.evm import pool
from sidecoo_subnet.evm.replay import EVIDENCE,read_gzip
from sidecoo_subnet.neurons.strategies import TRIO, load_blind_cases


@pytest.mark.parametrize("chain,height,fact_count",[(8453,68212483,3),(56,138371507,3),(56,138371518,1)])
def test_complete_pool_witnesses_and_scoped_credits(chain,height,fact_count):
    case = next(c for c in pool.load_pool_cases() if (c["chainId"],c["blockNumber"]) == (chain,height))
    truth = pool.load_truth(case)
    assert truth["status"] == "VERIFIED" and len(truth["facts"]) == fact_count
    parts = [pool.discover_case(n,case) for n in TRIO]
    assert all(p["status"] != "UNKNOWN" for p in parts)
    assert sorted((f for p in parts for f in p["facts"]),key=lambda f:f["factType"]) == sorted(truth["facts"],key=lambda f:f["factType"])
    assert [p["rpcCalls"] for p in parts] == [6,4,2]
    assert {f["factType"] for f in pool.public_baseline(case)} == {"pool.swap_output"}
    balance = int(truth["audit"]["token0BalanceBefore"]) - int(truth["audit"]["token0BalanceAfter"])
    if height == 138371518:
        assert balance < 0 and [p["status"] for p in parts] == ["CLEAR","CLEAR","VERIFIED"]
    else:
        assert balance > 0 and Decimal(balance) == Decimal(truth["audit"]["grossOutRaw"]) - Decimal(truth["audit"]["grossInRaw"])


def test_incomplete_or_mutated_pool_traces_suspend_scoring():
    spec = pool.pool_specs()[0]
    raw = read_gzip(EVIDENCE / pool.archive_name(spec))
    source = next(iter(raw["sources"].values()))
    receipt = source["records"]["receipts"]["response"]["result"][0]
    receipt["transactionIndex"] = "0xffff"
    with pytest.raises(ValueError,match="canonical block member"):
        pool.paired_views(raw)
    c = pool.load_pool_cases()[0]
    out = pool.discover_case("PoolFlowMiner",c,outage="PublicNode")
    assert out["status"] == "UNKNOWN" and out["rpcCalls"] > 0 and out["penalize"] is False


def test_negative_trace_records_spend_for_each_branch():
    cases = load_blind_cases()
    sample = {}
    for case in cases:
        result = pool.verify_clear_case(case)
        sample.setdefault(result["status"],result)
        if len(sample) == 3:
            break
    assert {s:r["rpcCalls"] for s,r in sample.items()} == {"CLEAR":6,"VERIFIED":6,"UNKNOWN":3}

