import json
import threading
import urllib.error
import urllib.request
from contextlib import ExitStack
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from sidecoo_subnet.auth import Identity, canonical
from sidecoo_subnet.incentive import make_commit, make_reveal, seal_round
from sidecoo_subnet.neurons.server import HttpServer, Node
from sidecoo_subnet.neurons.wire import Journal, SCHEMA
from sidecoo_subnet.neurons.wire import signed_post


def test_wire_schema_validates_phase_separation():
    schema = Draft202012Validator(
        json.loads(
            (Path(__file__).parents[1] / "schema/VerifySynapse.json").read_text()
        )
    )
    validator, miner = Identity.generate(), Identity.generate()
    import secrets

    salt = secrets.token_hex(32)
    desc = seal_round(
        validator,
        chain_id=56,
        round_id="unit",
        block_hash="0x" + "ab" * 32,
        admission={miner.hotkey: 7},
        opened_ms=1000,
        commit_end_ms=1200,
        reveal_end_ms=1300,
        selection={"baseline": []},
        salt=salt,
    )
    answer = {"facts": [], "status": "UNKNOWN"}
    commit = make_commit(miner, desc, answer, salt)
    for entry in (
        {"caseId": "56-001", "descriptor": desc},
        {"message": commit},
        {"message": make_reveal(miner, desc, answer, salt)},
        {"roundId": "unit"},
        {"caseId": "56-001", "roundId": "unit"},
    ):
        schema.validate({"schema": SCHEMA, "data": entry})
    assert not schema.is_valid(
        {"schema": SCHEMA, "data": {"message": {**commit, "salt": salt}}}
    )


def test_nonce_persists_across_restart(tmp_path):
    state = tmp_path / "nonces.sqlite"
    from time import time_ns

    nonce = time_ns()
    assert Journal(state).check_and_store("ss58-test", nonce)
    assert not Journal(state).check_and_store("ss58-test", nonce)


def test_node_refuses_unregistered_role_and_unsigned_requests(tmp_path):
    validator, other = Identity.generate(), Identity.generate()
    node = Node(
        "validator", validator, {"validator": validator.hotkey, "miners": {}}, tmp_path
    )
    with HttpServer(("127.0.0.1", 0), node) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        try:
            with urllib.request.urlopen(origin + "/health", timeout=5) as r:
                assert json.load(r)["hotkey"] == validator.hotkey
            path = "/v1/run"
            body = canonical({"schema": SCHEMA, "data": {"caseId": "56-001"}})
            for headers in (
                {},
                other.headers(validator.hotkey, path, body),
                validator.headers(other.hotkey, path, body),
            ):
                with pytest.raises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(
                        urllib.request.Request(
                            origin + path, body, headers, method="POST"
                        ),
                        timeout=5,
                    )
                assert error.value.code == 403
        finally:
            server.shutdown()
            thread.join(4)


def test_two_validators_with_same_round_id_use_distinct_callbacks(
    tmp_path, monkeypatch
):
    import secrets
    import sidecoo_subnet.neurons.server as service
    from sidecoo_subnet.evm.replay import load_replays
    from sidecoo_subnet.evm.pool import load_truth
    from sidecoo_subnet.incentive import attest, recompute

    first, second, miner = [Identity.generate() for _ in range(3)]
    arrival = [1_000_000]
    monkeypatch.setattr(service, "clock_ms", lambda: arrival[0])
    case = load_replays()[0]
    configs = [
        {"validator": v.hotkey, "miners": {miner.hotkey: 100}} for v in (first, second)
    ]
    validators = [
        Node("validator", v, c, tmp_path / str(i))
        for i, (v, c) in enumerate(zip((first, second), configs))
    ]

    def mounted(stack, node):
        http = HttpServer(("127.0.0.1", 0), node)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        stack.callback(http.server_close)
        stack.callback(http.shutdown)
        return "http://127.0.0.1:" + str(http.server_port)

    with ExitStack() as stack:
        urls = [mounted(stack, n) for n in validators]
        cfg = {
            **configs[0],
            "validatorUrl": urls[0],
            "autoReveal": False,
            "validators": {second.hotkey: urls[1]},
        }
        mining = Node("receipt", miner, cfg, tmp_path / "shared-miner")
        mining._catalog = {case["caseId"]: case}
        target = mounted(stack, mining)
        plans = []
        for v, n in zip((first, second), validators):
            salt = secrets.token_hex(32)
            select = {"caseId": case["caseId"], "baseline": []}
            desc = seal_round(
                v,
                chain_id=case["chainId"],
                block_hash=case["blockHash"],
                round_id="same-id",
                admission=cfg["miners"],
                opened_ms=arrival[0],
                commit_end_ms=arrival[0] + 1000,
                reveal_end_ms=arrival[0] + 2000,
                selection=select,
                salt=salt,
            )
            n.ledger.open(desc, trusted_validator=v.hotkey)
            ack = signed_post(
                v,
                target,
                miner.hotkey,
                "/v1/challenge",
                {"caseId": case["caseId"], "descriptor": desc},
            )
            assert ack["reason"] == "accepted"
            plans.append((select, salt, desc))
        with pytest.raises(ValueError):
            signed_post(
                second,
                target,
                miner.hotkey,
                "/v1/challenge",
                {"caseId": case["caseId"], "descriptor": plans[0][2]},
            )
        arrival[0] += 1000
        for v in (first, second):
            assert (
                signed_post(
                    v, target, miner.hotkey, "/v1/release", {"roundId": "same-id"}
                )["reason"]
                == "accepted"
            )
        for v, n, (select, salt, _) in zip((first, second), validators, plans):
            result = n.ledger.settle(
                "same-id",
                selection=select,
                salt=salt,
                truth=load_truth(case),
                now_ms=arrival[0] + 1000,
            )
            assert result == recompute(attest(n.ledger.export("same-id"), v))
            assert result["weights"] == {miner.hotkey: 65535}
