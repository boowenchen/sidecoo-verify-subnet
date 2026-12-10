"""Dispatch a sealed round using the registered validator and persist its public audit record."""

import argparse
import json
from pathlib import Path

from ..auth import Identity
from .wire import signed_post


def main():
    parser = argparse.ArgumentParser()
    for flag in ("config", "wallet-path", "wallet", "hotkey", "case-id", "output"):
        parser.add_argument("--" + flag, required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    key = Identity.wallet(Path(args.wallet_path), args.wallet, args.hotkey)
    result = signed_post(
        key,
        config["validatorUrl"],
        config["validator"],
        "/v1/run",
        {"caseId": args.case_id},
        timeout=120,
    )
    Path(args.output).write_text(json.dumps(result, indent=2) + "\n")
    print(result["roundId"], result["receipt"]["status"])


if __name__ == "__main__":
    main()
