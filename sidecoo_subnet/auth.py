"""Public-key identities, detached audit signatures and SDK btauth/1."""

from __future__ import annotations

import json
from pathlib import Path

from bittensor import Wallet, http_auth
from bittensor.sp_core import CRYPTO_SR25519, Keypair, verify as verify_sr25519


def canonical(value) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


class Identity:
    def __init__(self, signer):
        if signer.crypto_type != CRYPTO_SR25519:
            raise ValueError("This protocol revision requires an sr25519 identity")
        self.signer = signer
        self.hotkey = signer.ss58_address

    @classmethod
    def generate(cls):
        return cls(
            Keypair.create_from_mnemonic(Keypair.generate_mnemonic(12), CRYPTO_SR25519)
        )

    @classmethod
    def wallet(cls, path: Path, name: str, alias: str):
        return cls(Wallet(path=str(path), name=name, hotkey=alias).hotkey)

    def sign(self, payload: bytes) -> str:
        return self.signer.sign(payload).hex()

    def headers(self, receiver: str, path: str, body: bytes):
        return http_auth.sign(
            self.signer, method="POST", path=path, body=body, receiver_ss58=receiver
        )


def verify(hotkey: str, payload: bytes, signature: str) -> bool:
    try:
        return bool(
            verify_sr25519(
                payload,
                bytes.fromhex(signature.removeprefix("0x")),
                hotkey,
                CRYPTO_SR25519,
            )
        )
    except (TypeError, AttributeError, ValueError, OverflowError):
        return False
