# Blinded discovery and availability

The sealed 200-window EVM tape contains 100 positive and 100 negative focus-pool windows. Fifty positives cross multiple thresholds. A miner using pool logs and a miner using a transaction receipt independently recovered 64 identical swap facts. At least two miners solved the focus question in 64 windows. The unique contributions were 48 state facts and 48 flow facts. Receipt replay supplied a second route for swap evidence and contributed zero exclusive facts in normal operation.

| Strategy comparison | Correct distinct facts | Attempted reads | Facts per 1,000 reads |
|---|---:|---:|---:|
| Three miners | 160 | 1,176 | 136.05 |
| Strongest of four single scripts, mixed indexed scanner | 118 | 1,160 | 101.72 |
| Equally provisioned central scheduler | 160 | 1,176 | 136.05 |

The full-sample yield ratio was 1.3375×. All six arms spent exactly 1,152 reads each on the 192 healthy windows; the strict equal-spend ratio was 160/118, or 1.3559×. Focus classification produced 96 true positives, zero false positives and 96 confirmed negatives. Four unavailable positives counted as misses and four unavailable negatives remained unknown.

The generator assigns synthetic heights in construction order, with positive windows first. A classifier that knows this convention could infer the binary label from height. The frozen strategies compute their findings from RPC responses. The fact-yield and fault experiments require exact evidence values; a guessed positive label supplies no such evidence.

| Synthetic availability scenario | Injected windows | Three miners verified | Central verified | Difference |
|---|---:|---:|---:|---:|
| Matched providers, same outage and routing | 54 | 163 / 200 | 163 / 200 | 0.0 pp |
| Central RPC provider returns HTTP 429 | 98 | 139 / 200 | 98 / 200 | +20.5 pp |
| Central operator offline | 109 | 130 / 200 | 87 / 200 | +21.5 pp |

The independent routes have per-window quotas of 3, 2 and 1. The single-provider central scheduler has six. Failed requests consume quota; an offline operator makes zero requests. Of the injected windows alone, miners recovered 41/98 and 43/109 respectively. The central scheduler recovered zero in both. A correct positive requires an exact oracle-matching fact for the focus pool. A negative requires successful completion of all three scopes. The stress tests condition on failure of the central dependency, with a precommitted hash bit selecting affected windows. A central operator can also purchase multiple routes. The results describe the specified configurations and synthetic window mix.

```sh
python benchmarks/blind_suite.py --phase predict
python benchmarks/blind_suite.py --phase score
python benchmarks/blind_suite_isolated.py
```

The first command checks the design and evaluator commitments and reproduces the sealed predictions. The second opens the labels. The independent Linux worker receives public data on stdin after Landlock has denied filesystem reads. Its attempt to open the oracle returned EACCES and its 200 predictions matched. On other host platforms the isolation step prints a skip reason. Docker runs the Linux replay on a host kernel with Landlock support.
