# Incentive settlement

A validator seals the case selection, baseline, budget, admission snapshot and common windows before dispatch. Each miner signs a commitment to its chain, round, hotkey, descriptor, private salt and complete answer hash. At the common cutoff the miner can open that commitment. The server records its own receipt times. A validator signature covers the final transcript and its arrival log.

## Paying for an atomic fact

1. Match the evidence payload to the corroborated reference. The identity is the chain ID, finalized block hash, transaction hash, log index and fact type. Hex case, equivalent quantities and display annotations map to the same identity. Wrong payloads under a correct identity do not verify.
2. Reserve the case budget equally across the corroborated atoms. Remove atoms already in the public baseline or the persistent paid-fact ledger. A second attestation of the same atom can establish independent agreement.
3. For every remaining atom, divide its reservation among qualifying discoverers in proportion to their resources frozen at dispatch. Multiply each share by that discoverer's quality. The unpaid remainder stays visible in the receipt. A zero vector skips chain submission.

| Component | Definition |
|---|---|
| G | Valid identity and timing, matching commitment opening, at least one verified evidence unit and positive admission resource. |
| R | Confirmed covered positive atoms divided by all positives in a finite reference set. |
| P | Maximum of zero and `(TP − 2 × FP) / (TP + FP)`. Unobserved claims outside a partial reference are marked unverified. |
| N | Newly useful verified units divided by all verified units in this answer. |
| L | Full credit through 5 seconds. Linear decrease to zero at 15 seconds measured at commit receipt. |
| Q | `G × (0.45R + 0.30P + 0.15N + 0.10L)`. Clean and open-world cases omit R and divide the remaining sum by 0.55. |

A verified clean scope is one unit. Its commitment opens to the complete query evidence with the announced scope digest. A missing complete reference, source disagreement or unavailable source suspends the case. A retry can settle it once authority recovers. Each final receipt and the facts it paid are written in one SQLite transaction. Exact fractions survive process restarts and independent recomputation. Chain weights use nearest-integer, half-up quantization after scaling the highest credit to 65,535. The eventual Yuma emission depends on chain state.

## Reproduce the local experiment

Run from the repository root in its locked environment.

```bash
python benchmarks/anti_gaming_sim.py --verify-archive
python -m sidecoo_subnet.incentive verify evidence/incentive/example-transcript.json
python -m sidecoo_subnet.incentive weights evidence/incentive/example-credits.json
python benchmarks/anti_gaming_sim.py --output .work/independent-incentive
```

The published design and 20 seed commitments precede the experiment. Anyone can open the seeds, recover the lane schedule and independently verify the signed answers and payments. Fresh local identities generate fresh signatures on a rerun. The economic results are reproducible with the sealed inputs. [Experiment design](../../evidence/incentive/design.json) · [Commitments](../../evidence/incentive/precommit.json) · [Seed openings](../../evidence/incentive/seed-openings.json)

In 360 funded synthetic rounds the 20 copying identities collectively earned zero. The adaptive one-query strategy beat both fixed and lagged routing in 20 of 20 seeds. A separate validator calculation scores current and stale vectors against observed lane yield. Its unit is overlap with the verified distribution. Public testnet dividends require chain receipts. [Signed market rounds](../../evidence/incentive/rounds.jsonl.gz) · [Per-seed payments](../../evidence/incentive/per-seed.json)

Across 180 counterfactuals, a controller splitting 40 frozen resource units across 1, 5 or 20 identities gained zero percentage points. The originator holds 60 units. A correct answer shared privately before the deadline earns the coalition the same share as an independent discovery, including 40% at equal latency. The protocol makes post-reveal copying unprofitable and bounds the value of additional hotkeys under conserved resources. It cannot establish who originally observed information delivered before commitment. [Signed split experiments](../../evidence/incentive/split.jsonl.gz) · [Source-failure and collusion controls](../../evidence/incentive/control-transcripts.json)
