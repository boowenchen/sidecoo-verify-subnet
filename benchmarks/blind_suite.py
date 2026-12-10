"""Freeze predictions without oracle access, then open labels and score all comparators."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import platform
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmarks.blind_suite_data import BLIND, filehash, save_zip, seal
from sidecoo_subnet.evm.fixture import MeteredRPC, SourceUnavailable
from sidecoo_subnet.evm.replay import ROOT, canonical, read_gzip
from sidecoo_subnet.neurons.strategies import MINERS, TRIO, discover_case, fact_key, verify_clear_case

TOPOLOGY = json.loads((BLIND / "design.json").read_text(encoding="utf-8"))["topology"]


def load_blind_cases():
    return read_gzip(BLIND / "cases.json.gz")


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def pack(parts, case):
    facts = {fact_key(f):f for p in parts for f in p["facts"]}
    focus = any(f.get("pool") == case["pool"] for f in facts.values())
    unknown = any(p["status"] == "UNKNOWN" for p in parts)
    return {"prediction":"POSITIVE" if focus else ("UNKNOWN" if unknown else "NEGATIVE"),
            "facts":list(facts.values()),"calls":[c for p in parts for c in p["calls"]]}


def centralized(case, outage):
    rpc = MeteredRPC(case, 6, extra_outage=outage)
    results = []
    for name in TRIO:
        miner = MINERS[name]
        start = len(rpc.calls)
        try:
            facts = miner.search(case, lambda method, *p: rpc.call(miner.provider, method, *p), miner.default_budget)
            status = "VERIFIED" if facts else "CLEAR"
        except (SourceUnavailable, KeyError, IndexError, TypeError, ValueError):
            facts, status = [], "UNKNOWN"
        results.append({"status":status,"facts":facts,"calls":rpc.calls[start:]})
    return pack(results, case)


def topology_run(case, architecture, fault=None):
    """Run the same three searches on shared or independently metered routes."""
    if architecture == "central":
        route = TOPOLOGY["central"]
        shared = MeteredRPC(case, route["quota"], extra_outage=(
            fault["target"] if fault and fault["kind"] == "provider" else None))
        routes = [(route, shared)] * len(TRIO)
    else:
        unavailable = fault["target"] if fault and fault["kind"] == "provider" else None
        routes = [(r, MeteredRPC(case, r["quota"], extra_outage=unavailable))
                  for r in TOPOLOGY["network"]]
    parts, statuses = [], {}
    for name, (route, rpc) in zip(TRIO, routes, strict=True):
        miner = MINERS[name]
        start = len(rpc.calls)
        facts = []
        if fault and fault["kind"] == "operator" and route["operator"] == fault["target"]:
            status, reason = "UNKNOWN", "operator offline"
        else:
            def call(method, *params):
                return rpc.call(route["provider"], method, *params)
            try:
                facts = miner.search(case, call, miner.default_budget)
                status, reason = ("VERIFIED" if facts else "CLEAR"), "scope checked"
            except SourceUnavailable as exc:
                status, reason = "UNKNOWN", str(exc)
        statuses[name] = {"operator":route["operator"], "provider":route["provider"],
                          "quota":route["quota"], "status":status, "reason":reason}
        parts.append({"status":status, "facts":facts, "calls":rpc.calls[start:]})
    return {**pack(parts, case), "members":statuses}


def evaluate(case):
    result = {}
    for name in MINERS:
        result[name] = pack([discover_case(name, case, budget=6)], case)
    members = [discover_case(name, case) for name in TRIO]
    result["ensemble"] = pack(members, case)
    result["memberFacts"] = {name:part["facts"] for name,part in zip(TRIO,members)}
    result["central"] = centralized(case, None)
    outage = "A" if int(case["blockHash"], 16) % 4 == 0 else None
    result["outageSelected"] = bool(outage)
    result["ensembleFault"] = pack([discover_case(n, case, outage=outage) for n in TRIO], case)
    result["centralFault"] = centralized(case, outage)
    result["topology"] = {}
    for name, fault in TOPOLOGY["scenarios"].items():
        injected = int(case["blockHash"], 16) & (1 << fault["hashBit"]) == 0
        result["topology"][name] = {
            "injected": injected,
            **{arch:topology_run(case, arch, fault if injected else None)
               for arch in ("central", "network")}
        }
    return result


def check_files(names):
    seal_doc = json.loads((BLIND / "commitment.json").read_text(encoding="utf-8"))
    for name in names:
        if filehash(BLIND / name) != seal_doc["files"][name]:
            raise ValueError(f"opening does not match sealed file: {name}")
    return seal_doc


def predict():
    check_files(["design.json","cases.json.gz"])
    code = ["sidecoo_subnet/neurons/strategies.py","sidecoo_subnet/evm/fixture.py","benchmarks/blind_suite.py",
            "benchmarks/blind_suite_data.py","evidence/blind/v2/commitment.json"]
    frozen = {path:filehash(ROOT / path) for path in code}
    lockpath = BLIND / "evaluation-lock.json"
    if lockpath.exists():
        if json.loads(lockpath.read_text(encoding="utf-8"))["files"] != frozen:
            raise ValueError("evaluator differs from its sealed version")
    else:
        write_json(lockpath, {"frozenUtc":utc(),"files":frozen})
    cases = load_blind_cases()
    addresses, blocks = set(), set()
    for case in cases:
        group = {v for w in case["watches"] for v in (w["pool"], w["asset"])}
        if addresses & group or case["blockHash"] in blocks:
            raise ValueError("held-out address/block group reused")
        addresses |= group
        blocks.add(case["blockHash"])
    dev = read_gzip(BLIND / "dev.json.gz")
    for d in dev:
        c = d["case"]
        if c["blockHash"] in blocks or {v for w in c["watches"] for v in (w["pool"],w["asset"])} & addresses:
            raise ValueError("development group overlaps held-out group")
    started, cpu = time.monotonic(), time.process_time()
    predictions, timings = {}, []
    for case in cases:
        start = time.monotonic()
        predictions[case["caseId"]] = evaluate(case)
        elapsed = time.monotonic() - start
        timings.append(elapsed)
        if elapsed > 15:
            raise RuntimeError("15-second same-hardware case ceiling exceeded")
    path = BLIND / "predictions.json.gz"
    receipt = BLIND / "prediction-commitment.json"
    if receipt.exists():
        output_hash = filehash(path)
        if (json.loads(receipt.read_text(encoding="utf-8"))["sha256"] != output_hash
                or read_gzip(path) != predictions):
            raise ValueError("predictions differ from original sealed predictions")
    else:
        save_zip(path, predictions)
        output_hash = filehash(path)
    if not receipt.exists():
        write_json(receipt, {"sealedUtc":utc(),"sha256":output_hash,"sample":len(predictions),"labelReads":0,
                            "python":platform.python_version(),"machine":platform.machine(),"workers":1,
                            "wallSeconds":round(time.monotonic()-started,6),"cpuSeconds":round(time.process_time()-cpu,6),
                            "p95SecondsAllArms":round(sorted(timings)[math.ceil(.95*len(timings))-1],8),
                            "maxSecondsAllArms":round(max(timings),8)})
    print(f"Sealed {len(cases)} predictions; sha256 {output_hash}.")


def interval(n, total):
    if total == 0:
        return None
    z = 1.959963984540054
    p = n / total
    denom = 1 + z*z/total
    center = (p + z*z/(2*total)) / denom
    offset = z*math.sqrt(p*(1-p)/total + z*z/(4*total*total))/denom
    return [round(max(0,center-offset),5),round(min(1,center+offset),5)]


def confusion(rows):
    cm = Counter()
    for true, pred in rows:
        cm["unknownPositive" if true else "unknownNegative"] += pred == "UNKNOWN"
        cm["TP"] += true and pred == "POSITIVE"
        cm["FP"] += not true and pred == "POSITIVE"
        cm["FN"] += true and pred != "POSITIVE"
        cm["TN"] += not true and pred == "NEGATIVE"
    pos, calls = cm["TP"]+cm["FN"], cm["TP"]+cm["FP"]
    return {**cm,"precision":cm["TP"]/calls if calls else None,"recall":cm["TP"]/pos if pos else None,
            "precisionWilson95":interval(cm["TP"],calls),"recallWilson95":interval(cm["TP"],pos),
            "unknownRate":(cm["unknownPositive"]+cm["unknownNegative"])/len(rows)}


def verified_response(case, label, output):
    facts = {canonical(f) for f in output["facts"]}
    truth = {canonical(f) for f in label["facts"]}
    if facts - truth:
        return False
    if label["positive"]:
        return (output["prediction"] == "POSITIVE" and
                any(f["pool"] == case["pool"] for f in output["facts"]))
    return (output["prediction"] == "NEGATIVE" and
            all(member["status"] != "UNKNOWN" for member in output["members"].values()))


def score_topology(predictions, cases, labels):
    scenarios = {}
    for name in TOPOLOGY["scenarios"]:
        result = {}
        for arch in ("central", "network"):
            counts = Counter()
            calls = Counter()
            for cid, prediction in predictions.items():
                trial = prediction["topology"][name]
                output = trial[arch]
                verified = verified_response(cases[cid], labels[cid], output)
                counts["verified"] += verified
                counts["injectedWindows"] += trial["injected"]
                counts["verifiedInjected"] += verified and trial["injected"]
                counts["unknown"] += output["prediction"] == "UNKNOWN"
                calls.update(c["status"] for c in output["calls"])
            result[arch] = {**counts, "windows":len(cases), "attemptedRPC":sum(calls.values()),
                            "callStatus":dict(calls), "verifiableRate":counts["verified"]/len(cases)}
        result["differencePP"] = 100 * (result["network"]["verified"] -
                                        result["central"]["verified"]) / len(cases)
        result["met10ppTarget"] = result["differencePP"] >= 10
        scenarios[name] = result
    return scenarios


def score():
    receipt = json.loads((BLIND / "prediction-commitment.json").read_text(encoding="utf-8"))
    path = BLIND / "predictions.json.gz"
    if receipt["sha256"] != filehash(path):
        raise ValueError("unsealed predictions")
    check_files(["cases.json.gz","dev.json.gz","design.json","oracle-opening.json.gz"])
    opening = read_gzip(BLIND / "oracle-opening.json.gz")
    predictions = read_gzip(path)
    labels = {row["caseId"]:row for row in opening["labels"]}
    cases = {c["caseId"]:c for c in load_blind_cases()}
    if set(predictions) != set(cases) or set(labels) != set(cases):
        raise ValueError("prediction/label sample mismatch")
    methods = [*MINERS, "ensemble","central","ensembleFault","centralFault"]
    by_method = {}
    kinds = ["pool.reserve_decrease","pool.net_outflow","pool.swap_output"]
    independent = {n:set() for n in TRIO}
    for name in methods:
        claims, valid, query_counts, outcomes, classes = set(), set(), Counter(), [], {k:[] for k in kinds}
        for cid, broad in predictions.items():
            case, label, pred = cases[cid], labels[cid], broad[name]
            truth = {canonical(f) for f in label["facts"]}
            reported = {canonical(f) for f in pred["facts"]}
            claims |= reported
            valid |= reported & truth
            query_counts.update(c["method"] for c in pred["calls"])
            outcomes.append((label["positive"],pred["prediction"]))
            for kind in kinds:
                target = any(f["factType"] == kind and f["pool"] == case["pool"] for f in label["facts"])
                found = any(f["factType"] == kind and f["pool"] == case["pool"] for f in pred["facts"])
                classes[kind].append((target,"POSITIVE" if found else ("UNKNOWN" if pred["prediction"] == "UNKNOWN" else "NEGATIVE")))
            if name == "ensemble":
                for arm in TRIO:
                    independent[arm].update(canonical(f) for f in broad["memberFacts"][arm] if canonical(f) in truth)
        calls = sum(query_counts.values())
        by_method[name] = {"confusion":confusion(outcomes),"factClaims":len(claims),"uniqueValidFacts":len(valid),
                           "factPrecision":len(valid)/len(claims) if claims else None,
                           "rpcCalls":calls,"rpcMethods":dict(query_counts),"factsPer1000RPC":1000*len(valid)/calls,
                           "verifiableRate":sum(pred != "UNKNOWN" for _,pred in outcomes)/len(outcomes),
                           "perClass":{kind:confusion(samples) for kind,samples in classes.items()}}
    strongest = max(MINERS, key=lambda n:by_method[n]["factsPer1000RPC"])
    ratio = by_method["ensemble"]["factsPer1000RPC"]/by_method[strongest]["factsPer1000RPC"]
    marginal = {arm:len(independent[arm]-set.union(*(independent[n] for n in TRIO if n != arm))) for arm in TRIO}
    valid_counts = Counter(f for facts in independent.values() for f in facts)
    overlapping_windows = 0
    multiple_predicates = 0
    for cid, case in cases.items():
        focus = {canonical(f) for f in labels[cid]["facts"] if f["pool"] == case["pool"]}
        multiple_predicates += len(focus) >= 2
        found = predictions[cid]["memberFacts"]
        overlapping_windows += sum(any(canonical(f) in focus for f in found[n]) for n in TRIO) >= 2
    summary = {"evidenceClass":"synthetic, held-out EVM ABI fixtures","cases":len(labels),
               "positives":sum(x["positive"] for x in labels.values()), "negatives":sum(not x["positive"] for x in labels.values()),
               "groupSplit":{"dev":12,"heldOut":len(cases),"blockHashOrAddressOverlap":0},
               "truthKind":"bounded on-chain-like facts; no address ownership inference",
               "strongestSingle":strongest,"ensembleVsStrongest":ratio,"exclusiveByStrategy":marginal,"methods":by_method,
               "outageWindows":sum(p["outageSelected"] for p in predictions.values()),
               "centralFaultDifferencePP":100*(by_method["ensembleFault"]["verifiableRate"]-by_method["centralFault"]["verifiableRate"]),
               "overlap":{"multiPredicateFocusWindows":multiple_predicates,
                          "focusWindowsSolvedByMultipleMiners":overlapping_windows,
                          "exactFactsFoundByMultipleMiners":sum(n >= 2 for n in valid_counts.values())},
               "topology":score_topology(predictions,cases,labels),
               "caseBudgetRPC":6,"openedAfterPredictions":receipt["sha256"]}
    write_json(BLIND / "results.json",summary)
    clean = next(c for cid,c in cases.items() if not labels[cid]["positive"] and not c["unavailable"])
    negative = verify_clear_case(clean)
    if negative["scopeDigest"] != labels[clean["caseId"]]["scopeDigest"]:
        raise ValueError("clean scope proof failed its sealed oracle commitment")
    write_json(BLIND / "clean-negative.json",negative)
    cm = by_method["ensemble"]["confusion"]
    print(f"{len(labels)} held-out windows; TP {cm['TP']}, FP {cm['FP']}, FN {cm['FN']}, TN {cm['TN']}, UNKNOWN-negative {cm['unknownNegative']}.")
    print(f"Precision {cm['precision']:.2%}, recall {cm['recall']:.2%}, ensemble/strongest {ratio:.3f}x, matched central fault gap {summary['centralFaultDifferencePP']:.1f} pp.")
    for name, scenario in summary["topology"].items():
        print(f"{name}: {scenario['network']['verified']}/{len(cases)} vs "
              f"{scenario['central']['verified']}/{len(cases)} verified ({scenario['differencePP']:+.1f} pp).")
    if cm["precision"] < .95 or cm["recall"] < .85 or ratio < 1.20 or sum(v>0 for v in marginal.values()) < 2:
        raise SystemExit("one or more unconditional local gates failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase",choices=["seal","predict","score","replay"],default="replay")
    phase = parser.parse_args().phase
    if phase == "seal":
        seal()
    if phase in ["predict","replay"]:
        predict()
    if phase in ["score","replay"]:
        score()

