"""Rebuild a narrowly scoped ERC-20 event from two independent finalized views."""
from __future__ import annotations

import copy
import gzip
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "evidence" / "evm"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def read_gzip(path):
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def load_replays():
    return json.loads((EVIDENCE / "cases.json").read_text(encoding="utf-8"))


def hexbytes(value, length):
    if not isinstance(value, str) or not value.startswith("0x") or len(value) != 2 + length * 2:
        raise ValueError("malformed hex value")
    bytes.fromhex(value[2:])
    return value.lower()


def normalized_log(log):
    data = log["data"]
    if not data.startswith("0x") or len(data) % 2:
        raise ValueError("malformed data")
    bytes.fromhex(data[2:])
    return {
        "address": hexbytes(log["address"], 20),
        "blockHash": hexbytes(log["blockHash"], 32),
        "blockNumber": int(log["blockNumber"], 16),
        "txHash": hexbytes(log["transactionHash"], 32),
        "txIndex": int(log["transactionIndex"], 16),
        "logIndex": int(log["logIndex"], 16),
        "topics": [hexbytes(topic, 32) for topic in log["topics"]],
        "data": data.lower(), "removed": log.get("removed", False),
    }


def verify_source(case, bundle, provider):
    """Canonical headers form a parent-linked path to a mutually finalized anchor."""
    chain = bundle["sources"][provider]
    if int(chain["chainId"]["result"], 16) != case["chainId"]:
        raise ValueError("chain ID mismatch")
    height, anchor = case["blockNumber"], bundle["anchorNumber"]
    final = chain["finalized"]["result"]
    if not height <= anchor <= int(final["number"], 16):
        raise ValueError("unfinalized height")
    expected_hash = bundle["anchorHash"]
    if int(final["number"], 16) == anchor and final["hash"].lower() != expected_hash:
        raise ValueError("finalized head mismatch")
    for number in range(anchor, height - 1, -1):
        header = chain["headers"][str(number)]["result"]
        if int(header["number"], 16) != number or header["hash"].lower() != expected_hash:
            raise ValueError("header ancestry mismatch")
        expected_hash = header["parentHash"].lower()
    if header["hash"].lower() != case["blockHash"]:
        raise ValueError("pinned hash mismatch")
    response = chain["receipts"][case["txHash"]]
    if "error" in response:
        raise ValueError("source unavailable")
    receipt = response["result"]
    tx_index = int(receipt["transactionIndex"], 16)
    if (int(receipt["status"], 16) != 1 or receipt["blockHash"].lower() != case["blockHash"]
            or int(receipt["blockNumber"], 16) != height or receipt["transactionHash"].lower() != case["txHash"]
            or not 0 <= tx_index < len(header["transactions"]) or header["transactions"][tx_index].lower() != case["txHash"]):
        raise ValueError("receipt identity mismatch")
    logs = [normalized_log(entry) for entry in receipt["logs"]]
    if any(entry["removed"] or entry["blockHash"] != case["blockHash"] or entry["txHash"] != case["txHash"]
           or entry["blockNumber"] != height or entry["txIndex"] != tx_index for entry in logs):
        raise ValueError("log identity mismatch")
    indices = [log["logIndex"] for log in logs]
    if not indices or indices != list(range(indices[0], indices[0] + len(indices))):
        raise ValueError("incomplete or unordered receipt")
    selected = next((log for log in logs if log["logIndex"] == case["logIndex"]), None)
    if selected is None:
        raise ValueError("selected log missing")
    topics = selected["topics"]
    if (len(topics) != 3 or topics[0] != TRANSFER or any(topic[2:26] != "0" * 24 for topic in topics[1:])
            or len(selected["data"]) != 66 or selected["address"] != case["asset"]):
        raise ValueError("selected event outside scope")
    fact = {
        "chainId": case["chainId"], "blockHash": case["blockHash"], "txHash": case["txHash"],
        "logIndex": case["logIndex"], "factType": "erc20.transfer",
        "asset": selected["address"], "from": "0x" + topics[1][-40:],
        "to": "0x" + topics[2][-40:], "amountRaw": str(int(selected["data"], 16)),
    }
    return fact, digest({"blockHash": case["blockHash"], "txHash": case["txHash"], "status": 1, "logs": logs})


def replay_case(case, fault=None, bundle=None):
    if bundle is None:
        bundle = read_gzip(EVIDENCE / f"chain-{int(case['chainId'])}.json.gz")
    providers = tuple(bundle["sources"])
    if len(providers) != 2:
        raise ValueError("expected two separately operated sources")
    if fault:
        bundle = copy.deepcopy(bundle)
        secondary = bundle["sources"][providers[1]]
        if fault == "429":
            secondary["receipts"][case["txHash"]] = {"error": {"code": 429}}
        elif fault == "fork":
            secondary["headers"][str(case["blockNumber"])]["result"]["hash"] = "0x" + "f" * 64
        elif fault == "missing-log":
            logs = secondary["receipts"][case["txHash"]]["result"]["logs"]
            logs[:] = [x for x in logs if int(x["logIndex"], 16) != case["logIndex"]]
        else:
            raise ValueError("unknown fault")
    try:
        left, right = [verify_source(case, bundle, p) for p in providers]
        if left != right:
            raise ValueError("sources disagree")
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        return {"status": "UNKNOWN", "reason": str(exc), "facts": [], "digest": None, "penalize": False}
    fact, receipt_digest = left
    return {"status": "VERIFIED", "reason": "two matching finalized receipts", "facts": [fact],
            "digest": receipt_digest, "penalize": False}

