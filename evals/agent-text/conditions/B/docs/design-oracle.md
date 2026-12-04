# Fair-value bot notes

Feeds, parsers, the fair engine, the publish policy and the evaluation method live in `crates/bot` and its tests. This file keeps the rationale, open ideas and measurement records the code does not show.

## Principle
- The bot is the oracle. On-chain stores one price and enforces staleness. It never judges price correctness.
- Pyth is not the price source. It solves third-party trust, which a maker trading its own capital does not need. It is public, so it gives no edge.
- Upbit/Bithumb are KRW markets with a premium. Unsuitable as a USD reference.

## Basis pitfalls
- Basis jumps in liquidations.
- Staleness gets absorbed as basis.
- An EMA that is too fast erases the perp lead.

## Open idea
- With 2 candidates outlier rejection is off, so a large perp/spot disagreement shows up in `conf_bps` and does not halt. The bot should widen the quote on `conf_bps`.

## Infra notes [secondary]
- Binance in AWS Tokyo (~72ms REST from AWS Seoul).
- OKX ~Hong Kong. Bybit ~Singapore. Coinbase likely US East.
- Hyperliquid validators in Tokyo.
- Solana stake/leaders concentrated in Frankfurt/Amsterdam (~half of block production, early Sept 2026).
- End-to-end feed -> send -> confirmed latency must be measured. On-chain landing likely dominates.

## Verified endpoints (probe 2026-10-04)
- Korea access works for all 7 venues, including OKX and Bybit.
- Binance perp `aggTrade` and `markPrice` stream only on `wss://fstream.binance.com/market/ws/...`. On `/ws/` and `/public/ws/` they connect but stay silent. `bookTicker` works on `/ws/`.
- Binance spot uses `data-stream.binance.vision`. `usdcusdt` can be quiet for a while (silence threshold 60s).
- Coinbase `level2_batch` is acked as `level2_50`, with ~100ms batch lag. Heartbeat 1/s.
- Hyperliquid sends a snapshot of old trades right after subscribing to `trades`. It is recorded; consumers must drop it (by `time` or by position before the first live message).
- Clock skew between local receive time and exchange timestamps is within a few ms.

## Findings
Dataset: 2026-10-05 00:38 to 02:34 UTC, 115 min, 1.17 M samples, v1 halted on 0.09% of them. Full tables in the [report](eval/2026-10-05.md). Caveat: the Coinbase reference only gets a new point when its top of book changes and samples more than 2 s after the last change are dropped, so scored samples lean slightly toward active periods.
- **Raw perp mid is biased.** It sits 3.2 bps above Coinbase at every horizon (basis plus the USDT/USDC gap). Basis adjustment and USDC conversion remove it: v1 bias is -0.2 bps and RMSE at h = 0 drops from 3.3 to 0.7 bps.
- **v1 matches the equal-weight mean and beats spot-only at 1 s and 5 s.** At 150 ms latency, RMSE is 0.71 / 0.71 / 0.98 / 1.81 bps for v1 against 0.77 / 0.84 / 1.12 / 1.92 for `spot_conv` at h = 0 / 100 ms / 1 s / 5 s. The 2:1 perp weight did not beat 1:1, so the weight choice is not tuned. The gain over spot-only comes from the perp's faster updates. Both halves of the data agree (second half slightly better).
- **Hyperliquid, OKX and Bybit add almost nothing.** Adding all three at weight 0.25 cuts RMSE at h = 0 from 0.71 to 0.68 bps and nothing at 1 s or more. Hyperliquid trails Binance perp by about 750 ms by return correlation (0.56 at 750 ms, 0.07 at 0) and has a 240 ms median transport lag. OKX is level with Binance (0 ms), Bybit trails by about 50 ms. Hyperliquid stays at weight 0.
- **Coinbase trails Binance by about 150 ms**, so the h = 0 and 100 ms rows measure against a lagging reference. With L = 0 instead of 150 ms, v1 RMSE at 100 ms goes from 0.71 to 0.78 bps. Errors at h = 5 s (1.8 bps) are dominated by price movement, not source error. The h = 0 error (0.7 bps) is near the Coinbase half spread (about 0.4 bps), the floor of this reference.
- **Quoting 2 bps around F loses to adverse selection.** v1 fills have a mean markout of +2.05 bps at 0, -0.08 bps at 1 s and -0.36 bps at 5 s (152 fills). The edge is gone within 1 s, so the half spread must exceed 2 bps, and `max_age` plus the update cadence matter more than a better fair value. 150 fills is a small sample; treat the sign as indicative.

## Pyth
- As of 2026-10-05 the public Hermes returns 401 for price endpoints, so the breaker is inactive unless `--pyth-url` points to a working endpoint.

## Localnet results (120 s, validator slot 400 ms, threshold 1 bps, demo params half spread 5 bps)
- 28 updates sent, 28 landed, 0 failed. Landing delay (landed slot minus the slot the bot saw when sending): 27 at 0 slots, 1 at 1 slot.
- `|target - on-chain mid|`, sampled every 100 ms: p50 0.16 bps, p90 0.68, p99 1.74, max 2.50; 4.6% of samples at or above the 1 bps threshold. Nothing was clamped (real SOL moves are far below 100 bps per slot).
- Swaps (buy and sell, 1 to 30 SOL equivalents): actual output equals the pricing-crate quote, also when an update lands between quote and swap (the tool replays the quote at the mid and window from the program's `SwapEvent`).
- Bot stopped: the swap failed with `StalePrice` (6014) once the price was older than 20 slots. Bot restarted: the next swap succeeded.
- Brief fair halts (a quiet perp book older than 500 ms leaves one live source) occurred every few tens of seconds in this quiet market and lasted under a second.

## Devnet results
Run on 2026-10-05: `propamm-bot run --config data/devnet.json --serve 127.0.0.1:8788` against the public `api.devnet.solana.com` for about 6 minutes (defaults for a remote host: status poll 1000 ms, market refresh 3000 ms). Program `2PuFKsYDoYaVWFnSxVGgbD2Xvsz3nymLu2WuctvF6V3F`, market `ZAyJyncP3UN2BeU8uKKD65x9F6iiUBXxGgmKjRf4AFk`.

| Metric | Value |
|---|---|
| Updates sent / landed / failed | 167 / 163 / 4 (all `AlreadyUpdatedThisSlot`) |
| Landing delay in slots | p50 1, p90 2, max 13; histogram 1:132 2:22 4:1 5:4 6:2 9:1 13:1 |
| Landing delay in ms (slot time about 237 ms, from `getRecentPerformanceSamples`) | p50 about 240, p90 about 470, max about 3,100 |
| `abs(target - on-chain mid)`, 2,753 samples at 100 ms | p50 0.06 bps, p90 0.58, p99 1.71, max 3.54; 2.8% at or above the 1 bps threshold |
| HTTP 429 responses / RPC retries | 0 / 0 |
| Swaps | buy 100 USDC -> 0.828676813 SOL, sell 1 SOL -> 120.555921 USDC; quote equals actual |

- Compared with localnet (0 to 1 slot, 400 ms slots), devnet lands mostly 1 slot later (the 0-slot case needs the update in the same slot the bot saw) and has a tail up to 13 slots. A delay of 2 or more slots can produce `AlreadyUpdatedThisSlot` when the bot sends again before the previous update is visible.
- The fair engine halted briefly many times (a quiet perp book leaves one live source), as on localnet.
- The delay is measured in slots from the bot's ws slot. The 1000 ms status poll does not affect it, because the landed slot comes from the signature status.
- Public devnet RPC rate-limits per IP; a 6-minute run (about 170 sends, 1 status poll per second while updates are pending) saw no 429.
