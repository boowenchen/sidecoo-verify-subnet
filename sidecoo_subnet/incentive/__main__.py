"""Recompute a disclosed transcript or convert an exact credit map to chain u16."""

import argparse
import json
from pathlib import Path

from . import quantize, recompute


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["verify", "weights"])
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    if args.action == "verify":
        receipt = recompute(data)
        print(
            json.dumps(
                {
                    "roundId": receipt["roundId"],
                    "status": receipt["status"],
                    "weights": receipt["weights"],
                }
            )
        )
    else:
        print(json.dumps(quantize(data), sort_keys=True))


if __name__ == "__main__":
    main()
