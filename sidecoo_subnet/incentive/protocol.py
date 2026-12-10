"""Signed, domain-separated selection and miner commitments (wire version 1)."""

from __future__ import annotations

import hashlib
import json
import re

from sidecoo_subnet.auth import verify

VERSION = "sidecoo/settlement/1"
HEX = re.compile(r"[0-9a-fA-F]+\Z")


def canonical(value) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def _signing_bytes(record):
    return canonical([VERSION, {k: v for k, v in record.items() if k != "signature"}])


def signed(identity, record):
    return {**record, "signature": identity.sign(_signing_bytes(record))}


def authentic(hotkey, record):
    try:
        return verify(hotkey, _signing_bytes(record), record["signature"])
    except (KeyError, ValueError, TypeError, OverflowError):
        return False


def _salt(value):
    if (
        not isinstance(value, str)
        or not 32 <= len(value) <= 128
        or len(value) % 2
        or not HEX.fullmatch(value)
    ):
        raise ValueError("salt must encode 16 to 64 bytes")
    return value.lower()


def evm_hash(value):
    if (
        not isinstance(value, str)
        or len(value) != 66
        or value[:2].lower() != "0x"
        or not HEX.fullmatch(value[2:])
    ):
        raise ValueError("expected 32-byte EVM hash")
    return value.lower()


def opening(chain_id, round_id, block_hash, selection, salt):
    return digest(
        [VERSION, "selection", chain_id, round_id, evm_hash(block_hash), selection, _salt(salt)]
    )


def seal_round(
    validator,
    *,
    chain_id,
    round_id,
    block_hash,
    admission,
    opened_ms,
    commit_end_ms,
    reveal_end_ms,
    selection,
    salt,
    budget=1000,
    live_case_id=None,
    seed_commitment=None,
):
    """The signed public descriptor contains the selection commitment, never its opening."""
    desc = dict(
        version=VERSION,
        validator=validator.hotkey,
        chainId=chain_id,
        roundId=round_id,
        blockHash=evm_hash(block_hash),
        admission=dict(admission),
        openedMs=opened_ms,
        commitEndMs=commit_end_ms,
        revealEndMs=reveal_end_ms,
        budget=budget,
        selectionCommitment=opening(chain_id, round_id, block_hash, selection, salt),
    )
    if live_case_id is not None:
        desc["liveCaseId"] = live_case_id
    if seed_commitment is not None:
        desc["seedCommitment"] = seed_commitment
    validate_descriptor(desc)
    return signed(validator, desc)


def validate_descriptor(desc):
    if desc["version"] != VERSION or not isinstance(desc["roundId"], str) or not desc["roundId"]:
        raise ValueError("invalid round/version")
    evm_hash(desc["blockHash"])
    for field in ("chainId", "openedMs", "commitEndMs", "revealEndMs", "budget"):
        if type(desc[field]) is not int or desc[field] < 0:
            raise ValueError(f"invalid {field}")
    if not desc["chainId"] or not desc["openedMs"] < desc["commitEndMs"] < desc["revealEndMs"]:
        raise ValueError("invalid window or chain")
    if not isinstance(desc["admission"], dict) or any(
        not isinstance(k, str) or not k or type(v) is not int or v < 0
        for k, v in desc["admission"].items()
    ):
        raise ValueError("admission resources must be nonnegative integers")
    commitment = desc["selectionCommitment"]
    if not isinstance(commitment, str) or len(commitment) != 64 or not HEX.fullmatch(commitment):
        raise ValueError("invalid selection commitment")


def answer_hash(answer):
    if not isinstance(answer, dict) or not isinstance(answer.get("facts"), list):
        raise ValueError("answer must contain a fact list")
    # Event order does not change an answer. Every field, including evidence,
    # is bound; the more permissive atomic-fact identity is used only for scoring.
    return digest({**answer, "facts": sorted(answer["facts"], key=canonical)})


def _bound(descriptor, hotkey):
    return dict(
        roundId=descriptor["roundId"],
        chainId=descriptor["chainId"],
        hotkey=hotkey,
        descriptorHash=digest(descriptor),
    )


def answer_commitment(bound, salt, answer):
    return digest(
        [
            VERSION,
            "miner-answer",
            bound["chainId"],
            bound["roundId"],
            bound["hotkey"],
            bound["descriptorHash"],
            _salt(salt),
            answer_hash(answer),
        ]
    )


def make_commit(identity, descriptor, answer, salt):
    bound = _bound(descriptor, identity.hotkey)
    return signed(
        identity, {**bound, "kind": "commit", "commitment": answer_commitment(bound, salt, answer)}
    )


def make_reveal(identity, descriptor, answer, salt):
    return signed(
        identity,
        {
            **_bound(descriptor, identity.hotkey),
            "kind": "reveal",
            "salt": _salt(salt),
            "answer": answer,
        },
    )


def seal_weight_row(validator, epoch_id, row, salt):
    """Application lock for independent local recomputation, separate from Subtensor timelock."""
    if not epoch_id or any(type(v) is not int or not 0 <= v <= 65535 for v in row.values()):
        raise ValueError("invalid epoch/weight row")
    value = digest([VERSION, "weights", validator.hotkey, epoch_id, row, _salt(salt)])
    return signed(
        validator,
        dict(kind="weights", validator=validator.hotkey, epochId=epoch_id, commitment=value),
    )


def check_weight_row(lock, row, salt, trusted_validator):
    value = digest([VERSION, "weights", trusted_validator, lock["epochId"], row, _salt(salt)])
    return (
        lock.get("kind") == "weights"
        and lock.get("validator") == trusted_validator
        and lock.get("commitment") == value
        and authentic(trusted_validator, lock)
    )
