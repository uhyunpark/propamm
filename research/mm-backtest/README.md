# PropAMM market-making backtest (SOL/USDC, recorded ticks)

A tick-level backtest of running this repo's PropAMM as a market maker: the real on-chain
pricing code (`crates/pricing` `Ladder`, integer math, maker-favoring rounding), the real
publish policy (`crates/bot/src/publish.rs`: threshold, heartbeat, move band, inventory skew),
and the real fair-value engine (`crates/bot/src/fair.rs`), replayed over 2 hours of recorded
exchange feeds. Everything is a **backtest on recorded market data; no real orders or swaps
were placed**.

- Engine: `crates/bot/src/backtest.rs`, CLI `propamm-bot backtest` (Rust, 116 crate tests pass,
  clippy `-D warnings` clean).
- Walk-forward driver: `sweep.py`; charts: `plot.py`. Results in `out/` (`sweep.json`, `full_h*.md`).
- Data: `research/data/raw-2026-10-05/`, 2026-10-05 00:38:39 to 02:33:49 UTC, 115 min scored,
  ~1.17M Binance perp/spot book updates, plus Binance SOLUSDT perp and spot books, perp trades and mark/funding,
  USDCUSDT, OKX, Bybit, Hyperliquid, Coinbase (held out). Recorded with `propamm-bot record`.

```sh
cargo build -p propamm-bot --release
./target/release/propamm-bot backtest --data research/data/raw-2026-10-05 --half-spread-bps 2 \
    --skew-max-bps 6 --hedge-threshold-usd 10000        # one run, Markdown report to stdout (~3 s)
python3 research/mm-backtest/sweep.py --data research/data/raw-2026-10-05   # walk-forward (~1 min)
python3 research/mm-backtest/plot.py
```

## Model

| part | what happens |
|---|---|
| Quotes | Every 400 ms slot the bot computes fair from events received up to `t − 150 ms`, skews it by pool inventory, and the publish policy decides whether to send `update_price` (1 bp threshold, 4-slot heartbeat, 100 bp move band). The ladder is ±h bps + 1 bp/level, 4 levels × 25 SOL a side; depth resets when an update lands; quotes older than 8 slots are rejected as on-chain. Each update costs 11,300 lamports (average fee of 11 HumidiFi update transactions we inspected on mainnet, 2026-10-17). |
| Toxic flow | An arbitrageur with a perfect, zero-latency fair value picks off every level that beats fair by more than 1 bp, right after each update lands and again at each slot end. |
| Organic flow | 1% of every Binance SOLUSDT perp taker trade (size and side from the real prints, timed at exchange time + measured feed lag) trades against the current ladder. This is a proxy for aggregator flow and carries Binance's own information, so its markouts are real. |
| Hedge | Delta-neutral from the start (the 100 SOL starting inventory is shorted on the perp). When \|pool base + perp\| > threshold, the Binance perp is crossed at the recorded book 50 ms later, 5 bp taker (VIP0). Funding is applied at Binance funding times (none fall in this window). |
| Risk controls | Fair-engine halt (stale or too few sources, USDC depeg) → no update; source dispersion > 5 bp → halt; pre-hedge \|delta\| > $10k → pause quoting until hedged; session loss > $500 → kill. Each is counted in the report. |
| Accounting | Equity = pool (base at fair + USDC) + perp PnL − hedge fees − gas, valued at the zero-latency fair. Decomposed into spread capture per flow, pool mark-to-market, hedge mark-to-market, funding, fees and gas; the pool side is checked by an identity to about 1e-11 USD. |

## Results

### 1. Unit economics at each spread (full 115 min, ~$1.0M organic volume)

| half-spread | organic edge at fill | organic markout 60 s | organic net @60 s | arb loss at fill | hedge fees | total PnL | per $1M organic |
|---|---:|---:|---:|---:|---:|---:|---:|
| ±1 bp | +$87.78 (0.88 bp) | −$113.86 | −0.26 bp | −$146.02 | −$158.75 | **−$351.62** | −$352 |
| ±2 bp | +$193.49 (1.93 bp) | −$115.15 | +0.78 bp | −$80.94 | −$63.52 | **−$45.60** | −$45 |
| ±3 bp | +$291.53 (2.91 bp) | −$115.43 | +1.76 bp | −$45.24 | −$81.18 | **+$40.67** | +$41 |
| ±4 bp | +$390.82 (3.91 bp) | −$114.99 | +2.76 bp | −$28.51 | −$77.73 | **+$174.80** | +$175 |

Skew and hedge threshold per spread are the in-sample choices below. Pool and hedge
mark-to-market and gas make up the rest (see `out/full_h*.md`).

- The organic flow's adverse selection is **about 1.15 bp at 60 s regardless of the spread**:
  that is the information content of Binance taker flow. Per $ of organic volume, arbitrage takes another 0.3 to 1.5 bp
  and taker hedging 0.6 to 1.6 bp. For the chosen configs, break-even is between ±2 and ±3 bp.
- **Caveat that dominates the spread result:** organic flow here does not react to our price.
  In reality an aggregator routes away from a ±3 bp quote (in a separate read-only study on 2026-10-17,
  the best of 8 Solana PropAMMs quoted a median ~0.25 bp total spread on 10 SOL via Jupiter quotes), so the ±3/±4 bp rows
  are an upper bound on what a wider quote earns, not a recommendation.

![PnL components](pnl_components.png)

### 2. Walk-forward (out-of-sample) check

Split at 01:36:14 UTC: first ~58 min in-sample, last ~58 min out-of-sample. Because flow is
price-insensitive, the spread is **not** selected; for each spread, skew (0/3/6 bp) and hedge
threshold ($2k/$5k/$10k, capped by the $10k risk limit) are chosen on the first half and frozen.

| half-spread | chosen (skew, hedge) | in-sample PnL | out-of-sample PnL | OOS rank of the choice (of 9) | OOS median of all 9 |
|---|---|---:|---:|---:|---:|
| ±1 bp | 3 bp, $10k | −$126.89 | −$160.70 | 1 | −$262.09 |
| ±2 bp | 6 bp, $10k | −$27.77 | −$23.18 | 2 | −$98.09 |
| ±3 bp | 6 bp, $10k | +$41.61 | +$45.83 | 3 | −$17.16 |
| ±4 bp | 6 bp, $10k | +$90.95 | +$111.35 | 3 | +$46.35 |

The in-sample choice ranked in the top 3 of 9 out of sample at every spread, and its sign held.
What carried over is the hedge threshold: hedging less often, at the $10k risk limit, was
top-3 out of sample at every spread, so taker hedge fees are the controllable cost. The skew
choice did not carry over (skew 0 was best out of sample at ±2 to ±4 bp). Two ~58-minute halves of one calm session are a small sample: this
shows the method and the direction of the effects, not a durable PnL estimate.

![IS vs OOS](is_vs_oos.png)

### 3. Speed: cost of stale quotes

Arbitrage loss at fill (±2 bp config, full window) as the time from fair computation to the
price being live on chain grows:

| publish latency | 200 ms slots | 400 ms slots |
|---|---:|---:|
| 0 ms | $45.07 | $60.62 |
| 150 ms | $77.73 | $80.94 |
| 400 ms | $114.87 | $124.76 |
| 800 ms | $242.05 | $173.49 |

Adverse selection to arbitrageurs rises about 2.9x (400 ms slots) to 5.4x (200 ms slots) from 0 to
800 ms, so update latency is a first-order PnL driver for a PropAMM.

![latency](latency.png)

Hedge-fee sensitivity (±2 bp, OOS): 5 bp → −$23.18, 2 bp → −$12.30, 0 bp → −$5.04.

## Verification

- Reproduces the repo's existing fair-value evaluation (`docs/eval/2026-10-05.md`) exactly on
  the same files, so the data is the original recording.
- An independent review (separate agent, scratch copy, hand-checked against raw data)
  confirmed: no look-ahead in the fair grid (a run truncated with `--to` is byte-identical to
  the full run's prefix); taker side mapping (every organic fill of the reviewed run, 17,233 on the
  pre-fix default config, matched its raw aggTrade); atom/price units (first fill = ask level 0 rounded up, +2.0003 bp); every hedge
  matched the recorded book at `t + 50 ms`; total PnL rebuilt from the fill and hedge log.
  It also found four timing issues (skew used inventory 150 ms ahead of the decision, risk
  figures read after the hedge, unhedged starting inventory, trade-feed timestamps lagging the
  book feed by ~145 ms). All four were fixed before the numbers above; every fix that changed
  PnL made the result worse, not better.

## Limits

- One 115-minute session (calm, SOL ~121). Two halves are not independent regimes.
- Organic flow is price-insensitive and a fixed 1% share; real routing share depends on being
  the best price.
- Hedges fill in full at the top of the book; updates always land exactly 150 ms later; the
  arbitrageur is idle while the fair engine is halted (75 passes over the full window).
- No priority-fee competition or failed updates (see the devnet run in [`../README.md`](../README.md#devnet-operation)).
