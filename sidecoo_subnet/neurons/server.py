"""Validator and three miner services with sr25519-authenticated HTTP."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import secrets
import socket
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bittensor import http_auth
from bittensor.sp_core import CRYPTO_SR25519

from ..auth import Identity, canonical
from .wire import LIMIT, SCHEMA, Journal, reply_payload, signed_post

ROLES = {
    "state": "ContractStateMiner",
    "flow": "PoolFlowMiner",
    "receipt": "ReceiptReplayMiner",
}


def clock_ms():
    return time.time_ns() // 1_000_000


def wait_until(ms):
    time.sleep(max(0, (ms - clock_ms()) / 1000))


def cases():
    from ..evm.pool import load_pool_cases
    from ..evm.replay import load_replays
    from .strategies import load_blind_cases

    return {
        case["caseId"]: case
        for case in [*load_replays(), *load_blind_cases(), *load_pool_cases()]
    }


class Node:
    def __init__(self, role, identity, config, state):
        from ..incentive import Ledger

        self.role, self.identity, self.config = role, identity, config
        self.validator = config["validator"]
        self.callbacks = dict(config.get("validators", {}))
        if config.get("validatorUrl"):
            self.callbacks[self.validator] = config["validatorUrl"]
        self.state = Path(state)
        self.journal = Journal(self.state / f"{identity.hotkey}.sqlite")
        self.ledger_path = self.state / (identity.hotkey + "-ledger.sqlite")
        previous = self.state / "validator-ledger.sqlite"
        if role == "validator" and previous.is_file() and not self.ledger_path.exists():
            with sqlite3.connect(previous) as old:
                owner = old.execute("SELECT descriptor FROM rounds LIMIT 1").fetchone()
            if owner and json.loads(owner[0])["validator"] == identity.hotkey:
                self.ledger_path = previous
        self.ledger = Ledger(self.ledger_path) if role == "validator" else None
        self._catalog = None
        self._catalog_lock = threading.Lock()
        self._mining_locks = [threading.Lock() for _ in range(64)]

    def case(self, case_id):
        if case_id.startswith(("live-pool-", "live-tx-")):
            from ..evm.live_selector import parse_case
            return parse_case(case_id)
        with self._catalog_lock:
            if self._catalog is None:
                self._catalog = cases()
        live = case_id.startswith("live-")
        key = case_id.removeprefix("live-") if live else case_id
        if key not in self._catalog:
            raise ValueError("unknown case identifier")
        case = self._catalog[key]
        if live and case["kind"] != "real-evm":
            raise ValueError("live reads require a pinned real transaction")
        return {**case, "kind": "live-evm", "caseId": case_id} if live else case

    def handle(self, path, sender, data, received_ms):
        if self.role == "validator":
            if path == "/v1/run" and sender == self.validator:
                return self.run_round(data)
            if path in {"/v1/commit", "/v1/reveal"} and sender in self.config["miners"]:
                message = data["message"]
                if sender != message.get("hotkey"):
                    raise ValueError("wrong submitting identity")
                record = (
                    self.ledger.commit
                    if path.endswith("commit")
                    else self.ledger.reveal
                )
                reason = record(message["roundId"], message, received_ms)
                return {"reason": reason, "receivedMs": received_ms}
        elif sender in self.callbacks:
            if path == "/v1/seed":
                from ..incentive.protocol import signed
                import re
                rid, commitment = data["roundId"], data["seedCommitment"]
                if not isinstance(rid, str) or not 0 < len(rid) <= 160 or not re.fullmatch("[0-9a-f]{64}", commitment):
                    raise ValueError("invalid seed commitment")
                ack = self.journal.retain("seed/" + sender + "/" + rid, signed(self.identity, {
                    "roundId": rid, "validator": sender, "hotkey": self.identity.hotkey,
                    "seedCommitment": commitment, "receivedMs": received_ms,
                }))
                if commitment != ack["seedCommitment"]:
                    raise ValueError("seed already bound")
                return ack
            if path == "/v1/challenge":
                return self.commit(sender, data)
            if path == "/v1/release":
                return self.reveal(sender, data["roundId"])
        raise PermissionError("caller or route is outside this role")

    def commit(self, sender, data):
        from ..incentive.protocol import authentic

        desc = data["descriptor"]
        case = self.case(data["caseId"])
        if (
            desc["validator"] != sender
            or not authentic(sender, desc)
            or self.identity.hotkey not in desc["admission"]
            or desc["chainId"] != case["chainId"]
            or desc["blockHash"] != case["blockHash"]
            or ("liveCaseId" in desc and desc["liveCaseId"] != data["caseId"])
            or not desc["openedMs"] <= clock_ms() < desc["commitEndMs"]
        ):
            raise ValueError("challenge does not match this miner, case or window")
        if "seedCommitment" in desc:
            ack = self.journal.get("seed/" + sender + "/" + desc["roundId"])
            if ack["seedCommitment"] != desc["seedCommitment"]:
                raise ValueError("unknown seed commitment")
        key = sender + "/" + desc["roundId"]
        # A retry replays the same commitment and incurs no additional RPC units.
        with self._mining_locks[hash(key) % len(self._mining_locks)]:
            try:
                bundle = self.journal.get(key)
            except ValueError:
                bundle = self.mine_and_retain(key, desc, case)
        if bundle["descriptor"] != desc:
            raise ValueError("conflicting challenge for retained round")
        result = self.submit(sender, "/v1/commit", bundle["commit"])
        if result["reason"] == "accepted" and self.config.get("autoReveal", True):
            timer = threading.Timer(
                max(0, (desc["commitEndMs"] + 5 - clock_ms()) / 1000),
                self.open_at_cutoff,
                args=(sender, bundle),
            )
            timer.daemon = True
            timer.start()
        return {**result, "rpcCalls": bundle["rpcCalls"],
                **({k: bundle["rpcMeter"][k] for k in ("networkRPC", "billedUnits", "budget")}
                   if "rpcMeter" in bundle else {})}

    def mine_and_retain(self, key, desc, case):
        from ..evm.pool import verify_clear_case
        from ..incentive import make_commit, make_reveal

        result = self.mine(case)
        rpc_calls = result["rpcCalls"]
        facts = [
            f
            for f in result["facts"]
            if "pool" not in f or f["pool"] == case.get("pool")
        ]
        answer = {
            "status": "UNKNOWN" if result["status"] == "UNKNOWN" else "VERIFIED",
            "facts": facts,
        }
        if (
            result["status"] != "UNKNOWN"
            and not facts
            and case["kind"] == "synthetic-window"
        ):
            clean = verify_clear_case(case)
            rpc_calls += clean.get("rpcCalls", 0)
            if clean["status"] == "CLEAR":
                answer.update(
                    scopeDigest=clean["scopeDigest"], scopeProof=clean["scopeProof"]
                )
            else:
                answer["status"] = "UNKNOWN"
        salt = secrets.token_hex(32)
        return self.journal.retain(
            key,
            {
                "descriptor": desc,
                "salt": salt,
                "answer": answer,
                "rpcCalls": rpc_calls,
                **({"rpcMeter": {k: result[k] for k in ("calls", "networkRPC", "billedUnits", "budget")}}
                   if "billedUnits" in result else {}),
                "commit": make_commit(self.identity, desc, answer, salt),
                "reveal": make_reveal(self.identity, desc, answer, salt),
            },
        )

    def mine(self, case):
        from ..evm.pool import discover_case
        return discover_case(ROLES[self.role], case)

    def open_at_cutoff(self, sender, bundle):
        desc = bundle["descriptor"]
        wait_until(desc["commitEndMs"])
        if clock_ms() < desc["revealEndMs"]:
            try:
                self.submit(sender, "/v1/reveal", bundle["reveal"])
            except (OSError, ValueError, TimeoutError):
                # The validator requests any absent openings from the durable miner journal.
                return

    def submit(self, receiver, path, message):
        return signed_post(
            self.identity,
            self.callbacks[receiver],
            receiver,
            path,
            {"message": message},
        )

    def reveal(self, sender, round_id):
        from ..incentive import make_reveal

        try:
            bundle = self.journal.get(sender + "/" + round_id)
        except ValueError:
            bundle = self.journal.get(round_id)
        desc = bundle["descriptor"]
        if (
            desc["validator"] != sender
            or not desc["commitEndMs"] <= clock_ms() < desc["revealEndMs"]
        ):
            raise ValueError("reveal window is closed")
        return self.submit(
            sender,
            "/v1/reveal",
            bundle.get("reveal")
            or make_reveal(self.identity, desc, bundle["answer"], bundle["salt"]),
        )

    def dispatch(self, path, data, recipients=None):
        targets = self.config["miners"] if recipients is None else recipients
        if not targets:
            return {}

        def call(item):
            hotkey, url = item
            try:
                result = signed_post(self.identity, url, hotkey, path, data)
            except (OSError, ValueError, KeyError, TimeoutError) as exc:
                result = {
                    "reason": "peer-unavailable",
                    "failureType": type(exc).__name__,
                    "httpStatus": getattr(exc, "status", None),
                }
            return hotkey, result

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(16, len(targets))
        ) as pool:
            return dict(pool.map(call, ((k, self.config["peers"][k]) for k in targets)))

    def run_round(self, data):
        from ..incentive import attest
        from ..evm.pool import load_truth
        from ..evm.live_selector import paired_truth

        round_id = data.get("roundId") or secrets.token_hex(16)
        try:
            plan = self.journal.get(round_id)
        except ValueError:
            plan = self.journal.retain(round_id, self.prepare_round(round_id, data["caseId"]))
        if plan.get("requestedId", plan["caseId"]) != data["caseId"]:
            raise ValueError("round already bound to a different case")
        case = self.case(plan["caseId"])
        desc, selection, salt = plan["descriptor"], plan["selection"], plan["salt"]
        opened, end, close = desc["openedMs"], desc["commitEndMs"], desc["revealEndMs"]
        self.ledger.open(desc, trusted_validator=self.validator)
        commits = (
            self.dispatch(
                "/v1/challenge", {"caseId": case["caseId"], "descriptor": desc}
            )
            if clock_ms() < end
            else {}
        )
        wait_until(end + min(2500, (close - end) // 3))
        reveals = (
            self.dispatch(
                "/v1/release",
                {"roundId": round_id},
                self.ledger.missing_openings(round_id),
            )
            if clock_ms() < close
            else {}
        )
        retry = {}
        if self.ledger.missing_openings(round_id) and clock_ms() < close:
            wait_until(end + (close - end) // 2)
            if clock_ms() < close:
                retry = self.dispatch(
                    "/v1/release",
                    {"roundId": round_id},
                    self.ledger.missing_openings(round_id),
                )
        wait_until(close)
        validation = {}
        if "preflight" in plan:
            truth, after = paired_truth(case)
            if truth["status"] == "VERIFIED" and selection["truthDigest"] != hashlib.sha256(canonical(truth)).hexdigest():
                truth = {"status":"UNKNOWN", "facts":[], "complete":False, "reason":"sealed truth disagrees with fresh read"}
            validation = {"validatorRPC": {"beforeChallenge": plan["preflight"], "afterReveal": after}}
        else:
            truth = load_truth(case)
        receipt = self.ledger.settle(
            round_id, selection=selection, salt=salt, truth=truth, now_ms=clock_ms()
        )
        transcript = attest(self.ledger.export(round_id), self.identity)
        return {
            "schema": SCHEMA,
            "caseId": case["caseId"],
            "roundId": round_id,
            "credits": receipt["credits"],
            "receipt": receipt,
            "transcript": transcript,
            **validation,
            "delivery": {
                "openMs": opened,
                "commit": commits,
                "reveal": reveals,
                "revealRetry": retry,
                "closedMs": clock_ms(),
            },
        }

    def prepare_round(self, round_id, requested):
        from ..evm.live_selector import VERSION, paired_truth, seed_commitment, select_case
        from ..evm.pool import public_baseline
        from ..incentive import seal_round
        from ..incentive.protocol import authentic, digest

        selection, extra, public = {}, {}, {}
        if requested == "auto":
            seed = self.journal.retain("private-seed/" + round_id, {"seed": secrets.token_hex(32)})["seed"]
            chain_policy = self.config.get("liveChainId", "auto")
            seed_hash = seed_commitment(round_id, seed, chain_policy)
            replies = self.dispatch("/v1/seed", {"roundId": round_id, "seedCommitment": seed_hash})
            witnesses = {k: r for k, r in replies.items() if authentic(k, r) and r.get("hotkey") == k
                         and r.get("roundId") == round_id and r.get("validator") == self.validator
                         and r.get("seedCommitment") == seed_hash}
            if not witnesses:
                raise ValueError("seed was not witnessed before selection")
            def prior_round(candidate):
                reservation = self.journal.retain("issued/" + candidate, {"roundId": round_id})
                return None if reservation["roundId"] == round_id else reservation["roundId"]

            case, draw = select_case(seed, chain_id=None if chain_policy == "auto" else chain_policy,
                                     prior_round=prior_round)
            selection.update(seed=seed, draw=draw, seedWitnesses=witnesses, chainPolicy=chain_policy)
            public["seedCommitment"] = seed_hash
        else:
            case = self.case(requested)
        live = case["kind"] in ("live-pool", "live-tx")
        if live:
            truth, extra["preflight"] = paired_truth(case)
            if truth["status"] != "VERIFIED":
                raise ValueError("live selection lacks independent finalized truth")
            selection["truthDigest"] = digest(truth)
            public["liveCaseId"] = case["caseId"]
        selection.update(caseId=case["caseId"], caseDigest=digest(case), baseline=public_baseline(case),
                         selectionVersion=VERSION if live else "frozen-catalog-v1")
        opened, salt = clock_ms(), secrets.token_hex(32)
        end = opened + self.config.get("commitMs", 15_000)
        desc = seal_round(self.identity, chain_id=case["chainId"], round_id=round_id,
                          block_hash=case["blockHash"], admission=self.config["miners"], opened_ms=opened,
                          commit_end_ms=end, reveal_end_ms=end + self.config.get("revealMs", 30_000),
                          selection=selection, salt=salt, live_case_id=public.get("liveCaseId"),
                          seed_commitment=public.get("seedCommitment"))
        return {"requestedId": requested, "caseId": case["caseId"], "descriptor": desc,
                "selection": selection, "salt": salt, **extra}


class HttpServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, node):
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, Handler)
        self.node = node


class Handler(BaseHTTPRequestHandler):
    server_version = "sidecoo/0.2"

    def log_message(self, *args):
        pass

    def send(self, code, result):
        body = canonical(result)
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        node = self.server.node
        if self.path == "/health":
            return self.send(
                200,
                {"hotkey": node.identity.hotkey, "role": node.role, "schema": SCHEMA},
            )
        if self.path.startswith("/v1/evidence/") and node.role == "validator":
            from ..evm.replay import replay_case

            try:
                case = node.case(self.path.removeprefix("/v1/evidence/"))
                if case["kind"] == "pool-evm":
                    from ..evm.pool import load_truth

                    outcome = load_truth(case)
                elif case["kind"] == "real-evm":
                    outcome = replay_case(case)
                else:
                    raise ValueError("a captured transaction is required")
                return self.send(
                    200, {"case": case, "verification": outcome, "schema": SCHEMA}
                )
            except ValueError:
                return self.send(404, {"error": "unknown captured transaction"})
        self.send(404, {"error": "route"})

    def do_POST(self):
        node = self.server.node
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= LIMIT:
                return self.send(413, {"error": "body size"})
            self.connection.settimeout(60)
            body = self.rfile.read(size)
            received = clock_ms()
            if len(body) != size:
                raise ValueError("short body")
            caller = http_auth.verify(
                dict(self.headers),
                body,
                method="POST",
                path=self.path,
                self_hotkey_ss58=node.identity.hotkey,
                expected_crypto_type=CRYPTO_SR25519,
                nonce_store=node.journal,
            )
            packet = json.loads(body)
            if packet.get("schema") != SCHEMA or not isinstance(
                packet.get("data"), dict
            ):
                raise ValueError("schema mismatch")
            data = node.handle(self.path, caller.hotkey_ss58, packet["data"], received)
            sig = node.identity.sign(reply_payload(str(caller.nonce_ns), body, data))
            return self.send(
                200, {"hotkey": node.identity.hotkey, "data": data, "signature": sig}
            )
        except (http_auth.AuthError, PermissionError):
            self.send(403, {"error": "authentication or role"})
        except (ValueError, TypeError, KeyError, TimeoutError):
            self.send(422, {"error": "invalid request or round"})
        except Exception:
            # No wallet material, provider URLs, or untrusted request bodies enter logs.
            self.send(500, {"error": "internal verification error"})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", required=True, choices=["validator", *ROLES])
    parser.add_argument("--wallet-path", required=True, type=Path)
    parser.add_argument("--wallet", required=True)
    parser.add_argument("--hotkey", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    identity = Identity.wallet(args.wallet_path, args.wallet, args.hotkey)
    if (args.role == "validator" and identity.hotkey != config["validator"]) or (
        args.role != "validator" and identity.hotkey not in config["miners"]
    ):
        parser.error("wallet identity does not match configured role")
    node = Node(
        args.role,
        identity,
        config,
        config.get("stateDir", str(args.config.parent / "state")),
    )
    with HttpServer((args.host, args.port), node) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
