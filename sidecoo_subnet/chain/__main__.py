"""Bittensor 11.3.8 testnet operator CLI."""

import argparse
import asyncio
import getpass
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .observer import EVIDENCE, GENESIS, observe, read, save
from .operator import commit, deploy, reconcile, verify_proof, reference_reveal
from .testnet import ROLES, ROOT, RUNTIME, Pending, addresses, bind_cache, digest, exclusive, inspect_sdk


def prepare_wallet(args):
    import bittensor as bt
    private = args.wallet_path.resolve()
    if not private.is_relative_to(RUNTIME.resolve()):
        raise ValueError("Generated wallet files belong under the ignored .work/testnet runtime directory")
    wallet = bt.Wallet(name=args.wallet, hotkey="validator", path=str(private))
    if not wallet.coldkey_file.exists_on_device():
        password = getpass.getpass("Dedicated testnet coldkey password: ")
        if not password or password != getpass.getpass("Confirm coldkey password: "):
            raise ValueError("Password confirmation failed")
        wallet.create_new_coldkey(coldkey_password=password, use_password=True, suppress=True)
    for role in ROLES:
        role_wallet = bt.Wallet(name=args.wallet, hotkey=role, path=str(private))
        if not role_wallet.hotkey_file.exists_on_device():
            role_wallet.create_new_hotkey(use_password=False, suppress=True)
    _, owner, hotkeys = addresses(private, args.wallet)
    return {"network":"test","genesis":GENESIS,"fundingAddress":owner,"hotkeys":hotkeys}


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("inspect", help="Fetch current public prices and replay five Stage 1 comparison subnets")
    sdk = sub.add_parser("sdk-inspect", help="Compare official SDK metagraph and raw SCALE at one finalized block")
    sdk.add_argument("--netuid", type=int, default=673)
    old = sub.add_parser("reference", help="Recompute an archived public reference from raw SCALE offline")
    old.add_argument("--name", choices=["Tensile","CycleTithe","Vantage","Mona","Sabi"], default="CycleTithe")
    sub.add_parser("plan", help="Print the testnet-only execution order without loading keys or signing")
    sub.add_parser("encryption-check", help="Build a real SDK timelock ciphertext using a synthetic schedule and public key")
    sub.add_parser("reference-reveal", help="Trace a historical public competitor's drand commitment into a finalized weight row")
    init = sub.add_parser("prepare-wallet", help="Initialize private local role files and print public SS58 addresses")
    op = sub.add_parser("deploy", help="Register, activate, advertise and health-check one validator and three miners")
    op.add_argument("--public-ip", required=True)
    op.add_argument("--base-port", type=int, default=8091)
    op.add_argument("--netuid", type=int)
    op.add_argument("--max-create-rao", type=int, default=2_000_000_000)
    op.add_argument("--max-uid-burn-rao", type=int, default=2_000_000)
    op.add_argument("--validator-stake-rao", type=int, default=0, help="One-time initial test rao if the hotkey has zero stake")
    op.add_argument("--miner-stake-rao", type=int, default=0, help="One-time initial test rao per zero-stake mining hotkey")
    op.add_argument("--case-id", default="auto", help="Select a fresh finalized pool (default auto) or supply an explicit case ID")
    op.add_argument("--wait-reveal", action="store_true", help="Remain running until the committed row is publicly verified")
    send = sub.add_parser("commit", help="Sign a drand commitment from a verified round")
    send.add_argument("--vector", type=Path, required=True)
    send.add_argument("--netuid", type=int, required=True)
    send.add_argument("--config", type=Path, default=RUNTIME / "roles.json")
    send.add_argument("--hotkey", default="validator")
    send.add_argument("--recover-block", type=int, help="Additional finalized candidate for recovery after a lost receipt")
    for action in [init, op, send]:
        action.add_argument("--wallet-path", type=Path, default=RUNTIME / "wallets")
        action.add_argument("--wallet", default="sidecoo-test")
    verify = sub.add_parser("reconcile", help="Find the finalized reveal event and verify u16 weights")
    verify.add_argument("manifest", type=Path)
    public = sub.add_parser("verify-proof", help="Recompute a public settlement against historical testnet state")
    public.add_argument("manifest", type=Path)
    return p


def reference(name):
    from .observer import REFERENCE_NETUIDS, anchor, capture_subnet
    packets = read(EVIDENCE / "reference-rows-rpc.json")
    by_request = {(p["request"]["method"], json.dumps(p["request"]["params"])): p["response"]["result"] for p in packets}

    class Recorded:
        def call(self, method, params):
            return by_request[(method, json.dumps(params))]

    expected = read(EVIDENCE / "reference-rows.json")
    _, block_hash = anchor(Recorded(), expected["blockNumber"])
    subnet = capture_subnet(Recorded(), block_hash, REFERENCE_NETUIDS[name])
    if block_hash != expected["blockHash"] or json.loads(json.dumps(subnet)) != expected["subnets"][name]:
        raise ValueError("Archived projection diverges from raw storage")
    return {"evidenceClass":"public-competitor-reference", "blockHash":block_hash,
            "blockNumber":expected["blockNumber"], "name":name, **subnet}


def main(argv=None):
    args = parser().parse_args(argv)
    for value in (getattr(args,"wallet","wallet"), getattr(args,"hotkey","hotkey")):
        if not value or value in {".",".."} or "/" in value or "\\" in value:
            raise ValueError("Wallet and hotkey names must be single directory names")
    if getattr(args,"netuid",None) is not None and not 0 < args.netuid < 4096:
        raise ValueError("Invalid non-root test subnet ID")
    command = args.command
    if command == "plan":
        return {"network":"test","genesis":GENESIS,"sdk":"11.3.8","signatures":0,"transactions":0,
                "roles":list(ROLES),"steps":["quote and check public funding","recover owned NetUID or register",
                "activate after the on-chain delay","enable timelocked weights","register role hotkeys",
                "publish four ServeAxon endpoints","freeze finalized admission and start signed HTTP",
                "recompute signed round and commit", "match finalized reveal event, hotkeys and raw u16"]}
    if command == "reference":
        return reference(args.name)
    if command == "reference-reveal":
        return asyncio.run(reference_reveal())
    if command == "encryption-check":
        from .encryption import prepare
        result = asyncio.run(prepare())
        save(EVIDENCE / "sdk-timelock-build.json",result)
        return result
    if command == "inspect":
        return observe(EVIDENCE)
    if command == "sdk-inspect":
        return asyncio.run(inspect_sdk(EVIDENCE,args.netuid))
    if command == "verify-proof":
        result = asyncio.run(verify_proof(args.manifest))
        return {k:result[k] for k in ["evidenceClass","netuid","validatorUid","roundId","blockHash","u16","weightStatus"]}
    os.umask(0o077)
    bind_cache()
    with exclusive(RUNTIME):
        if command == "prepare-wallet":
            return prepare_wallet(args)
        if command == "deploy":
            result = asyncio.run(deploy(args))
            public = {"netuid":result["netuid"],"roles":result["roles"],"weightStatus":result["weightStatus"]}
            if args.case_id:
                args.netuid, args.config, args.hotkey = result["netuid"], RUNTIME/"roles.json", "validator"
                args.vector = RUNTIME / ("first-round-" + digest([args.netuid,result["roles"]["validator"]["hotkey"],args.case_id]) + ".json")
                if not args.vector.exists():
                    subprocess.run([sys.executable, "-m", "sidecoo_subnet.neurons.rounds", "--config",str(args.config),
                        "--wallet-path",str(args.wallet_path),"--wallet",args.wallet,"--hotkey",args.hotkey,
                        "--case-id",args.case_id,"--output",str(args.vector)], check=True)
                path = asyncio.run(commit(args))
                public.update(weightStatus="COMMIT_FINALIZED",privateManifest=str(path.relative_to(ROOT)))
                if args.wait_reveal:
                    while True:
                        try:
                            verified = asyncio.run(reconcile(path))
                            public.update(weightStatus=verified["weightStatus"],blockHash=verified["blockHash"])
                            break
                        except Pending as pending:
                            print(str(pending), file=sys.stderr, flush=True)
                            time.sleep(30)
            return public
        if command == "commit":
            path = asyncio.run(commit(args))
            return {"status":"commit-finalized","privateManifest":str(path.relative_to(ROOT))}
        result = asyncio.run(reconcile(args.manifest))
        return {k:result[k] for k in ["evidenceClass","netuid","validatorUid","roundId","blockHash","u16","weightStatus"]}


if __name__ == "__main__":
    try:
        print(json.dumps(main(), indent=2, sort_keys=True))
    except Pending as exc:
        print(f"Pending: {exc}", file=sys.stderr)
        raise SystemExit(75)
