"""Prepare an unsigned SDK timelock call against a simulated subnet schedule."""
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from bittensor.sp_core import ss58_decode

from .observer import EVIDENCE, read
from .operator import ciphertext_hash, journaled_commit
from .testnet import Journal, RUNTIME


async def prepare():
    class Schedule:
        async def block_number(self):
            return 8624273

        async def block_hash(self, _):
            return "synthetic-schedule"

        async def block_time(self):
            return 12.0

        async def query(self, _, name, params, *, block_hash):
            return {"Uids":0, "CommitRevealWeightsEnabled":True, "WeightsSetRateLimit":0,
                    "LastUpdate":[0,0,0,0], "MinAllowedWeights":1, "MaxWeightsLimit":65535,
                    "SubnetEpochConsensus":"Yuma", "MechanismCountCurrent":1, "SubnetworkN":4,
                    "Tempo":360, "RevealPeriodEpochs":1, "LastEpochBlock":8623989,
                    "PendingEpochAt":None, "SubnetEpochIndex":77, "BlocksSinceLastStep":284}[name]

        async def compose(self, call):
            return call

    # Encryption consumes only an account ID, which is already public on chain.
    # There is no signing or transport object in this rehearsal.
    hotkey = read(EVIDENCE / "sdk-metagraph.json")["neurons"][0]["hotkey"]
    identity = SimpleNamespace(ss58_address=hotkey, public_key=bytes(ss58_decode(hotkey)))
    RUNTIME.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=RUNTIME) as temp:
        journal = Journal(Path(temp)/"private.json",{"scope":"unsigned-build"})
        journal.data["actions"]["commit"] = {"state":"submitting"}
        built = await journaled_commit(journal,netuid=44,uids=[1,2,3],weights=[6,3,1]).build(Schedule(),identity)
        recovered = read(journal.path)["actions"]["commit"]["prepared"]
    cipher = built.call.params["commit"]
    if isinstance(cipher,str):
        cipher = bytes.fromhex(cipher.removeprefix("0x"))
    if not cipher or built.call.function != "commit_timelocked_mechanism_weights" or not built.extras["reveal_round"]:
        raise RuntimeError("SDK did not produce a timelocked commitment")
    if recovered.get(ciphertext_hash(cipher)) != built.extras["reveal_round"]:
        raise ValueError("Pre-signing recovery digest differs from SDK output")
    import hashlib
    return {"evidenceClass":"local-unsigned-sdk-build", "sdk":version("bittensor"),
            "pallet":built.call.module,"function":built.call.function,"ciphertextBytes":len(cipher),
            "ciphertextSha256":hashlib.sha256(bytes(cipher)).hexdigest(),
            "drandRevealRound":built.extras["reveal_round"],"recoveryDigestMatched":True,"signatures":0,"transactions":0}
