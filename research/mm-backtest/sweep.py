"""Walk-forward parameter selection for the PropAMM market-making backtest.

Runs `propamm-bot backtest` on the recorded 2026-10-05 SOL feeds:
  - in-sample (IS): first half of the recording, every grid point
  - out-of-sample (OOS): second half, frozen IS choice per half-spread (grid OOS shown for rank only)
Also runs the full window for the chosen configs (CSV for charts), a latency / slot-time
sensitivity of the arbitrage (adverse selection) cost, and a hedge-fee sensitivity.

Usage: python3 sweep.py --data DIR [--bin PATH] [--out DIR]
Deterministic: no randomness anywhere in the backtest.
"""
import argparse, itertools, json, os, subprocess
from concurrent.futures import ThreadPoolExecutor

p = argparse.ArgumentParser()
p.add_argument("--data", required=True)
p.add_argument("--bin", default=os.path.join(os.path.dirname(__file__), "../../target/release/propamm-bot"))
p.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "out"))
a = p.parse_args()
os.makedirs(a.out, exist_ok=True)

START, END = 1791160719, 1791167629          # first scored second, last record (UTC)
MID = (START + END) // 2                      # 2026-10-05 01:36:14 UTC
GRID = {
    "half-spread-bps": [1, 2, 3, 4],
    "skew-max-bps": [0, 3, 6],
    "hedge-threshold-usd": [2000, 5000, 10000],
}

def run(name, args, frm=None, to=None, csv=False):
    cmd = [a.bin, "backtest", "--data", a.data, "--json", f"{a.out}/{name}.json"]
    if frm: cmd += ["--from", str(frm)]
    if to: cmd += ["--to", str(to)]
    if csv: cmd += ["--csv", f"{a.out}/{name}.csv"]
    for k, v in args.items():
        cmd += [f"--{k}", str(v)]
    md = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    open(f"{a.out}/{name}.md", "w").write(md)
    return json.load(open(f"{a.out}/{name}.json"))

def tag(cfg):
    return "_".join(f"{k.split('-')[0]}{v}" for k, v in cfg.items())

def score(s):
    return s["pnl"]

configs = [dict(zip(GRID, vals)) for vals in itertools.product(*GRID.values())]
with ThreadPoolExecutor(os.cpu_count()) as ex:
    is_res = list(ex.map(lambda c: run("is_" + tag(c), c, to=MID), configs))
    oos_res = list(ex.map(lambda c: run("oosgrid_" + tag(c), c, MID), configs))
rows = [{**c, "is_pnl": score(s), "is_maxdd": s["max_drawdown_usd"], "oos_pnl": score(o),
         "oos_maxdd": o["max_drawdown_usd"]} for c, s, o in zip(configs, is_res, oos_res)]

# The organic flow in this model does not react to our price (it is a fixed share of Binance
# taker flow), so a wider spread always "wins" in-sample. The spread is therefore NOT selected:
# for each half-spread, only skew and hedge threshold are chosen on IS, then frozen for OOS.
# The OOS run of every grid point is computed only to show where the IS choice ranks.
chosen_by_spread = {}
for h in GRID["half-spread-bps"]:
    cand = [r for r in rows if r["half-spread-bps"] == h]
    best = max(cand, key=lambda r: r["is_pnl"])
    rank = sorted(cand, key=lambda r: -r["oos_pnl"]).index(best) + 1
    chosen_by_spread[h] = {"cfg": {k: best[k] for k in GRID}, "is_pnl": best["is_pnl"],
                           "oos_pnl": best["oos_pnl"], "oos_rank": rank, "n": len(cand),
                           "oos_median_all": sorted(r["oos_pnl"] for r in cand)[len(cand) // 2]}
chosen = chosen_by_spread[2]["cfg"]
default = {"half-spread-bps": 2, "skew-max-bps": 3, "hedge-threshold-usd": 2000}
with ThreadPoolExecutor(os.cpu_count()) as ex:
    futs = {f"full_h{h}": ex.submit(run, f"full_h{h}", c["cfg"], None, None, True)
            for h, c in chosen_by_spread.items()}
    futs["full_default"] = ex.submit(run, "full_default", default, None, None, True)
    res = {k: f.result() for k, f in futs.items()}

# Adverse-selection sensitivity: arbitrage loss vs publish latency and slot time (default config, full window).
lat = []
jobs = [(slot, l) for slot in (200, 400) for l in (0, 150, 400, 800)]
with ThreadPoolExecutor(os.cpu_count()) as ex:
    outs = list(ex.map(lambda j: run(f"lat_s{j[0]}_l{j[1]}", {**chosen, "slot-ms": j[0], "publish-latency-ms": j[1]}), jobs))
for (slot, l), s in zip(jobs, outs):
    lat.append({"slot_ms": slot, "latency_ms": l, "arb_edge_usd": s["arb"]["edge_usd"],
                "arb_markout_60s_usd": s["arb"]["markout_usd"][2], "arb_volume_usd": s["arb"]["volume_usd"],
                "total_pnl": s["pnl"]})

# Cost sensitivity: hedge fee (VIP / maker hedging) for the chosen config, OOS.
fees = []
for fee in (5.0, 2.0, 0.0):
    s = run(f"oos_fee{fee}", {**chosen, "hedge-fee-bps": fee}, MID)
    fees.append({"hedge_fee_bps": fee, "oos_pnl": s["pnl"]})

json.dump({"split_utc": {"start": START, "mid": MID, "end": END}, "grid": GRID,
           "chosen_by_spread": chosen_by_spread, "default": default, "rows": rows,
           "latency": lat, "hedge_fee_oos": fees,
           "full": {k: {"pnl": v["pnl"], "edge_organic": v["edge_organic"], "edge_arb": v["edge_arb"],
                        "pool_mtm": v["pool_mtm"], "hedge_mtm": v["hedge_mtm"], "hedge_fees": v["hedge_fees"],
                        "gas": v["gas"], "max_drawdown_usd": v["max_drawdown_usd"]} for k, v in res.items()}},
          open(f"{a.out}/sweep.json", "w"), indent=1)
for h, c in chosen_by_spread.items():
    print(h, c)
