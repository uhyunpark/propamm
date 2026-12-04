# Research: market making, hedging and carry on real market data

Three pieces of work around this PropAMM, each reproducible from data in this folder. Every
number comes from a backtest on recorded or downloaded market data, or from a devnet run.
**None of it is real-money trading.**

| | what | data | result (headline) |
|---|---|---|---|
| [`mm-backtest/`](mm-backtest/) | Tick-level backtest of running this PropAMM as a market maker: the real on-chain pricing code, publish policy and fair-value engine, with arbitrage and organic flow, perp hedging, risk breakers and PnL attribution. Rust (`propamm-bot backtest`). | ~2 h (115 min) of recorded SOL feeds, 7 feeds from 5 exchanges, 2026-10-05 (`data/raw-2026-10-05`) | Binance taker flow costs ~1.15 bp of adverse selection at 60 s whatever the spread; with arbitrage and hedging, break-even for the chosen configs sits between ±2 and ±3 bp. The in-sample choice held its sign out of sample at every spread; the hedge threshold carried over, the skew did not. Arbitrage loss rises about 2.9x to 5.4x as update latency goes from 0 to 800 ms. |
| [`funding-carry/`](funding-carry/) | Delta-neutral funding carry (long spot / short perp) and cross-venue funding spread across Hyperliquid, Binance, OKX and Bybit, with walk-forward selection, fees and a basis haircut. Python. | 39,221 funding prints, 13 coins × 4 venues, 2026-07-18 to 10-17, public APIs (`funding-carry/data/fetch.mjs`) | Carry chosen on the first 45 days earned 7.60% annualized on notional out of sample (46 days, 90% CI 5.93 to 9.59%), 5.70% on capital at 3x. The return comes mostly from Hyperliquid funding exceeding CEX funding (always-on HL baseline 6.45%), not from timing. The cross-venue spread made ~1% with a CI that includes 0, on 2 round trips. Basis P&L is not modelled (funding data only). |
| [Devnet operation](#devnet-operation) | The bot (`propamm-bot run`) publishing live prices to a PropAMM market on Solana devnet from live Binance books. | live | See below. |

## Devnet operation

DEVNET_SECTION

## How this was checked

Each backtest was reviewed by a separate agent that had only the code and data, with
instructions to look for look-ahead, sign, unit and fee errors and to hand-check individual
fills against the raw files. Findings and fixes are in `mm-backtest/README.md` (Verification) and in the PR
description for the carry study. In the market-making backtest every fix that changed PnL made
the result worse, not better; all fixes are included.
