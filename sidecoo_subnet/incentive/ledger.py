"""A single SQLite transaction closes a round and consumes its paid facts."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager

from .protocol import (
    HEX,
    VERSION,
    answer_commitment,
    authentic,
    canonical,
    digest,
    opening,
    signed,
    validate_descriptor,
)
from .scoring import compute, pending_reason, reference


def _decision(desc, kind, packet, received_ms, previous):
    hotkey = packet.get("hotkey")
    if not isinstance(hotkey, str) or hotkey not in desc["admission"]:
        return "not-admitted"
    if not authentic(hotkey, packet):
        return "bad-signature"
    if kind == "reveal" and received_ms < desc["commitEndMs"]:
        return "early-reveal"
    expected = {"kind", "roundId", "chainId", "descriptorHash", "hotkey", "signature"}
    expected.update(("commitment",) if kind == "commit" else ("salt", "answer"))
    if set(packet) != expected:
        return "malformed-packet"
    if (
        packet.get("kind") != kind
        or packet.get("roundId") != desc["roundId"]
        or (
            packet.get("chainId") != desc["chainId"] or packet.get("descriptorHash") != digest(desc)
        )
    ):
        return "wrong-round"
    prior = previous.get(kind)
    if prior is not None:
        a = {k: v for k, v in prior[0].items() if k != "signature"}
        b = {k: v for k, v in packet.items() if k != "signature"}
        return "duplicate" if a == b else "already-bound"
    if kind == "commit":
        if not desc["openedMs"] <= received_ms < desc["commitEndMs"]:
            return "commit-window"
        commitment = packet.get("commitment")
        if (
            not isinstance(commitment, str)
            or len(commitment) != 64
            or not HEX.fullmatch(commitment)
        ):
            return "invalid-commitment"
    else:
        if received_ms >= desc["revealEndMs"]:
            return "reveal-window"
        if "commit" not in previous:
            return "missing-commit"
        try:
            opened = answer_commitment(packet, packet["salt"], packet["answer"])
        except (KeyError, ValueError, TypeError):
            return "invalid-opening"
        if opened != previous["commit"][0]["commitment"].lower():
            return "opening-mismatch"
    return "accepted"


def _check_opening(desc, selection, salt, truth):
    if "liveCaseId" in desc:
        if desc["liveCaseId"] != selection["caseId"] or "truthDigest" not in selection:
            raise ValueError("live opening differs from announced scope")
    if "seedCommitment" in desc:
        from ..evm.live_selector import seed_commitment, verify_selection
        commitment = desc["seedCommitment"]
        if seed_commitment(desc["roundId"], selection["seed"], selection["chainPolicy"]) != commitment:
            raise ValueError("selection seed commitment mismatch")
        witnesses = selection["seedWitnesses"]
        if not witnesses or any(
            k not in desc["admission"] or not authentic(k, ack) or ack.get("hotkey") != k
            or ack.get("validator") != desc["validator"] or ack.get("roundId") != desc["roundId"]
            or ack.get("seedCommitment") != commitment for k, ack in witnesses.items()
        ):
            raise ValueError("invalid preselection witness")
        verify_selection(selection)
    if (
        opening(desc["chainId"], desc["roundId"], desc["blockHash"], selection, salt)
        != desc["selectionCommitment"]
    ):
        raise ValueError("validator selection commitment mismatch")
    if truth.get("status") not in ("UNKNOWN", "VERIFIED"):
        raise ValueError("truth must be VERIFIED or UNKNOWN")
    if (
        truth["status"] == "VERIFIED"
        and "truthDigest" in selection
        and digest(truth) != selection["truthDigest"]
    ):
        raise ValueError("blind truth commitment mismatch")


def _pending(desc, reason):
    return dict(
        status="UNKNOWN",
        roundId=desc["roundId"],
        chainId=desc["chainId"],
        blockHash=desc["blockHash"],
        reason=reason,
        scores={},
        credits={},
        weights={},
        paidFacts=[],
        allocated="0",
        unallocated=str(desc["budget"]),
        budget=desc["budget"],
    )


def _tally(desc, accepted, errors, selection, truth, prepaid):
    submissions = {}
    for hotkey, pair in accepted.items():
        if "reveal" in pair:
            submissions[hotkey] = (pair["reveal"][0]["answer"], pair["commit"][1])
        elif "commit" in pair:
            errors.setdefault(hotkey, "missing-reveal")
    return compute(desc, submissions, errors, truth, selection, set(prepaid))


class Ledger:
    """Can be shared between threads or opened per request. All state is local."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=30)
        self.guard = threading.RLock()
        self.db.executescript("""
            PRAGMA temp_store=MEMORY;
            PRAGMA journal_mode=PERSIST;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS rounds(
                id TEXT PRIMARY KEY, descriptor TEXT NOT NULL, adjudication TEXT, closed INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS events(
                seq INTEGER PRIMARY KEY, rid TEXT NOT NULL, hotkey TEXT, kind TEXT NOT NULL,
                arrival INTEGER NOT NULL, packet TEXT NOT NULL, reason TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS packets_by_round ON events(rid,hotkey,reason);
            CREATE TABLE IF NOT EXISTS paid(fact TEXT PRIMARY KEY, rid TEXT NOT NULL);
        """)

    def close(self):
        self.db.close()

    def missing_openings(self, round_id):
        """Committed hotkeys whose accepted opening has not yet arrived."""
        with self.guard:
            rows = self.db.execute(
                "SELECT hotkey FROM events WHERE rid=? AND reason='accepted' "
                "GROUP BY hotkey HAVING MAX(kind='commit')=1 AND MAX(kind='reveal')=0",
                (round_id,),
            )
            return [hotkey for (hotkey,) in rows]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @contextmanager
    def _transaction(self):
        with self.guard:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def open(self, descriptor, *, trusted_validator):
        validate_descriptor(descriptor)
        if descriptor["validator"] != trusted_validator or not authentic(
            trusted_validator, descriptor
        ):
            raise ValueError("untrusted validator or signature")
        data = canonical(descriptor).decode()
        with self._transaction():
            old = self.db.execute(
                "SELECT descriptor FROM rounds WHERE id=?", (descriptor["roundId"],)
            ).fetchone()
            if old is not None:
                if old[0] != data:
                    raise ValueError("round descriptor is immutable")
                return "duplicate"
            self.db.execute(
                "INSERT INTO rounds(id,descriptor) VALUES(?,?)", (descriptor["roundId"], data)
            )
            return "accepted"

    def _round(self, rid):
        row = self.db.execute(
            "SELECT descriptor,adjudication,closed FROM rounds WHERE id=?", (rid,)
        ).fetchone()
        if row is None:
            raise KeyError("unknown round")
        return json.loads(row[0]), json.loads(row[1]) if row[1] else None, bool(row[2])

    def _submit(self, rid, kind, packet, received_ms):
        if not isinstance(packet, dict) or type(received_ms) is not int:
            return "malformed"
        hotkey = packet.get("hotkey")
        if not isinstance(hotkey, str):
            return "not-admitted"
        with self._transaction():
            desc, adjudication, closed = self._round(rid)
            rows = self.db.execute(
                "SELECT kind,packet,arrival FROM events WHERE rid=? AND hotkey=? AND reason='accepted'",
                (rid, hotkey),
            )
            previous = {phase: (json.loads(data), stamp) for phase, data, stamp in rows}
            reason = _decision(desc, kind, packet, received_ms, previous)
            if reason == "duplicate" or closed or adjudication is not None:
                return "duplicate" if reason == "duplicate" else "round-closed"
            if reason in ("bad-signature", "not-admitted", "malformed-packet"):
                return reason
            if reason == "early-reveal":
                # Never retain an answer or salt received inside the blind window.
                packet = {"hotkey": hotkey, "withheldPacketHash": digest(packet)}
            self.db.execute(
                "INSERT INTO events(rid,hotkey,kind,arrival,packet,reason) VALUES(?,?,?,?,?,?)",
                (rid, hotkey, kind, received_ms, canonical(packet).decode(), reason),
            )
            return reason

    def commit(self, round_id, signed, received_ms):
        return self._submit(round_id, "commit", signed, received_ms)

    def reveal(self, round_id, signed, received_ms):
        return self._submit(round_id, "reveal", signed, received_ms)

    def _events(self, rid):
        rows = self.db.execute(
            "SELECT kind,arrival,packet,reason FROM events WHERE rid=? ORDER BY seq", (rid,)
        )
        return [dict(kind=k, receivedMs=t, packet=json.loads(m), reason=r) for k, t, m, r in rows]

    def settle(self, round_id, *, selection, salt, truth, now_ms):
        with self._transaction():
            desc, last, closed = self._round(round_id)
            if type(now_ms) is not int or now_ms < desc["revealEndMs"]:
                raise ValueError("reveal window still open")
            _check_opening(desc, selection, salt, truth)
            if closed:
                if truth["status"] == "VERIFIED" and last["truth"] != truth:
                    raise ValueError("conflicting final adjudication")
                return last["receipt"]
            prepaid = []
            reason = pending_reason(desc, truth)
            if reason is not None:
                receipt = _pending(desc, reason)
            else:
                checked, _, clean = reference(desc, truth, selection)
                for key in sorted(set(checked) | ({clean} if clean is not None else set())):
                    if self.db.execute("SELECT 1 FROM paid WHERE fact=?", (key,)).fetchone():
                        prepaid.append(key)
                accepted, errors = _materialize(desc, self._events(round_id), verify_events=False)
                receipt = _tally(desc, accepted, errors, selection, truth, prepaid)
                self.db.executemany(
                    "INSERT INTO paid(fact,rid) VALUES(?,?)",
                    [(k, round_id) for k in receipt["paidFacts"]],
                )
            adjudication = dict(
                selection=selection,
                selectionSalt=salt,
                truth=truth,
                prepaid=prepaid,
                settledMs=now_ms,
                receipt=receipt,
            )
            self.db.execute(
                "UPDATE rounds SET adjudication=?,closed=? WHERE id=?",
                (canonical(adjudication).decode(), int(reason is None), round_id),
            )
            return receipt

    def export(self, round_id):
        """Closed/pending rounds are public; in-flight answers cannot be exported."""
        with self._transaction():
            desc, adjudication, _ = self._round(round_id)
            if adjudication is None:
                raise ValueError("round not yet adjudicated")
            return {"descriptor": desc, "events": self._events(round_id), **adjudication}


def _materialize(desc, events, *, verify_events):
    accepted, errors = {}, {}
    for event in events:
        packet, kind, stamp, reason = (
            event["packet"],
            event["kind"],
            event["receivedMs"],
            event["reason"],
        )
        hotkey = packet["hotkey"]
        if kind not in ("commit", "reveal") or type(stamp) is not int:
            raise ValueError("invalid receipt event")
        pair = accepted.setdefault(hotkey, {})
        if verify_events:
            if reason == "early-reveal":
                if stamp >= desc["commitEndMs"] or "withheldPacketHash" not in packet:
                    raise ValueError("invalid redacted early opening")
            elif _decision(desc, kind, packet, stamp, pair) != reason:
                raise ValueError("signed receipt decision mismatch")
        if reason == "accepted":
            pair[kind] = (packet, stamp)
            errors.pop(hotkey, None)
        else:
            errors[hotkey] = reason
    return accepted, errors


def attest(transcript, validator):
    """Seal receipt arrival times, selection opening, inputs and the final result."""
    if transcript["descriptor"]["validator"] != validator.hotkey:
        raise ValueError("wrong attesting validator")
    body = {k: v for k, v in transcript.items() if k != "attestation"}
    return {
        **body,
        "attestation": signed(validator, {"kind": "transcript", "sha256": digest(body)}),
    }


def recompute(transcript, *, trusted_validator=None):
    """Standalone verifier. Requires only published receipts and public SS58 identities."""
    desc = transcript["descriptor"]
    validate_descriptor(desc)
    if trusted_validator is not None and desc["validator"] != trusted_validator:
        raise ValueError("unexpected transcript validator")
    if not authentic(desc["validator"], desc):
        raise ValueError("invalid validator signature")
    seal = transcript.get("attestation", {})
    body = {k: v for k, v in transcript.items() if k != "attestation"}
    if (
        seal.get("kind") != "transcript"
        or seal.get("sha256") != digest(body)
        or not authentic(desc["validator"], seal)
    ):
        raise ValueError("invalid arrival-log attestation")
    selection, truth = transcript["selection"], transcript["truth"]
    _check_opening(desc, selection, transcript["selectionSalt"], truth)
    if transcript["settledMs"] < desc["revealEndMs"]:
        raise ValueError("premature settlement")
    accepted, errors = _materialize(desc, transcript["events"], verify_events=True)
    reason = pending_reason(desc, truth)
    receipt = (
        _pending(desc, reason)
        if reason is not None
        else _tally(desc, accepted, errors, selection, truth, transcript["prepaid"])
    )
    if receipt != transcript["receipt"]:
        raise ValueError("recalculated settlement differs")
    return receipt


def recompute_series(transcripts):
    """Verify an ordered history from an empty ledger, including every prior-paid claim."""
    plans, seen, paid, receipts = {}, {}, set(), []
    for entry in transcripts:
        rid = entry["descriptor"]["roundId"]
        receipt = recompute(entry)
        plan = digest(entry["descriptor"])
        if plans.setdefault(rid, plan) != plan:
            raise ValueError("round descriptor changed between adjudications")
        if rid in seen:
            if seen[rid] != entry["attestation"]["sha256"]:
                raise ValueError("conflicting closed round in history")
            continue
        if receipt["status"] != "UNKNOWN":
            checked, _, clean = reference(entry["descriptor"], entry["truth"], entry["selection"])
            candidates = set(checked) | ({clean} if clean is not None else set())
            if set(entry["prepaid"]) != paid & candidates or paid & set(receipt["paidFacts"]):
                raise ValueError("cross-round paid-fact history mismatch")
            paid.update(receipt["paidFacts"])
            seen[rid] = entry["attestation"]["sha256"]
        receipts.append(receipt)
    return receipts
