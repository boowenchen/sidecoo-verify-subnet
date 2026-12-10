"""Finality-pinned SDK reads and test-only signing. All amounts are integer rao."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
from contextlib import asynccontextmanager, contextmanager
from fractions import Fraction
from importlib.metadata import version
from pathlib import Path

from .observer import EVIDENCE, GENESIS, ROOT, RPCReader, anchor, capture_subnet, read, save

ROLES = ("validator", "state", "flow", "receipt")
RUNTIME = ROOT / ".work" / "testnet"
TEST_WSS = "wss://test.finney.opentensor.ai:443"


class Pending(Exception):
    """Chain or operator prerequisites are pending; exit 75 allows a safe resume."""


def digest(value) -> str:
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def published_ip(text: str) -> str:
    value = ipaddress.ip_address(text)
    if not value.is_global or value.is_multicast:
        raise ValueError("ServeAxon requires an externally reachable unicast IP")
    return str(value)


def addresses(wallet_path, name):
    import bittensor as bt

    wallets = {role: bt.Wallet(name=name, hotkey=role, path=str(wallet_path)) for role in ROLES}
    try:
        owner = wallets["validator"].coldkeypub.ss58_address
        hotkeys = {role: wallet.hotkeypub.ss58_address for role, wallet in wallets.items()}
    except FileNotFoundError as exc:
        raise Pending("Public key companions missing; initialize the dedicated testnet wallet first") from exc
    if len(set(hotkeys.values())) != len(ROLES):
        raise ValueError("Four distinct role hotkeys are required")
    return wallets, owner, hotkeys


def bind_cache():
    cache = RUNTIME / "sdk-cache"
    cache.mkdir(parents=True, exist_ok=True)
    os.environ["BITTENSOR_RUNTIME_CACHE_DIR"] = str(cache / "runtime")
    os.environ["BTCLI_TOKEN_SYMBOLS_CACHE"] = str(cache / "symbols.json")
    os.environ["BTCLI_SUBNET_NAMES_CACHE"] = str(cache / "names.json")


@asynccontextmanager
async def test_client():
    bind_cache()
    import bittensor as bt

    if version("bittensor") != "11.3.8":
        raise RuntimeError("Expected the pinned bittensor 11.3.8 SDK")
    async with bt.Client(TEST_WSS, fallback_endpoints=[], archive_endpoints=[]) as client:
        genesis = await client.block_info(0)
        if not genesis or genesis.hash != GENESIS:
            raise RuntimeError("Refusing a chain with a different genesis")
        yield client


def raw_row(reader, netuid, block, validator_uid):
    _, block_hash = anchor(reader, block)
    roster = capture_subnet(reader, block_hash, netuid)["neurons"]
    if not 0 <= validator_uid < len(roster):
        raise ValueError("Validator UID unavailable at pinned block")
    return block_hash, roster[validator_uid], roster


async def at_final(client):
    return await client.at(await client.finalized_block())


async def graph(view, netuid):
    from bittensor.metagraph import fetch

    value = await fetch(view, netuid, commitments=False)
    if value is None:
        raise ValueError("NetUID absent at pinned block")
    return value


async def submit(client, intent, wallet):
    response = await client.execute(intent, wallet, wait_for_inclusion=True, wait_for_finalization=True)
    response.raise_for_failure()
    if not response.extrinsic_id or not response.block_hash:
        raise RuntimeError("Missing finalized extrinsic coordinates")
    height = int(response.extrinsic_id.split("-")[0])
    return {"action": intent.op, "extrinsicId": response.extrinsic_id, "blockHash": response.block_hash,
            "blockNumber": height, "netuid": response.data.get("netuid"), "revealRound": response.data.get("reveal_round")}


class Journal:
    """Persist before signing. Ambiguous submissions are resolved against finalized state."""

    def __init__(self, path, identity):
        self.path = Path(path)
        self.data = read(path) if self.path.exists() else {"identity": identity, "actions": {}}
        if self.data["identity"] != identity:
            raise ValueError("Journal belongs to different hotkeys, coldkey or chain")

    async def apply(self, label, satisfied, send):
        record = self.data["actions"].get(label, {})
        if satisfied:
            return record.get("receipt")
        if record:
            raise Pending(f"Prior {label} is recorded; reconcile its finalized receipt before sending again")
        self.data["actions"][label] = {"state": "submitting"}
        save(self.path, self.data)
        from bittensor import ChainError

        try:
            receipt = await send()
        except ChainError as exc:
            # A failed finalized dispatch or a known rejection has no effect.
            if getattr(exc, "name", None):
                self.data["actions"].pop(label)
                save(self.path, self.data)
            raise
        self.data["actions"][label].update(state="finalized", receipt=receipt)
        save(self.path, self.data)
        return receipt


@contextmanager
def exclusive(directory):
    import fcntl

    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "operator.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Pending("Another deployment or settlement is in progress") from exc
        yield


async def eligibility(client, view, netuid):
    import bittensor as bt

    st = bt.storage.SubtensorModule
    cr, floor, cap, version_key, min_stake, epoch, sched, active, delay = await asyncio.gather(
        view.read("commit_reveal_enabled", netuid=netuid),
        view.query(st.MinAllowedWeights, [netuid]), view.query(st.MaxWeightsLimit, [netuid]),
        view.query(st.WeightsVersionKey, [netuid]),
        view.query(st.StakeThreshold),
        view.read("epoch_status", netuid=netuid), view.read("subnet_start_schedule", netuid=netuid),
        view.read("subnet_state", netuid=netuid), view.query(st.StartCallDelay),
    )
    # The current runtime reads configurable StartCallDelay; the SDK convenience
    # schedule uses its InitialStartCallDelay default. Keep both in evidence.
    if delay is not None:
        sched["sdkDefaultStartDelay"] = sched["start_call_delay"]
        sched.update(start_call_delay=int(delay), earliest_start_block=sched["registered_at"] + int(delay))
    return {"commitReveal": bool(cr), "minAllowedWeights": int(floor or 0),
            "maxWeightLimitU16": int(cap), "weightsVersionKey": int(version_key or 0),
            "stakeThresholdRao": int(min_stake or 0), "epoch": epoch, "schedule": sched,
            "lifecycle": active.value if active else None}


async def inspect_sdk(directory, netuid=673):
    async with test_client() as client:
        view = await at_final(client)
        g, terms, fee, info = await asyncio.gather(graph(view, netuid), eligibility(client, view, netuid),
            view.read("subnet_registration_cost"), view.block_info())
        raw = RPCReader()
        _, reference_hash = anchor(raw, view.block)
        if reference_hash != info.hash:
            raise ValueError("SDK/HTTP finalized anchor mismatch")
        independent = capture_subnet(raw, info.hash, netuid)
        from bittensor.sp_core import ss58_decode
        rows = await view.query_map(__import__("bittensor").storage.SubtensorModule.Weights, [netuid])
        by_uid = {int(uid): {int(i): int(w) for i, w in weights} for uid, weights in rows}
        for n in g.neurons:
            observed = independent["neurons"][n.uid]
            if (observed["u16"] != by_uid.get(n.uid, {}) or observed["validatorPermit"] != n.validator_permit
                or observed["hotkeyAccountIdHex"] != "0x" + bytes(ss58_decode(n.hotkey)).hex()):
                raise ValueError("Raw storage and SDK metagraph disagree")
        report = {"network": "test", "evidenceClass": "public-competitor-reference", "netuid": netuid,
                  "sdk": version("bittensor"), "blockNumber": view.block, "blockHash": info.hash,
                  "subnetCreateCostRao": fee.rao, "conditions": terms, "mechanism": 0,
                  "neurons": [{"uid": n.uid, "hotkey": n.hotkey, "permit": n.validator_permit,
                       "stakeRao": n.total_stake.rao, "servedEndpoint": n.axon, "u16": by_uid.get(n.uid,{})} for n in g.neurons]}
        save(directory / "sdk-metagraph.json", report)
        save(directory / "sdk-metagraph-rpc.json", raw.calls)
        return report


def planned_row(credits, registered, validator, minimum, maximum):
    from bittensor.intents.weights import clip_to_max_weight, normalize

    if validator in credits and Fraction(credits[validator]) > 0:
        raise ValueError("Self-weight cannot represent miner evidence")
    items = []
    for address, value in credits.items():
        q = Fraction(str(value))
        if q < 0 or address not in registered:
            raise ValueError("Unknown recipient or negative credit")
        if q:
            items.append((registered[address], q))
    if not items:
        raise Pending("No payable evidence; no weights will be submitted")
    items.sort()
    uids = [uid for uid, _ in items]
    if len(set(uids)) != len(uids):
        raise ValueError("Two hotkeys mapped to one UID")
    floats = [float(q) for _, q in items]
    if maximum < 65535:
        floats = clip_to_max_weight(floats, maximum / 65535)
    kept, weights = normalize(uids, floats)
    if len(kept) < minimum or max(weights) * 65535 > maximum * sum(weights) + 65535:
        raise Pending("Round cannot satisfy the current subnet weight limits")
    return {str(i): w for i, w in zip(kept, weights)}, items


def checked_round(doc, validator):
    from sidecoo_subnet.incentive import recompute

    transcript = doc["transcript"]
    if not transcript.get("attestation"):
        raise ValueError("Missing validator attestation")
    verified = recompute(transcript, trusted_validator=validator)
    if verified != doc["receipt"] or verified["credits"] != doc["credits"]:
        raise ValueError("Settlement differs from recomputed signed round")
    if verified.get("roundId") != doc["roundId"]:
        raise ValueError("Round ID differs from recomputed receipt")
    signer = transcript["descriptor"]["validator"]
    if signer != validator:
        raise ValueError("Round attestation does not belong to the signing validator")


def verify_row(expected, actual, tolerance=1):
    expected = {int(k): v for k, v in expected.items() if v}
    actual = {int(k): v for k, v in actual.items() if v}
    if not expected or set(expected) != set(actual):
        return False
    return max(abs(actual[i] - expected[i]) for i in expected) <= tolerance
