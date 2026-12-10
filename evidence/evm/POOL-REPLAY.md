# Which way did the pool's funds move?

These historical examples use two independently operated endpoints per chain. The primary asset is token0. Each example fixes the pair, transaction, block and parent hash. The amount is a token quantity. It does not measure a liquidity-provider withdrawal or indicate motive.

| Case | Token0 movement over the whole block | Facts independently confirmed |
| --- | --- | --- |
| Base, block 68,212,483 | 0.001751780493691862 WETH out | Reserve decrease, net token outflow, nominated swap output |
| BNB Smart Chain, block 138,371,507 | 0.15421995918012084 BSC-USD out | Reserve decrease, net token outflow, nominated swap output |
| BNB Smart Chain, block 138,371,518 | 0.098148765283065742 BSC-USD in | Nominated swap output |

The last transaction paid token0 to a swap recipient. All successful transactions in that block, taken together, increased the pool's token0 balance. The state and flow miners both returned CLEAR for their outward-movement predicates. This is a real counterexample to treating one outbound transfer as a pool-wide outflow.

```sh
python benchmarks/evm_replay_pools.py
```

The first example uses the Base Uniswap V2 WETH/USDC pair. The two BSC examples use the factory-registered BSC-USD/WBNB pair. Each replay first checks the finalized head, both historical headers, the pair's `factory()`, `token0()`, `token1()` and the factory's `getPair()` response. Each operator supplied either the entire block's receipts or an individual receipt for every transaction in its header. Receipt positions and every log index must cover the block exactly. A deliberately removed unrelated receipt suspends the whole window. [Uniswap V2 deployment addresses](https://developers.uniswap.org/docs/protocols/v2/deployments)

The state miner compares the parent and current `getReserves()` results and identifies the last Sync log. The flow miner queries both indexed Transfer directions and deduplicates the block-level claim at the last outbound log. The receipt miner decodes the named Swap. Separately, the validator scans every transaction and checks that `balanceOf(pool)` at the two heights yields the same signed net movement as the complete log sum. Every enrolled miner replays its own method on both operators' inputs. The already-public swap is removed from the incremental payout budget.

`pool-selection.json` specifies the addresses and sampling rule. The showcase deliberately includes a positive example on each chain and preserves the first BSC counterexample. It is separate from the randomly generated blind set and the 50-transaction ERC-20 replay. `pool-cases.json` is the runtime catalog and `pool-results.json` contains the atomic facts, balances, reserve values, number of receipts and logs, operator call counts and fee-free replay results. `pool-8453.json.gz`, `pool-56.json.gz` and `pool-56-out.json.gz` preserve the full public JSON-RPC requests and responses. The digest binds every normalized receipt in the block.

Base supplied historical state by EIP-1898 block hash through the Base and PublicNode RPCs. BSC supplied historical state and complete receipts through PublicNode and Blast. Both BSC endpoints were checked by block number and hash before and after the state reads. Blast required an individual receipt per transaction. A fresh comparison is available with `python benchmarks/evm_replay_pools.py --refetch`; it preserves the original capture and writes separate live rechecks. Public archives can rate-limit a later request.

