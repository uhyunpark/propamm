"""Charts for the market-making backtest. Reads out/ written by sweep.py."""
import csv, json, os, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
FIG = os.path.dirname(os.path.abspath(__file__))
S = json.load(open(f"{OUT}/sweep.json"))
INK, MUTED, GRID = "#1f2933", "#6b7280", "#e5e7eb"
C = ["#2563eb", "#059669", "#d97706", "#dc2626", "#7c3aed", "#0891b2"]
plt.rcParams.update({"font.size": 10, "axes.edgecolor": MUTED, "axes.labelcolor": INK,
                     "xtick.color": MUTED, "ytick.color": MUTED, "axes.grid": True,
                     "grid.color": GRID, "axes.spines.top": False, "axes.spines.right": False})

def rows(name):
    with open(f"{OUT}/{name}.csv") as f:
        return [{k: float(v) for k, v in r.items()} for r in csv.DictReader(f)]

# 1. PnL decomposition over time, chosen config at half-spread 2 bps (full window).
r = rows("full_h2")
t0 = r[0]["t_ns"]
x = [(q["t_ns"] - t0) / 60e9 for q in r]
fig, ax = plt.subplots(figsize=(9, 4.6))
series = [("total PnL", "pnl", INK, 2.2), ("spread capture, organic", "edge_organic", C[1], 1.3),
          ("spread capture, arbitrage", "edge_arb", C[3], 1.3), ("hedge fees", "hedge_fees", C[2], 1.3),
          ("pool MTM + hedge MTM", None, C[0], 1.3), ("gas", "gas", C[4], 1.3)]
for label, key, col, lw in series:
    if key is None:
        y = [q["pool_mtm"] + q["hedge_mtm"] for q in r]
    elif key in ("hedge_fees", "gas"):
        y = [-q[key] for q in r]
    else:
        y = [q[key] for q in r]
    ax.plot(x, y, color=col, lw=lw, label=label)
mid = (S["split_utc"]["mid"] * 1e9 - t0) / 60e9
ax.axvline(mid, color=MUTED, ls="--", lw=1)
ax.text(mid + 1, ax.get_ylim()[1] * 0.92, "in-sample | out-of-sample", color=MUTED, fontsize=9)
ax.set_xlabel("minutes since 2026-10-05 00:38:39 UTC")
ax.set_ylabel("cumulative USDC")
ax.set_title("SOL/USDC PropAMM backtest, half-spread 2 bps: PnL components", loc="left", color=INK)
ax.legend(frameon=False, fontsize=8, ncol=3, loc="lower left")
fig.tight_layout(); fig.savefig(f"{FIG}/pnl_components.png", dpi=150); plt.close(fig)

# 2. IS vs OOS PnL per half-spread (frozen IS choice) with every grid point OOS for context.
fig, ax = plt.subplots(figsize=(7, 4))
hs = S["grid"]["half-spread-bps"]
for i, h in enumerate(hs):
    c = S["chosen_by_spread"][str(h)] if str(h) in S["chosen_by_spread"] else S["chosen_by_spread"][h]
    pts = [q["oos_pnl"] for q in S["rows"] if q["half-spread-bps"] == h]
    ax.scatter([i + 0.18] * len(pts), pts, s=12, color=MUTED, alpha=0.6, zorder=2,
               label="OOS, every grid point" if i == 0 else None)
    ax.bar(i - 0.18, c["is_pnl"], width=0.3, color=C[0], label="in-sample (chosen)" if i == 0 else None)
    ax.bar(i + 0.18, c["oos_pnl"], width=0.3, color=C[1], label="out-of-sample (frozen)" if i == 0 else None)
ax.axhline(0, color=INK, lw=0.8)
ax.set_xticks(range(len(hs)), [f"±{h} bps" for h in hs])
ax.set_ylabel("USDC per ~58 min")
ax.set_title("PnL by half-spread: skew and hedge threshold chosen in-sample", loc="left", color=INK, fontsize=10)
ax.legend(frameon=False, fontsize=8)
fig.tight_layout(); fig.savefig(f"{FIG}/is_vs_oos.png", dpi=150); plt.close(fig)

# 3. Arbitrage (adverse selection) loss vs publish latency, 200 and 400 ms slots.
fig, ax = plt.subplots(figsize=(7, 4))
for i, slot in enumerate((200, 400)):
    pts = sorted((q["latency_ms"], -(q["arb_edge_usd"]) ) for q in S["latency"] if q["slot_ms"] == slot)
    ax.plot([p[0] for p in pts], [p[1] for p in pts], marker="o", color=C[i], label=f"{slot} ms slots")
ax.set_xlabel("publish latency (ms): fair computed → price live on chain")
ax.set_ylabel("USDC lost to arbitrageurs at fill (2 h)")
ax.set_title("Cost of stale quotes vs update latency (half-spread 2 bps)", loc="left", color=INK, fontsize=10)
ax.legend(frameon=False)
fig.tight_layout(); fig.savefig(f"{FIG}/latency.png", dpi=150); plt.close(fig)
print("ok")
