"use strict";
const el = (id) => document.getElementById(id);
const fmt = (n) => new Intl.NumberFormat("en-US").format(n);
const short = (s) => (s.length > 22 ? s.slice(0, 12) + "…" + s.slice(-7) : s);
const element = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const chainName = (c) => (c.chainId === 8453 ? "Base" : "BNB Chain");
const itemTitle = (c) =>
  c.chainId === 8453 ? "USDC transfer" : "BSC-USD transfer";
function units(raw, decimals) {
  const s = String(raw).padStart(decimals + 1, "0");
  const tail = s.slice(-decimals).replace(/0+$/, "");
  return s.slice(0, -decimals) + (tail ? "." + tail : "");
}
let db,
  filtered = [],
  page = 0,
  selected,
  chainFilter = "all",
  generation = 0;
async function dataFile(path) {
  if (window.verifyOffline && Object.hasOwn(window.verifyOffline, path))
    return window.verifyOffline[path];
  const reply = await fetch(path, { cache: "no-store" });
  if (!reply.ok) throw Error("Snapshot unavailable");
  return reply.json();
}
function rows(target, pairs) {
  target.replaceChildren(
    ...pairs.map(([k, v, title]) => {
      const r = element("div"),
        val = element("dd", v);
      if (title) val.title = title;
      r.append(element("dt", k), val);
      return r;
    }),
  );
}
function stat(k, v, detail) {
  const box = element("article", undefined, "stat");
  box.append(
    element("span", k),
    element("strong", v),
    element("small", detail),
  );
  return box;
}
function pick(id) {
  selected = db.cases.find((c) => c.caseId === id);
  generation++;
  const c = selected;
  el("caseId").textContent = "CASE " + c.caseId;
  el("caseName").textContent = itemTitle(c);
  el("caseStatus").textContent = "Finalized";
  el("caseStatus").className = "badge";
  rows(el("details"), [
    ["Chain / block", chainName(c) + " / " + fmt(c.blockNumber)],
    ["Transaction", short(c.txHash), c.txHash],
    ["Block hash", short(c.blockHash), c.blockHash],
    [
      "Log / transfer",
      c.logIndex +
        " / " +
        units(c.amountRaw, c.decimals) +
        " " +
        (c.chainId === 8453 ? "USDC" : "BSC-USD"),
      "Raw units: " + c.amountRaw,
    ],
  ]);
  connectRound(el("caseRound"), c.caseId);
  const ops = db.networks[c.chainId].providers;
  el("sources").replaceChildren(
    ...ops.map((name) => {
      const b = element("div", undefined, "source-card");
      b.append(element("i"), element("b", name), element("small", "RPC"));
      return b;
    }),
  );
  el("rawLink").href = "data/replays/" + c.caseId + ".json";
  el("replayResult").replaceChildren();
  el("fault").value = "";
  el("replay").disabled = false;
  for (const btn of el("cases").querySelectorAll("button")) {
    const sel = btn.dataset.id === id;
    btn.classList.toggle("active", sel);
    btn.setAttribute("aria-pressed", String(sel));
  }
}
function renderList(reset = false) {
  const query = el("query").value.trim().toLowerCase();
  filtered = db.cases.filter(
    (c) =>
      (chainFilter === "all" || String(c.chainId) === chainFilter) &&
      [
        c.caseId,
        c.txHash,
        c.blockHash,
        String(c.blockNumber),
        c.assetLabel,
      ].some((s) => s.toLowerCase().includes(query)),
  );
  if (reset) page = 0;
  let visible = filtered.slice(page * 4, page * 4 + 4);
  el("cases").replaceChildren(
    ...visible.map((c) => {
      const b = element("button", undefined, "case-btn");
      b.dataset.id = c.caseId;
      b.setAttribute("aria-label", "Inspect case " + c.caseId);
      b.append(
        element("b", itemTitle(c)),
        element("small", short(c.txHash)),
        element("span", c.caseId),
      );
      b.onclick = () => {
        pick(c.caseId);
        if (matchMedia("(max-width:680px)").matches)
          document
            .querySelector(".inspector")
            .scrollIntoView({ block: "start" });
      };
      return b;
    }),
  );
  el("prev").disabled = page === 0;
  el("next").disabled = (page + 1) * 4 >= filtered.length;
  el("page").textContent = filtered.length
    ? page * 4 +
      1 +
      "–" +
      Math.min((page + 1) * 4, filtered.length) +
      " of " +
      filtered.length
    : "No matching cases";
  const inspector = document.querySelector(".inspector");
  inspector.hidden = visible.length === 0;
  if (visible.length)
    pick(
      visible.some((c) => c.caseId === selected?.caseId)
        ? selected.caseId
        : visible[0].caseId,
    );
}
async function replay() {
  const here = ++generation,
    c = selected,
    fault = el("fault").value;
  el("replay").disabled = true;
  try {
    const o = await replayPair(
      await dataFile("data/replays/" + c.caseId + ".json"),
      fault,
    );
    if (here !== generation) return;
    const ok = o.status === "VERIFIED";
    el("caseStatus").textContent = o.status;
    el("caseStatus").className = ok ? "badge" : "badge unknown";
    const message = ok
      ? "Both providers reproduced the same transfer. SHA-256 " + o.digest
      : o.reason + ". Settlement suspended. Miner penalty: 0.";
    el("replayResult").replaceChildren(
      element("div", message, ok ? "result" : "result unknown"),
    );
  } catch (e) {
    if (here === generation)
      el("replayResult").replaceChildren(
        element("div", e.message, "result unknown"),
      );
  } finally {
    if (here === generation) el("replay").disabled = false;
  }
}
function viewRound() {
  const r = db.rounds.find((v) => v.roundId === el("rounds").value);
  if (!r) return;
  const link = element("a", "Signed transcript ↗");
  link.href = "data/rounds/" + r.roundId + ".json";
  link.target = "_blank";
  link.rel = "noopener";
  const links = element("span", undefined, "round-links");
  links.append(link);
  el("roundDetail").replaceChildren(
    element("span", "Case " + r.caseId),
    element("span", r.status.replaceAll("_", " ")),
    element("span", "Allocated " + r.allocated + " / " + r.budget),
    links,
  );
}
function connectRound(anchor, caseId) {
  const found =
    db.rounds.find((r) => r.caseId === caseId && r.status === "SETTLED") ||
    db.rounds.find((r) => r.caseId === caseId);
  anchor.hidden = !found;
  if (!found) return;
  anchor.textContent = found.roundId + " · miner credit ↓";
  anchor.href = "#settlement";
  anchor.onclick = () => {
    el("rounds").value = found.roundId;
    viewRound();
  };
}
function showPool() {
  const p = db.pools.find((x) => x.caseId === el("poolCase").value);
  if (!p) return;
  const control = el("poolReplay");
  control.disabled = false;
  el("poolResult").replaceChildren();
  control.onclick = async () => {
    control.disabled = true;
    const current = () => el("poolCase").value === p.caseId;
    try {
      const result = await replayPool(
        p,
        await poolArchive("data/pools/" + p.raw),
      );
      if (!current()) return;
      const ok = result.status === "VERIFIED";
      const explanation = ok
        ? result.transactions +
          " receipts and " +
          result.logs +
          " logs per source. Transfers, balances and final reserves agree. SHA-256 " +
          result.digest
        : result.reason + ". Settlement suspended.";
      el("poolResult").replaceChildren(
        element(
          "div",
          result.status + " · " + explanation,
          ok ? "result" : "result unknown",
        ),
      );
    } catch (error) {
      if (current())
        el("poolResult").replaceChildren(
          element("div", "UNKNOWN · " + error.message, "result unknown"),
        );
    } finally {
      if (current()) control.disabled = false;
    }
  };
  const rawDelta =
    BigInt(p.scope.token0BalanceBefore) - BigInt(p.scope.token0BalanceAfter);
  const direction =
    rawDelta > 0n ? "outflow" : rawDelta < 0n ? "inflow" : "unchanged";
  el("poolTitle").textContent =
    p.assetSymbol + " / " + p.otherSymbol + " · " + direction;
  rows(el("poolDetails"), [
    ["Finalized block", chainName(p) + " / " + fmt(p.blockNumber)],
    [
      "Net " + direction,
      units(rawDelta < 0n ? -rawDelta : rawDelta, p.token0Decimals) +
        " " +
        p.assetSymbol,
    ],
    [
      "Checked block scope",
      p.scope.completeBlockTransactions +
        " transactions · " +
        p.scope.completeBlockLogs +
        " logs",
    ],
    ["Independent sources", p.operators.join(" + ")],
    [
      "Confirmed facts",
      p.facts
        .map((f) => f.replace("pool.", "").replaceAll("_", " "))
        .join(" · "),
    ],
  ]);
  const proof = element("a", "Two-provider raw capture ↗", "raw-link");
  proof.href = "data/pools/" + p.raw;
  const report = element("a", "Scope and proof JSON ↗", "raw-link");
  report.href = "data/pools/" + p.caseId + ".json";
  report.target = "_blank";
  report.rel = "noopener";
  const round = element("a", undefined, "raw-link");
  connectRound(round, p.caseId);
  el("poolLinks").replaceChildren(proof, report, round);
}
function boot(data) {
  db = data;
  el("mode").textContent = db.mode;
  el("chainMode").textContent = db.settlementState;
  for (const [cid, id] of [
    [8453, "ticksBase"],
    [56, "ticksBnb"],
  ]) {
    const group = db.cases.filter((c) => c.chainId === cid);
    el(id).replaceChildren(
      ...group.map((c) => {
        const tick = element("i");
        tick.title = c.caseId;
        return tick;
      }),
    );
  }
  el("coverageTotal").textContent = db.cases.length + " / " + db.cases.length;
  el("captureDate").textContent =
    "Captured " + db.capturedUtc.slice(0, 10) + " UTC";
  el("stats").replaceChildren(
    stat(
      "Finalized transfers",
      String(db.cases.length),
      "Two sources per event",
    ),
    stat(
      "Discovery uplift",
      db.uplift.toFixed(2) + "×",
      "Equal-budget synthetic benchmark",
    ),
    stat(
      "Copycat credit",
      db.gaming.copySharePercent.toFixed(2) + "%",
      "20 replicas · 20 sealed seeds",
    ),
    stat(
      "Local signed rounds",
      String(db.http.rounds),
      "One validator · three miners",
    ),
  );
  renderList(true);
  el("replay").onclick = replay;
  el("query").oninput = () => renderList(true);
  el("fault").onchange = () => {
    generation++;
    el("replay").disabled = false;
    el("replayResult").replaceChildren();
    el("caseStatus").textContent = "Finalized";
    el("caseStatus").className = "badge";
  };
  document.querySelectorAll("[data-chain]").forEach(
    (b) =>
      (b.onclick = () => {
        chainFilter = b.dataset.chain;
        document.querySelectorAll("[data-chain]").forEach((v) => {
          const yes = v === b;
          v.classList.toggle("chosen", yes);
          v.setAttribute("aria-pressed", String(yes));
        });
        renderList(true);
      }),
  );
  el("prev").onclick = () => {
    page--;
    renderList();
  };
  el("next").onclick = () => {
    page++;
    renderList();
  };
  const h = db.http;
  const live = db.projectSettlement,
    denominator = live ? live.rowDenominator : h.weightDenominator;
  const weightRows = live
    ? Object.entries(live.u16).map(([uid, value]) => ["UID " + uid, value])
    : [
        ["Contract state", "state"],
        ["Pool flow", "flow"],
        ["Receipt replay", "receipt"],
      ].map(([name, key]) => [name, h.weights[h.roles[key]] || 0]);
  el("denominator").textContent =
    "Raw u16 / row sum " + fmt(denominator) + " · " + db.weightMode;
  el("weights").replaceChildren(
    ...weightRows.map(([name, v]) => {
      const pct = denominator ? (100 * v) / denominator : 0;
      const w = element("div", undefined, "weight"),
        legend = element("div"),
        rail = element("div", undefined, "rail"),
        fill = element("i");
      legend.append(
        element("b", name),
        element("span", fmt(v) + " · " + pct.toFixed(1) + "%"),
      );
      fill.style.width = pct + "%";
      rail.append(fill);
      w.append(legend, rail);
      return w;
    }),
  );
  rows(el("chain"), [
    ["Project NetUID", db.projectNetuid ?? "Awaiting registration"],
    ["Observed network", "Bittensor testnet"],
    ["Finalized block", fmt(db.chain.blockNumber)],
    ["Block hash", short(db.chain.blockHash), db.chain.blockHash],
    ["Project finalized rows", String(db.chain.ourFinalizedWeightRowsObserved)],
    [
      "Mechanism / validator UID",
      live ? live.mechanism + " / " + live.validatorUid : "Pending",
    ],
    ["Local commit p95", fmt(h.commitP95Ms) + " ms"],
  ]);
  el("rounds").replaceChildren(
    ...db.rounds.map((r) => {
      const o = element("option", r.roundId);
      o.value = r.roundId;
      return o;
    }),
  );
  el("rounds").onchange = viewRound;
  viewRound();
  el("poolCase").replaceChildren(
    ...db.pools.map((p) => {
      const o = element("option", chainName(p) + " / " + fmt(p.blockNumber));
      o.value = p.caseId;
      return o;
    }),
  );
  el("poolCase").onchange = showPool;
  showPool();
  rows(el("gaming"), [
    [
      "Honest strategy wins",
      db.gaming.strictWinningSeeds + " / " + db.gaming.seeds + " seeds",
    ],
    ["Copycat share", db.gaming.copySharePercent + "%"],
    [
      "1 / 5 / 20 hotkey difference",
      db.gaming.maxSplitGapPercentagePoints + " pp",
    ],
    [
      "Pre-window collusion scenario",
      db.gaming.predeadlineLeakSharePercent + "% to admitted copier",
    ],
  ]);
  rows(el("cost"), [
    ["Public RPC requests", String(db.cost.rpcAttempts)],
    [
      "RPC reads / verified event",
      db.cost.rpcAttemptsPerVerifiedCase.toFixed(2),
    ],
    ["Metered RPC fee / event", "US$0.00"],
    ["Test host CPU time", h.activeCpuSeconds.toFixed(2) + " s"],
    ["External adoption receipts", String(db.cost.verifiedAdoptions)],
    ["Cost per adopted event", db.cost.costPerAdoptedEvent ?? "Unmeasured"],
  ]);
  const blind = db.blind;
  const pct = (ratio) => (100 * ratio).toFixed(1) + "%";
  const faultRow = (name, scenario) => [
    name,
    pct(scenario.network.verifiableRate) + " vs. " + pct(scenario.central.verifiableRate) +
      " (" + (scenario.differencePP >= 0 ? "+" : "") + scenario.differencePP.toFixed(1) + " pp)",
  ];
  rows(el("outages"), [
    ["Windows solved by multiple miners", blind.overlap + " / " + blind.windows],
    ["Matched provider access", pct(blind.sameSourceNetwork) + " vs. " + pct(blind.sameSourceCentral)],
    faultRow("Single provider · HTTP 429", blind.topology.provider429),
    faultRow("Single operator · offline", blind.topology.operatorDown),
  ]);
  el("costNote").textContent = db.cost.note;
}
async function refresh() {
  try {
    const next = await dataFile("data/telemetry.json");
    if (
      !db ||
      next.http.utc !== db.http.utc ||
      next.blind.seal !== db.blind.seal ||
      next.mode !== db.mode ||
      next.chain.blockHash !== db.chain.blockHash
    )
      boot(next);
    const age = Math.max(
      0,
      Math.floor((Date.now() - Date.parse(db.http.utc)) / 60000),
    );
    el("freshness").textContent =
      "Snapshot " +
      db.http.utc.replace("T", " ").replace("Z", " UTC") +
      " · " +
      age +
      " min old";
    el("loadError").hidden = true;
  } catch (e) {
    el("loadError").hidden = false;
    el("loadError").textContent = db
      ? "Snapshot refresh delayed. Last verified values retained."
      : "Open the dashboard through its HTTP preview. " + e.message;
  }
}
refresh();
setInterval(refresh, 15000);
