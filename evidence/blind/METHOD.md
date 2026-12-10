# First blinded pool-window benchmark

This page records the original tape used by the archived signed HTTP rounds. The current benchmark adds independently reproducible overlapping facts, provider quotas and operator outage trials. [Current methodology and results](v2/METHOD.md)

The focus question is whether a designated pair crossed a raw-unit threshold at a pinned block. Three independent evidence paths can establish a positive. Contract state compares consecutive reserve snapshots and locates the final Sync. Pool flow subtracts incoming from outgoing transfers and accounts for self-transfers. Receipt replay decodes the nominated swap and its output. Every classification has a finite pool, asset, threshold and time window. These are generated EVM fixtures. The separate paired-provider capture contains the real-chain observations.

The 200 evaluation windows contain 100 positives and 100 negatives. Each block hash and each pool/token address belongs to one group. Twelve separate development examples precede this run. The generator creates labeled ledger transitions before encoding EVM RPC responses and shares no classifier with the miners. Secondary pools create extra coverage opportunities during the equal-budget comparison. Classification and its confidence intervals refer to the focus pool. Each arm had a single worker, six logical RPCs including failed requests, the same inputs and a 15-second ceiling. The miner strategy functions receive only observations.

`commitment.json` seals the public tape, development data, salted oracle opening and experiment design. `evaluation-lock.json` pins the evaluator. `prediction-commitment.json` records the output hash before scoring opens the oracle. Each original prediction and each logical RPC is in `predictions.json.gz`. Published openings let a reviewer rebuild the whole run. These seals were recorded locally. The independent Linux replay disables all filesystem reads after imports via Landlock. An explicit label-file read returns EACCES and the worker receives only the public tape over stdin. Its 200 outputs match the sealed prediction payload exactly.

The original command outputs and hashes are in [the first verification record](verification.json). The benchmark commands in this release run the [current sealed tape](v2/METHOD.md).

The ensemble detected 96 of 100 positive cases, with zero false alerts in 100 negative cases. Four positives and four negatives were unavailable; all four unknown positives count as misses. The 95% Wilson intervals are 96.15–100% for precision and 90.16–98.43% for recall. Per-class confusion counts and uncertainty appear in `results.json`. A negative proof, with all six queries and a digest of the complete recorded source scope, is in `clean-negative.json`. A single empty result is scoped to the strategy that produced it.

| Comparison | Unique correct facts | Attempted RPCs | Facts per 1,000 RPCs |
| --- | ---: | ---: | ---: |
| Three miners | 115 | 1,176 | 97.789 |
| Strongest single script (mixed-rule indexed log scanner) | 81 | 1,160 | 69.828 |
| Matched centralized three-strategy scheduler | 115 | 1,176 | 97.789 |

The three miners found 1.400× as many distinct correct facts per 1,000 attempted RPCs as the strongest of four standalone scripts. Their exclusive contributions were 39 reserve, 38 flow and 38 swap facts. Eight unavailable cases ended some searches early. In the 192 healthy paired cases each arm spent exactly 1,152 RPCs. The ratio there was 115/81, or 1.420×. The central scheduler obtained the same healthy and fault results with identical source access. When the predeclared provider-A outage was applied to 53 windows, both achieved an 80.5% overall verifiable-response rate. This experiment supports strategy diversity; the additional advantage over an equally provisioned central scheduler remains unproven.

The positive-case output is a reproducible observation about the supplied data. The benchmark has no estimate for overall mainnet risk recall, no address ownership inference and no production coverage guarantee.

