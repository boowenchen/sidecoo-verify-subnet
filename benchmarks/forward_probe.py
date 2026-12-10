"""Send two new signed rounds to the live public EVM RPCs through the normal HTTP path."""

import concurrent.futures
import json
import multiprocessing
import tempfile
from pathlib import Path

from benchmarks.http_rehearsal import ROOT, ROLES, start
from sidecoo_subnet.auth import Identity
from sidecoo_subnet.incentive import recompute
from sidecoo_subnet.neurons.wire import signed_post


def main():
    ctx = multiprocessing.get_context("fork")
    validator = Identity.generate()
    tmp = ROOT / ".work/tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tmp) as scratch:
        children = {}
        try:
            for role in ROLES:
                key = validator if role == "validator" else Identity.generate()
                children[role] = start(ctx, role, Path(scratch), key)
            urls = {
                role: "http://127.0.0.1:" + str(child[3])
                for role, child in children.items()
            }
            config = {
                "validator": validator.hotkey,
                "validatorUrl": urls["validator"],
                "warmCatalogCase": "8453-001",
                "miners": {children[r][2]: 100 for r in ROLES[1:]},
                "peers": {children[r][2]: urls[r] for r in ROLES[1:]},
                "commitMs": 15000,
                "revealMs": 7000,
            }
            for _, pipe, *_ in children.values():
                pipe.send(config)
            for _, pipe, *_ in children.values():
                assert pipe.poll(120) and pipe.recv()

            def perform(case):
                return signed_post(
                    validator,
                    urls["validator"],
                    validator.hotkey,
                    "/v1/run",
                    {"roundId": case, "caseId": case},
                    timeout=100,
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(perform, ["live-8453-001", "live-56-001"]))
            results = []
            for event in outcomes:
                rec = recompute(event["transcript"])
                assert rec == event["receipt"]
                results.append(
                    {
                        "caseId": event["caseId"],
                        "status": rec["status"],
                        "allocated": rec["allocated"],
                        "rpcCallsByMiner": sum(
                            v.get("rpcCalls", 0)
                            for v in event["delivery"]["commit"].values()
                        ),
                        "truth": event["transcript"]["truth"]["status"],
                    }
                )
            (ROOT / "evidence/http/forward-rpc.json").write_text(
                json.dumps(
                    {
                        "kind": "local signed dispatch, fresh public EVM RPC reads",
                        "results": results,
                        "rounds": outcomes,
                    },
                    indent=2,
                )
                + "\n"
            )
            assert all(
                x["truth"] == "VERIFIED"
                and x["status"] == "SETTLED"
                and x["rpcCallsByMiner"] == 8
                for x in results
            ), results
            print(
                "2/2 new signed rounds settled using fresh public EVM RPC reads on both chains"
            )
        finally:
            for proc, pipe, *_ in children.values():
                if proc.is_alive():
                    proc.terminate()
                proc.join(5)
                pipe.close()


if __name__ == "__main__":
    main()
