import sys
from collections import Counter

import pytest

from benchmarks import blind_suite_isolated
from benchmarks.blind_suite import BLIND, TOPOLOGY, topology_run, verified_response
from sidecoo_subnet.evm.replay import canonical, read_gzip


@pytest.fixture(scope="module")
def development():
    return read_gzip(BLIND / "dev.json.gz")


def test_shared_and_separate_quotas_check_same_window(development):
    case = development[0]["case"]
    central = topology_run(case, "central")
    network = topology_run(case, "network")
    assert central["facts"] == network["facts"]
    assert len(central["calls"]) == len(network["calls"]) == 6
    assert Counter(q["provider"] for q in central["calls"]) == {"rpc-A": 6}
    assert Counter(q["provider"] for q in network["calls"]) == {"rpc-A": 3, "rpc-B": 2, "rpc-C": 1}


@pytest.mark.parametrize("name,attempts,status", [("provider429", 3, "429"), ("operatorDown", 0, None)])
def test_fault_stops_only_the_assigned_route(development, name, attempts, status):
    case, label = development[0]["case"], development[0]["label"]
    fault = TOPOLOGY["scenarios"][name]
    central = topology_run(case, "central", fault)
    network = topology_run(case, "network", fault)
    assert central["prediction"] == "UNKNOWN"
    assert len(central["calls"]) == attempts
    assert all(q["status"] == status for q in central["calls"])
    assert sum(q["provider"] == "rpc-A" for q in network["calls"]) == (1 if attempts else 0)
    assert sum(q["provider"] != "rpc-A" for q in network["calls"]) == 3
    assert verified_response(case, label, network)
    assert not verified_response(case, label, central)


def test_strict_verification_requires_complete_negative_and_correct_values(development):
    for sample in development:
        case, label = sample["case"], sample["label"]
        healthy = topology_run(case, "network")
        assert verified_response(case, label, healthy)
        if not label["positive"]:
            incomplete = topology_run(case, "network", TOPOLOGY["scenarios"]["operatorDown"])
            assert not verified_response(case, label, incomplete)
        elif healthy["facts"]:
            altered = {**healthy["facts"][0], "amountRaw": "0"}
            assert canonical(altered) != canonical(healthy["facts"][0])
            assert not verified_response(case, label, {**healthy, "facts": [altered]})


def test_non_linux_skips_isolation_without_starting_worker(monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "darwin")
    blind_suite_isolated.run()
    assert "SKIPPED Landlock on darwin" in capsys.readouterr().out
