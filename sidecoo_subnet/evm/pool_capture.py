"""Acquire pinned pair state and complete EVM block receipts from independent operators."""
from __future__ import annotations

import datetime as dt
from concurrent.futures import ThreadPoolExecutor

from .fixture import GET_RESERVES
from .live import CHAINS, request_rpc


def query_source(spec, url):
    records = {}
    def get(key, method, params):
        start = dt.datetime.now(dt.timezone.utc).isoformat()
        response = request_rpc(url, method, params)
        records[key] = {"method":method,"params":params,"startedUtc":start,
                        "endedUtc":dt.datetime.now(dt.timezone.utc).isoformat(),"response":response}
        if response.get("result") is None:
            raise ValueError(f"{key}: provider error {response.get('error',{}).get('code','missing')}")
        return response["result"]
    height = int(spec["height"], 16)
    start_reads = {"finalized":("eth_getBlockByNumber",["finalized",False]),"chainId":("eth_chainId",[]),
                   "parent":("eth_getBlockByNumber",[hex(height-1),False]),"block":("eth_getBlockByNumber",[hex(height),False]),
                   "receipts":("eth_getBlockReceipts",[hex(height)])}
    individual = url == "https://bsc-mainnet.public.blastapi.io"
    if individual:
        del start_reads["receipts"]
    def run(item):
        key,(method,params) = item
        return key,get(key, method,params)
    with ThreadPoolExecutor(3) as worker:
        anchors = dict(worker.map(run,start_reads.items()))
    if int(anchors["finalized"]["number"],16) < height:
        raise ValueError("block has not finalized")
    if individual:
        tasks = {f"receipt:{tx}":("eth_getTransactionReceipt",[tx]) for tx in anchors["block"]["transactions"]}
        with ThreadPoolExecutor(4) as worker:
            list(worker.map(run,tasks.items()))
    pin = {"blockHash":anchors["block"]["hash"],"requireCanonical":True}
    prior = {"blockHash":anchors["parent"]["hash"],"requireCanonical":True}
    # BSC nodes can reject EIP-1898 on eth_call. Fence numbered calls with
    # repeated finalized historical headers from both providers.
    if spec["chainId"] == 56:
        pin,prior = hex(height),hex(height - 1)
    pool, first, second = spec["pool"],spec["token0"],spec["token1"]
    balance_data = "0x70a08231" + pool[2:].rjust(64,"0")
    pair_data = "0xe6a43905" + first[2:].rjust(64,"0") + second[2:].rjust(64,"0")
    reads = {"stateNow":(pool, GET_RESERVES,pin),"stateBefore":(pool,GET_RESERVES,prior),
             "balanceNow":(first,balance_data,pin),"balanceBefore":(first,balance_data,prior),
             "token0":(pool,"0x0dfe1681",pin),"token1":(pool,"0xd21220a7",pin),
             "factory":(pool,"0xc45a0155",pin),"registered":(spec["factory"],pair_data,pin),
             "decimals":(first,"0x313ce567",pin)}
    jobs = {key:("eth_call",[{"to":addr,"data":data},query]) for key,(addr,data,query) in reads.items()}
    with ThreadPoolExecutor(3) as worker:
        list(worker.map(run,jobs.items()))
    for key, number in (("parent",height-1),("block",height)):
        checked = get(key + "After", "eth_getBlockByNumber",[hex(number),False])
        if checked["hash"] != anchors[key]["hash"]:
            raise ValueError("historical block changed during state reads")
    return {"endpoint":url, "records":records}


def capture_pool(spec):
    providers = CHAINS[spec["chainId"]][2]
    if spec["chainId"] == 56:
        providers = {"PublicNode":providers["PublicNode"],"Blast":"https://bsc-mainnet.public.blastapi.io"}
    with ThreadPoolExecutor(2) as worker:
        results = list(worker.map(lambda pair: (pair[0],query_source(spec,pair[1])),providers.items()))
    return {"spec":spec,"capturedUtc":dt.datetime.now(dt.timezone.utc).isoformat(),"sources":dict(results)}

