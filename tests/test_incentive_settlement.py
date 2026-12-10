import copy
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction as F

import pytest

from sidecoo_subnet.auth import Identity
from sidecoo_subnet.incentive import (
    Ledger,
    attest,
    check_weight_row,
    digest,
    make_commit,
    make_reveal,
    quantize,
    recompute,
    recompute_series,
    seal_round,
    seal_weight_row,
)
from sidecoo_subnet.incentive.protocol import signed


@pytest.fixture(scope="module")
def ids():
    return [Identity.generate() for _ in range(4)]


BLOCK = "0x" + "a1" * 32
SALT = "ff" * 32  # public opening material; signing identities are always ephemeral


def event(n):
    return {
        "chainId": 8453,
        "blockHash": BLOCK,
        "txHash": "0x" + f"{n:064x}",
        "logIndex": n,
        "factType": "Transfer",
        "proof": {"token": "0x" + "a4" * 20, "amountRaw": str(17 * n)},
    }


def manifest(ids, rid="test", truth=None, baseline=(), resources=None):
    v, a, b, c = ids
    truth = truth or dict(status="VERIFIED", complete=True, facts=[event(1), event(2)])
    selection = {"baseline": list(baseline), "truthDigest": digest(truth)}
    desc = seal_round(
        v,
        chain_id=8453,
        round_id=rid,
        block_hash=BLOCK,
        opened_ms=1000,
        commit_end_ms=16000,
        reveal_end_ms=21000,
        selection=selection,
        salt=SALT,
        budget=1000,
        admission=resources or {a.hotkey: 60, b.hotkey: 40, c.hotkey: 0},
    )
    return desc, selection, truth


def enter(ledger, desc, identity, answer, commit_ms=2000, reveal_ms=18000):
    rid = desc["roundId"]
    first = ledger.commit(rid, make_commit(identity, desc, answer, SALT), commit_ms)
    second = ledger.reveal(rid, make_reveal(identity, desc, answer, SALT), reveal_ms)
    return first, second


def close(ledger, desc, selection, truth):
    return ledger.settle(desc["roundId"], selection=selection, salt=SALT, truth=truth, now_ms=21000)


def test_exact_scoring_fixed_budget_dedup_and_attested_replay(ids):
    v, a, b, c = ids
    desc, selection, truth = manifest(ids, baseline=[event(1)])
    changed_case = {
        **event(2),
        "logIndex": "0x2",
        "blockHash": BLOCK.upper(),
        "annotation": "another display",
        "proof": {"token": event(2)["proof"]["token"].upper(), "amountRaw": "34"},
    }
    with Ledger(":memory:") as ledger:
        ledger.open(desc, trusted_validator=v.hotkey)
        assert enter(ledger, desc, a, {"facts": [event(1), event(2), event(2)]}) == (
            "accepted",
            "accepted",
        )
        assert enter(ledger, desc, b, {"facts": [changed_case]}) == ("accepted", "accepted")
        enter(ledger, desc, c, {"facts": [event(2)]})
        receipt = close(ledger, desc, selection, truth)
        sa, sb = (receipt["scores"][k.hotkey] for k in (a, b))
        assert sa["QExact"] == "37/40" and sb["QExact"] == "31/40"
        assert F(sa["credit"]) == 500 * F(3, 5) * F(37, 40)
        assert F(sb["credit"]) == 500 * F(2, 5) * F(31, 40)
        assert receipt["credits"][c.hotkey] == "0"
        assert (
            len(receipt["paidFacts"]) == 1
            and F(receipt["allocated"]) + F(receipt["unallocated"]) == 1000
        )
        record = attest(ledger.export("test"), v)
        assert recompute(record) == receipt
        with pytest.raises(ValueError, match="attestation"):
            recompute(ledger.export("test"))
        with pytest.raises(ValueError, match="unexpected transcript validator"):
            recompute(record, trusted_validator=b.hotkey)
        bad = copy.deepcopy(record)
        bad["events"][0]["receivedMs"] += 20
        with pytest.raises(ValueError, match="attestation"):
            recompute(bad)


@pytest.mark.parametrize(
    "attack,expected",
    [
        ("missing", "missing-commit"),
        ("late-commit", "missing-commit"),
        ("late-reveal", "reveal-window"),
        ("early-reveal", "early-reveal"),
        ("substitute", "opening-mismatch"),
        ("wrong-round", "wrong-round"),
        ("fabricate", "no-verified-evidence"),
        ("abstain", "miner-abstained"),
    ],
)
def test_ineligible_answers_receive_no_budget(ids, attack, expected):
    v, a, *_ = ids
    desc, selection, truth = manifest(ids)
    submitted = {"facts": [event(1)]}
    if attack == "fabricate":
        submitted = {"facts": [{**event(1), "proof": {"wrong": "bytes"}}]}
    if attack == "abstain":
        submitted["status"] = "UNKNOWN"
    commit = make_commit(a, desc, submitted, SALT)
    answer = {"facts": [event(2)]} if attack == "substitute" else submitted
    reveal = make_reveal(a, desc, answer, SALT)
    if attack == "wrong-round":
        commit, reveal = (signed(a, {**p, "roundId": "other"}) for p in (commit, reveal))
    with Ledger(":memory:") as ledger:
        ledger.open(desc, trusted_validator=v.hotkey)
        if attack != "missing":
            ledger.commit("test", commit, 16000 if attack == "late-commit" else 1000)
        stamp = {"late-reveal": 21000, "early-reveal": 15999}.get(attack, 16000)
        ledger.reveal("test", reveal, stamp)
        receipt = close(ledger, desc, selection, truth)
        row = receipt["scores"][a.hotkey]
        assert (row["G"], row["reason"], row["credit"], receipt["weights"]) == (
            0,
            expected,
            "0",
            {},
        )
        assert recompute(attest(ledger.export("test"), v)) == receipt
        if attack == "early-reveal":
            assert "answer" not in ledger.export("test")["events"][-1]["packet"]


def test_trusted_signer_binding_and_duplicate_preserve_arrival(ids):
    v, a, b, _ = ids
    desc, selection, truth = manifest(ids)
    answer = {"facts": [event(1)]}
    commit = make_commit(a, desc, answer, SALT)
    with Ledger(":memory:") as ledger:
        with pytest.raises(ValueError, match="untrusted"):
            ledger.open(desc, trusted_validator=b.hotkey)
        ledger.open(desc, trusted_validator=v.hotkey)
        with pytest.raises(ValueError):
            ledger.open({**desc, "budget": 9999}, trusted_validator=v.hotkey)
        malicious = {**commit, "hotkey": b.hotkey}
        assert ledger.commit("test", malicious, 1001) == "bad-signature"
        assert (
            ledger.commit("test", signed(a, {**commit, "answer": answer, "salt": SALT}), 1001)
            == "malformed-packet"
        )
        assert ledger.commit("test", commit, 1001) == "accepted"
        assert ledger.commit("test", commit, 16001) == "duplicate"
        assert (
            ledger.commit("test", make_commit(a, desc, {"facts": [event(2)]}, SALT), 2000)
            == "already-bound"
        )
        assert ledger.reveal("test", make_reveal(a, desc, answer, SALT), 16000) == "accepted"
        with pytest.raises(ValueError, match="still open"):
            ledger.settle("test", selection=selection, salt=SALT, truth=truth, now_ms=20999)
        with pytest.raises(ValueError, match="selection"):
            close(ledger, desc, {"baseline": []}, truth)
        with pytest.raises(ValueError, match="blind truth"):
            close(ledger, desc, selection, {**truth, "facts": [event(2)]})
        assert close(ledger, desc, selection, truth)["scores"][a.hotkey]["L"] == 1


def test_clean_requires_complete_scope_and_open_world_omits_recall(ids):
    v, a, b, _ = ids
    proof = {"from": 100, "to": 100, "pool": "example", "logs": [], "blockHash": BLOCK}
    scope = digest(proof)
    truth = dict(status="VERIFIED", complete=True, facts=[], scopeDigest=scope, scopeProof=proof)
    with Ledger(":memory:") as ledger:
        desc, selection, _ = manifest(ids, truth=truth)
        ledger.open(desc, trusted_validator=v.hotkey)
        enter(ledger, desc, a, {"facts": [], "scopeDigest": scope, "scopeProof": proof})
        enter(ledger, desc, b, {"facts": [], "scopeDigest": scope})
        result = close(ledger, desc, selection, truth)
        assert result["scores"][a.hotkey]["R"] is None and result["credits"][a.hotkey] == "1000"
        assert result["credits"][b.hotkey] == "0" and result["scores"][b.hotkey]["G"] == 0
    truth = {"status": "VERIFIED", "complete": False, "facts": [event(1)]}
    with Ledger(":memory:") as ledger:
        desc, selection, _ = manifest(ids, truth=truth)
        ledger.open(desc, trusted_validator=v.hotkey)
        enter(
            ledger,
            desc,
            a,
            {"facts": [event(1), {**event(1), "proof": {"amountRaw": "999"}}, event(3)]},
            commit_ms=11000,
        )
        enter(ledger, desc, b, {"facts": [event(3)]})
        scored = close(ledger, desc, selection, truth)["scores"][a.hotkey]
        assert (
            scored["R"] is None
            and scored["P"] == 0
            and scored["L"] == 0.5
            and scored["unverified"] == 1
        )
        assert F(scored["QExact"]) == F(20, 55)
        unknown = ledger.export("test")["receipt"]["scores"][b.hotkey]
        assert (
            unknown["G"] is None and unknown["fp"] == 0 and unknown["reason"] == "coverage-unknown"
        )


def test_scope_digest_without_source_records_suspends_the_case(ids):
    v, a, *_ = ids
    scope = digest("bounded fixture")
    truth = {"status": "VERIFIED", "complete": True, "facts": [], "scopeDigest": scope}
    with Ledger(":memory:") as ledger:
        desc, selection, _ = manifest(ids, truth=truth)
        ledger.open(desc, trusted_validator=v.hotkey)
        enter(ledger, desc, a, {"facts": [], "scopeDigest": scope})
        receipt = close(ledger, desc, selection, truth)
        assert receipt["status"] == "UNKNOWN" and receipt["scores"] == {}
        assert recompute(attest(ledger.export("test"), v)) == receipt


@pytest.mark.parametrize("repeat", [False, True])
def test_unverified_fact_limit_per_miner_including_repeated_items(ids, repeat):
    from sidecoo_subnet.incentive.scoring import MAX_UNVERIFIED_FACTS

    v, a, b, _ = ids
    truth = dict(status="VERIFIED", complete=False, facts=[event(1)])
    desc, selection, _ = manifest(ids, truth=truth)
    extras = [event(2 if repeat else i + 2) for i in range(MAX_UNVERIFIED_FACTS + 1)]
    with Ledger(":memory:") as ledger:
        ledger.open(desc, trusted_validator=v.hotkey)
        enter(ledger, desc, a, {"facts": [event(1), *extras[:-1]]})
        enter(ledger, desc, b, {"facts": [event(1), *extras]})
        receipt = close(ledger, desc, selection, truth)
        assert receipt["credits"][a.hotkey] == "1000"
        assert receipt["scores"][b.hotkey]["reason"] == "unverified-fact-limit"
        assert receipt["credits"][b.hotkey] == "0"
        assert recompute(attest(ledger.export("test"), v)) == receipt


def test_atomic_across_restarts_concurrent_closures_and_unknown_retry(ids, tmp_path):
    v, a, *_ = ids
    dbfile = tmp_path / "ledger.db"
    prepared = [manifest(ids, name) for name in ("first", "second")]
    with Ledger(dbfile) as ledger:
        for desc, selection, truth in prepared:
            ledger.open(desc, trusted_validator=v.hotkey)
            enter(ledger, desc, a, {"facts": [event(1)]})
            pending = close(ledger, desc, selection, {"status": "UNKNOWN", "reason": "RPC 429"})
            assert (
                pending["status"] == "UNKNOWN"
                and pending["weights"] == {}
                and pending["scores"] == {}
            )
            assert recompute(attest(ledger.export(desc["roundId"]), v)) == pending

    def settle(args):
        with Ledger(dbfile) as ledger:
            return close(ledger, *args)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(settle, prepared))
    assert sorted(x["status"] for x in results) == ["NO_INCREMENT", "SETTLED"]
    with Ledger(dbfile) as ledger:
        ordered = sorted(
            (attest(ledger.export(x["roundId"]), v) for x in results),
            key=lambda t: len(t["prepaid"]),
        )
        assert len(recompute_series(ordered)) == 2
        assert len(recompute_series([*ordered, attest(ordered[-1], v)])) == 2
        with pytest.raises(ValueError, match="paid-fact history"):
            recompute_series(ordered[::-1])
        assert close(ledger, *prepared[0]) == results[0]


def test_u16_limits_and_weight_opening(ids):
    assert quantize({"low": "1/2", "high": "1", "none": "0"}) == {
        "low": 32768,
        "high": 65535,
        "none": 0,
    }
    assert quantize({"none": "0"}) == {}
    with pytest.raises(ValueError):
        quantize({"invalid": "-1"})
    row = {"2": 65535, "3": 32768}
    lock = seal_weight_row(ids[0], "epoch-1", row, SALT)
    assert check_weight_row(lock, row, SALT, ids[0].hotkey)
    assert not check_weight_row(lock, {"2": 65535}, SALT, ids[0].hotkey)
    assert not check_weight_row(lock, row, SALT, ids[1].hotkey)
