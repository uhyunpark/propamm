# PropAMM market-making backtest

- Data: `/home/user/data/raw-2026-10-05`, 2026-10-05 00:38:39 to 2026-10-05 02:33:49 UTC (115.2 min, 17274 slots of 400 ms).
- Ladder: ±1 bps + 1 bps/level, 4 levels × 25 SOL per side; skew max 3 bps; update threshold 1 bps, heartbeat 4 slots, max age 8 slots, publish latency 150 ms.
- Flows: organic = 1.00% of every Binance SOLUSDT perp aggTrade, timed at the trade time plus the perp book feed's median lag (16.65 ms; aggTrade receipt lags by 161.34 ms). Arbitrage right after each update lands and at each slot end, against the zero-latency fair, cost 1 bps.
- Hedge: delta-neutral from the start (perp short of the starting base, fee $6.05), then Binance perp at the book 50 ms after the slot end, 5 bps taker, when |pool base + perp| > $10000.
- Model limits: organic flow is price-insensitive (a fixed share of Binance taker flow whatever our price), so wider spreads lose no flow here. Hedges fill in full at the top of the book with no depth cap. Updates always land exactly `publish_latency` after the decision. The arbitrageur is skipped while the fair engine is halted (75 passes). The identity check constrains the pool side only; the perp leg is marked at its own mid.
- Costs: 11300 lamports per price update at the SOL fair value. Funding: applied at Binance funding times inside the window (0 events).
- Inputs: 0 parse errors, 0 malformed lines skipped.

## PnL (USDC)

| component | USD |
|---|---:|
| spread capture, organic | 87.78 |
| spread capture, arbitrage | -146.02 |
| pool inventory mark-to-market | -94.35 |
| hedge (perp) mark-to-market | -33.82 |
| funding | 0.00 |
| hedge fees | -158.75 |
| price-update gas | -6.46 |
| **total** | **-351.62** |

Capital $24196.59 (pool at start). Identity error -2.39e-12 USD. Max drawdown $346.34. Max |inventory − start| 99.71 SOL. Max |net delta| $14185.13 before hedging (after any fill), $9985.62 after the slot-end hedge; largest hedge $14177.70. Sharpe -475.46 (annualized from 115 one-minute returns; a short window, read as indicative only).

## Flows

| flow | fills | SOL | volume $ | edge $ | edge bps | markout 1s $ | 10s $ | 60s $ | net@60s bps |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| organic | 17240 | 8231.41 | 998516.50 | 87.78 | 0.88 | -87.85 | -106.36 | -113.86 | -0.26 |
| arbitrage | 330 | 8163.09 | 990193.96 | -146.02 | -1.47 | -13.34 | -20.34 | -6.10 | -1.54 |

Markout = pool base change × (fair(t+h) − fair(t)); negative is adverse selection. PnL per $1M organic volume: $-352.14. Hedges: 28 trades, $317504.02 notional.

## Updates and risk controls

| event | count |
|---|---:|
| price updates sent | 4711 |
| force_price (first price) | 1 |
| held: within threshold | 12479 |
| held: fair engine halted | 74 |
| held: source dispersion > max conf | 0 |
| held: paused (hard limit or kill) | 9 |
| updates clamped to the move band | 0 |
| slots with a stale (rejected) price | 1 |
| slots paused at the delta hard limit | 9 |
| organic prints while not tradable | 7 |
| organic prints without depth or vault | 3 |
| hedges skipped: no fresh perp book | 0 |
| arbitrage passes right after an update | 4712 |
| arbitrage passes skipped: fair engine halted | 75 |
| kill switch (loss > $500) | not hit |

