# PropAMM market-making backtest

- Data: `/home/user/data/raw-2026-10-05`, 2026-10-05 00:38:39 to 2026-10-05 02:33:49 UTC (115.2 min, 17274 slots of 400 ms).
- Ladder: ±2 bps + 1 bps/level, 4 levels × 25 SOL per side; skew max 3 bps; update threshold 1 bps, heartbeat 4 slots, max age 8 slots, publish latency 150 ms.
- Flows: organic = 1.00% of every Binance SOLUSDT perp aggTrade, timed at the trade time plus the perp book feed's median lag (16.65 ms; aggTrade receipt lags by 161.34 ms). Arbitrage right after each update lands and at each slot end, against the zero-latency fair, cost 1 bps.
- Hedge: delta-neutral from the start (perp short of the starting base, fee $6.05), then Binance perp at the book 50 ms after the slot end, 5 bps taker, when |pool base + perp| > $2000.
- Model limits: organic flow is price-insensitive (a fixed share of Binance taker flow whatever our price), so wider spreads lose no flow here. Hedges fill in full at the top of the book with no depth cap. Updates always land exactly `publish_latency` after the decision. The arbitrageur is skipped while the fair engine is halted (75 passes). The identity check constrains the pool side only; the perp leg is marked at its own mid.
- Costs: 11300 lamports per price update at the SOL fair value. Funding: applied at Binance funding times inside the window (0 events).
- Inputs: 0 parse errors, 0 malformed lines skipped.

## PnL (USDC)

| component | USD |
|---|---:|
| spread capture, organic | 188.97 |
| spread capture, arbitrage | -50.17 |
| pool inventory mark-to-market | -69.48 |
| hedge (perp) mark-to-market | -40.32 |
| funding | 0.00 |
| hedge fees | -357.19 |
| price-update gas | -6.40 |
| **total** | **-334.59** |

Capital $24196.59 (pool at start). Identity error 4.77e-12 USD. Max drawdown $331.49. Max |inventory − start| 100.00 SOL. Max |net delta| $13525.94 before hedging (after any fill), $1996.46 after the slot-end hedge; largest hedge $13422.93. Sharpe -469.24 (annualized from 115 one-minute returns; a short window, read as indicative only).

## Flows

| flow | fills | SOL | volume $ | edge $ | edge bps | markout 1s $ | 10s $ | 60s $ | net@60s bps |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| organic | 17239 | 8259.99 | 1001997.68 | 188.97 | 1.89 | -88.69 | -106.56 | -115.73 | 0.73 |
| arbitrage | 114 | 2767.08 | 335632.59 | -50.17 | -1.49 | -1.37 | -5.16 | -8.31 | -1.74 |

Markout = pool base change × (fair(t+h) − fair(t)); negative is adverse selection. PnL per $1M organic volume: $-333.92. Hedges: 209 trades, $714377.18 notional.

## Updates and risk controls

| event | count |
|---|---:|
| price updates sent | 4671 |
| force_price (first price) | 1 |
| held: within threshold | 12526 |
| held: fair engine halted | 74 |
| held: source dispersion > max conf | 0 |
| held: paused (hard limit or kill) | 2 |
| updates clamped to the move band | 0 |
| slots with a stale (rejected) price | 1 |
| slots paused at the delta hard limit | 2 |
| organic prints while not tradable | 6 |
| organic prints without depth or vault | 5 |
| hedges skipped: no fresh perp book | 0 |
| arbitrage passes right after an update | 4672 |
| arbitrage passes skipped: fair engine halted | 75 |
| kill switch (loss > $500) | not hit |

