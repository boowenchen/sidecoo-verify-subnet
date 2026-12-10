"""Exercise the real unauthenticated consumer route for three finalized pool decisions."""

import json
import tempfile
import threading
import urllib.request
from pathlib import Path

from sidecoo_subnet.auth import Identity
from sidecoo_subnet.evm.pool import load_pool_cases
from sidecoo_subnet.neurons.server import HttpServer, Node

ROOT = Path(__file__).resolve().parents[1]


def run():
    identity = Identity.generate()
    tmp = ROOT / ".work/tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    results = []
    with tempfile.TemporaryDirectory(dir=tmp) as state:
        node = Node(
            "validator",
            identity,
            {"validator": identity.hotkey, "miners": {}},
            Path(state),
        )
        with HttpServer(("127.0.0.1", 0), node) as server:
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                for case in load_pool_cases():
                    route = "/v1/evidence/" + case["caseId"]
                    with urllib.request.urlopen(
                        "http://127.0.0.1:" + str(server.server_port) + route,
                        timeout=45,
                    ) as res:
                        data = json.load(res)
                    v = data["verification"]
                    assert v["status"] == "VERIFIED" and v["facts"]
                    decision = (
                        "escalate net outflow"
                        if any(f["factType"] == "pool.net_outflow" for f in v["facts"])
                        else "close single-swap outflow alert"
                    )
                    results.append(
                        {
                            "who": "team-operated rehearsal monitor",
                            "route": route,
                            "status": res.status,
                            "decision": decision,
                            "receipt": data,
                        }
                    )
            finally:
                server.shutdown()
                t.join(5)
    out = ROOT / "evidence/http/consumer-pools.json"
    out.write_text(
        json.dumps(
            {"ownUse": True, "independentAdoptions": 0, "requests": results}, indent=2
        )
        + "\n"
    )
    print(f"{len(results)} consumer HTTP responses verified")


if __name__ == "__main__":
    run()
