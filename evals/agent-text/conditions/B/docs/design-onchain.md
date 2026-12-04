# On-chain design notes

Mechanics, layout, check order, rounding and CU budgets live in the code and its tests. This file keeps only the decisions and records they do not show.

## Scope
- ExactIn only.
- Units in names: `_atoms`, `_bps`, `_slots`, `_ms`.

## Anti order-splitting
Two layers:
1. Within a slot window: cumulative `consumed`, reset by the (single) price update of each slot. Verified on Brady's prop-amm: splitting never beats a single trade.
2. Across windows: the bot folds inventory skew into mid.

- Risk seen in Brady: segment size changes when total quantity changes via opposite-side flow.

## Accepted risks (v1)
- No admin rotation. A lost cold key locks funds. If added later, use two-step propose/accept.
- Write locks: `update_price` writes Market; `swap` writes Market (`consumed`) and the vaults. Update and swaps serialize on Market.

## Per-network config
- Slot time differs by network. Mainnet ~250ms since 2026-09-18 (SIMD-0525, epoch 1037). 200ms stage is active on devnet/testnet per solana.com; mainnet date TBD.
- `max_age_slots` and bot heartbeat are per-network config.
- The UI reads slot duration. It never assumes one.

## CU expectations (external, before measuring)
| Item | Number | Source |
|------|--------|--------|
| Anchor overhead per instruction | ~450-550 CU | Anchor bench / COMPUTE_UNITS.md, Agave 4.2 |
| p-token transfer | 79 CU | [secondary, Helius] |
| SPL Token transfer | 4,645 CU | [secondary, Helius] |
| HumidiFi update | 47 CU | operator interview [secondary] |
| Prop AMM update, median | 485-676 CU | arXiv 2609.38056 |
| Prop AMM swap | >= 16,938 CU | arXiv 2609.38056 |

Measured numbers: `cargo test -p propamm-tests --test pinocchio cu_ladder -- --nocapture`.

## Reference implementation
- github.com/benedictbrady/prop-amm: Pinocchio 0.8, ladder of 7 prices / 6 segments per side, `consumed` reset on oracle update.
