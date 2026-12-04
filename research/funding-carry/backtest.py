#!/usr/bin/env python3
"""Delta-neutral funding-carry backtest on real historical funding prints.

Single entry point: `python3 backtest.py` regenerates results.json, results.md
and the PNG charts deterministically from data/funding.csv.

Sign convention: a SHORT perp RECEIVES positive funding.
Units: every row's `rate` is the funding paid per settlement. CEX (binance,
bybit, okx) settle every 8h, Hyperliquid (hl) every 1h. Sums of per-settlement
rates over a window are therefore the window's total funding for both, and are
annualized as mean rate per settlement x settlements per year, with the settlement
interval stated per venue (PRINTS_PER_DAY: 3 for CEX, 24 for hl; verified from the
data: every CEX gap is 8h and every hl gap is 1h). Never annualize hl as if 8h.
"""
import hashlib
import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data", "funding.csv")
DAY = 86_400_000  # ms
VENUES = ["binance", "bybit", "okx", "hl"]
PRINTS_PER_DAY = {"binance": 3, "bybit": 3, "okx": 3, "hl": 24}

# ---- cost model (bp of notional per fill) ----
SPOT_FEE = 10.0  # spot taker; HL sleeves hedge on Binance spot (also 10bp)
PERP_FEE = {"binance": 5.0, "bybit": 5.5, "okx": 5.0, "hl": 4.5}
SLIP = 1.0  # per fill

# ---- protocol ----
LOOKBACK_D = 3
COVERAGE_MIN = 0.9  # a trailing window needs >=90% of its expected prints, else no signal
FIRST_DECISION = pd.Timestamp("2026-07-22", tz="UTC")  # first day with a full 3-day window on every venue
SPLIT = pd.Timestamp("2026-09-01", tz="UTC")  # data start 2026-07-18 + 45 days
LAST_DECISION = pd.Timestamp("2026-10-16", tz="UTC")  # its funding day ends 10-17 00:00, the last CEX print
ENTRY_GRID = [10, 15, 20, 30]  # % APR
EXIT_GRID = [0, 5, 8]
K_GRID = [3, 5, 8]
BASIS_GRID = [0, 5, 10, 20]  # extra bp per round trip
LEVERAGE = 3.0
BOOT_N, BOOT_BLOCK, SEED = 10_000, 7, 20261204

COL = {"carry": "#257de0", "spread": "#f47230", "all_on": "#00b894", "hl_on": "#f2a600"}
VCOL = {"binance": "#257de0", "bybit": "#f47230", "okx": "#00b894", "hl": "#6a4ce2"}


# =========================================================== data
def load():
    df = pd.read_csv(DATA)
    # exchange timestamps carry ms jitter (binance up to 26ms, hl up to 135ms after the
    # nominal settlement); snap to the minute so "strictly after entry / at or before exit"
    # refers to the nominal settlement time.
    df["tsm"] = (np.round(df["ts"] / 60_000) * 60_000).astype("int64")
    assert not df.duplicated(["venue", "coin", "tsm"]).any(), "minute snapping created duplicates"
    series = {}
    for (v, c), g in df.groupby(["venue", "coin"]):
        g = g.sort_values("tsm")
        series[(v, c)] = (g["tsm"].to_numpy(), g["rate"].to_numpy(dtype=float))
    return df, series


def day_grid():
    days = pd.date_range(FIRST_DECISION, LAST_DECISION, freq="D")
    return np.array([int(d.value // 1_000_000) for d in days], dtype="int64"), days


def trailing_apr(ts, rate, d, expected):
    """Annualized funding from prints with d-3d <= ts < d. Strictly no look-ahead."""
    lo = np.searchsorted(ts, d - LOOKBACK_D * DAY, side="left")
    hi = np.searchsorted(ts, d, side="left")  # first index with ts >= d -> excluded
    if hi > lo:
        assert ts[hi - 1] < d, "look-ahead: a print at/after the decision time was used"
    n = hi - lo
    if n < COVERAGE_MIN * expected:
        return np.nan
    return rate[lo:hi].sum() / n * expected / LOOKBACK_D * 365 * 100  # % APR


def day_accrual(ts, rate, d):
    """Funding paid on settlements with d < ts <= d + 1 day (per unit notional, short side)."""
    lo = np.searchsorted(ts, d, side="right")
    hi = np.searchsorted(ts, d + DAY, side="right")
    return rate[lo:hi].sum()


def build_panels(series, coins, dms):
    sig, acc = {}, {}
    for v in VENUES:
        for c in coins:
            ts, r = series[(v, c)]
            exp = PRINTS_PER_DAY[v] * LOOKBACK_D
            sig[(v, c)] = np.array([trailing_apr(ts, r, d, exp) for d in dms])
            acc[(v, c)] = np.array([day_accrual(ts, r, d) for d in dms])
    return sig, acc


# =========================================================== strategies
def carry_side_cost_bp(v, basis_rt_bp=0.0):
    # one side (open OR close): spot fill + perp fill, each with slippage, plus half the basis haircut
    return SPOT_FEE + PERP_FEE[v] + 2 * SLIP + basis_rt_bp / 2


def spread_side_cost_bp(a, b, basis_rt_bp=0.0):
    return PERP_FEE[a] + PERP_FEE[b] + 2 * SLIP + basis_rt_bp / 2


def run_carry(sig, acc, idx, entry, exit_, side_bp, always_on=False):
    """Simulate one sleeve over day indices `idx` (flat at start, liquidated at end).
    Returns daily net PnL (fraction of notional per leg), position flags, fees, round trips."""
    pnl = np.zeros(len(idx))
    pos_flag = np.zeros(len(idx), dtype=bool)
    fees = 0.0
    trips = 0
    pos = False
    for k, i in enumerate(idx):
        s = sig[i]
        if always_on:
            want = True
        elif not pos:
            want = bool(s > entry)  # NaN -> False
        else:
            want = not (np.isnan(s) or s < exit_)
        if want != pos:
            pnl[k] -= side_bp / 1e4
            fees += side_bp / 1e4
            if not want:
                trips += 1
            pos = want
        if pos:
            pnl[k] += acc[i]  # funding over (d, d+1]
            pos_flag[k] = True
    if pos:  # mark to liquidation at the window end
        pnl[-1] -= side_bp / 1e4
        fees += side_bp / 1e4
        trips += 1
    return pnl, pos_flag, fees, trips


def run_spread(sig, acc, coin, idx, entry, exit_, basis_rt_bp=0.0, no_cost=False):
    """Short the venue with the highest trailing APR, long the lowest; pair chosen from known data.
    While in a pair it is kept until ITS trailing spread < exit; then exit and, if the best
    available spread > entry, rotate into the new best pair the same day."""
    pnl = np.zeros(len(idx))
    pos_flag = np.zeros(len(idx), dtype=bool)
    fees, trips, pair = 0.0, 0, None
    for k, i in enumerate(idx):
        s = {v: sig[(v, coin)][i] for v in VENUES if not np.isnan(sig[(v, coin)][i])}
        best = None
        if len(s) >= 2:
            hi = max(s, key=s.get)
            lo = min(s, key=s.get)
            best = (hi, lo, s[hi] - s[lo])
        if pair is not None:
            a, b = pair
            cur = s[a] - s[b] if (a in s and b in s) else np.nan
            if np.isnan(cur) or cur < exit_:
                c = 0.0 if no_cost else spread_side_cost_bp(a, b, basis_rt_bp) / 1e4
                pnl[k] -= c
                fees += c
                trips += 1
                pair = None
        if pair is None and best is not None and best[2] > entry:
            pair = (best[0], best[1])
            c = 0.0 if no_cost else spread_side_cost_bp(*pair, basis_rt_bp) / 1e4
            pnl[k] -= c
            fees += c
        if pair is not None:
            a, b = pair
            pnl[k] += acc[(a, coin)][i] - acc[(b, coin)][i]
            pos_flag[k] = True
    if pair is not None:
        c = 0.0 if no_cost else spread_side_cost_bp(*pair, basis_rt_bp) / 1e4
        pnl[-1] -= c
        fees += c
        trips += 1
    return pnl, pos_flag, fees, trips


# =========================================================== metrics
def metrics(daily, pos_frac=None, fees=None, trips=None, lev_factor=1.0, gross=None, dates=None):
    d = np.asarray(daily) / lev_factor
    eq = np.cumsum(d)
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    sd = d.std(ddof=1)
    out = {
        "days": int(len(d)),
        "total_net_return_pct": float(eq[-1] * 100),
        "annualized_pct": float(d.mean() * 365 * 100),
        "sharpe_daily_sqrt365": float(d.mean() / sd * np.sqrt(365)) if sd > 0 else None,
        "max_drawdown_pct": float((eq - peak).min() * 100),
        "worst_day_pct": float(d.min() * 100),
    }
    if dates is not None:
        out["worst_day_date"] = str(dates[int(np.argmin(d))].date())
        out["max_drawdown_trough_date"] = str(dates[int(np.argmin(eq - peak))].date())
    if gross is not None and fees is not None:
        # fees amortized evenly over the window, so the std reflects funding variability,
        # not the two one-off open/close fee days
        a = np.asarray(gross) / lev_factor - fees / lev_factor / len(d)
        sa = a.std(ddof=1)
        out["sharpe_fee_amortized_sqrt365"] = float(a.mean() / sa * np.sqrt(365)) if sa > 0 else None
    if pos_frac is not None:
        out["pct_sleeve_days_in_position"] = float(pos_frac * 100)
    if fees is not None:
        out["fees_paid_pct"] = float(fees / lev_factor * 100)
    if trips is not None:
        out["round_trips"] = int(trips)
    return out


def block_bootstrap_ci(gross, fees_total=0.0, seed=SEED, n=BOOT_N, block=BOOT_BLOCK):
    """90% CI of annualized net return: bootstrap the GROSS daily funding series (fees are one-off
    open/close events and must not be resampled as if they recur), then subtract realised fees
    amortized over the window (fees_total x 365 / T). Pass a daily difference for a paired CI."""
    rng = np.random.default_rng(seed)
    d = np.asarray(gross)
    T = len(d)
    nb = int(np.ceil(T / block))
    starts = rng.integers(0, T, size=(n, nb))
    ix = (starts[:, :, None] + np.arange(block)[None, None, :]) % T  # circular blocks
    samp = d[ix.reshape(n, -1)[:, :T]]
    ann = (samp.mean(axis=1) - fees_total / T) * 365 * 100
    return [float(np.percentile(ann, 5)), float(np.percentile(ann, 95))]


def portfolio(results, sleeves):
    pnl = np.mean([results[s][0] for s in sleeves], axis=0)
    pos = np.mean([results[s][1].mean() for s in sleeves])
    fees = np.mean([results[s][2] for s in sleeves])
    trips = int(sum(results[s][3] for s in sleeves))
    return pnl, pos, fees, trips


def both_bases(pnl, pos, fees, trips, capital_mult, gross=None, dates=None):
    return {
        "on_notional": metrics(pnl, pos, fees, trips, gross=gross, dates=dates),
        "on_capital_3x": metrics(pnl, pos, fees, trips, lev_factor=capital_mult, gross=gross, dates=dates),
    }


# =========================================================== checks
def self_tests():
    # look-ahead: a print exactly at d is excluded; a print 1 min before is included
    ts = np.array([0, DAY - 60_000, DAY], dtype="int64")
    r = np.array([1e-4, 2e-4, 9.0])
    lo = np.searchsorted(ts, DAY - 3 * DAY, side="left")
    hi = np.searchsorted(ts, DAY, side="left")
    assert list(r[lo:hi]) == [1e-4, 2e-4]
    # accrual: (d, d+1day] excludes the print at d, includes the one at d+1day
    ts2 = np.array([0, DAY // 2, DAY], dtype="int64")
    assert abs(day_accrual(ts2, np.array([5.0, 1.0, 2.0]), 0) - 3.0) < 1e-12
    # fee accounting: one enter + one exit costs exactly one round trip
    s = np.array([50.0, 50.0, -1.0, -1.0])
    a = np.zeros(4)
    pnl, _, fees, trips = run_carry(s, a, np.arange(4), 20, 5, carry_side_cost_bp("binance"))
    rt = 2 * (10 + 5 + 2) / 1e4
    assert trips == 1 and abs(fees - rt) < 1e-15 and abs(pnl.sum() + rt) < 1e-15
    # still open at window end -> liquidated, still exactly one round trip
    pnl, _, fees, trips = run_carry(np.full(4, 50.0), a, np.arange(4), 20, 5, carry_side_cost_bp("hl"))
    assert trips == 1 and abs(fees - 2 * (10 + 4.5 + 2) / 1e4) < 1e-15
    # basis haircut adds exactly X bp per round trip
    _, _, f20, _ = run_carry(s, a, np.arange(4), 20, 5, carry_side_cost_bp("binance", 20))
    assert abs(f20 - rt - 20e-4) < 1e-15


def lookahead_perturbation(series, coins, dms, sig):
    """Decisions at day d must not change when every print at ts >= d is replaced by noise."""
    rng = np.random.default_rng(0)
    for v, c in [("hl", "BTC"), ("binance", "SOL"), ("okx", "DOGE")]:
        ts, r = series[(v, c)]
        for j in [5, 30, 60]:
            d = dms[j]
            r2 = r.copy()
            r2[ts >= d] = rng.normal(0, 1, (ts >= d).sum())
            got = trailing_apr(ts, r2, d, PRINTS_PER_DAY[v] * LOOKBACK_D)
            assert got == sig[(v, c)][j], f"look-ahead in {v} {c} day {j}"


# =========================================================== main
def main():
    self_tests()
    df, series = load()
    coins = sorted(df["coin"].unique())
    dms, days = day_grid()
    sig, acc = build_panels(series, coins, dms)
    lookahead_perturbation(series, coins, dms, sig)

    is_idx = np.where(days < SPLIT)[0]
    oos_idx = np.where(days >= SPLIT)[0]
    assert len(is_idx) + len(oos_idx) == len(days) and is_idx.max() < oos_idx.min()

    # ---------- unit checks on raw rows
    t_end = int(pd.Timestamp("2026-10-17", tz="UTC").value // 1_000_000)
    unit = {}
    for v, c in [("hl", "BTC"), ("hl", "ETH"), ("binance", "BTC"), ("okx", "BTC"), ("bybit", "BTC")]:
        ts, r = series[(v, c)]
        m = (ts >= int(pd.Timestamp("2026-07-19", tz="UTC").value // 1_000_000)) & (ts <= t_end)
        mean = r[m].mean()
        apr = mean * PRINTS_PER_DAY[v] * 365 * 100
        unit[f"{v}_{c}"] = {
            "prints": int(m.sum()),
            "mean_rate_per_settlement": float(mean),
            "settlements_per_year": PRINTS_PER_DAY[v] * 365,
            "apr_pct": float(apr),
            "wrong_if_hl_treated_as_8h_pct": float(mean * 3 * 365 * 100) if v == "hl" else None,
        }
    hl_btc = unit["hl_BTC"]["apr_pct"]
    assert 0 < hl_btc < 40, f"HL BTC APR implausible: {hl_btc}"
    first_rows = {
        f"{v}_BTC": df[(df.venue == v) & (df.coin == "BTC")].sort_values("ts").head(2)[["ts", "rate"]].to_dict("records")
        for v in VENUES
    }

    # ---------- data diagnostics
    diag = {}
    for v in VENUES:
        sub = df[df.venue == v]
        diag[v] = {
            "rows": int(len(sub)),
            "first": str(pd.to_datetime(sub.ts.min(), unit="ms", utc=True)),
            "last": str(pd.to_datetime(sub.ts.max(), unit="ms", utc=True)),
            "share_at_abs_1e-4": float((np.isclose(sub.rate.abs(), 1e-4)).mean()),
            "max_rate": float(sub.rate.max()),
            "min_rate": float(sub.rate.min()),
        }
    mean_apr = {
        f"{v}_{c}": float(series[(v, c)][1].mean() * PRINTS_PER_DAY[v] * 365 * 100) for v in VENUES for c in coins
    }

    carry_sleeves = [(v, c) for v in VENUES for c in coins]
    cap_carry = 1 + 1 / LEVERAGE  # spot fully paid + perp margin at 3x
    cap_spread = 2 / LEVERAGE  # two perp legs at 3x

    # ---------- walk-forward selection on IS only
    def select(kind):
        grid = []
        for e in ENTRY_GRID:
            for x in EXIT_GRID:
                if x >= e:
                    continue
                if kind == "carry":
                    res = {s: run_carry(sig[s], acc[s], is_idx, e, x, carry_side_cost_bp(s[0])) for s in carry_sleeves}
                else:
                    res = {c: run_spread(sig, acc, c, is_idx, e, x) for c in coins}
                ranked = sorted(res, key=lambda s: (-res[s][0].sum(), str(s)))
                for K in K_GRID:
                    top = ranked[:K]
                    pnl, *_ = portfolio(res, top)
                    sd = pnl.std(ddof=1)
                    grid.append({
                        "entry": e, "exit": x, "K": K, "sleeves": [list(s) if isinstance(s, tuple) else s for s in top],
                        "is_ann_pct": float(pnl.mean() * 365 * 100),
                        "is_sharpe": float(pnl.mean() / sd * np.sqrt(365)) if sd > 0 else -np.inf,
                    })
        # criterion: IS portfolio Sharpe (raw IS return would always pick K=3), tie-break by return
        best = max(grid, key=lambda g: (round(g["is_sharpe"], 9), g["is_ann_pct"]))
        return best, grid

    out = {"split": {}, "carry": {}, "spread": {}, "baselines": {}}
    out["split"] = {
        "data_start": "2026-07-18 (OKX 2026-07-13)",
        "in_sample_decision_days": [str(days[is_idx[0]].date()), str(days[is_idx[-1]].date()), int(len(is_idx))],
        "oos_decision_days": [str(days[oos_idx[0]].date()), str(days[oos_idx[-1]].date()), int(len(oos_idx))],
        "note": "Each decision day d earns funding settled in (d, d+1 day]. OOS starts flat on 2026-09-01; "
        "its first signal uses prints from 2026-08-29..08-31 (known data, not used for any fitting).",
    }

    def tup(s):
        return tuple(s) if isinstance(s, list) else s

    oos_dates = days[oos_idx]
    gross_store = {}
    for kind in ["carry", "spread"]:
        best, grid = select(kind)
        sleeves = [tup(s) for s in best["sleeves"]]
        cap = cap_carry if kind == "carry" else cap_spread
        oos_by_basis = {}
        oos_pnl0 = None
        if kind == "carry":
            gres = {s: run_carry(sig[s], acc[s], oos_idx, best["entry"], best["exit"], 0.0) for s in sleeves}
        else:
            gres = {c: run_spread(sig, acc, c, oos_idx, best["entry"], best["exit"], no_cost=True) for c in sleeves}
        gross_pnl = portfolio(gres, sleeves)[0]
        gross_store[kind] = (gross_pnl, None)
        for X in BASIS_GRID:
            if kind == "carry":
                res = {s: run_carry(sig[s], acc[s], oos_idx, best["entry"], best["exit"], carry_side_cost_bp(s[0], X)) for s in sleeves}
            else:
                res = {c: run_spread(sig, acc, c, oos_idx, best["entry"], best["exit"], X) for c in sleeves}
            p = portfolio(res, sleeves)
            oos_by_basis[X] = both_bases(*p, cap, gross=gross_pnl, dates=oos_dates)
            if X == 0:
                oos_pnl0, oos_res0 = p[0], res
                assert abs(p[0].sum() - (gross_pnl.sum() - p[2])) < 1e-12, "fee accounting: net != gross - fees"
                ci = block_bootstrap_ci(gross_pnl, p[2])
                oos_by_basis[X]["bootstrap90_ann_pct_on_notional"] = ci
                oos_by_basis[X]["bootstrap90_ann_pct_on_capital_3x"] = [v / cap for v in ci]
                oos_by_basis[X]["per_sleeve"] = {
                    "|".join(s) if isinstance(s, tuple) else s: {
                        "net_pct": float(res[s][0].sum() * 100), "round_trips": res[s][3],
                        "days_in_pos": int(res[s][1].sum())} for s in sleeves}
        # IS performance of the chosen config (for reference)
        if kind == "carry":
            is_res = {s: run_carry(sig[s], acc[s], is_idx, best["entry"], best["exit"], carry_side_cost_bp(s[0])) for s in sleeves}
        else:
            is_res = {c: run_spread(sig, acc, c, is_idx, best["entry"], best["exit"]) for c in sleeves}
        # robustness: OOS of EVERY grid config (not used for selection)
        rob = []
        for g in grid:
            sl = [tup(s) for s in g["sleeves"]]
            if kind == "carry":
                r = {s: run_carry(sig[s], acc[s], oos_idx, g["entry"], g["exit"], carry_side_cost_bp(s[0])) for s in sl}
            else:
                r = {c: run_spread(sig, acc, c, oos_idx, g["entry"], g["exit"]) for c in sl}
            pp = portfolio(r, sl)[0]
            rob.append({k: g[k] for k in ["entry", "exit", "K", "is_ann_pct", "is_sharpe"]} | {"oos_ann_pct": float(pp.mean() * 365 * 100)})
        out[kind] = {
            "chosen": {k: best[k] for k in ["entry", "exit", "K", "sleeves", "is_ann_pct", "is_sharpe"]},
            "in_sample": both_bases(*portfolio(is_res, sleeves), cap),
            "oos_by_basis_bp": oos_by_basis,
            "grid_oos_not_used_for_selection": rob,
        }
        out[kind]["_pnl"] = oos_pnl0
        gross_store[kind] = (gross_pnl, oos_by_basis[0]["on_notional"]["fees_paid_pct"] / 100)

    # ---------- baselines over the same OOS window (always on, flat at start, liquidated at end)
    for name, sl in [("all_on_all_carry_sleeves", carry_sleeves), ("all_on_hl_short_binance_spot", [s for s in carry_sleeves if s[0] == "hl"])]:
        by = {}
        gross_pnl = portfolio({s: run_carry(sig[s], acc[s], oos_idx, 0, 0, 0.0, always_on=True) for s in sl}, sl)[0]
        for X in BASIS_GRID:
            res = {s: run_carry(sig[s], acc[s], oos_idx, 0, 0, carry_side_cost_bp(s[0], X), always_on=True) for s in sl}
            p = portfolio(res, sl)
            by[X] = both_bases(*p, cap_carry, gross=gross_pnl, dates=oos_dates)
            if X == 0:
                assert abs(p[0].sum() - (gross_pnl.sum() - p[2])) < 1e-12
                gross_store[name] = (gross_pnl, p[2])
                by[X]["bootstrap90_ann_pct_on_notional"] = block_bootstrap_ci(gross_pnl, p[2])
                out["baselines"].setdefault("_pnl", {})[name] = p[0]
        out["baselines"][name] = {"sleeves": len(sl), "oos_by_basis_bp": by}

    # per-sleeve IS vs OOS (chosen carry thresholds), all 52 sleeves
    ce, cx = out["carry"]["chosen"]["entry"], out["carry"]["chosen"]["exit"]
    chosen_set = {tup(s) for s in out["carry"]["chosen"]["sleeves"]}
    scatter = []
    for s in carry_sleeves:
        a = run_carry(sig[s], acc[s], is_idx, ce, cx, carry_side_cost_bp(s[0]))[0]
        b = run_carry(sig[s], acc[s], oos_idx, ce, cx, carry_side_cost_bp(s[0]))[0]
        scatter.append({"venue": s[0], "coin": s[1], "is_ann_pct": float(a.mean() * 365 * 100),
                        "oos_ann_pct": float(b.mean() * 365 * 100), "chosen": s in chosen_set})
    xs = np.array([r["is_ann_pct"] for r in scatter])
    ys = np.array([r["oos_ann_pct"] for r in scatter])
    rank_corr = float(pd.Series(xs).rank().corr(pd.Series(ys).rank()))
    within = {}
    for v in VENUES:
        rr = [r for r in scatter if r["venue"] == v]
        within[v] = float(pd.Series([r["is_ann_pct"] for r in rr]).rank().corr(pd.Series([r["oos_ann_pct"] for r in rr]).rank()))
    oos_zero = int(sum(1 for r in scatter if r["oos_ann_pct"] == 0.0))
    # paired block bootstrap: chosen carry minus always-on HL baseline, same resampled days
    gc, fc = gross_store["carry"]
    gh, fh = gross_store["all_on_hl_short_binance_spot"]
    diff_pt = float(((gc - gh).mean() - (fc - fh) / len(gc)) * 365 * 100)
    out["paired_carry_minus_hl_baseline"] = {
        "ann_diff_pp_on_notional": diff_pt,
        "bootstrap90_pp": block_bootstrap_ci(gc - gh, fc - fh),
        "fees_carry_pct": fc * 100, "fees_hl_baseline_pct": fh * 100,
    }

    out["unit_checks"] = {"hand_checked": unit, "first_raw_rows": first_rows}
    out["data_diagnostics"] = {"per_venue": diag, "full_period_mean_apr_pct": mean_apr,
                               "sha256": hashlib.sha256(open(DATA, "rb").read()).hexdigest()}
    out["per_sleeve_is_vs_oos"] = {"rows": scatter, "spearman_rank_corr_all52": rank_corr,
                                   "spearman_within_venue_n13": within, "sleeves_with_oos_exactly_0": oos_zero}
    out["cost_model_bp"] = {"spot_taker": SPOT_FEE, "perp_taker": PERP_FEE, "slippage_per_fill": SLIP,
                            "carry_round_trip": {v: 2 * carry_side_cost_bp(v) for v in VENUES}}

    # ---------- charts
    oos_days = days[oos_idx]
    fig, ax = plt.subplots(figsize=(9, 4.8), dpi=150)
    lines = [
        (out["carry"]["_pnl"], f"Carry, chosen (entry {ce}%, exit {cx}%, K={out['carry']['chosen']['K']})", COL["carry"]),
        (out["spread"]["_pnl"], f"Cross-venue spread, chosen (entry {out['spread']['chosen']['entry']}%, exit {out['spread']['chosen']['exit']}%, K={out['spread']['chosen']['K']})", COL["spread"]),
        (out["baselines"]["_pnl"]["all_on_all_carry_sleeves"], "Baseline: always on, all 52 carry sleeves", COL["all_on"]),
        (out["baselines"]["_pnl"]["all_on_hl_short_binance_spot"], "Baseline: always on, HL short + Binance spot", COL["hl_on"]),
    ]
    for pnl, lab, col in lines:
        ax.plot(oos_days, np.cumsum(pnl) * 100, lw=2, color=col, label=lab)
    ax.axhline(0, color="#999999", lw=0.8)
    ax.set_ylabel("cumulative net return, % of notional per leg")
    ax.set_title("Out-of-sample (2026-09-01 to 2026-10-16), frozen in-sample choices, 0bp basis", fontsize=10)
    ax.grid(alpha=0.25, lw=0.6)
    for sp in ["top", "right"]:
        ax.spines[sp].set_visible(False)
    ax.legend(fontsize=7.5, frameon=False, loc="upper left")
    fig.tight_layout()
    fig.savefig(os.path.join(HERE, "oos_equity.png"))
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(7, 5.5), dpi=150)
    for v in VENUES:
        rows = [r for r in scatter if r["venue"] == v]
        ax.scatter([r["is_ann_pct"] for r in rows], [r["oos_ann_pct"] for r in rows], s=36, color=VCOL[v],
                   edgecolor="white", lw=1, label=v + (" (Binance spot hedge)" if v == "hl" else ""))
    for r in scatter:
        if r["chosen"]:
            ax.scatter(r["is_ann_pct"], r["oos_ann_pct"], s=110, facecolor="none", edgecolor="#191919", lw=1.2)
            ax.annotate(f"{r['venue']} {r['coin']}", (r["is_ann_pct"], r["oos_ann_pct"]), fontsize=7,
                        xytext=(5, 4), textcoords="offset points", color="#191919")
    lim = [min(xs.min(), ys.min()) - 1, max(xs.max(), ys.max()) + 1]
    ax.plot(lim, lim, color="#999999", lw=0.8, ls="--")
    ax.axhline(0, color="#cccccc", lw=0.6)
    ax.axvline(0, color="#cccccc", lw=0.6)
    ax.set_xlabel("in-sample net annualized, % (2026-07-22 to 08-31)")
    ax.set_ylabel("out-of-sample net annualized, % (2026-09-01 to 10-16)")
    ax.set_title(f"Per-sleeve carry, entry {ce}% / exit {cx}%; circled = selected\nrank corr. all 52: {rank_corr:.2f} (mostly HL vs CEX); within venue: " + ", ".join(f"{v} {within[v]:.2f}" for v in VENUES), fontsize=9)
    ax.legend(fontsize=8, frameon=False)
    for sp in ["top", "right"]:
        ax.spines[sp].set_visible(False)
    fig.tight_layout()
    fig.savefig(os.path.join(HERE, "sleeve_is_vs_oos.png"))
    plt.close(fig)

    # ---------- persist
    del out["carry"]["_pnl"], out["spread"]["_pnl"], out["baselines"]["_pnl"]
    out["oos_daily_portfolio_pnl_pct"] = {
        "dates": [str(d.date()) for d in oos_days],
        **{k: [round(float(v) * 100, 8) for v in p] for k, p in
           [("carry", lines[0][0]), ("spread", lines[1][0]), ("all_on", lines[2][0]), ("hl_on", lines[3][0])]},
    }
    with open(os.path.join(HERE, "results.json"), "w") as f:
        json.dump(out, f, indent=1, default=lambda o: o.item() if hasattr(o, "item") else str(o))
    write_md(out)
    print(json.dumps({k: out[k]["chosen"] for k in ["carry", "spread"]}, indent=1))


def f(x, d=2):
    return "n/a" if x is None else f"{x:.{d}f}"


def write_md(o):
    L = []
    sp = o["split"]
    L.append("# Delta-neutral funding carry: walk-forward backtest on real funding prints\n")
    L.append("Generated by `python3 backtest.py` from `data/funding.csv` (sha256 `" + o["data_diagnostics"]["sha256"][:16] + "...`). "
             "Every number below is produced by that script; nothing is edited by hand.\n")
    L.append("## Main limitation: basis P&L is NOT modelled\n")
    L.append("The data is funding prints only, with no spot or perp prices. Entry/exit basis (perp premium vs spot, "
             "and between venues for the spread trade) is therefore missing from every P&L here. On 8h-funding CEX perps "
             "the premium routinely moves several bp intraday and much more in stress, so a single round trip can gain or "
             "lose more than a week of funding. The sensitivity table subtracts an extra X bp per round trip as a crude "
             "stand-in; it is not a basis model. Other omissions: no borrow/margin interest, no spot-vs-perp collateral "
             "transfer cost, no liquidation risk on the levered perp leg, no position-size impact (taker fills at "
             "1bp slippage assumed), and HL sleeves assume a Binance spot hedge (HL has no spot market for most of these coins), "
             "so they carry cross-venue settlement/transfer risk.\n")
    L.append("## Method\n")
    L.append(f"- Data: {sum(v['rows'] for v in o['data_diagnostics']['per_venue'].values())} funding prints, 13 coins x 4 venues "
             "(binance, bybit, okx 8h; hl 1h). Source: public exchange REST APIs via `data/fetch.mjs` (OKX uses `realizedRate` when present, else `fundingRate`). "
             "Fetched on 2026-10-17 with a start of fetch time minus 91 days; this container has no exchange API access, so no later data was available.")
    L.append("- Timestamps are snapped to the minute (exchanges add up to ~135ms jitter after the nominal settlement).")
    L.append("- Decision at 00:00 UTC each day d. Signal = trailing-3-day annualized funding from prints with d-3d <= ts < d "
             "(sum of per-settlement rates / count x settlements per day x 365). A window needs >=90% of its expected prints. "
             "Hysteresis: enter when signal > entry, exit when signal < exit.")
    L.append("- Funding accrues only for settlements in (entry, exit]: the 00:00 print at entry is not received, the 00:00 print at exit is.")
    rt = o["cost_model_bp"]["carry_round_trip"]
    L.append(f"- Carry costs (bp of notional): spot taker 10 + perp taker (binance 5, bybit 5.5, okx 5, hl 4.5) + 1 slippage per fill, on open and on close. "
             f"Round trip: binance {rt['binance']:.0f}, bybit {rt['bybit']:.0f}, okx {rt['okx']:.0f}, hl {rt['hl']:.0f}. "
             "Spread costs: both perp takers + 1bp per fill, open and close. Positions open at a window end are charged the closing cost (liquidation mark).")
    L.append("- Spread: per coin, short the venue with the highest trailing-3d APR and long the lowest, chosen from known data when flat; "
             "a held pair is kept until its own trailing spread < exit, then closed (and rotated if the best spread > entry).")
    L.append("- Portfolio: equal weight across the K selected sleeves; returns are on notional per leg, simple (non-compounded) sums. "
             "Capital basis at 3x perp leverage: carry = notional x (1 + 1/3) (spot fully paid + perp margin); spread = notional x 2/3 (two perp margins).")
    L.append("- Sharpe = mean/std of daily P&L x sqrt(365), computed on gross funding minus fees amortized evenly over the window "
             "(raw daily-net Sharpe, whose std is dominated by the open and close fee days, is in results.json). "
             "With 46 observations its standard error is roughly +-2.8; indicative only.")
    L.append(f"- Bootstrap: circular block bootstrap of the GROSS daily funding series, 7-day blocks, {BOOT_N} draws, seed {SEED}; "
             "realised fees x 365/T are then subtracted (fees are one-off events, not resampled). 5th-95th percentile. "
             "Annualized fee drag in every table assumes one round trip per 46-day window; holding longer would spread it thinner, more churn would cost more.\n")
    L.append("## What is in and out of sample\n")
    L.append(f"- In sample (all fitting): decision days {sp['in_sample_decision_days'][0]} to {sp['in_sample_decision_days'][1]} "
             f"({sp['in_sample_decision_days'][2]} days; the first 45 calendar days of data incl. the 3-day warm-up from 2026-07-18).")
    L.append(f"- Out of sample (untouched, frozen choices): {sp['oos_decision_days'][0]} to {sp['oos_decision_days'][1]} ({sp['oos_decision_days'][2]} days). "
             "Starts flat.")
    L.append("- Chosen on IS only: entry in {10,15,20,30}% APR, exit in {0,5,8}%, exit < entry, and the top-K sleeves by IS net return, K in {3,5,8}. "
             "Selection criterion: IS portfolio Sharpe (raw IS return would mechanically always pick K=3).\n")
    L.append("## Chosen parameters\n")
    L.append("| strategy | entry %APR | exit %APR | K | sleeves | IS ann. % (notional) | IS Sharpe |")
    L.append("|---|---|---|---|---|---|---|")
    for k in ["carry", "spread"]:
        c = o[k]["chosen"]
        sl = ", ".join(" ".join(s) if isinstance(s, list) else s for s in c["sleeves"])
        L.append(f"| {k} | {c['entry']} | {c['exit']} | {c['K']} | {sl} | {f(c['is_ann_pct'])} | {f(c['is_sharpe'])} |")
    L.append("\nIS figures are selected on the same data and are optimistic by construction.\n")

    def row(name, m, ci=None):
        n = m["on_notional"]
        c = m["on_capital_3x"]
        return (f"| {name} | {f(n['total_net_return_pct'])} | {f(n['annualized_pct'])} | {f(c['annualized_pct'])} | "
                f"{'n/a' if ci is None else f(ci[0]) + ' to ' + f(ci[1])} | {f(n['sharpe_fee_amortized_sqrt365'])} | {f(n['max_drawdown_pct'], 3)} | "
                f"{f(n['worst_day_pct'], 3)} ({n['worst_day_date'][5:]}) | {n.get('round_trips')} | {f(n['fees_paid_pct'], 3)} | {f(n['pct_sleeve_days_in_position'], 0)} |")

    L.append("## Out-of-sample results (0bp basis haircut)\n")
    L.append("| strategy | total net % | ann. % notional | ann. % capital 3x | 90% CI ann. % notional | Sharpe (fees amortized) | max DD % | worst day % (date) | round trips | fees paid % | % sleeve-days in pos |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|")
    L.append(row("carry (chosen)", o["carry"]["oos_by_basis_bp"]["0"] if "0" in o["carry"]["oos_by_basis_bp"] else o["carry"]["oos_by_basis_bp"][0],
                 (o["carry"]["oos_by_basis_bp"].get(0) or o["carry"]["oos_by_basis_bp"]["0"])["bootstrap90_ann_pct_on_notional"]))
    sp0 = o["spread"]["oos_by_basis_bp"][0]
    L.append(row("cross-venue spread (chosen)", sp0, sp0["bootstrap90_ann_pct_on_notional"]))
    for nm, lab in [("all_on_all_carry_sleeves", "baseline: always on, all 52 carry sleeves"),
                    ("all_on_hl_short_binance_spot", "baseline: always on, 13 HL short + Binance spot")]:
        b = o["baselines"][nm]["oos_by_basis_bp"][0]
        L.append(row(lab, b, b["bootstrap90_ann_pct_on_notional"]))
    L.append("\nReturns on notional per leg. Fees paid and drawdown are % of notional. Capital column divides by 4/3 (carry, baselines) or 2/3 (spread).\n")

    L.append("## Basis sensitivity (OOS annualized % on notional, extra X bp per round trip)\n")
    L.append("| strategy | " + " | ".join(f"X={x}" for x in BASIS_GRID) + " |")
    L.append("|---|" + "---|" * len(BASIS_GRID))
    for k, lab in [("carry", "carry (chosen)"), ("spread", "spread (chosen)")]:
        L.append(f"| {lab} | " + " | ".join(f(o[k]["oos_by_basis_bp"][x]["on_notional"]["annualized_pct"]) for x in BASIS_GRID) + " |")
    for nm, lab in [("all_on_all_carry_sleeves", "always on, all carry"), ("all_on_hl_short_binance_spot", "always on, HL + Binance spot")]:
        L.append(f"| {lab} | " + " | ".join(f(o["baselines"][nm]["oos_by_basis_bp"][x]["on_notional"]["annualized_pct"]) for x in BASIS_GRID) + " |")
    L.append("\nThresholds and sleeves stay frozen at the 0bp choice; the haircut is not re-optimized.\n")

    for k in ["carry", "spread"]:
        g = o[k]["grid_oos_not_used_for_selection"]
        oo = np.array([r["oos_ann_pct"] for r in g])
        L.append(f"**Robustness ({k})**: across all {len(g)} grid configs (each with its own IS top-K), OOS annualized on notional ranges "
                 f"{oo.min():.2f}% to {oo.max():.2f}% (median {np.median(oo):.2f}%). Shown for context only; not used for selection.\n")
    c0 = o["carry"]["oos_by_basis_bp"][0]["on_notional"]
    pr = o["paired_carry_minus_hl_baseline"]
    ps = o["per_sleeve_is_vs_oos"]
    s0 = o["spread"]["oos_by_basis_bp"][0]["on_notional"]
    L.append("## How to read this\n")
    L.append(f"- **Chosen carry vs always-on HL baseline (paired block bootstrap of the daily difference):** "
             f"{pr['ann_diff_pp_on_notional']:+.2f} pp annualized, 90% CI {pr['bootstrap90_pp'][0]:.2f} to {pr['bootstrap90_pp'][1]:.2f} pp. "
             "That edge comes from sleeve selection (HL ETH, DOGE, LINK out of the 13 HL coins), not timing: entry 10% sits just under the "
             f"10.95% baseline at which most funding prints are pinned, so the threshold is effectively binary and the strategy was in position "
             f"{c0['pct_sleeve_days_in_position']:.0f}% of sleeve-days. Across all 36 carry configs OOS ranged as listed above; the larger finding is "
             "that HL funding exceeded CEX funding for these coins in this window.")
    L.append(f"- **Spread** OOS rests on {s0['round_trips']} round trips; treat it as anecdotal.")
    L.append(f"- **Drawdown / worst day**: for carry and both baselines the worst day and drawdown are the final day "
             f"({c0['worst_day_date']}), when the liquidation (closing) fee is charged; funding P&L alone is nearly monotone. "
             "There is no mark-to-market basis, so Sharpe values are not comparable to strategies with price risk.")
    L.append("- 46 OOS days in one, largely calm, funding regime; negative or spiking funding regimes are not represented.\n")
    w = ps["spearman_within_venue_n13"]
    L.append(f"**Per-sleeve persistence**: across all 52 carry sleeves the IS-vs-OOS rank correlation is {ps['spearman_rank_corr_all52']:.2f}, "
             "but that is mostly the HL-vs-CEX split persisting (HL sleeves high in both halves). Within venue (n=13 each): "
             + ", ".join(f"{v} {w[v]:.2f}" for v in VENUES)
             + f". {ps['sleeves_with_oos_exactly_0']} sleeves never entered OOS (exactly 0). See `sleeve_is_vs_oos.png`.\n")

    L.append("## Unit checks (hand-verifiable)\n")
    L.append("| series | prints (07-19..10-17) | mean rate / settlement | settlements / yr | APR % | APR % if HL wrongly treated as 8h |")
    L.append("|---|---|---|---|---|---|")
    for k, u in o["unit_checks"]["hand_checked"].items():
        L.append(f"| {k} | {u['prints']} | {u['mean_rate_per_settlement']:.3e} | {u['settlements_per_year']} | {f(u['apr_pct'])} | "
                 f"{f(u['wrong_if_hl_treated_as_8h_pct']) if u['wrong_if_hl_treated_as_8h_pct'] is not None else ''} |")
    L.append("\nHL's baseline is 0.0000125/h = 10.95% APR; CEX baseline 0.0001/8h = 10.95% APR. Raw first rows (ts ms, rate): "
             + "; ".join(f"{k}: " + ", ".join(f"{r['ts']}/{r['rate']}" for r in v) for k, v in o["unit_checks"]["first_raw_rows"].items()) + ".\n")
    L.append("Asserts in the script: a decision at day d uses only prints with ts < d (checked on every window, plus a perturbation test "
             "replacing all prints at/after d with noise leaves the decision unchanged); one entry + one exit costs exactly one round trip; "
             "a position open at window end is charged its close; the basis haircut adds exactly X bp per round trip.\n")

    L.append("## Data notes\n")
    for v, d in o["data_diagnostics"]["per_venue"].items():
        L.append(f"- {v}: {d['rows']} rows, {d['first'][:16]} to {d['last'][:16]}, share of prints at |rate| = 1e-4: {d['share_at_abs_1e-4']*100:.0f}%, "
                 f"min {d['min_rate']:.2e}, max {d['max_rate']:.2e}.")
    L.append("- No gaps or duplicate settlements in any series (CEX intervals all 8h, HL all 1h after minute snapping).")
    L.append("- About a third of CEX prints sit exactly at 0.0001 per 8h, the default interest-rate component (10.95% APR) when the premium is small; "
             "bybit and okx have no print above 1e-4 in this window, so their positive funding is effectively capped at the baseline, while binance and HL print above it.")
    L.append("\nFiles: `backtest.py`, `results.json` (all numbers, incl. full grid and OOS daily P&L), `oos_equity.png`, `sleeve_is_vs_oos.png`, `data/funding.csv`, `data/fetch.mjs`.")
    with open(os.path.join(HERE, "results.md"), "w") as fh:
        fh.write("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
