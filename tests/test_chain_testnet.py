import asyncio
import copy
import hashlib
import json
from threading import Thread
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace as Item

import bittensor as bt
import pytest

from sidecoo_subnet.auth import Identity
from sidecoo_subnet.chain import operator as op
from sidecoo_subnet.chain import testnet as adapter
from sidecoo_subnet.chain.__main__ import main, parser, reference
from sidecoo_subnet.chain.observer import GENESIS, weight_row
from sidecoo_subnet.incentive import Ledger, attest, digest, make_commit, make_reveal, seal_round


@pytest.mark.parametrize("name", ["Tensile","CycleTithe","Vantage","Mona","Sabi"])
def test_reconstruct_official_reference_from_wire(name):
    doc = reference(name)
    assert doc["blockNumber"] == 8624090 and doc["mechanism"] == 0
    if name == "CycleTithe":
        rows = doc["neurons"]
        assert rows[0]["u16"] == rows[2]["u16"] == {0:44296,1:65535,3:17531}
        assert rows[0]["rowDenominator"] == 127362


def test_network_and_row_guards():
    assert main(["plan"])["signatures"] == 0
    with pytest.raises(ValueError, match="Invalid non-root"):
        main(["sdk-inspect","--netuid","0"])
    with pytest.raises(ValueError, match="externally"):
        adapter.published_ip("127.0.0.1")
    with pytest.raises(ValueError):
        weight_row("0x040001")
    assert adapter.planned_row({"a":"3/4","b":"1/4"},{"a":2,"b":7},"v",2,65535)[0] == {"2":65535,"7":21845}
    with pytest.raises(adapter.Pending):
        adapter.planned_row({"a":"0"},{"a":1},"v",1,65535)
    with pytest.raises(ValueError):
        adapter.planned_row({"v":"1"},{"v":0},"v",1,65535)
    assert adapter.verify_row({"1":65535,"2":100},{1:65535,2:99})
    assert not adapter.verify_row({"1":65535,"2":100},{1:65535})


def test_ambiguous_registration_cannot_be_rebroadcast(tmp_path):
    journal = adapter.Journal(tmp_path/"run.json",{"net":"test"})
    async def dropped():
        raise TimeoutError("connection lost")
    with pytest.raises(TimeoutError):
        asyncio.run(journal.apply("create",False,dropped))
    resumed = adapter.Journal(tmp_path/"run.json",{"net":"test"})
    with pytest.raises(adapter.Pending):
        asyncio.run(resumed.apply("create",False,dropped))
    assert asyncio.run(resumed.apply("create",True,dropped)) is None


def signed_round(keys):
    validator, *miners = keys
    chain_hash = "0x" + "a1"*32
    fact = {"chainId":8453,"blockHash":chain_hash,"txHash":"0x"+"b2"*32,"logIndex":0,"factType":"Transfer",
            "proof":{"token":"0x"+"c3"*20,"amountRaw":"9"}}
    truth = {"status":"VERIFIED","complete":True,"facts":[fact]}
    policy = {"truthDigest":digest(truth),"baseline":[]}
    salt = "12" * 32
    desc = seal_round(validator, chain_id=8453, round_id="round-test", block_hash=chain_hash,
                      admission={m.hotkey:10 for m in miners},opened_ms=1000,commit_end_ms=3000,
                      reveal_end_ms=5000,selection=policy,salt=salt)
    with Ledger(":memory:") as db:
        db.open(desc, trusted_validator=validator.hotkey)
        for m in miners:
            answer = {"facts":[fact]}
            db.commit("round-test", make_commit(m,desc,answer,salt),2000)
            db.reveal("round-test", make_reveal(m,desc,answer,salt),4000)
        result = db.settle("round-test",selection=policy,salt=salt,truth=truth,now_ms=5000)
        transcript = attest(db.export("round-test"),validator)
    return {"roundId":"round-test","credits":result["credits"],"receipt":result,"transcript":transcript}


class Model:
    """Only the remote chain I/O is substituted. The SDK intent types, signature
    verification, admission, vector conversion, queue search and proof are real."""

    def __init__(self, keys):
        self.roles = {role:k.hotkey for role,k in zip(op.ROLES,keys)}
        self.owner = "test-owner"
        self.created = self.started = self.cr = self.committed = False
        self.until = 8
        self.nodes = {}
        self.actions = []
        self.row = {}
        self.existing = set()

    async def finalized_block(self):
        return self.until

    async def at(self, block):
        model = self
        class View:
            async def block_info(self):
                return Item(hash=f"block-{block}", timestamp=datetime.fromtimestamp(0, UTC))

            async def query_map(self, item):
                return [(44,model.roles["validator"])] if model.created else []

            async def query(self, field, params=None):
                if field == bt.storage.SubtensorModule.SubnetOwner:
                    return model.owner
                if field == bt.storage.SubtensorModule.SubnetOwnerHotkey:
                    return model.roles["validator"]
                if field == bt.storage.System.Events:
                    return model.events(block)
                if field == bt.storage.SubtensorModule.LastUpdate:
                    return [10,0,0,0]
                raise AssertionError(field)

            async def read(self, name, **kwargs):
                if name in ("balance","burn","subnet_registration_cost"):
                    return bt.rao({"balance":4_000_000_000,"burn":500_000,"subnet_registration_cost":1_000_000_000}[name])
                if name == "uid":
                    n = model.nodes.get(kwargs["hotkey_ss58"])
                    return n.uid if n else None
                if name == "timelocked_weight_commits":
                    if model.committed and 10 <= block < 16:
                        return {1:[dict(hotkey=model.roles["validator"], commit_block=10, reveal_round=197, ciphertext="0x01")]}
                    return {}
                if name == "epoch_status":
                    return {"epoch_index":2}
                raise AssertionError(name)
        view = View()
        view.block = block
        return view

    def events(self, block):
        event = {"module_id":"SubtensorModule", "event_id":"TimelockedWeightsRevealed",
                 "attributes":(44,self.roles["validator"])}
        if block == 10:
            cipher_hash = "0x"+hashlib.blake2b(bytes.fromhex("01"),digest_size=32).hexdigest()
            event.update(event_id="TimelockedWeightsCommitted", attributes=(self.roles["validator"],44,cipher_hash,197))
        return [{"extrinsic_idx":3 if block == 10 else None, "event":event}]

    async def terms(self, client, view, netuid):
        return {"lifecycle":"started" if self.started else "registered","commitReveal":self.cr,
                "schedule":{"earliest_start_block":1}, "minAllowedWeights":1,
                "maxWeightLimitU16":65535,"weightsVersionKey":0,"epoch":{"epoch_index":2}}

    async def graph(self, view, netuid):
        return Item(neurons=list(self.nodes.values()), by_hotkey=self.nodes.get)

    async def send(self, client, intent, wallet):
        self.actions.append(intent.op)
        if intent.op == "register_subnet":
            self.created = True
        elif intent.op == "start_call":
            self.started = True
        elif intent.op == "set_hyperparameter":
            self.cr = True
        elif intent.op == "burned_register":
            role = next(k for k,v in self.roles.items() if v == intent.hotkey_ss58)
            self.nodes[intent.hotkey_ss58] = Item(hotkey=intent.hotkey_ss58,uid=op.ROLES.index(role),
                total_stake=bt.rao(10),validator_permit=role=="validator",axon=None)
        elif intent.op == "serve_axon":
            self.nodes[wallet.hotkeypub.ss58_address].axon = op.endpoint(intent.ip,intent.port)
        elif intent.op == "commit_weights":
            self.committed = True
            self.row = {uid:65535 for uid in intent.uids}
            self.until = 13
        else:
            raise AssertionError(intent.op)
        return {"action":intent.op,"netuid":44,"extrinsicId":"10-0003","blockHash":"block-10","blockNumber":10,"revealRound":197}

    def raw(self, reader, netuid, block, uid):
        from bittensor.sp_core import ss58_decode
        roster = [{"hotkeyAccountIdHex":"0x"+bytes(ss58_decode(h)).hex(),"u16":self.row,
                   "rowDenominator":sum(self.row.values())} for h in self.roles.values()]
        return f"block-{block}",roster[uid],roster


def test_full_funded_flow_unfunded_resume_and_public_reconciliation(tmp_path, monkeypatch):
    keys = [Identity.generate() for _ in op.ROLES]
    model = Model(keys)
    doc = signed_round(keys)
    wallets = {role:Item(hotkeypub=Item(ss58_address=hk)) for role,hk in model.roles.items()}

    @asynccontextmanager
    async def connection():
        yield model
    monkeypatch.setattr(op,"test_client",connection)
    monkeypatch.setattr(op,"addresses",lambda *a:(wallets,model.owner,model.roles))
    monkeypatch.setattr(bt,"Wallet",lambda **kwargs:wallets[kwargs["hotkey"]])
    monkeypatch.setattr(op,"eligibility",model.terms)
    monkeypatch.setattr(op,"graph",model.graph)
    monkeypatch.setattr(op,"submit",model.send)
    monkeypatch.setattr(op,"raw_row",model.raw)
    monkeypatch.setattr(op,"RUNTIME",tmp_path/"runtime")
    monkeypatch.setattr(op,"EVIDENCE",tmp_path/"public")
    monkeypatch.setattr(op,"services",lambda *args:{k:"local-health-verified" for k in op.ROLES})
    args = Item(wallet_path=tmp_path,wallet="local",public_ip="1.1.1.1",base_port=8091,netuid=None,
                max_create_rao=5000,max_uid_burn_rao=1000000,validator_stake_rao=0,miner_stake_rao=0)
    with pytest.raises(adapter.Pending,match="Creation quote"):
        asyncio.run(op.deploy(args))
    assert not model.actions
    args.max_create_rao=2_000_000_000
    manifest = asyncio.run(op.deploy(args))
    original = list(model.actions)
    assert manifest["weightStatus"]=="NO_VERIFIED_REVEAL"
    assert original.count("serve_axon") == 4 and original.count("burned_register") == 4
    asyncio.run(op.deploy(args))
    assert model.actions == original
    args.netuid=44
    args.vector=tmp_path/"round.json"
    args.vector.write_text(json.dumps(doc))
    args.config=op.RUNTIME/"roles.json"
    args.hotkey="validator"
    pending = asyncio.run(op.commit(args))
    assert asyncio.run(op.commit(args)) == pending and model.actions.count("commit_weights")==1
    with pytest.raises(adapter.Pending,match="still pending"):
        asyncio.run(op.reconcile(pending))
    assert not (op.EVIDENCE/"settlements").exists()
    model.until=20
    proof = asyncio.run(op.reconcile(pending))
    assert proof["blockNumber"] == 16 and proof["u16"] == {"1":65535,"2":65535,"3":65535}
    published = op.EVIDENCE/"settlements"/pending.name
    assert asyncio.run(op.verify_proof(published))["evidenceClass"] == "testnet-live"
    bad = copy.deepcopy(proof)
    bad["u16"]["1"] = 65530
    published.write_text(json.dumps(bad))
    with pytest.raises(ValueError,match="Published u16"):
        asyncio.run(op.verify_proof(published))
    doc["credits"] = {keys[1].hotkey:"100"}
    args.vector.write_text(json.dumps(doc))
    with pytest.raises(ValueError,match="Settlement differs"):
        asyncio.run(op.commit(args))


def test_reveal_cannot_be_certified_by_an_unchanged_row():
    event = {"event":{"module_id":"SubtensorModule","event_id":"WeightsSet","attributes":(44,0)}}
    with pytest.raises(ValueError,match="No matching"):
        op.reveal_event([event],44,"alice")
    with pytest.raises(ValueError):
        op.commit_event([], "11-03", 12, 44, "alice", 1)


def test_finalized_ciphertext_recovers_a_lost_submission_ack(tmp_path):
    model = Model([Identity.generate() for _ in op.ROLES])
    model.created, model.committed, model.until = True, True, 20
    journal = adapter.Journal(tmp_path/"crash.json", {"network":"test"})
    journal.data.update(preflightBlock=8)
    journal.data["actions"]["commit"] = {"state":"submitting","prepared":{op.ciphertext_hash("0x01"):197}}
    view = asyncio.run(model.at(20))
    assert asyncio.run(op.recover_commit(model,view,44,model.roles["validator"],0,journal))
    assert json.loads(journal.path.read_text())["actions"]["commit"]["receipt"]["extrinsicId"] == "10-0003"
    journal.data["actions"]["commit"]["prepared"] = {op.ciphertext_hash("0x02"):197}
    with pytest.raises(adapter.Pending):
        asyncio.run(op.recover_commit(model,view,44,model.roles["validator"],0,journal))


def test_deploy_defaults_to_auto_and_accepts_captured_pool_override():
    from sidecoo_subnet.evm.pool import discover_case, load_pool_cases, public_baseline
    cli = parser()
    deploy = ["deploy", "--public-ip", "127.0.0.1"]
    assert cli.parse_args(deploy).case_id == "auto"
    case_id = cli.parse_args([*deploy, "--case-id", "pool-8453-68212483"]).case_id
    assert case_id == "pool-8453-68212483"
    case = next(c for c in load_pool_cases() if c["caseId"] == case_id)
    baseline = {f["factType"] for f in public_baseline(case)}
    state = {f["factType"] for f in discover_case("ContractStateMiner",case)["facts"]} - baseline
    flow = {f["factType"] for f in discover_case("PoolFlowMiner",case)["facts"]} - baseline
    assert state and "pool.net_outflow" in flow and state.isdisjoint(flow)


@pytest.mark.parametrize("bind,url", [("127.0.0.1","127.0.0.1"),("::1","[::1]")])
def test_real_role_health_over_both_ip_families(bind,url):
    from sidecoo_subnet.neurons.server import HttpServer
    identity = Identity.generate()
    with HttpServer((bind,0), Item(role="validator",identity=identity)) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            address = f"http://{url}:{server.server_address[1]}"
            assert op.probe(address, "validator", identity.hotkey)
            with pytest.raises(ValueError, match="different role"):
                op.probe(address, "flow", identity.hotkey)
        finally:
            server.shutdown()
            worker.join()
