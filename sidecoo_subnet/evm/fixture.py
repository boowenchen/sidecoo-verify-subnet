"""Bounded, metered EVM RPC replay. Requests and replies use Ethereum wire shapes."""
from __future__ import annotations

from .replay import TRANSFER

SYNC = "0x1c411e9a96e071241c2f21f7726b17ae89e3cab4c78be50e062b03a9fffbbad1"
SWAP = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"
GET_RESERVES = "0x0902f1ac"


def topic_address(address):
    return "0x" + "0" * 24 + address.lower()[2:]


def words(data):
    if not data.startswith("0x") or (len(data) - 2) % 64:
        raise ValueError("invalid ABI tuple")
    return [int(data[i:i + 64], 16) for i in range(2, len(data), 64)]


class SourceUnavailable(Exception):
    pass


class MeteredRPC:
    """Serve the sealed block. Every attempted call, including failure, uses one slot."""
    def __init__(self, case, budget, extra_outage=None):
        self.case = case
        self.budget = budget
        self.extra_outage = extra_outage
        self.calls = []

    def call(self, provider, method, *params):
        if len(self.calls) >= self.budget:
            raise SourceUnavailable("budget exhausted")
        call = {"provider": provider, "method": method, "params": list(params), "status": "OK"}
        self.calls.append(call)
        if self.case["unavailable"] or self.extra_outage == provider:
            call["status"] = "429"
            raise SourceUnavailable("RPC 429")
        observations = self.case["observations"]
        if method == "eth_call":
            target, anchor = params
            block = anchor["blockHash"]
            if anchor.get("requireCanonical") is not True:
                raise ValueError("canonical snapshot required")
            if target["data"] != GET_RESERVES or block not in [self.case["blockHash"], self.case["parentHash"]]:
                raise ValueError("unsealed state query")
            key = "current" if block == self.case["blockHash"] else "parent"
            return observations["state"][target["to"]][key]
        if method == "eth_getTransactionReceipt":
            return observations["receipts"][params[0]]
        if method != "eth_getLogs":
            raise ValueError("unsupported query method")
        query = params[0]
        if query["blockHash"] != self.case["blockHash"] or not isinstance(query["address"], str):
            raise ValueError("a single address and sealed block are required")
        result = []
        for log in observations["logs"]:
            if log["address"] != query["address"]:
                continue
            for index, topic in enumerate(query.get("topics", [])):
                if topic is not None and (index >= len(log["topics"]) or log["topics"][index] != topic):
                    break
            else:
                result.append(log)
        return result

