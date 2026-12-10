"""btauth/1 transport. Each reply binds the request nonce and content digest."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from ..auth import Identity, canonical, verify

SCHEMA = "sidecoo.verify/1"
LIMIT = 4 * 1024 * 1024


class PeerResponseError(ValueError):
    def __init__(self, status, path):
        super().__init__(f"Peer returned HTTP {status} for {path}")
        self.status = status


def reply_payload(nonce: str, body: bytes, data: dict) -> bytes:
    return b"sidecoo/reply/v1\0" + canonical(
        [nonce, hashlib.sha256(body).hexdigest(), data]
    )


def signed_post(
    identity: Identity, url: str, receiver: str, path: str, data: dict, timeout=45
):
    body = canonical({"schema": SCHEMA, "data": data})
    headers = identity.headers(receiver, path, body)
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url.rstrip("/") + path, body, headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            packet = json.loads(response.read(LIMIT + 1))
    except urllib.error.HTTPError as exc:
        raise PeerResponseError(exc.code, path) from None
    payload = reply_payload(headers["X-Bittensor-Nonce"], body, packet["data"])
    if packet.get("hotkey") != receiver or not verify(
        receiver, payload, packet.get("signature")
    ):
        raise ValueError("Peer reply signature failed")
    return packet["data"]


class Journal:
    """Keep accepted nonces and private, unrevealed mineral answers across restarts."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, timeout=15, check_same_thread=False)
        self.lock = threading.Lock()
        with self.connection as conn:
            # SQLite's rollback journal also works on WSL2's mounted Windows drives.
            conn.execute("PRAGMA journal_mode=PERSIST")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS nonces (sender TEXT, nonce INTEGER, PRIMARY KEY(sender, nonce))"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS pending (round_id TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )

    def check_and_store(self, hotkey_ss58: str, nonce_ns: int) -> bool:
        with self.lock, self.connection as conn:
            conn.execute(
                "DELETE FROM nonces WHERE nonce < ?", (time.time_ns() - 30_000_000_000,)
            )
            cur = conn.execute(
                "INSERT OR IGNORE INTO nonces VALUES (?,?)", (hotkey_ss58, nonce_ns)
            )
            return cur.rowcount == 1

    def retain(self, round_id: str, bundle: dict):
        with self.lock, self.connection as conn:
            conn.execute(
                "INSERT OR IGNORE INTO pending VALUES (?,?)",
                (round_id, canonical(bundle).decode()),
            )
            return json.loads(
                conn.execute(
                    "SELECT value FROM pending WHERE round_id=?", (round_id,)
                ).fetchone()[0]
            )

    def get(self, round_id: str):
        with self.lock, self.connection as conn:
            row = conn.execute(
                "SELECT value FROM pending WHERE round_id=?", (round_id,)
            ).fetchone()
        if row is None:
            raise ValueError("unrecognized round")
        return json.loads(row[0])
