"""Read public Subtensor storage over HTTPS, independently of the signing SDK."""

from __future__ import annotations

import argparse
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

RPC = "https://test.finney.opentensor.ai"
GENESIS = "0x8f9cf856bf558a14440e75569c9e58594757048d7b3a84b5d25f6bd978263105"
REFERENCE_HEIGHT = 8624090
REFERENCE_NETUIDS = {"Tensile": 680, "CycleTithe": 673, "Vantage": 682, "Mona": 677, "Sabi": 683}
ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "evidence" / "testnet"
# Twox128(SubtensorModule) + Twox128(storage item). All map parameters below
# use Identity and unsigned 16-bit little-endian indexes on this runtime.
PALLET = "0x658faa385070e074c85bf6b568cf0555"
FIELDS = {
    "SubnetworkN": "a1048e9d244171852dfe8db314dc68ca",
    "ValidatorPermit": "56af5b07ace59da2c9d7f0d48bc93143",
    "Burn": "01be1755d08418802946bca51b686325",
    "Keys": "9f99a2ce711f3a31b2fc05604c93f179",
    "Weights": "a1e7036061f484bc3048a64b64e35ec4",
    "LegacyWeightsMinStakeRaw": "f222d9d386eee52e21c3269dcb2836c4",
    "TotalNetworks": "5f3bb7bcd0a076a48abf8c256d221721",
    "SubnetLimit": "a336e39c4086c4d5f43b7e6dff8a04f6",
    "NetworkRateLimit": "9432d347db1cb70ce515b7a097bb84d9",
}


def save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf8", newline="\n") as stream:
        json.dump(data, stream, indent=2, sort_keys=True, ensure_ascii=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def read(path: Path):
    return json.loads(path.read_text(encoding="utf8"))


class RPCReader:
    def __init__(self):
        self.calls = []

    def call(self, method, params):
        body = {"jsonrpc": "2.0", "id": len(self.calls) + 1, "method": method, "params": params}
        request = Request(RPC, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        for attempt in range(3):
            try:
                with urlopen(request, timeout=20) as reply:
                    payload = json.load(reply)
                break
            except (URLError, TimeoutError) as error:
                if isinstance(error, HTTPError) and error.code not in (429, 502, 503, 504):
                    raise
                if attempt == 2:
                    raise
                time.sleep(1 + attempt)
        self.calls.append({"request": body, "response": payload})
        if payload.get("id") != body["id"] or "result" not in payload:
            raise RuntimeError(f"Invalid public response for {method}")
        return payload["result"]


def number(value: str) -> int:
    if value is None:
        raise ValueError("Missing stored integer")
    return int.from_bytes(bytes.fromhex(value.removeprefix("0x")), "little")


def split_vec(data: str) -> tuple[int, bytes]:
    payload = bytes.fromhex(data.removeprefix("0x"))
    if not payload:
        raise ValueError("Missing SCALE vector length")
    mode = payload[0] & 3
    if mode == 3:
        raise ValueError("Invalid length for bounded subnet vector")
    nbytes = 1 << mode
    if len(payload) < nbytes:
        raise ValueError("Truncated SCALE compact length")
    return int.from_bytes(payload[:nbytes], "little") >> 2, payload[nbytes:]


def weight_row(data: str | None) -> dict[int, int]:
    if data is None:
        return {}
    count, content = split_vec(data)
    if count * 4 != len(content):
        raise ValueError("Bad SCALE weight row")
    entries = {}
    for i in range(0, len(content), 4):
        uid = int.from_bytes(content[i:i + 2], "little")
        if uid in entries:
            raise ValueError("Duplicate weight destination")
        entries[uid] = int.from_bytes(content[i + 2:i + 4], "little")
    return entries


def key(field: str, *params: int) -> str:
    return PALLET + FIELDS[field] + "".join(i.to_bytes(2, "little").hex() for i in params)


def values(reader, block_hash, keys):
    batch = reader.call("state_queryStorageAt", [keys, block_hash])
    if len(batch) != 1 or batch[0]["block"] != block_hash:
        raise ValueError("Storage reply anchored to a different block")
    result = dict(batch[0]["changes"])
    if set(result) != set(keys) or len(result) != len(batch[0]["changes"]):
        raise ValueError("Missing or duplicated storage entries")
    return [result[k] for k in keys]


def capture_subnet(reader, block_hash, netuid):
    count, permits_raw, burn = values(reader, block_hash, [key(f, netuid) for f in ("SubnetworkN", "ValidatorPermit", "Burn")])
    size = number(count)
    if permits_raw is None:
        permits = []
    else:
        permit_count, permits = split_vec(permits_raw)
        if len(permits) != permit_count or not set(permits) <= {0, 1}:
            raise ValueError("Invalid permit vector")
    roster = []
    for start in range(0, size, 32):
        ids = range(start, min(size, start + 32))
        packed = values(reader, block_hash, [key(f, netuid, uid) for uid in ids for f in ("Keys", "Weights")])
        for offset, uid in enumerate(ids):
            hotkey, raw_row = packed[2 * offset:2 * offset + 2]
            row = weight_row(raw_row)
            roster.append({
                "uid": uid, "hotkeyAccountIdHex": hotkey,
                "validatorPermit": bool(uid < len(permits) and permits[uid]),
                "u16": row, "rowDenominator": sum(row.values()),
            })
    return {"netuid": netuid, "mechanism": 0, "uidBurnRao": number(burn), "neurons": roster}


def anchor(reader, height=None):
    genesis = reader.call("chain_getBlockHash", [0])
    if genesis != GENESIS:
        raise ValueError("Unexpected testnet genesis")
    final_hash = reader.call("chain_getFinalizedHead", [])
    final_header = reader.call("chain_getHeader", [final_hash])
    final_height = int(final_header["number"], 16)
    if height is None:
        return final_height, final_hash
    if not 0 <= height <= final_height:
        raise ValueError("Block is outside finalized history")
    block_hash = reader.call("chain_getBlockHash", [height])
    if block_hash is None or int(reader.call("chain_getHeader", [block_hash])["number"], 16) != height:
        raise ValueError("Invalid historical block")
    return height, block_hash


def observe(directory: Path):
    reader = RPCReader()
    height, block_hash = anchor(reader)
    fields = ["LegacyWeightsMinStakeRaw", "TotalNetworks", "SubnetLimit", "NetworkRateLimit"]
    items = values(reader, block_hash, [key(f) for f in fields])
    quote = reader.call("state_call", ["SubnetRegistrationRuntimeApi_get_network_registration_cost", "0x", block_hash])
    status = {
        "evidenceClass": "public-testnet-read-only", "network": "test", "genesis": GENESIS,
        "source": RPC, "blockNumber": height, "blockHash": block_hash,
        "fetchedUtc": datetime.now(UTC).isoformat(), "subnetCreateCostRao": number(quote),
        "runtimeSpec": reader.call("state_getRuntimeVersion", [block_hash])["specVersion"],
        "parameters": {n: number(v) if v is not None else None for n, v in zip(fields, items)},
        "ourNetuid": None, "ourFinalizedWeightRowsObserved": 0,
        "ownershipStatus": "No team deployment receipt supplied to observer",
    }
    save(directory / "public-head-rpc.json", reader.calls)
    save(directory / "public-head.json", status)
    expected = read(EVIDENCE / "reference-standard.json")
    historical = RPCReader()
    height, block_hash = anchor(historical, REFERENCE_HEIGHT)
    snapshots = {}
    for name, netuid in REFERENCE_NETUIDS.items():
        snap = capture_subnet(historical, block_hash, netuid)
        observed_rows = {str(n["uid"]): sorted(n["u16"].items()) for n in snap["neurons"] if n["u16"]}
        prior_rows = {str(i): sorted(map(tuple, pairs)) for i, pairs in expected["weights"][str(netuid)].items()}
        if observed_rows != prior_rows or block_hash != expected["blockHash"] or height != expected["blockNumber"]:
            raise ValueError(f"Historical comparison mismatch on {name}")
        snapshots[name] = snap
    save(directory / "reference-rows-rpc.json", historical.calls)
    save(directory / "reference-rows.json", {"evidenceClass": "public-competitor-reference", "network": "test",
         "blockNumber": height, "blockHash": block_hash, "subnets": snapshots})
    return status


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=EVIDENCE)
    output = observe(parser.parse_args().out)
    print(f"Testnet finalized {output['blockNumber']} | create {output['subnetCreateCostRao']} rao | five historical subnets matched")
