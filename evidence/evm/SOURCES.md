# Finalized transfer receipts

The 50 case IDs in `cases.json` represent distinct real transactions. Each row asks whether the identified ERC-20 log occurred. The amount is stored as an integer string in the token's native smallest unit. A verified transfer alone does not establish why a wallet moved funds or whether a pool lost liquidity.

| Chain | Operators | Asset | Finalized anchor | Blocks | Transactions |
| --- | --- | --- | ---: | ---: | ---: |
| Base (8453) | Base, PublicNode | USDC | 68,211,037 | 16 | 25 |
| BNB Smart Chain (56) | BNB Chain, PublicNode | Binance-Peg BSC-USD | 138,369,989 | 16 | 25 |

Each `chain-*.json.gz` contains the actual two `eth_chainId` responses, two finalized heads, both parent-linked canonical header paths with full transaction lists, both receipts for every selected transaction, the selection query and response, and the UTC-timestamped request log. The selection used the first 25 distinct transfer-bearing transactions under the round-robin block rule in `selection.json`. Each provider reported a head at or above the common anchor. The capture includes 87 successful reads per chain. PublicNode provided the candidate list. A case additionally needed matching results from the other operator.

Run these commands from the checkout to authenticate the capture files, rebuild both passes, and optionally request one fresh pair of receipts.

```sh
sha256sum --check evidence/evm/SHA256SUMS
python benchmarks/evm_replay.py
python benchmarks/evm_replay.py --live-case 8453-001
```

A replayer checks transaction membership at the receipt's index, the block hash, the full ordered log sequence, the selected event signature and ERC-20 ABI arguments. The two clean passes re-open both compressed bundles and traverse the cases in opposite orders. `replay-results.json` records the fact and normalized receipt digest for each case, both pass digests and all six fault outcomes. The fresh-read command performs eight RPCs, checks the requested historical header below each operator's current finalized head and saves a receipt for that request.

The `chain-*.json.gz` snapshots use read-only public endpoints. No wallet is needed. [Base network information](https://docs.base.org/base-chain/network-information) · [BNB Chain RPC endpoints](https://docs.bnbchain.org/bnb-smart-chain/developers/json_rpc/json-rpc-endpoint/) · [Base PublicNode](https://base-rpc.publicnode.com/) · [BNB Smart Chain PublicNode](https://bsc-rpc.publicnode.com/)

