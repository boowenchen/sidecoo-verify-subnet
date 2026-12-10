# Verify Subnet | Market entry

**First buyer.** A wallet risk analyst or a liquidity-monitoring team deciding whether a reported pool movement deserves escalation. The first deliverable is one machine-readable event with its chain, block hash, transaction, log index, token, direction, raw amount and reproducible source pair.

| Workflow | Current alternative | Product and purchasing unit |
|---|---|---|
| Investigate an alert | Open a block explorer, find the receipt, compare an RPC and copy fields into a ticket | Query a pinned event and attach both records to the same ticket |
| Triage a pool watchlist | Run a flat rule against one feed | Verify a scoped state change, pool-flow rule or receipt. Suspend the decision if an input is unavailable |
| Audit a provider invoice | Count all queries, including retries or duplicates | Bill once per distinct adopted event. Replays and returning to an old ticket are included |

The initial buyer can run the public replay locally, select a historic alert, compare the signed receipt with their own triage, then record a disposition and a redacted decision reference. The pilot accepts an event hash, decision date, public-use permission, role and outcome. Repeated use of the same event counts once. Conversion would be a paid watchlist or per-event agreement after the buyer measures its own labor saved.

**Pricing experiment.** A proposed first quote is US$0.05 per adopted event, with an unpriced evaluation period. This is a testable offer. At 10,000 adopted events it would gross US$500 before provider, hosting, retries and labor. No pilot fee, price acceptance or revenue has been recorded for this release.

**Economics.** Count provider charges, allocated host hours, retry cost and necessary analyst time. Divide by unique evidence-backed decisions. Hardware rates and analyst time require a buyer's actual operating data. Break-even is undefined at zero verified adoptions.

**Availability.** In 200 sealed synthetic windows, independent quotas of 3, 2 and 1 reads per window kept 139 replies verifiable during the supplier-limit scenario. A central scheduler with one six-read quota verified 98 (69.5% vs. 49.0%, +20.5 percentage points). During the operator-outage scenario the counts were 130 and 87 (65.0% vs. 43.5%, +21.5 points). Both schedulers reached 81.5% with identical provider access under the matched outage. A buyer can also provision separate providers centrally. These trials measure the value of separate failure domains under the specified faults. A forward pilot would establish the frequency of those faults in operation. [Sealed design](evidence/blind/v2/design.json) · [Results and denominators](evidence/blind/v2/results.json)

**Mainnet gate.** Demonstrate three finalized public-testnet settlements with independently operated participation, plus one external user adopting ten unique events on two dates with attributable feedback. Confirm a positive contribution margin from an agreed buyer price before seeking paid infrastructure or mainnet capital.
