# Bittensor testnet operator guide

The operator pins the official test endpoint, genesis and SDK 11.3.8 before signing. One validator and three mining hotkeys exchange signed HTTP requests. Subtensor records the endpoints and later the validator's timelocked weight row. A public observer can reconstruct both the off-chain score and the on-chain integer row. [SDK release](https://pypi.org/project/bittensor/11.3.8/) · [Subnet creation](https://guides.learnbittensor.org/subnets/create-a-subnet) · [Commit–reveal](https://guides.learnbittensor.org/concepts/commit-reveal)

## Check a public record

From the checkout root, WSL2 or Linux with Python 3.12 can decode a historical reference immediately. This command needs no wallet, network or third-party packages.

```bash
python3.12 -m sidecoo_subnet.chain reference --name CycleTithe
```

At finalized block **8,624,090**, validators 0 and 2 both weighted UIDs 0, 1 and 3 at 44,296, 65,535 and 17,531. The denominator for each displayed row is 127,362. Each hotkey and raw SCALE reply is archived. The rows belong to CycleTithe. [Decoded rows](../../evidence/testnet/reference-rows.json) · [Raw requests and responses](../../evidence/testnet/reference-rows-rpc.json)

```bash
bash scripts/deploy_testnet.sh inspect
bash scripts/deploy_testnet.sh sdk-inspect --netuid 673
bash scripts/deploy_testnet.sh encryption-check
bash scripts/deploy_testnet.sh reference-reveal
```

`inspect` refreshes the registration quote and the five historical comparison subnets through HTTPS. `sdk-inspect` independently compares raw storage against SDK metagraph hotkeys, permits and u16 rows at one finalized block. `encryption-check` builds the SDK's actual drand ciphertext against a synthetic schedule without a signer. [Finalized head](../../evidence/testnet/public-head.json) · [SDK comparison](../../evidence/testnet/sdk-metagraph.json)

The production queue and event verifier also traced CycleTithe's public extrinsic **8608503-0005**. Its committed ciphertext matched the on-chain Blake2 digest. Drand round **34,613,693** resolved at finalized block **8,608,515**, where the raw row contained 44,296, 65,535 and 17,531. The public proof preserves both block hashes and the validator's identities in SS58 and raw account formats. [Commit and reveal](../../evidence/testnet/historical-reference-reveal.json)

## Fund and deploy

Use an existing dedicated classic sr25519 test wallet with role aliases `validator`, `state`, `flow` and `receipt`, or run the first command below to generate one locally. Its coldkey is encrypted. The four unattended hotkeys and coldkey stay in the ignored `.work/testnet/wallets/` directory. Keep that directory private and backed up. Only its public SS58 addresses are printed.

```bash
bash scripts/deploy_testnet.sh prepare-wallet
bash scripts/deploy_testnet.sh plan
```

Give the public funding address to the event administrator or official test-TAO channel. At the recorded height, creating a subnet cost 1 test TAO. Existing reference subnet 673 charged 0.0005 test TAO per additional UID. The new subnet's burn, four accounts' fees and the operator's chosen initial stake determine the required balance. [Official community entry](https://guides.learnbittensor.org/resources/community-links) · [CLI quotes](../../evidence/testnet/btcli-readonly.json)

Expose four TCP ports, beginning at 8091, on the Linux host's routable address. Inside WSL the same requirement applies to the host's NAT and inbound routing. The example's stake inputs are **test rao**, with one billion rao per test TAO. Choose the amounts from the funded balance and the current permit conditions. Existing delegated stake can supply the admission resources. The optional flags allocate a one-time initial stake only to zero-stake hotkeys.

```bash
bash scripts/deploy_testnet.sh deploy --public-ip "$PUBLIC_IP" \
  --validator-stake-rao "$VALIDATOR_RAO" --miner-stake-rao "$EACH_MINER_RAO" \
  --case-id auto --wait-reveal
```

For an existing wallet store, pass `--wallet-path DIR --wallet NAME`. To reuse a registered subnet, also pass `--netuid N`. The operator matches both the coldkey and owner hotkey before registration or activation. It reads the dynamic cost and balance, activates after the runtime's configured start delay, enables commit-reveal, registers missing UIDs and publishes four ServeAxon endpoints. It verifies each local health response matches its role and hotkey. Configure external firewall reachability before using the public endpoint. With `--case-id auto` (the default), miners witness a seed commitment before the validator draws a fresh V2 pool swap from recent finalized blocks. Two public RPC operators verify the selected swap and reserves both before the challenge and after the openings. The first round is stored by NetUID, validator and request ID so a retry can resume it. Exit 75 names a pending chain or funding condition.

Five minutes is the hands-on registration target after funding. The observed testnet activation delay was zero blocks. Inclusion, finality, registration capacity, permit eligibility and drand determine actual elapsed time. The recorded comparison subnet had a 360-block tempo with a measured 12-second block interval. A five-minute window cannot demonstrate three settlement cycles. [Chain conditions](../../evidence/testnet/sdk-metagraph.json)

## Replay the live selector

`python -m benchmarks.live_rounds --output fresh-rounds.json` runs three local signed HTTP rounds using public read-only EVM endpoints. The trial alternates BSC, Base and BSC for coverage. The deployment default derives the chain from the seed. Miners acknowledge the seed commitment before selection. The seed orders the sixteen most recent mutually finalized heights and ranks observed candidate events in the first eligible block. After the reveal deadline, the validator opens the seed, candidate list and truth. A separate pair of post-reveal RPC reads must reproduce the pre-challenge fact and receipt digest.

The pool challenge verifies one V2 Swap, a preceding Sync from the same emitter and its end-of-block reserves. The transaction variant verifies one ERC-20 Transfer. The pinned ID carries the chain, height, block hash, transaction index, log index and emitter. Each actual HTTP POST uses one quota unit, including upstream failures. Pool miners have six units and transfer miners four. The transcript and saved responses from both independent RPC operators can be checked offline. [Signed rounds and RPC witnesses](../../evidence/http/live-rounds.json)

## Submit and verify another round

```bash
.venv/bin/python -m sidecoo_subnet.neurons.rounds \
  --config .work/testnet/roles.json --wallet-path .work/testnet/wallets \
  --wallet sidecoo-test --hotkey validator --case-id "$CASE_ID" \
  --output .work/testnet/round.json
bash scripts/deploy_testnet.sh commit --netuid "$NETUID" --vector .work/testnet/round.json
bash scripts/deploy_testnet.sh reconcile "$PRIVATE_MANIFEST"
bash scripts/deploy_testnet.sh verify-proof "$PUBLIC_SETTLEMENT_FILE"
```

`commit` prints its local manifest path. The operator authenticates the validator and miners, recomputes the signed transcript, checks admission against historical stake and resolves destination hotkeys to UIDs. It checks permit, minimum row length and per-weight ceiling before building the timelock. The signed request uses the chain's current weights version key. Before signing, the operator journals the exact SDK ciphertext digest and drand round. If the process loses its acknowledgement, rerunning the command recovers the matching finalized event without rebroadcasting. An older inclusion can be selected with `--recover-block HEIGHT`. The first-stage selection and miner commits are application messages. The subsequent drand commitment encrypts the validator's numerical row.

A separately operated permitted validator may supply its own `--wallet-path`, `--wallet`, `--hotkey` and `--config`. Its config identifies its validator SS58, the chosen test NetUID, its miners and their finalized stake snapshot in `admissionBlock`, `admissionBlockHash` and `miners`. To share mining endpoints, add the second validator's public SS58 and reachable callback URL to each miner's `validators` map and restart that miner with its updated config. Each miner sends the commit and reveal to the validator that signed the challenge. A separate signer counts as an independently operated node only when its operator supplies evidence of control.

The numerical row is constrained by that subnet's hyperparameters. If the cap clips it, the on-chain check uses the clipped distribution. A row with no payable facts causes the operator to skip submission.

`reconcile` looks up the **specific finalized extrinsic and its drand queue entry**, finds the first finalized block where the entry disappears and requires the matching `TimelockedWeightsRevealed` event there. It then cross-checks every hotkey and the u16 row against raw SCALE over HTTPS, with tolerance of one quantization unit per destination. Only this path writes `evidence/testnet/settlements/*.json`. The artifact includes the signed score inputs, both block hashes and the raw requests. Anyone can run `verify-proof` on the public artifact without a private manifest or wallet. Yuma payout has a separate state and remains unmeasured by this command. [Runtime reveal handler](https://raw.githubusercontent.com/RaoFoundation/subtensor/main/pallets/subtensor/src/coinbase/reveal_commits.rs)

## Current operator evidence

The W7 checkout was supplied with no funded team wallet or public team settlement receipt. The inventory records the searched public locations. The included reference rows, SDK observations and unsigned build establish interoperability. Team NetUID, independently operated validator, three public settlement cycles and an external reachability probe require their respective receipts. [Availability](../../evidence/testnet/availability.json)
