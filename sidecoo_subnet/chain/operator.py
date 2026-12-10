"""Resumable registration, role startup and commit/reveal reconciliation."""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from .observer import EVIDENCE, GENESIS, ROOT, RPCReader, read, save
from .testnet import (ROLES, RUNTIME, Journal, Pending, addresses, at_final, checked_round,
                      digest, eligibility, graph, planned_row, published_ip, raw_row,
                      submit, test_client, verify_row)


def endpoint(ip, port):
    return f"[{ip}]:{port}" if ipaddress.ip_address(ip).version == 6 else f"{ip}:{port}"


async def owned_netuid(view, owner, validator, requested):
    import bittensor as bt
    st = bt.storage.SubtensorModule
    if requested is not None:
        cold, hot = await asyncio.gather(view.query(st.SubnetOwner, [requested]), view.query(st.SubnetOwnerHotkey, [requested]))
        if (str(cold), str(hot)) != (owner, validator):
            raise ValueError("Requested NetUID does not belong to the configured owner and validator")
        return requested
    matches = [int(uid) for uid, hot in await view.query_map(st.SubnetOwnerHotkey) if str(hot) == validator]
    owned = [uid for uid in matches if str(await view.query(st.SubnetOwner, [uid])) == owner]
    if len(owned) > 1:
        raise ValueError("Choose the owned subnet with --netuid")
    return owned[0] if owned else None


async def readiness(args, client, wallets, owner, hotkeys, journal):
    import bittensor as bt
    from bittensor.intents import BurnedRegister, RegisterSubnet, ServeAxon, SetHyperparameter, StartCall
    from bittensor.intents.staking import AddStake

    validator = wallets["validator"]
    view = await at_final(client)
    netuid = await owned_netuid(view, owner, hotkeys["validator"], args.netuid)
    if netuid is None:
        quote, balance = await asyncio.gather(view.read("subnet_registration_cost"), view.read("balance", coldkey_ss58=owner))
        if quote.rao > args.max_create_rao or balance.rao <= quote.rao:
            raise Pending(f"Creation quote {quote.rao} test rao; coldkey balance {balance.rao} rao; fees also apply")
        receipt = await journal.apply("create", False, lambda: submit(client, RegisterSubnet(), validator))
        netuid = receipt["netuid"]
        if netuid is None:
            raise Pending("Creation is queued; recover the assigned NetUID on the next finalized check")
    view = await at_final(client)
    await owned_netuid(view, owner, hotkeys["validator"], netuid)
    terms = await eligibility(client, view, netuid)
    if terms["lifecycle"] not in {"registered", "started"}:
        raise Pending("Subnet is outside its operating lifecycle")
    if terms["lifecycle"] != "started":
        earliest = terms["schedule"]["earliest_start_block"]
        if view.block < earliest:
            raise Pending(f"Created NetUID {netuid}; activation is available at finalized block {earliest}")
        await journal.apply("start", False, lambda: submit(client, StartCall(netuid), validator))
    if not terms["commitReveal"]:
        await journal.apply("enable-commit-reveal", False, lambda: submit(client,
            SetHyperparameter(netuid, "commit_reveal_weights_enabled", True), validator))

    for index, role in enumerate(ROLES):
        sender, hotkey = wallets[role], hotkeys[role]
        state = await at_final(client)
        registered = await state.read("uid", hotkey_ss58=hotkey, netuid=netuid)
        if registered is None:
            burn, balance = await asyncio.gather(state.read("burn", netuid=netuid), state.read("balance", coldkey_ss58=owner))
            if burn.rao > args.max_uid_burn_rao or balance.rao <= burn.rao:
                raise Pending(f"{role} registration quote {burn.rao} test rao; coldkey balance {balance.rao} rao")
            await journal.apply(f"register/{role}", False, lambda: submit(client, BurnedRegister(netuid, hotkey), validator))
        g = await graph(await at_final(client), netuid)
        neuron = g.by_hotkey(hotkey)
        if neuron is None:
            raise Pending(f"{role} registration is awaiting finalized membership")
        amount = args.validator_stake_rao if index == 0 else args.miner_stake_rao
        if amount > 0 and neuron.total_stake.rao == 0:
            await journal.apply(f"initial-stake/{role}", False, lambda: submit(client,
                AddStake(hotkey_ss58=hotkey, netuid=netuid, amount_tao=bt.rao(amount)), validator))
        port = args.base_port + index
        advertised = endpoint(args.public_ip, port)
        await journal.apply(f"serve/{role}/{advertised}", neuron.axon == advertised,
                            lambda: submit(client, ServeAxon(netuid, args.public_ip, port), sender))
    view = await at_final(client)
    current = await graph(view, netuid)
    terms = await eligibility(client, view, netuid)
    info = await view.block_info()
    members = {}
    for i, (role, hotkey) in enumerate(hotkeys.items()):
        n = current.by_hotkey(hotkey)
        if n is None or n.axon != endpoint(args.public_ip, args.base_port + i):
            raise Pending(f"{role} ServeAxon is awaiting finalized confirmation")
        members[role] = {"hotkey": hotkey, "uid": n.uid, "permit": n.validator_permit,
                         "admissionStakeUnits": n.total_stake.rao, "endpoint": n.axon}
    if not terms["commitReveal"]:
        raise Pending("Subnet commit-reveal is awaiting enablement")
    return {"network": "test", "genesis": GENESIS, "netuid": netuid, "owner": owner,
            "blockNumber": view.block, "blockHash": info.hash, "roles": members, "conditions": terms,
            "mechanism": 0, "evidenceClass": "testnet-registered", "weightStatus": "NO_VERIFIED_REVEAL"}


def role_config(manifest, base_port):
    members = manifest["roles"]
    loopback = "[::1]" if members["validator"]["endpoint"].startswith("[") else "127.0.0.1"
    miners = {members[role]["hotkey"]: members[role]["admissionStakeUnits"] for role in ROLES[1:]}
    if any(stake <= 0 for stake in miners.values()):
        raise Pending("Fund or delegate a positive frozen stake to each mining hotkey before paid rounds")
    return {"validator": members["validator"]["hotkey"], "validatorUrl": f"http://{loopback}:{base_port}",
            "miners": miners, "peers": {members[role]["hotkey"]: f"http://{loopback}:{base_port+i}" for i, role in enumerate(ROLES) if i},
            "admissionBlockHash": manifest["blockHash"], "admissionBlock": manifest["blockNumber"],
            "netuid": manifest["netuid"], "stateDir": str(RUNTIME / "neuron-state")}


def probe(url, role, hotkey):
    from json import load
    try:
        with build_opener(ProxyHandler({})).open(url + "/health", timeout=2) as resp:
            doc = load(resp)
    except (URLError, TimeoutError):
        return False
    if (doc.get("role"), doc.get("hotkey")) != (role, hotkey):
        raise ValueError("Port already serves a different role or signing key")
    return True


def services(args, manifest, config_path):
    launched = []
    ipv6 = ipaddress.ip_address(args.public_ip).version == 6
    bind, loopback = ("::", "[::1]") if ipv6 else ("0.0.0.0", "127.0.0.1")
    try:
        for i, role in enumerate(ROLES):
            port = args.base_port + i
            url = f"http://{loopback}:{port}"
            hotkey = manifest["roles"][role]["hotkey"]
            if probe(url, role, hotkey):
                continue
            proc = subprocess.Popen([sys.executable, "-m", "sidecoo_subnet.neurons.server", "--role", role,
                "--wallet-path", str(args.wallet_path), "--wallet", args.wallet, "--hotkey", role, "--host", bind,
                "--port", str(port), "--config", str(config_path)], cwd=ROOT, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            launched.append(proc)
            for _ in range(60):
                if proc.poll() is not None:
                    raise RuntimeError(f"{role} process exited during startup")
                if probe(url, role, hotkey):
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError(f"{role} health check timed out")
        return {role: "local-health-verified" for role in ROLES}
    except BaseException:
        for child in launched:
            child.terminate()
        raise


async def deploy(args):
    args.public_ip = published_ip(args.public_ip)
    if not 1 <= args.base_port <= 65532 or min(args.max_create_rao, args.max_uid_burn_rao, args.validator_stake_rao, args.miner_stake_rao) < 0:
        raise ValueError("Invalid port or testnet amounts")
    wallets, owner, hotkeys = addresses(args.wallet_path, args.wallet)
    identity = {"genesis": GENESIS, "coldkey": owner, "roles": hotkeys}
    journal = Journal(RUNTIME / f"deploy-{digest(identity)[:16]}.json", identity)
    async with test_client() as client:
        manifest = await readiness(args, client, wallets, owner, hotkeys, journal)
    save(EVIDENCE / "deployment.json", manifest)
    config_path = RUNTIME / "roles.json"
    config = role_config(manifest, args.base_port)
    if config_path.exists():
        previous = read(config_path)
        # Persistent processes retain their configuration. Preserve the
        # admission snapshot across restarts until the operator changes roster.
        if previous["validator"] == config["validator"] and previous["miners"].keys() == config["miners"].keys() and previous["peers"] == config["peers"] and previous["netuid"] == config["netuid"]:
            config = previous
        else:
            raise ValueError("Existing local neuron roster differs; use a separate deployment directory")
    save(config_path, config)
    manifest["processes"] = services(args, manifest, config_path)
    manifest["admissionSnapshot"] = {"block": config["admissionBlock"], "hash": config["admissionBlockHash"], "units": config["miners"]}
    save(EVIDENCE / "deployment.json", manifest)
    return manifest


async def queue(view, netuid, hotkey):
    pending = await view.read("timelocked_weight_commits", netuid=netuid, mechid=0)
    return [r for group in pending.values() for r in group if r["hotkey"] == hotkey]


async def check_admission(client, netuid, doc, snapshot):
    if snapshot["block"] > await client.finalized_block():
        raise ValueError("Admission block is not finalized")
    view = await client.at(snapshot["block"])
    info, roster = await asyncio.gather(view.block_info(), graph(view, netuid))
    desc = doc["transcript"]["descriptor"]
    if info.hash != snapshot["hash"] or int(info.timestamp.timestamp() * 1000) > desc["openedMs"]:
        raise ValueError("Admission block hash or pre-challenge time mismatch")
    if desc["admission"] != snapshot["units"]:
        raise ValueError("Signed admission differs from the frozen snapshot")
    for hotkey, units in desc["admission"].items():
        neuron = roster.by_hotkey(hotkey)
        if neuron is None or units != neuron.total_stake.rao or units <= 0:
            raise ValueError("Frozen admission disagrees with finalized miner stake")


def commit_path(netuid, hotkey, round_id):
    return RUNTIME / "weights" / (digest([netuid, hotkey, round_id]) + ".json")


def ciphertext_hash(value):
    if isinstance(value, str):
        value = bytes.fromhex(value[2:]) if value.startswith("0x") else bytes(json.loads(value))
    return "0x" + hashlib.blake2b(bytes(value), digest_size=32).hexdigest()


def journaled_commit(journal, **kwargs):
    from bittensor.intents import CommitWeights

    class CaptureBeforeSigning:
        def __init__(self, substrate):
            self.substrate = substrate

        def __getattr__(self, name):
            return getattr(self.substrate, name)

        async def compose(self, call):
            if call.function == "commit_timelocked_mechanism_weights":
                entry = journal.data["actions"]["commit"]
                prepared = entry.setdefault("prepared", {})
                prepared[ciphertext_hash(call.params["commit"])] = int(call.params["reveal_round"])
                save(journal.path, journal.data)
            return await self.substrate.compose(call)

    class DurableCommit(CommitWeights):
        async def build(self, substrate, wallet):
            return await super().build(CaptureBeforeSigning(substrate), wallet)

    return DurableCommit(**kwargs)


async def recover_commit(client, view, netuid, validator, uid, journal, extra_block=None):
    import bittensor as bt

    action = journal.data["actions"]["commit"]
    prepared = action.get("prepared", {})
    if not prepared:
        # The SDK did not reach call composition. A signature could not be sent.
        journal.data["actions"].pop("commit")
        save(journal.path, journal.data)
        return False
    latest = await view.query(bt.storage.SubtensorModule.LastUpdate, [netuid])
    candidates = {r["commit_block"] for r in await queue(view, netuid, validator)}
    if latest and uid < len(latest):
        candidates.add(int(latest[uid]))
    if extra_block is not None:
        candidates.add(extra_block)
    for height in sorted(candidates):
        if not journal.data["preflightBlock"] <= height <= view.block:
            continue
        at = await client.at(height)
        for record in await at.query(bt.storage.System.Events):
            event = record.get("event", {})
            if event.get("module_id") != "SubtensorModule" or event.get("event_id") != "TimelockedWeightsCommitted":
                continue
            fields = event["attributes"]
            fields = list(fields.values()) if isinstance(fields,dict) else fields
            if len(fields) != 4 or (fields[0],int(fields[1]),prepared.get(fields[2])) != (validator,netuid,int(fields[3])):
                continue
            info = await at.block_info()
            result = {"action":"commit_weights", "netuid":netuid, "extrinsicId":f"{height}-{record['extrinsic_idx']:04d}",
                      "blockHash":info.hash, "blockNumber":height, "revealRound":int(fields[3])}
            action.update(state="finalized",receipt=result)
            save(journal.path,journal.data)
            return True
    raise Pending("Awaiting the original ciphertext in finalized history; --recover-block can pin its inclusion height")


async def commit(args):
    import bittensor as bt
    wallet = bt.Wallet(name=args.wallet, hotkey=args.hotkey, path=str(args.wallet_path))
    validator = wallet.hotkeypub.ss58_address
    doc = read(args.vector)
    checked_round(doc, validator)
    cfg = read(args.config)
    if cfg["netuid"] != args.netuid or cfg["validator"] != validator:
        raise ValueError("Deployment config disagrees with selected subnet or validator")
    frozen = {"block":cfg["admissionBlock"], "hash":cfg["admissionBlockHash"], "units":cfg["miners"]}
    path = commit_path(args.netuid, validator, doc["roundId"])
    journal = Journal(path, {"genesis": GENESIS, "netuid": args.netuid, "validator": validator,
                             "roundId": doc["roundId"], "transcriptDigest": digest(doc)})
    async with test_client() as client:
        view = await at_final(client)
        g = await graph(view, args.netuid)
        v = g.by_hotkey(validator)
        previous = journal.data["actions"].get("commit", {})
        if previous.get("state") == "finalized":
            return path
        if previous and await recover_commit(client, view, args.netuid, validator, journal.data["validatorUid"],
                                             journal, getattr(args,"recover_block",None)):
            return path
        if v is None or not v.validator_permit:
            raise Pending("Validator permit pending at finalized block")
        if await queue(view, args.netuid, validator):
            raise Pending("A previous validator commitment is waiting for drand; reconcile it first")
        registered = {n.hotkey: n.uid for n in g.neurons}
        terms = await eligibility(client, view, args.netuid)
        if not terms["commitReveal"]:
            raise Pending("Testnet commit-reveal is disabled")
        expected, items = planned_row(doc["credits"], registered, validator, terms["minAllowedWeights"], terms["maxWeightLimitU16"])
        if set(doc["credits"]) != set(cfg["miners"]):
            raise ValueError("Receipt roster differs from the deployed admission map")
        await check_admission(client, args.netuid, doc, frozen)
        journal.data.update(preflightBlock=view.block, expected=expected, terms=terms, validatorUid=v.uid,
                            recipients={k: registered[k] for k in doc["credits"]}, round=doc, admission=frozen)
        await journal.apply("commit", False, lambda: submit(client, journaled_commit(journal,netuid=args.netuid,
            uids=[i for i,_ in items], weights=[float(q) for _,q in items], version_key=terms["weightsVersionKey"]), wallet))
    return path


def reveal_event(events, index, hotkey):
    for entry in events:
        event = entry.get("event", {})
        if event.get("module_id") != "SubtensorModule" or event.get("event_id") != "TimelockedWeightsRevealed":
            continue
        args = event.get("attributes", [])
        if isinstance(args, dict):
            args = list(args.values())
        if len(args) == 2 and int(args[0]) == index and str(args[1]) == hotkey:
            return event
    raise ValueError("No matching authenticated TimelockedWeightsRevealed event at the queue transition")


def commit_event(events, extrinsic_id, height, index, hotkey, reveal_round):
    number, ordinal = map(int, extrinsic_id.split("-"))
    if number != height:
        raise ValueError("Extrinsic ID does not belong to the stated block")
    for entry in events:
        event = entry.get("event", {})
        if (entry.get("extrinsic_idx") != ordinal or event.get("module_id") != "SubtensorModule"
                or event.get("event_id") != "TimelockedWeightsCommitted"):
            continue
        args = event.get("attributes", [])
        if isinstance(args, dict):
            args = list(args.values())
        if len(args) == 4 and str(args[0]) == hotkey and int(args[1]) == index and int(args[3]) == reveal_round:
            return event
    raise ValueError("No matching drand commitment event on the declared extrinsic")


async def follow_commit(client, netuid, hotkey, receipt, upper=None):
    import bittensor as bt
    start, reveal_round = receipt["blockNumber"], receipt["revealRound"]
    inclusion = await client.at(start)
    committed = commit_event(await inclusion.query(bt.storage.System.Events), receipt["extrinsicId"],
                             start, netuid, hotkey, reveal_round)

    async def matching_entries(block):
        entries = await queue(await client.at(block), netuid, hotkey)
        return [r for r in entries if r["commit_block"] == start and r["reveal_round"] == reveal_round]

    at_commit = await matching_entries(start)
    if len(at_commit) != 1:
        raise ValueError("A unique encrypted commitment is required")
    chain_digest = ciphertext_hash(at_commit[0]["ciphertext"])
    fields = committed["attributes"]
    fields = list(fields.values()) if isinstance(fields,dict) else fields
    if fields[2] != chain_digest:
        raise ValueError("Finalized queue ciphertext differs from the commitment event")
    high = await client.finalized_block() if upper is None else upper
    if await matching_entries(high):
        raise Pending(f"Timelock {reveal_round} is still pending at finalized block {high}")
    low = start
    while high - low > 1:
        middle = (low + high) // 2
        if await matching_entries(middle):
            low = middle
        else:
            high = middle
    view = await client.at(high)
    event = reveal_event(await view.query(bt.storage.System.Events), netuid, hotkey)
    return high, event, committed, chain_digest


async def prove(saved):
    import bittensor as bt
    from bittensor.sp_core import ss58_decode

    ident = saved["identity"]
    netuid, hotkey = ident["netuid"], ident["validator"]
    checked_round(saved["round"], hotkey)
    if ident["genesis"] != GENESIS or ident["roundId"] != saved["round"]["roundId"] or ident["transcriptDigest"] != digest(saved["round"]):
        raise ValueError("Commit manifest binding mismatch")
    receipt = saved["actions"]["commit"]["receipt"]
    start, reveal_round = receipt["blockNumber"], receipt["revealRound"]
    if reveal_round is None:
        raise ValueError("No drand reveal round in finalized commitment")
    reader = RPCReader()
    async with test_client() as client:
        await check_admission(client, netuid, saved["round"], saved["admission"])
        inclusion = await client.at(start)
        registered = await graph(inclusion, netuid)
        v = registered.by_hotkey(hotkey)
        if v is None or v.uid != saved["validatorUid"]:
            raise ValueError("Validator registration changed at inclusion")
        terms = await eligibility(client, inclusion, netuid)
        expected, _ = planned_row(saved["round"]["credits"], {n.hotkey:n.uid for n in registered.neurons},
                                  hotkey, terms["minAllowedWeights"], terms["maxWeightLimitU16"])
        if expected != saved["expected"]:
            raise ValueError("Preflight vector differs from independent inclusion-block calculation")
        included_hash, _, _ = raw_row(reader, netuid, start, v.uid)
        if receipt["blockHash"] != included_hash:
            raise ValueError("Commit inclusion hash differs from finalized history")
        if {k:registered.by_hotkey(k).uid for k in saved["round"]["credits"]} != saved["recipients"]:
            raise ValueError("Committed recipient mapping differs from the inclusion metagraph")

        high, event, committed, chain_digest = await follow_commit(client, netuid, hotkey, receipt)
        prepared = saved["actions"]["commit"].get("prepared")
        if prepared and prepared.get(chain_digest) != reveal_round:
            raise ValueError("The included ciphertext does not match the local pre-signing journal")
        view = await client.at(high)
        block_hash, row, roster = raw_row(reader, netuid, high, v.uid)
        if row["hotkeyAccountIdHex"] != "0x" + bytes(ss58_decode(hotkey)).hex():
            raise ValueError("Validator UID was recycled")
        for address, uid in saved["recipients"].items():
            if roster[uid]["hotkeyAccountIdHex"] != "0x" + bytes(ss58_decode(address)).hex():
                raise ValueError("Miner UID was recycled")
        if not verify_row(expected, row["u16"]):
            raise ValueError("Finalized u16 row diverges from the independently recomputed round")
        epoch = await view.read("epoch_status", netuid=netuid)
    proof = {"evidenceClass":"testnet-live", "network":"test", "genesis":GENESIS, "netuid":netuid,
             "mechanism":0, "validator":hotkey, "validatorUid":v.uid, "roundId":ident["roundId"],
             "commit":receipt, "commitEvent":committed, "ciphertextBlake2b256":chain_digest,
             "weightStatus":"REVEALED", "yumaPayout":"UNMEASURED",
             "blockNumber":high, "blockHash":block_hash, "epoch":epoch, "revealEvent":event,
             "u16":{str(k):w for k,w in row["u16"].items()}, "rowDenominator":row["rowDenominator"], "expectedU16":expected,
             "recipients":saved["recipients"], "admission":saved["admission"], "round":saved["round"], "rawRpc":reader.calls}
    return proof


async def reconcile(path: Path):
    proof = await prove(read(path))
    save(EVIDENCE / "settlements" / (path.stem + ".json"), proof)
    return proof


async def verify_proof(path: Path):
    """Only a public artifact and the official RPC are needed, including on a fresh host."""
    previous = read(path)
    saved = {"identity":{"netuid":previous["netuid"], "validator":previous["validator"],
             "genesis":previous["genesis"], "roundId":previous["roundId"], "transcriptDigest":digest(previous["round"])},
             "round":previous["round"], "validatorUid":previous["validatorUid"], "expected":previous["expectedU16"],
             "actions":{"commit":{"receipt":previous["commit"]}}, "recipients":previous["recipients"],"admission":previous["admission"]}
    live = await prove(saved)
    # Live RPC envelope IDs and the sampled latest head can change across reruns.
    # The two finalized anchors, events, inputs and row must remain identical.
    for field in ("evidenceClass","network","netuid","mechanism","validator","validatorUid","genesis",
                  "roundId","commit","commitEvent","ciphertextBlake2b256","revealEvent","blockHash","blockNumber","u16",
                  "rowDenominator","epoch","expectedU16","recipients","weightStatus","yumaPayout"):
        if digest(live[field]) != digest(previous[field]):
            raise ValueError(f"Published {field} differs from the recomputed proof")
    return live


async def reference_reveal():
    """Run the exact production event/queue verifier on a third-party public commit."""
    from bittensor.sp_core import ss58_decode
    history = read(EVIDENCE / "historical-commit-inspection.json")
    start, netuid = history["height"], history["netuid"]
    sender = history["commits"][0]
    hotkey = sender["hotkey"]
    event = history["events"][0]
    reader = RPCReader()
    from .observer import anchor
    _, start_hash = anchor(reader, start)
    receipt = {"blockNumber":start, "blockHash":start_hash, "revealRound":sender["revealRound"],
               "extrinsicId":f"{start}-{event['extrinsic_idx']:04d}"}
    async with test_client() as client:
        high, reveal, committed, cipher_hash = await follow_commit(client, netuid, hotkey, receipt, upper=8624090)
        model = await graph(await client.at(start), netuid)
        uid = model.by_hotkey(hotkey).uid
        block_hash, row, _ = raw_row(reader, netuid, high, uid)
    if row["hotkeyAccountIdHex"] != "0x" + bytes(ss58_decode(hotkey)).hex() or not row["u16"]:
        raise ValueError("Historical receipt did not resolve to the expected validator")
    sample = {"evidenceClass":"public-competitor-reference", "name":"CycleTithe", "network":"test",
              "netuid":netuid, "mechanism":0,"validator":hotkey,"validatorUid":uid,"commit":receipt,
              "commitEvent":committed,"ciphertextBlake2b256":cipher_hash,"revealEvent":reveal,
              "blockNumber":high,"blockHash":block_hash,"u16":row["u16"],"rowDenominator":row["rowDenominator"],
              "rawRpc":reader.calls}
    save(EVIDENCE / "historical-reference-reveal.json",sample)
    return {k:sample[k] for k in ("name","netuid","validatorUid","commit","blockNumber","blockHash","u16")}
