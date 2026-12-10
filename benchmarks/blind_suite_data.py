"""Construct paired latent ledgers and ABI fixtures. This module has no miner imports."""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import random
import secrets
from pathlib import Path

from sidecoo_subnet.evm.fixture import SWAP, SYNC, TRANSFER, topic_address
from sidecoo_subnet.evm.replay import ROOT, canonical, digest

BLIND = ROOT / "evidence" / "blind" / "v2"
FAMILIES = ["reserve", "flow", "swap"]


def abi(*values):
    return "0x" + "".join(f"{value:064x}" for value in values)


def make_group(rng, index, positive, prefix, unavailable):
    def hex_id(size):
        return "0x" + rng.randbytes(size).hex()
    height = (2_000_000 if prefix == "dev" else 3_000_000) + index
    block_hash, parent = hex_id(32), hex_id(32)
    txs = [hex_id(32) for _ in range(6)]
    chain = rng.choice([56, 8453])
    focus_family = FAMILIES[index % 3]
    indices = list(range(3))
    watches, states, logs, expected = [], {}, [], []
    for i in indices:
        pool, asset, party = hex_id(20), hex_id(20), hex_id(20)
        threshold = rng.randint(5000, 5_000_000)
        watch = {"pool":pool, "asset":asset, "threshold":str(threshold), "txHash":txs[2 * i]}
        watches.append(watch)
        active = set()
        if i == 0 and positive:
            active.add(focus_family)
            if index % 2 == 0:
                active.add(FAMILIES[(index + 1) % 3])
            if index % 6 == 0:
                active.update(FAMILIES)
        elif i > 0 and rng.randrange(32) == 0:
            active.add(rng.choice(FAMILIES))
        def amount(name):
            if name in active:
                return threshold + rng.randrange(0, 2 * threshold)
            return rng.choice([0, threshold - 1, rng.randrange(threshold)])
        def log(tx, contract, topics, data):
            idx = len(logs)
            entry = {"address":contract,"topics":topics,"data":data,"blockHash":block_hash,
                     "blockNumber":hex(height),"transactionHash":tx,"transactionIndex":hex(txs.index(tx)),
                     "logIndex":hex(idx),"removed":False}
            logs.append(entry)
            return {"chainId":chain,"blockHash":block_hash,"txHash":tx,"logIndex":idx}
        drop, net, swapout = amount("reserve"), amount("flow"), amount("swap")
        before, other = rng.randint(4, 12) * threshold, rng.randint(4, 12) * threshold
        after = before - drop
        timestamp = 1_800_000_000 + index
        states[pool] = {"parent":abi(before, other, timestamp - 2), "current":abi(after, other + 1, timestamp)}
        case_tx, tail_tx = txs[2*i:2*i+2]
        paid_in = rng.randint(1, threshold)
        swap_id = log(case_tx, pool, [SWAP, topic_address(party), topic_address(pool)], abi(0, paid_in, swapout, 0))
        if "swap" in active:
            expected.append({**swap_id,"factType":"pool.swap_output","pool":pool,"amountRaw":str(swapout),"input1Raw":str(paid_in)})
        rebound = rng.randint(1, threshold)
        self_transfer = rng.randint(1, threshold)
        log(case_tx, asset, [TRANSFER,topic_address(pool),topic_address(pool)], abi(self_transfer))
        log(case_tx, asset, [TRANSFER,topic_address(party),topic_address(pool)], abi(rebound))
        log(case_tx, asset, [TRANSFER,topic_address(party),topic_address(asset)], abi(threshold * 3))
        flow_id = log(tail_tx, asset, [TRANSFER,topic_address(pool),topic_address(party)], abi(net + rebound))
        if "flow" in active:
            expected.append({**flow_id,"factType":"pool.net_outflow","pool":pool,"asset":asset,
                             "amountRaw":str(net),"grossOutRaw":str(net + rebound + self_transfer),
                             "grossInRaw":str(rebound + self_transfer)})
        sync_id = log(tail_tx, pool, [SYNC], abi(after, other + 1))
        if "reserve" in active:
            expected.append({**sync_id,"factType":"pool.reserve_decrease","pool":pool,
                             "reserveBeforeRaw":str(before),"reserveAfterRaw":str(after)})
    receipts = {tx:{"status":"0x1","transactionHash":tx,"blockHash":block_hash,"blockNumber":hex(height),
                    "transactionIndex":hex(j),"logs":[row for row in logs if row["transactionHash"] == tx]}
                for j,tx in enumerate(txs)}
    rng.shuffle(logs)
    case = {"kind":"synthetic-window","tapeVersion":2,"caseId":hex_id(12),"chainId":chain,"blockNumber":height,
            "blockHash":block_hash,"parentHash":parent,"txHash":txs[0],"pool":watches[0]["pool"],
            "asset":watches[0]["asset"], "watches":watches,"transactions":txs, "unavailable":unavailable,
            "observations":{"state":states,"receipts":receipts,"logs":logs}}
    return case, {"caseId":case["caseId"],"positive":positive,"family":focus_family,"facts":expected,
                  "scopeDigest":digest([case["chainId"], block_hash, watches[0], states, receipts])}


def save_zip(path, content):
    path.write_bytes(gzip.compress(canonical(content), mtime=0))


def filehash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def seal():
    target = BLIND / "commitment.json"
    if target.exists():
        raise SystemExit("sealed group already exists; replay the existing commitment")
    seed = secrets.token_hex(24)
    rng = random.Random(seed)
    cases, labels, dev = [], [], []
    for prefix, count in [("dev", 12), ("blind", 200)]:
        for index in range(count):
            positive = index < count // 2
            unavailable = prefix == "blind" and index % (count // 2) < 4
            case, label = make_group(rng, index, positive, prefix, unavailable)
            if prefix == "dev":
                dev.append({"case":case,"label":label})
            else:
                cases.append(case)
                labels.append(label)
    rng.shuffle(cases)
    rng.shuffle(labels)
    save_zip(BLIND / "cases.json.gz", cases)
    save_zip(BLIND / "dev.json.gz", dev)
    save_zip(BLIND / "oracle-opening.json.gz", {"generationSeed":seed,"labels":labels})
    names = ["cases.json.gz", "dev.json.gz", "oracle-opening.json.gz", "design.json"]
    files = {name:filehash(BLIND / name) for name in names}
    receipt = {"version":1,"sealedUtc":dt.datetime.now(dt.timezone.utc).isoformat(),"groups":len(cases),
               "oracleCommitment":files["oracle-opening.json.gz"],"files":files}
    target.write_text(json.dumps(receipt, indent=2)+"\n", encoding="utf-8")
    print(f"Sealed {len(cases)} blind cases; public dataset sha256 {files['cases.json.gz']}.")

