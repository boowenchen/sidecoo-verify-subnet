# sidecoo Verify Subnet

From the extracted project directory on macOS or Linux, run `docker run --rm --network none "$(docker build -q .)" judge_replay` to build the locked image and verify a signed case plus the three live EVM round transcripts offline.

An open-source, CPU-only Bittensor Track 1 project for wallet analysts and liquidity monitors. It answers a narrow question. Did a specific pool actually lose tokens over a finalized block, and which evidence provider earned credit for proving it?

In BNB Smart Chain block **138,371,518**, one swap paid token0 out. Across the entire block the pool **gained 0.098148765283065742 BSC-USD**. The monitor can close that single-swap outflow alert. It can escalate a different, independently verified outflow at block **138,371,507**. The two decisions use complete block receipts, pool balances, reserves and the last Sync event. [Pool evidence](evidence/evm/POOL-REPLAY.md) · [Consumer HTTP receipts](evidence/http/consumer-pools.json)

**Open the product.** Double-click [the offline dashboard](web/preview.html), select a transfer and click **Replay evidence**. The browser derives the amount from raw logs and hashes both providers' complete receipts. Remove a log to see `UNKNOWN`. In the pool selector, choose BNB Chain block 138,371,518 and click **Reconcile whole block**. The browser unpacks the original two-provider RPC capture, sums every matching transfer, checks the historical balances and final reserve event, and hashes all block receipts. The related round opens the signed miner-credit record. [1080p screen walkthrough](evidence/media/verify-subnet-cp2.mp4) · [English captions](evidence/media/cp2-en.srt)

## Reproduce a case

On Linux or WSL2, use Python 3.12 and an Internet connection for the first dependency install. The project-local bootstrap supplies uv when needed. The SDK, CLI and native bindings are locked. Captured evidence and public signing identities are included. The reviewer does not need a wallet.

```bash
bash scripts/cold_review.sh
.venv/bin/python scripts/judge_replay.py --case-id 8453-001
.venv/bin/python -m sidecoo_subnet.chain reference --name CycleTithe
python3.12 -m http.server 18767 --bind 127.0.0.1 --directory web
```

Use `--case-id pool-8453-68212483` in the judge command to replay the signed whole-pool case instead. The last command serves the same [verification desk](http://127.0.0.1:18767/). The judge command checks the selected real event, a missing-data control, the signed score for the matching case and two historical public u16 rows at Bittensor block 8,624,090. Those public rows belong to CycleTithe. Our rehearsal weights and the project's public NetUID each have their own dashboard fields. [Cold-run timing](evidence/runs/cold-review.json) · [Raw public storage](evidence/testnet/reference-rows-rpc.json)

## What ran

| Question | Measured result | Evidence |
|---|---|---|
| Do providers corroborate real transfers? | 25 Base + 25 BNB Chain transactions. Two clean replays agree for all 50. All six source-failure controls suspend adjudication. | [Archive and fault results](evidence/evm/replay-results.json) |
| Can the three methods prove real pool movements? | Three purposively selected finalized windows. Both chains have an outflow. One BNB Chain window is a net-inflow counterexample. A fresh two-provider retrieval reproduced all three windows. | [Initial witnesses](evidence/evm/pool-results.json) · [Fresh reads](evidence/evm/pool-live-recheck.json) |
| Does the blind suite distinguish true and false alerts? | 100 positive and 100 negative held-out windows. TP 96, FP 0, FN 4, confirmed TN 96. Eight unknowns include the four missed positives. Precision 100%, recall 96%. | [Confusion matrices and 95% intervals](evidence/blind/v2/results.json) · [Isolated prediction](evidence/blind/v2/isolated-replay.json) |
| What does miner diversity buy? | Multiple strategies solved 64 of 200 focus windows. Across the corpus they independently recovered 64 identical facts. The ensemble returned 160 distinct facts in 1,176 attempted reads versus 118 in 1,160 for the strongest single script (1.3375× per read). On the 192 windows with exactly 1,152 reads in each arm, the ratio was 1.3559×. | [Predeclared budget and comparator](evidence/blind/v2/design.json) · [Results](evidence/blind/v2/results.json) |
| Can independent operators keep answering during a failure? | Under the matched outage, both architectures returned verifiable answers for 163/200 windows (81.5%). With three independent providers and operators versus one, a simulated 429 gave 139/200 versus 98/200 (+20.5 percentage points). A simulated operator outage gave 130/200 versus 87/200 (+21.5 points). Each arm had a six-call ceiling per window. These are stress scenarios on synthetic observations. | [Precommitted scenarios](evidence/blind/v2/design.json) · [Counts and call budgets](evidence/blind/v2/results.json) |
| Did the incentive survive copying? | 360 market rounds, 20 precommitted seeds, 20/20 strict wins, zero credit to 20 pure copies. Splitting a fixed resource into 1, 5 or 20 hotkeys changed the joint share by 0 percentage points. | [Run summary](evidence/incentive/summary.json) · [Signed archive verification](evidence/incentive/archive-verification.json) |
| Does the system recover? | One validator and three signed HTTP miners, concurrent dispatch, transcript replay, a validator restart and a provider-order swap. The raw timing log identifies every arrival. | [CPU, memory, timings and weights](evidence/http/summary.json) · [Raw rounds](evidence/http/rounds.jsonl) |

## Protocol

The transport uses Bittensor 11.3.8 `btauth/1` over HTTP. It authenticates sender, receiver, method, path, request bytes and nonce. Replies bind the request nonce and digest. Miner commitments and reveals also have detached sr25519 signatures so they remain verifiable offline. IP endpoints are registered with `ServeAxon`. [Wire schema](schema/VerifySynapse.json) · [Official SDK release](https://pypi.org/project/bittensor/11.3.8/)

1. The validator seals the selected case, admission snapshot, budget, baseline and common deadlines. The challenge identifies a finalized block on exactly one chain.
2. Miners use contract state, pool flow or receipt replay. They commit a hash binding chain, round, hotkey, salt and canonical answer hash. A reveal may arrive only after the common commitment deadline. The validator supplies the receipt clock.
3. An exact fact is identified by chain, block hash, transaction, log index and type. The verifier also checks its evidence values. Prior payments and public facts have zero incremental budget. Simultaneous valid contributors share each remaining atom according to resources frozen before dispatch.
4. Quality uses `G × (0.45R + 0.30P + 0.15N + 0.10L)`. A clean finite scope needs a verifiable full-scope record. Source disagreement suspends the case. Payment uses exact fractions and an atomic SQLite ledger. An incomplete reference permits eight unverified fact entries per miner per round. A ninth, including a duplicate, gives the submission zero credit. A 15-second time cap applies to commitment, with the first five seconds scored equally.
5. Reviewers reconstruct credits and scale the maximum to 65,535. Raw rows are displayed with their denominator. On the public testnet a locked application vector, timelock submission, revealed storage row and Yuma payout represent distinct events. [Settlement details](sidecoo_subnet/incentive/README.md) · [Testnet operator guide](sidecoo_subnet/chain/README.md)

The load rehearsal keeps the same 15-second commitment deadline for all three miners. Miners open their signed answers during the next 30 seconds. The validator requests any missing opening from the miner's durable journal. A valid round requires all three timely commitments, all three timely openings and at least one verifiable answer. The report lists commitment and opening latencies separately.

With `--case-id auto`, the validator obtains signed acknowledgments of its seed commitment before sampling finalized heights. It fetches the selected event privately from two RPC operators, seals the truth in the signed challenge and checks both operators again after the reveal deadline. The miner reads public RPCs within a per-case budget. Failed requests consume units and unavailable evidence produces `UNKNOWN`. [Signed rounds and raw RPC responses](evidence/http/live-rounds.json) The signed simulation also quantifies advance leakage. An admitted collaborator with 40% of the competing resource can earn 40% of a shared fact at equal latency if it obtains the answer before the cutoff. [Pressure tests](evidence/incentive/split-shares.json)

## Run the experiments

```bash
source scripts/env.sh
uv sync --locked --python python3.12
python -m pytest -q --basetemp .work/pytest-review
python -m benchmarks.blind_suite --phase replay
python -m benchmarks.blind_suite_isolated
python -m benchmarks.anti_gaming_sim --verify-archive
python -m benchmarks.anti_gaming_sim --output .work/new-seed-run
python -m benchmarks.evm_replay
python -m benchmarks.evm_replay_pools
python -m benchmarks.live_rounds --output .work/fresh-live-rounds.json
python -m benchmarks.http_rehearsal
python -m benchmarks.dual_validator
python scripts/build_dashboard.py
```

The held-out prediction subprocess accepts challenge observations on stdin. Linux Landlock restricts file reads after startup. Other operating systems report the isolation step as skipped. The Docker image runs Linux on macOS and Linux hosts. A separate scorer opens the labels. The capture experiments use free, read-only public RPCs. To refresh one real case use `python -m benchmarks.evm_replay --live-case 8453-001`. To re-query both operators for all three pool windows run `python -m benchmarks.evm_replay_pools --refetch`. [Benchmark methodology](evidence/blind/v2/design.json) · [Verification runs](evidence/runs/)

## Deploy to the Bittensor testnet

```bash
bash scripts/deploy_testnet.sh plan
bash scripts/deploy_testnet.sh inspect
bash scripts/deploy_testnet.sh sdk-inspect --netuid 673
```

After funding a dedicated test wallet, the following operation checks the genesis, registers and starts the subnet, registers missing hotkeys, advertises four endpoints, runs a signed round and verifies its weight commitment and eventual reveal. Supply a routable address and stake values for that wallet. Network finality, permit eligibility and drand determine elapsed time.

```bash
bash scripts/deploy_testnet.sh deploy --public-ip "$PUBLIC_IP" \
  --validator-stake-rao "$VALIDATOR_RAO" --miner-stake-rao "$EACH_MINER_RAO" \
  --case-id auto --wait-reveal
python scripts/build_dashboard.py --live-proof "$PUBLIC_SETTLEMENT_FILE"
```

The public observer rechecks the supplied proof before exporting `testnet-live`. The packaged data displays `local-rehearsal`. Our own funded NetUID, three public settlement epochs and an independently operated validator still require receipts. [Deployment and recovery](sidecoo_subnet/chain/README.md) · [Observed operator inventory](evidence/testnet/availability.json)

## Boundaries, economics and licensing

| Existing at CP1 | Built for this entry |
|---|---|
| sidecoo identity, existing consumer property, CP1 proposal, existing sidecoo assets and public proposal page | Python subnet, signing protocol, incentive ledger, three miners, blind corpus, multi-provider captures, testnet tooling, read-only dashboard and narrated film |

The original site and its existing contracts have their own ownership and release history. This package runs independently. The code and newly authored project material use the [MIT license](LICENSE). Third-party RPC observations, chain records and SDK components retain their provenance and applicable licenses.

The business unit is one unique, externally adopted decision. Public RPC use is metered per request and measured host time is recorded in the economics file. With zero verified external adoptions, the realized cost per adoption and actual buyer price are unknown. [Unit economics](evidence/unit-economics.json) · [One-page GTM](GTM.md)
