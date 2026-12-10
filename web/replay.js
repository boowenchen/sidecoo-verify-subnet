/* Rebuild each provider's canonical receipt independently in the browser. */
"use strict";
const TransferTopic =
  "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef";
const ordered = (x) =>
  Array.isArray(x)
    ? x.map(ordered)
    : x && typeof x === "object"
      ? Object.fromEntries(
          Object.keys(x)
            .sort()
            .map((k) => [k, ordered(x[k])]),
        )
      : x;
const integer = (s) => Number.parseInt(s, 16);
function requireCheck(ok, message) {
  if (!ok) throw Error(message);
}
async function sha(value) {
  const bytes = new TextEncoder().encode(JSON.stringify(ordered(value)));
  return Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
    (b) => b.toString(16).padStart(2, "0"),
  ).join("");
}
function normalizeLog(log) {
  return {
    address: log.address.toLowerCase(),
    blockHash: log.blockHash.toLowerCase(),
    blockNumber: integer(log.blockNumber),
    txHash: log.transactionHash.toLowerCase(),
    txIndex: integer(log.transactionIndex),
    logIndex: integer(log.logIndex),
    topics: log.topics.map((t) => t.toLowerCase()),
    data: log.data.toLowerCase(),
    removed: log.removed || false,
  };
}
async function checkSource(example, src) {
  const c = example.case,
    rec = src.receipt,
    anchor = example.anchor;
  requireCheck(
    src.chainId === c.chainId && src.finalized.number >= anchor.number,
    "Finality unavailable",
  );
  let head = anchor.hash;
  let height = anchor.number;
  for (const link of src.path) {
    requireCheck(
      link.number === height && link.hash === head,
      "Finalized header path diverged",
    );
    head = link.parentHash;
    height--;
  }
  const last = src.path.at(-1);
  requireCheck(
    last && last.number === c.blockNumber && last.hash === c.blockHash,
    "Pinned block mismatch",
  );
  requireCheck(
    rec &&
      rec.status === "0x1" &&
      rec.blockHash.toLowerCase() === c.blockHash &&
      integer(rec.blockNumber) === c.blockNumber &&
      rec.transactionHash.toLowerCase() === c.txHash &&
      src.transactions[integer(rec.transactionIndex)]?.toLowerCase() ===
        c.txHash,
    "Receipt identity mismatch",
  );
  const logs = rec.logs.map(normalizeLog);
  requireCheck(
    logs.every(
      (l, i) =>
        !l.removed &&
        l.txHash === c.txHash &&
        l.blockHash === c.blockHash &&
        l.blockNumber === c.blockNumber &&
        l.txIndex === integer(rec.transactionIndex) &&
        l.logIndex === logs[0].logIndex + i,
    ),
    "Receipt scope incomplete",
  );
  const l = logs.find((item) => item.logIndex === c.logIndex);
  requireCheck(
    l &&
      l.topics.length === 3 &&
      l.topics[0] === TransferTopic &&
      l.address === c.asset &&
      l.topics.slice(1).every((t) => /^0x0{24}[a-f0-9]{40}$/.test(t)) &&
      /^0x[a-f0-9]{64}$/.test(l.data),
    "Selected transfer missing",
  );
  const fact = {
    chainId: c.chainId,
    blockHash: c.blockHash,
    txHash: c.txHash,
    logIndex: c.logIndex,
    factType: "erc20.transfer",
    asset: l.address,
    from: "0x" + l.topics[1].slice(-40),
    to: "0x" + l.topics[2].slice(-40),
    amountRaw: BigInt(l.data).toString(),
  };
  return {
    fact,
    digest: await sha({
      blockHash: c.blockHash,
      txHash: c.txHash,
      status: 1,
      logs,
    }),
  };
}
async function replayPair(data, fault) {
  const sample = structuredClone(data),
    sources = sample.sources;
  try {
    requireCheck(
      sources.length === 2 && sources[0].operator !== sources[1].operator,
      "Independent provider pair missing",
    );
    if (fault === "429") throw Error("Secondary RPC returned HTTP 429");
    if (fault === "fork") sources[1].path.at(-1).hash = "injected-fork";
    if (fault === "missing-log")
      sources[1].receipt.logs = sources[1].receipt.logs.filter(
        (l) => integer(l.logIndex) !== sample.case.logIndex,
      );
    const [a, b] = await Promise.all(
      sources.map((s) => checkSource(sample, s)),
    );
    requireCheck(
      a.digest === b.digest &&
        a.digest === sample.expected.digest &&
        JSON.stringify(ordered(a.fact)) === JSON.stringify(ordered(b.fact)) &&
        JSON.stringify(ordered(a.fact)) ===
          JSON.stringify(ordered(sample.expected.fact)),
      "Independent evidence differs",
    );
    return { status: "VERIFIED", digest: a.digest, fact: a.fact };
  } catch (e) {
    return { status: "UNKNOWN", reason: e.message, penalize: false };
  }
}

async function poolArchive(path) {
  let bytes;
  if (window.verifyOffline) {
    bytes = Uint8Array.from(atob(window.verifyOffline[path]), (c) =>
      c.charCodeAt(0),
    );
  } else {
    const response = await fetch(path);
    requireCheck(response.ok, "Raw pool capture unavailable");
    bytes = new Uint8Array(await response.arrayBuffer());
  }
  const stream = new Blob([bytes]).stream();
  const json =
    bytes[0] === 0x1f && bytes[1] === 0x8b
      ? stream.pipeThrough(new DecompressionStream("gzip"))
      : stream;
  return new Response(json).json();
}

async function reconcilePoolSource(c, records) {
  const value = (key) => records[key].response.result;
  const block = value("block"),
    parent = value("parent");
  requireCheck(
    integer(value("chainId")) === c.chainId &&
      block.hash === c.blockHash &&
      integer(block.number) === c.blockNumber &&
      integer(value("finalized").number) >= c.blockNumber &&
      parent.hash === c.parentHash &&
      block.parentHash === parent.hash &&
      value("blockAfter").hash === block.hash &&
      value("parentAfter").hash === parent.hash,
    "Canonical window changed",
  );
  const poolTopic = "0x" + c.pool.slice(2).padStart(64, "0");
  const balanceSelector = "0x70a08231" + poolTopic.slice(2);
  function call(key, target, selector, pin) {
    const { method, params } = records[key];
    const [request, at] = params;
    requireCheck(
      method === "eth_call" &&
        request.to === target &&
        request.data === selector &&
        (at === pin.number ||
          (at?.blockHash === pin.hash && at.requireCanonical === true)),
      "Unpinned contract call",
    );
    return value(key);
  }
  const amountBefore = BigInt(
    call("balanceBefore", c.asset, balanceSelector, parent),
  );
  const amountAfter = BigInt(
    call("balanceNow", c.asset, balanceSelector, block),
  );
  const reserves = call("stateNow", c.pool, "0x0902f1ac", block).toLowerCase();
  const txs = block.transactions.map((s) => s.toLowerCase());
  requireCheck(
    new Set(txs).size === txs.length && txs.includes(c.txHash),
    "Block membership mismatch",
  );
  const receipts = records.receipts
    ? [...value("receipts")]
    : txs.map((tx) => value("receipt:" + tx));
  requireCheck(receipts.length === txs.length, "Incomplete block receipts");
  receipts.sort(
    (a, b) => integer(a.transactionIndex) - integer(b.transactionIndex),
  );
  let logsSeen = 0,
    incoming = 0n,
    outgoing = 0n,
    lastSync;
  const witness = receipts.map((receipt, i) => {
    const tx = txs[i],
      status = integer(receipt.status);
    requireCheck(
      receipt.transactionHash.toLowerCase() === tx &&
        receipt.blockHash === block.hash &&
        integer(receipt.blockNumber) === c.blockNumber &&
        integer(receipt.transactionIndex) === i &&
        (status === 1 || (status === 0 && receipt.logs.length === 0)),
      "Receipt identity mismatch",
    );
    const logs = receipt.logs.map((raw) => {
      const l = normalizeLog(raw);
      requireCheck(
        !l.removed &&
          l.logIndex === logsSeen++ &&
          l.txHash === tx &&
          l.txIndex === i &&
          l.blockHash === c.blockHash &&
          l.blockNumber === c.blockNumber,
        "Incomplete or divergent logs",
      );
      if (
        l.address === c.asset &&
        l.topics.length === 3 &&
        l.topics[0] === TransferTopic
      ) {
        if (l.topics[1] === poolTopic) outgoing += BigInt(l.data);
        if (l.topics[2] === poolTopic) incoming += BigInt(l.data);
      }
      if (
        l.address === c.pool &&
        l.topics.length === 1 &&
        l.topics[0] ===
          "0x1c411e9a96e071241c2f21f7726b17ae89e3cab4c78be50e062b03a9fffbbad1"
      )
        lastSync = l.data;
      return {
        address: l.address,
        topics: l.topics,
        data: l.data,
        blockHash: l.blockHash,
        blockNumber: block.number,
        transactionHash: tx,
        transactionIndex: "0x" + i.toString(16),
        logIndex: "0x" + l.logIndex.toString(16),
        removed: false,
      };
    });
    return [tx, status, logs];
  });
  requireCheck(
    lastSync === reserves.slice(0, 130),
    "Last Sync and reserve call disagree",
  );
  const delta = amountBefore - amountAfter;
  requireCheck(
    outgoing - incoming === delta,
    "Transfers and account balances disagree",
  );
  return {
    digest: await sha(witness),
    delta: delta.toString(),
    logs: logsSeen,
    transactions: txs.length,
  };
}

async function replayPool(c, archive) {
  try {
    const sources = Object.values(archive.sources);
    requireCheck(
      sources.length === 2 && sources[0].endpoint !== sources[1].endpoint,
      "Independent sources unavailable",
    );
    const [a, b] = await Promise.all(
      sources.map((s) => reconcilePoolSource(c, s.records)),
    );
    requireCheck(
      JSON.stringify(a) === JSON.stringify(b) &&
        a.digest === c.scope.fullReceiptDigest &&
        BigInt(a.delta) ===
          BigInt(c.scope.token0BalanceBefore) -
            BigInt(c.scope.token0BalanceAfter),
      "Provider or archived scope mismatch",
    );
    return { status: "VERIFIED", ...a };
  } catch (error) {
    return { status: "UNKNOWN", reason: error.message, penalize: false };
  }
}
