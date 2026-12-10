"""Exact case budgets, scoped negatives, atomic identity and chain quantization."""

from __future__ import annotations

import re
from collections import defaultdict
from fractions import Fraction as F

from .protocol import canonical, digest, evm_hash

ID_FIELDS = {"chainId", "blockHash", "txHash", "logIndex", "factType"}
ANNOTATIONS = {"annotation", "description", "note"}
KIND = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,95}\Z")
MAX_UNVERIFIED_FACTS = 8


def _integer(value):
    if type(value) is int:
        number = value
    elif isinstance(value, str):
        number = int(value, 16 if value.lower().startswith("0x") else 10)
    else:
        raise ValueError("integer required")
    if number < 0:
        raise ValueError("negative quantity")
    return number


def _normalize(value):
    if isinstance(value, dict):
        return {k: _normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    if isinstance(value, str) and re.fullmatch(r"0[xX][0-9a-fA-F]+", value):
        return value.lower()
    return value


def _atom(fact, desc):
    if not isinstance(fact, dict):
        raise ValueError("missing fact object")
    chain = _integer(fact["chainId"])
    block = evm_hash(fact["blockHash"])
    if (chain, block) != (desc["chainId"], desc["blockHash"]):
        raise ValueError("fact off anchor")
    kind = fact["factType"]
    if not isinstance(kind, str) or not KIND.fullmatch(kind):
        raise ValueError("unknown fact type format")
    identity = [chain, block, evm_hash(fact["txHash"]), _integer(fact["logIndex"]), kind.lower()]
    proof = {k: _normalize(v) for k, v in fact.items() if k not in ID_FIELDS | ANNOTATIONS}
    if not proof:
        raise ValueError("evidence required")
    return canonical(identity).decode(), digest(proof)


def _scope_key(desc, value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{64}", value):
        raise ValueError("invalid complete-scope digest")
    return canonical(
        ["clean-scope", desc["chainId"], desc["blockHash"], value.lower().removeprefix("0x")]
    ).decode()


def pending_reason(desc, truth):
    if truth["status"] == "UNKNOWN":
        return truth.get("reason", "source-unavailable")
    if truth.get("facts") == []:
        if not truth.get("complete"):
            return "no verified coverage"
        try:
            _scope_key(desc, truth.get("scopeDigest"))
        except ValueError:
            return "missing bounded scope"
        proof = truth.get("scopeProof")
        if not isinstance(proof, dict) or not proof:
            return "complete scope evidence unavailable"
        if truth.get("scopeProofDigest", digest(proof)) != digest(proof):
            return "scope proof disagrees with reference digest"
    return None


def reference(desc, truth, selection):
    if truth.get("status") != "VERIFIED" or type(truth.get("complete")) is not bool:
        raise ValueError("invalid adjudicated truth")
    if not isinstance(truth.get("facts"), list):
        raise ValueError("missing confirmed fact list")
    checked = {}
    for fact in truth["facts"]:
        key, proof = _atom(fact, desc)
        if key in checked and checked[key] != proof:
            raise ValueError("contradictory reference for atomic fact")
        checked[key] = proof
    baseline = set()
    for fact in selection.get("baseline", []):
        key, proof = _atom(fact, desc)
        if checked.get(key) != proof:
            raise ValueError("baseline lacks source corroboration")
        baseline.add(key)
    clean = None
    if truth["complete"] and not checked:
        clean = _scope_key(desc, truth.get("scopeDigest"))
        if selection.get("baselineScopeDigest") is not None:
            if _scope_key(desc, selection["baselineScopeDigest"]) != clean:
                raise ValueError("unconfirmed baseline scope")
            baseline.add(clean)
    return checked, baseline, clean


def _claims(desc, answer, checked, complete):
    """Return unique verified IDs and distinct unsupported claims, including conflicting payloads."""
    correct, incorrect, unverified = set(), set(), set()
    unverified_items = 0
    for fact in answer["facts"]:
        try:
            key, proof = _atom(fact, desc)
        except (KeyError, ValueError, TypeError):
            incorrect.add(("invalid", digest(fact)))
            continue
        if key not in checked and not complete:
            # Repeating the same claim still consumes reveal bandwidth.
            unverified_items += 1
            if unverified_items > MAX_UNVERIFIED_FACTS:
                return None
            unverified.add(key)
        elif checked.get(key) == proof:
            correct.add(key)
        else:
            incorrect.add((key, proof))
    return correct, len(incorrect), len(unverified)


def _zero(reason):
    return dict(
        G=0,
        R=None,
        P=0,
        N=0,
        L=0,
        Q=0,
        QExact="0",
        tp=0,
        fp=0,
        reason=reason,
        credit="0",
        awardedFacts=[],
    )


def quantize(credits):
    """Scale to max 65535; nearest integer, halves up. All-zero means skip the extrinsic."""
    values = {k: F(v) for k, v in credits.items()}
    if any(v < 0 for v in values.values()):
        raise ValueError("negative credit")
    top = max(values.values(), default=F(0))
    if not top:
        return {}
    return {k: int(v * 65535 / top + F(1, 2)) for k, v in sorted(values.items())}


def compute(desc, submissions, last_error, truth, selection, prepaid):
    checked, baseline, clean = reference(desc, truth, selection)
    denominator = len(checked) if clean is None else 1
    per_fact = F(desc["budget"], denominator) if denominator else F(0)
    scores, claimants, qualities = {}, defaultdict(list), {}
    for hotkey, resource in sorted(desc["admission"].items()):
        entry = submissions.get(hotkey)
        if not resource or entry is None:
            scores[hotkey] = _zero(
                "no-resource" if not resource else last_error.get(hotkey, "missing-commit")
            )
            continue
        answer, commit_ms = entry
        if answer.get("status", "VERIFIED") != "VERIFIED":
            scores[hotkey] = _zero(
                "miner-abstained" if answer.get("status") == "UNKNOWN" else "invalid-status"
            )
            continue
        claims = _claims(desc, answer, checked, truth["complete"])
        if claims is None:
            scores[hotkey] = _zero("unverified-fact-limit")
            continue
        valid, fp, unverified = claims
        if (
            clean is not None
            and not fp
            and not answer["facts"]
            and answer.get("scopeProof") == truth["scopeProof"]
        ):
            try:
                if _scope_key(desc, answer.get("scopeDigest")) == clean:
                    valid.add(clean)
            except ValueError:
                pass
        tp = len(valid)
        if not tp:
            scores[hotkey] = {**_zero("no-verified-evidence"), "fp": fp}
            if unverified and not fp:
                scores[hotkey].update(
                    G=None,
                    P=None,
                    N=None,
                    L=None,
                    Q=None,
                    QExact=None,
                    reason="coverage-unknown",
                    unverified=unverified,
                )
            continue
        added = valid - baseline - prepaid
        recall = F(tp, len(checked)) if truth["complete"] and checked else None
        precision = max(F(0), F(tp - 2 * fp, tp + fp))
        novelty = F(len(added), tp)
        elapsed = commit_ms - desc["openedMs"]
        latency = min(F(1), max(F(0), F(15000 - elapsed, 10000)))
        quality = 30 * precision + 15 * novelty + 10 * latency
        quality = (45 * recall + quality) / 100 if recall is not None else quality / 55
        qualities[hotkey] = quality
        scores[hotkey] = dict(
            G=1,
            R=float(recall) if recall is not None else None,
            P=float(precision),
            N=float(novelty),
            L=float(latency),
            Q=float(quality),
            QExact=str(quality),
            tp=tp,
            fp=fp,
            credit="0",
            awardedFacts=[],
            reason="valid" if added else "already-known",
        )
        if unverified:
            scores[hotkey]["unverified"] = unverified
        for key in added:
            claimants[key].append(hotkey)
    credits = dict.fromkeys(scores, F(0))
    paid = []
    for key, keys in sorted(claimants.items()):
        resource_sum = sum(desc["admission"][k] for k in keys)
        paid_here = F(0)
        for hotkey in sorted(keys):
            fraction = F(desc["admission"][hotkey], resource_sum)
            amount = per_fact * fraction * qualities[hotkey]
            if amount:
                scores[hotkey]["awardedFacts"].append(
                    dict(fact=key, resourceShare=str(fraction), credit=str(amount))
                )
                credits[hotkey] += amount
                paid_here += amount
        if paid_here:
            paid.append(key)
    for hotkey in credits:
        scores[hotkey]["credit"] = str(credits[hotkey])
    total = sum(credits.values(), F(0))
    return dict(
        status="SETTLED" if total else "NO_INCREMENT",
        roundId=desc["roundId"],
        chainId=desc["chainId"],
        blockHash=desc["blockHash"],
        budget=desc["budget"],
        unitBudget=str(per_fact),
        scores=scores,
        credits={k: str(v) for k, v in credits.items()},
        allocated=str(total),
        unallocated=str(desc["budget"] - total),
        paidFacts=paid,
        weights=quantize(credits),
    )
