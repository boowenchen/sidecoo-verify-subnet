"""Read a caller-selected ERC-20 receipt on fixed, independently operated public RPCs."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import urllib.error
import urllib.request

from .replay import canonical, hexbytes, replay_case

CHAINS = {
    8453: ("Base", "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
           {"Base": "https://mainnet.base.org", "PublicNode": "https://base-rpc.publicnode.com"}),
    56: ("BNB Smart Chain", "0x55d398326f99059ff775485246999027b3197955",
         {"BNB Chain": "https://bsc-dataseed.bnbchain.org", "PublicNode": "https://bsc-rpc.publicnode.com"}),
}


def request_rpc(endpoint, method, params):
    req = urllib.request.Request(endpoint, canonical({"jsonrpc":"2.0","id":1,"method":method,"params":params}),
                                 {"Content-Type":"application/json","User-Agent":"sidecoo-verify/1"})
    with urllib.request.urlopen(req, timeout=4) as response:
        raw = response.read(12_000_001)
    if len(raw) > 12_000_000:
        raise ValueError("RPC response too large")
    return json.loads(raw)


def check_live(case, request=request_rpc):
    """Confirm an explicitly pinned header below each provider's finalized head."""
    chain_id = case["chainId"]
    try:
        chain, _, providers = CHAINS[chain_id]
        tx = hexbytes(case["txHash"], 32)
        hexbytes(case["blockHash"],32)
        hexbytes(case["asset"],20)
        height = case["blockNumber"]
        if type(height) is not int or height < 0 or type(case["logIndex"]) is not int or case["logIndex"] < 0:
            raise ValueError("invalid height or index")
    except (KeyError, ValueError, TypeError) as exc:
        return {"status":"UNKNOWN","facts":[],"reason":str(exc),"digest":None,"penalize":False,"rpcCalls":0,"calls":[]}
    calls = [(provider, url, method, params, slot) for provider,url in providers.items() for method,params,slot in
             [("eth_chainId",[],"chainId"),("eth_getBlockByNumber",["finalized",False],"finalized"),
              ("eth_getBlockByNumber",[hex(height),False],"header"),("eth_getTransactionReceipt",[tx],"receipt")]]
    def fetch(item):
        provider, url, method, params, slot = item
        start = dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            result = request(url,method,params)
            status = "OK" if result.get("result") is not None else str(result.get("error",{}).get("code","missing"))
        except (OSError, ValueError, TypeError) as exc:
            status = str(getattr(exc, "code", type(exc).__name__))
            result = {"error":{"code":status}}
        return provider, slot, result, {"provider":provider,"method":method,"params":params,"startUtc":start,
            "endUtc":dt.datetime.now(dt.timezone.utc).isoformat(),"status":status}
    sources = {p:{"endpoint":url,"headers":{},"receipts":{}} for p,url in providers.items()}
    logs = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for p,slot,result,entry in pool.map(fetch, calls):
            logs.append(entry)
            if slot == "header":
                sources[p]["headers"][str(height)] = result
            elif slot == "receipt":
                sources[p]["receipts"][tx] = result
            else:
                sources[p][slot] = result
    bundle = {"chainId":chain_id,"chain":chain,"anchorHash":case["blockHash"],"anchorNumber":height,
              "sources":sources,"requestLog":logs}
    verdict = replay_case(case,bundle=bundle)
    verdict.update(rpcCalls=len(logs),calls=logs,raw=bundle)
    return verdict

