"""Run three fresh, signed local HTTP rounds against public Base and BSC RPCs."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
from fractions import Fraction
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading

from sidecoo_subnet.auth import Identity
from sidecoo_subnet.evm.pool import load_truth
from sidecoo_subnet.evm.live_selector import parse_case, replay_witnesses
from sidecoo_subnet.incentive import recompute, recompute_series
from sidecoo_subnet.neurons.server import HttpServer, Node, cases
from sidecoo_subnet.neurons.wire import signed_post


class LookupTableMiner(Node):
    """Has every archived case ID and can read every published answer, without RPC."""
    def mine(self, case):
        cached = self.catalog.get(case["caseId"])
        answer = load_truth(cached) if cached is not None else {"status": "UNKNOWN", "facts": []}
        return {**answer, "rpcCalls": 0}


def review_published(path=None):
    """Check the signed history and independently decode both operators' saved RPC replies offline."""
    path = Path(path) if path else Path(__file__).resolve().parents[1] / "evidence/http/live-rounds.json"
    proof = json.loads(path.read_text(encoding="utf-8"))
    rounds, roles = proof["rounds"], proof["roles"]
    if len({r["caseId"] for r in rounds}) != len(rounds) or len(rounds) < 3:
        raise ValueError("expected at least three distinct live rounds")
    receipts = recompute_series([r["transcript"] for r in rounds])
    units = 0
    chains = set()
    for event, receipt in zip(rounds, receipts):
        transcript = event["transcript"]
        desc = transcript["descriptor"]
        case = parse_case(event["caseId"])
        if (desc["validator"] != roles["validator"] or case["caseId"] != desc["liveCaseId"]
                or desc["commitEndMs"] - desc["openedMs"] != 15_000
                or desc["revealEndMs"] - desc["commitEndMs"] != 30_000):
            raise ValueError("live challenge identity or window mismatch")
        if (receipt != event["receipt"] or receipt["status"] != "SETTLED" or Fraction(receipt["allocated"]) <= 0):
            raise ValueError("round did not settle positive verified work")
        for phase in ("beforeChallenge", "afterReveal"):
            if replay_witnesses(case, event["validatorRPC"][phase]) != transcript["truth"]:
                raise ValueError("archived RPC witnesses disagree with committed truth")
        score = receipt["scores"][roles["lookup"]]
        if (score["reason"], score["QExact"], score["credit"]) != ("miner-abstained", "0", "0"):
            raise ValueError("lookup miner received score or credit")
        for role in ("state", "flow", "receipt"):
            meter = event["delivery"]["commit"][roles[role]]
            if not 0 < meter["rpcCalls"] == meter["networkRPC"] == meter["billedUnits"] <= meter["budget"]:
                raise ValueError("invalid live miner RPC accounting")
            units += meter["billedUnits"]
        chains.add(case["chainId"])
    if chains != {56, 8453}:
        raise ValueError("expected Base and BSC")
    return {"verifiedRounds": len(rounds), "chains": sorted(chains), "lookupScore": "0.00",
            "minerNetworkRPC": units, "catalogSize": proof["catalogSize"]}


def run(output, count=3):
    identities = {role: Identity.generate() for role in ("validator", "receipt", "flow", "state", "lookup")}
    validator = identities["validator"]
    admission = {v.hotkey: 100 for k, v in identities.items() if k != "validator"}
    with TemporaryDirectory() as scratch, ExitStack() as stack:
        servers = {role: stack.enter_context(HttpServer(("127.0.0.1", 0), None)) for role in identities}
        urls = {role: f"http://127.0.0.1:{s.server_port}" for role, s in servers.items()}
        config = {"validator": validator.hotkey, "validatorUrl": urls["validator"], "miners": admission,
                  "peers": {i.hotkey: urls[k] for k, i in identities.items() if k != "validator"}}
        catalog = cases()
        for role, ident in identities.items():
            cls = LookupTableMiner if role == "lookup" else Node
            node = cls(role, ident, config, Path(scratch))
            if role == "lookup":
                node.catalog = catalog
            servers[role].node = node
            threading.Thread(target=servers[role].serve_forever, daemon=True).start()
            stack.callback(servers[role].shutdown)
        control_case = catalog["8453-001"]
        control = servers["lookup"].node.mine(control_case)
        assert control["facts"] and control["rpcCalls"] == 0
        results = {"evidenceClass": "local signed HTTP rounds with read-only public mainnet EVM RPC",
                   "catalogSize": len(catalog), "catalogKinds": dict(Counter(c["kind"] for c in catalog.values())),
                   "lookupPositiveControl": {"caseId": control_case["caseId"], "facts": control["facts"], "networkRPC": 0},
                   "roles": {k: v.hotkey for k, v in identities.items()},
                   "rounds": [], "summary": []}
        for i in range(count):
            config["liveChainId"] = (56, 8453)[i % 2]
            result = signed_post(validator, urls["validator"], validator.hotkey, "/v1/run",
                                 {"caseId": "auto"}, timeout=240)
            receipt = recompute(result["transcript"], trusted_validator=validator.hotkey)
            if receipt["status"] != "SETTLED":
                failures = {phase: {provider: [c for c in calls if c["status"] != "OK"]
                            for provider, calls in rpc.items()} for phase, rpc in result["validatorRPC"].items()}
                raise ValueError(f"round ended {receipt['status']}: {receipt.get('reason')}; {failures}")
            lookup = receipt["scores"][identities["lookup"].hotkey]
            observed = sum(v.get("networkRPC", 0) for v in result["delivery"]["commit"].values())
            billed = sum(v.get("billedUnits", 0) for v in result["delivery"]["commit"].values())
            assert receipt == result["receipt"] and receipt["status"] == "SETTLED" and Fraction(receipt["allocated"]) > 0, (
                result["caseId"], receipt["status"], result["transcript"]["truth"], result["delivery"]["commit"])
            assert lookup["reason"] == "miner-abstained" and lookup["QExact"] == "0" and lookup["credit"] == "0"
            assert billed == observed > 0 and result["caseId"] not in catalog
            assert result["caseId"] not in {r["caseId"] for r in results["rounds"]}
            assert all(len(phase) == 2 and all(calls and all(c["status"] == "OK" for c in calls)
                       for calls in phase.values()) for phase in result["validatorRPC"].values())
            for phase in result["validatorRPC"].values():
                assert replay_witnesses(parse_case(result["caseId"]), phase) == result["transcript"]["truth"]
            results["rounds"].append(result)
            summary = {"caseId": result["caseId"], "minerNetworkRPC": observed, "billedUnits": billed,
                       "lookupScore": "0.00", "lookupCredit": lookup["credit"], "allocated": receipt["allocated"]}
            results["summary"].append(summary)
            if i == count - 1:
                # Replace the public witness file only after all requested rounds pass.
                temp = output.with_name(output.name + ".tmp")
                temp.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
                temp.replace(output)
            print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("evidence/http/live-rounds.json"))
    run(parser.parse_args().output)
