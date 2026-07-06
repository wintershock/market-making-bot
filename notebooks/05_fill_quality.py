"""
05_fill_quality.py
===================
Section 7.1: Base vs dOBI-only vs Combined の fill quality 对比
  - bad fill % (adverse selection)
  - adverse selection at 50/100/200ms markout
  - realized PnL / fill
  - inventory stats

Section 10: Per-day PnL/fills breakdown table
"""
from __future__ import annotations
import json, sys
from pathlib import Path
import numpy as np
import polars as pl

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).parent.parent))
from src.data.loader import load_day

DATA_ROOT = Path("take-home-project/take-home-project/data")
DATES     = ["2026-03-19", "2026-03-20", "2026-03-21"]

# fills dirs and their realized_pnl / total_pnl (from previous backtest runs)
CONFIGS = {
    "Base":     {"dir": Path("outputs/improved"),     "realized": [1.25, 13.42, 17.86],  "total": [0.30,  10.75, 15.0]},
    "dOBI":     {"dir": Path("outputs/dobi_only"),    "realized": [14.87, 22.25, 24.17], "total": [14.17, 19.08, 30.72]},
    "Combined": {"dir": Path("outputs/timing_guard"), "realized": [11.80, 26.29, 23.74], "total": [11.0,  23.0,  28.52]},
    "qty_drop": {"dir": Path("outputs/qty_drop_only"),"realized": [0.80,  21.20, 25.86], "total": [-0.06, 17.93, 28.74]},
}

def load_fills(fills_dir: Path, date: str) -> list[dict]:
    path = fills_dir / f"fills_{date}.json"
    return json.load(open(path)) if path.exists() else []

def adverse_selection(ob: pl.DataFrame, fills: list[dict]) -> dict:
    """Compute adverse selection metrics for a list of fills against OB data."""
    if not fills:
        return {}
    ob_s = ob.sort("datetime").with_columns(
        ((pl.col("bid_price_1") + pl.col("ask_price_1")) / 2).alias("mid")
    )
    ts_arr  = ob_s["datetime"].to_numpy()
    mid_arr = ob_s["mid"].to_numpy()

    adv = {50: [], 100: [], 200: []}
    for fill in fills:
        ts   = int(fill["ts"])
        side = fill["side"]
        idx  = np.searchsorted(ts_arr, ts, side="left")
        mid0 = float(mid_arr[max(0, idx - 1)])
        if mid0 <= 0:
            continue
        for w_ms, w_ns in [(50, 50_000_000), (100, 100_000_000), (200, 200_000_000)]:
            mask  = (ts_arr >= ts + 1_000_000) & (ts_arr <= ts + w_ns)
            posts = mid_arr[mask]
            if len(posts) == 0:
                continue
            ret = (posts.mean() - mid0) / mid0
            # adverse for bid = price falls; adverse for ask = price rises
            adv_ret = -ret if side == "bid" else ret
            adv[w_ms].append(adv_ret)

    result = {}
    for w in [50, 100, 200]:
        a = np.array(adv[w])
        if len(a) == 0:
            result[w] = (float("nan"), float("nan"))
        else:
            result[w] = (float(a.mean() * 1e4), float((a > 0).mean() * 100))
    return result

# ── Compute per-config per-day metrics ──────────────────────────────────────
rows = []  # (config, date, n_fills, realized_pnl, total_pnl, adv_50, adv_100, adv_200, bad_pct)

for name, cfg in CONFIGS.items():
    for i, date in enumerate(DATES):
        fills = load_fills(cfg["dir"], date)
        n     = len(fills)
        if n == 0:
            continue
        data  = load_day(DATA_ROOT, date)
        adv   = adverse_selection(data["orderbook"], fills)
        realized = cfg["realized"][i]
        rows.append({
            "config": name, "date": date, "n_fills": n,
            "realized": realized,
            "pnl_per_fill": realized / n * 1000,  # in milli-USD
            "adv_50":  adv.get(50,  (float("nan"), float("nan")))[0],
            "adv_100": adv.get(100, (float("nan"), float("nan")))[0],
            "adv_200": adv.get(200, (float("nan"), float("nan")))[0],
            "bad_pct": adv.get(200, (float("nan"), float("nan")))[1],
        })

# ── Section 7.1: Fill quality comparison ─────────────────────────────────────
print("# Section 7.1: Fill Quality 对比（Base vs dOBI-only vs Combined）")
print()
print("逆向选择 = 成交后 mid 向对我们不利方向移动的幅度（正 = 坏）")
print()

# Aggregate over 3 days
agg = {}
for name in CONFIGS:
    sub = [r for r in rows if r["config"] == name]
    if not sub:
        continue
    tot_fills    = sum(r["n_fills"]    for r in sub)
    tot_realized = sum(r["realized"]   for r in sub)
    agg[name] = {
        "fills":       tot_fills,
        "realized":    tot_realized,
        "pnl_per_fill": tot_realized / tot_fills * 1000 if tot_fills else 0,
        "adv_50":  np.nanmean([r["adv_50"]  for r in sub]),
        "adv_100": np.nanmean([r["adv_100"] for r in sub]),
        "adv_200": np.nanmean([r["adv_200"] for r in sub]),
        "bad_pct": np.nanmean([r["bad_pct"] for r in sub]),
    }

print("## 3 日汇总")
print()
print("| 配置 | fills | realized_pnl | PnL/fill (m$) | 坏成交% | adv-50ms (bps) | adv-100ms | adv-200ms |")
print("|------|------:|:------------:|:-------------:|:-------:|:--------------:|:---------:|:---------:|")
for name, a in agg.items():
    print(f"| {name} | {a['fills']:,} | {a['realized']:+.2f} | {a['pnl_per_fill']:+.3f}"
          f" | {a['bad_pct']:.1f}% | {a['adv_50']:+.4f} | {a['adv_100']:+.4f} | {a['adv_200']:+.4f} |")

print()
print("## 逐日明细")
print()
print("| 配置 | 日期 | fills | realized | PnL/fill (m$) | bad% | adv-200ms |")
print("|------|------|------:|:--------:|:-------------:|:----:|:---------:|")
for r in sorted(rows, key=lambda x: (x["config"], x["date"])):
    print(f"| {r['config']} | {r['date']} | {r['n_fills']:,}"
          f" | {r['realized']:+.2f} | {r['pnl_per_fill']:+.3f}"
          f" | {r['bad_pct']:.1f}% | {r['adv_200']:+.4f} |")

# ── Section 10: Per-day PnL table ─────────────────────────────────────────────
print()
print("---")
print("# Section 10: 按日拆分结果（total_pnl）")
print()
print("| 日期 | Base | dOBI-only | qty-drop only | Combined |")
print("|------|-----:|----------:|--------------:|---------:|")
for i, date in enumerate(DATES):
    b   = CONFIGS["Base"]["total"][i]
    d   = CONFIGS["dOBI"]["total"][i]
    q   = CONFIGS["qty_drop"]["total"][i]
    c   = CONFIGS["Combined"]["total"][i]
    print(f"| {date} | {b:+.2f} | {d:+.2f} | {q:+.2f} | {c:+.2f} |")
# Totals
print(f"| **合计** | **{sum(CONFIGS['Base']['total']):+.1f}** "
      f"| **{sum(CONFIGS['dOBI']['total']):+.1f}** "
      f"| **{sum(CONFIGS['qty_drop']['total']):+.1f}** "
      f"| **{sum(CONFIGS['Combined']['total']):+.1f}** |")

print()
print("| 日期 | Base fills | dOBI fills | qty-drop fills | Combined fills |")
print("|------|:----------:|:----------:|:--------------:|:--------------:|")
fills_by = {name: {r["date"]: r["n_fills"] for r in rows if r["config"] == name}
            for name in CONFIGS}
for date in DATES:
    print(f"| {date} "
          f"| {fills_by['Base'].get(date, 0):,} "
          f"| {fills_by['dOBI'].get(date, 0):,} "
          f"| {fills_by['qty_drop'].get(date, 0):,} "
          f"| {fills_by['Combined'].get(date, 0):,} |")
tot_fills = {n: sum(fills_by[n].values()) for n in CONFIGS}
print(f"| **合计** "
      f"| **{tot_fills['Base']:,}** "
      f"| **{tot_fills['dOBI']:,}** "
      f"| **{tot_fills['qty_drop']:,}** "
      f"| **{tot_fills['Combined']:,}** |")
