"""
04_timing_guard_diagnostics.py
===================================
Section 1: 四象限诊断 — 每个 OB tick 按 (dOBI guard, qty_drop guard) 触发状态
            分入 A/B/C/D 四类，计算各类的未来 50/100/200ms mid return
Section 2: Guard 运行统计 — bid/ask 触发次数、被抑制比例、重叠率
输出供 docs/11.timing_guard_diagnostics.md 使用
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import polars as pl

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).parent.parent))
from src.data.loader import load_day

DATA_ROOT   = Path("take-home-project/take-home-project/data")
DATES       = ["2026-03-19", "2026-03-20", "2026-03-21"]
DOBI_THR    = 0.3   # same as current mm_v1_dobi_only config
QTY_FRAC    = 0.5
WINDOWS_NS  = [50_000_000, 100_000_000, 200_000_000]   # 50 / 100 / 200 ms in ns

lines: list[str] = []


def log(s: str = "") -> None:
    print(s, flush=True)
    lines.append(s)


# ─────────────────────────────────────────────────────────────────────────────
# Core tick-level feature builder
# ─────────────────────────────────────────────────────────────────────────────

def build_tick_features(ob: pl.DataFrame) -> pl.DataFrame:
    """Return a DataFrame with per-tick dOBI, qty_drop flags, and mid price."""
    df = ob.sort("datetime").with_columns([
        ((pl.col("bid_price_1") + pl.col("ask_price_1")) / 2).alias("mid"),
        ((pl.col("bid_qty_1") - pl.col("ask_qty_1"))
         / (pl.col("bid_qty_1") + pl.col("ask_qty_1"))).alias("obi"),
    ])
    df = df.with_columns([
        (pl.col("obi") - pl.col("obi").shift(1)).alias("dobi"),
        ((pl.col("datetime") - pl.col("datetime").shift(1)) / 1e9).alias("dt_s"),
        pl.col("bid_qty_1").shift(1).alias("prev_bid_qty"),
        pl.col("ask_qty_1").shift(1).alias("prev_ask_qty"),
    ]).with_columns([
        (pl.col("dobi") / pl.col("dt_s").clip(lower_bound=0.001)).alias("dobi_dt"),
    ]).drop_nulls(["dobi_dt", "prev_bid_qty"])

    # Filter session-boundary gaps
    df = df.filter(pl.col("dt_s") < 2.0)

    # Guard signals (separate bid / ask)
    df = df.with_columns([
        # dOBI guard: bearish accel → suppress bid; bullish accel → suppress ask
        (pl.col("dobi_dt") < -DOBI_THR).cast(pl.Int8).alias("dobi_bid"),
        (pl.col("dobi_dt") >  DOBI_THR).cast(pl.Int8).alias("dobi_ask"),
        # qty_drop guard
        (
            (pl.col("prev_bid_qty") > 0) &
            (pl.col("bid_qty_1") < pl.col("prev_bid_qty") * (1 - QTY_FRAC))
        ).cast(pl.Int8).alias("qdrop_bid"),
        (
            (pl.col("prev_ask_qty") > 0) &
            (pl.col("ask_qty_1") < pl.col("prev_ask_qty") * (1 - QTY_FRAC))
        ).cast(pl.Int8).alias("qdrop_ask"),
    ])
    return df


def forward_mid_ret(ts_arr: np.ndarray, mid_arr: np.ndarray,
                    ts_i: int, window_ns: int) -> float:
    """Average mid return from ts_i to ts_i+window_ns."""
    lo = ts_i + 1_000_000   # skip <1ms (avoid same-tick artifacts)
    hi = ts_i + window_ns
    mask = (ts_arr >= lo) & (ts_arr <= hi)
    if mask.sum() == 0:
        return float("nan")
    idx_ref = np.searchsorted(ts_arr, ts_i, side="left")
    ref_mid = float(mid_arr[max(0, idx_ref - 1)])
    if ref_mid <= 0:
        return float("nan")
    return float(mid_arr[mask].mean() - ref_mid) / ref_mid


# ─────────────────────────────────────────────────────────────────────────────
# Section 1: Quadrant analysis
# ─────────────────────────────────────────────────────────────────────────────

def quadrant_stats(df: pl.DataFrame) -> dict:
    """
    Classify each tick into A/B/C/D by (dOBI_any, qdrop_any) guard trigger.
    Compute forward mid return distributions per quadrant.
    Returns aggregated statistics.
    """
    ts_arr  = df["datetime"].to_numpy()
    mid_arr = df["mid"].to_numpy()

    dobi_any  = np.maximum(df["dobi_bid"].to_numpy(), df["dobi_ask"].to_numpy())
    qdrop_any = np.maximum(df["qdrop_bid"].to_numpy(), df["qdrop_ask"].to_numpy())

    # C-quadrant: qdrop fires but dOBI does NOT (the "new" contribution of qty_drop)
    quad = np.where(dobi_any & qdrop_any,  "D",
           np.where(dobi_any & ~qdrop_any, "B",
           np.where(~dobi_any & qdrop_any, "C", "A")))

    n = len(ts_arr)
    stats = {}
    for label in ["A", "B", "C", "D"]:
        mask = quad == label
        idxs = np.where(mask)[0]
        cnt  = int(mask.sum())

        fwd = {w: [] for w in WINDOWS_NS}
        for i in idxs[::max(1, len(idxs)//2000)]:  # sample up to 2000 ticks for speed
            for w in WINDOWS_NS:
                r = forward_mid_ret(ts_arr, mid_arr, ts_arr[i], w)
                if np.isfinite(r):
                    fwd[w].append(r)

        stats[label] = {
            "n": cnt,
            "pct": 100.0 * cnt / n,
            "fwd": {w: (np.mean(v) * 1e4 if v else float("nan"))
                    for w, v in fwd.items()},
        }
    return stats


# ─────────────────────────────────────────────────────────────────────────────
# Section 2: Guard operation statistics
# ─────────────────────────────────────────────────────────────────────────────

def guard_stats(df: pl.DataFrame, n_baseline_fills: int, n_dobi_fills: int) -> dict:
    n = len(df)
    db  = df["dobi_bid"].to_numpy()
    da  = df["dobi_ask"].to_numpy()
    qb  = df["qdrop_bid"].to_numpy()
    qa  = df["qdrop_ask"].to_numpy()

    dobi_bid_n   = int(db.sum())
    dobi_ask_n   = int(da.sum())
    qdrop_bid_n  = int(qb.sum())
    qdrop_ask_n  = int(qa.sum())
    dual_bid     = int((db & qb).sum())
    dual_ask     = int((da & qa).sum())
    supp_bid     = int(np.maximum(db, qb).sum())   # combined suppression
    supp_ask     = int(np.maximum(da, qa).sum())
    dobi_only_bid = int((db & ~qb).sum())
    qdrop_only_bid = int((qb & ~db).sum())

    return {
        "n_ticks": n,
        "dobi_bid_n": dobi_bid_n,   "dobi_bid_pct":  100*dobi_bid_n/n,
        "dobi_ask_n": dobi_ask_n,   "dobi_ask_pct":  100*dobi_ask_n/n,
        "qdrop_bid_n": qdrop_bid_n, "qdrop_bid_pct": 100*qdrop_bid_n/n,
        "qdrop_ask_n": qdrop_ask_n, "qdrop_ask_pct": 100*qdrop_ask_n/n,
        "dual_bid_n": dual_bid,     "dual_bid_pct":  100*dual_bid/max(qdrop_bid_n,1),
        "dual_ask_n": dual_ask,     "dual_ask_pct":  100*dual_ask/max(qdrop_ask_n,1),
        "supp_bid_pct": 100*supp_bid/n,
        "supp_ask_pct": 100*supp_ask/n,
        "dobi_only_bid": dobi_only_bid,
        "qdrop_only_bid": qdrop_only_bid,
        "overlap_frac_bid": 100*dual_bid/max(qdrop_bid_n,1),
        "fills_baseline": n_baseline_fills,
        "fills_dobi": n_dobi_fills,
        "fills_reduction_pct": 100*(n_baseline_fills - n_dobi_fills)/max(n_baseline_fills,1),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

# fills for baseline (V1-microprice) and dOBI-only from outputs/
FILLS_BASELINE = {"2026-03-19": 3956, "2026-03-20": 3401, "2026-03-21": 1813}
FILLS_DOBI     = {"2026-03-19": 3445, "2026-03-20": 3004, "2026-03-21": 1672}

all_quad:  dict[str, dict] = {}
all_guard: dict[str, dict] = {}

for date in DATES:
    data = load_day(DATA_ROOT, date)
    df   = build_tick_features(data["orderbook"])
    all_quad[date]  = quadrant_stats(df)
    all_guard[date] = guard_stats(df,
                                  FILLS_BASELINE[date],
                                  FILLS_DOBI[date])

# ── Section 1 output ─────────────────────────────────────────────────────────
log("# Section 1: 四象限诊断")
log()
log("dOBI 阈值: %.2f /s  |  qty_drop 阈值: %.0f%%" % (DOBI_THR, QTY_FRAC*100))
log()
log("## 1.1 各象限 tick 数量与占比")
log()
log("| 日期 | A（正常） | B（dOBI独有） | C（qty_drop独有） | D（重叠） |")
log("|------|:--------:|:------------:|:----------------:|:--------:|")
for date in DATES:
    q = all_quad[date]
    log(f"| {date} "
        f"| {q['A']['n']:,} ({q['A']['pct']:.1f}%) "
        f"| {q['B']['n']:,} ({q['B']['pct']:.1f}%) "
        f"| {q['C']['n']:,} ({q['C']['pct']:.1f}%) "
        f"| {q['D']['n']:,} ({q['D']['pct']:.1f}%) |")

log()
log("## 1.2 各象限未来 50/100/200ms mid return（单位：bps）")
log()
W_LABELS = {50_000_000: "50ms", 100_000_000: "100ms", 200_000_000: "200ms"}
for date in DATES:
    q = all_quad[date]
    log(f"### {date}")
    log("| 象限 | 含义 | fwd 50ms | fwd 100ms | fwd 200ms |")
    log("|------|:----:|:--------:|:---------:|:---------:|")
    for label, desc in [("A","正常报价区"),("B","dOBI独有拦截"),
                        ("C","qty_drop新增拦截"),("D","两信号重叠")]:
        fwd = q[label]["fwd"]
        log(f"| {label} | {desc} "
            f"| {fwd[50_000_000]:+.4f} "
            f"| {fwd[100_000_000]:+.4f} "
            f"| {fwd[200_000_000]:+.4f} |")
    log()

log("## 1.3 C 象限解读（qty_drop 真正新增拦截的时刻）")
log()
for date in DATES:
    q   = all_quad[date]
    qC  = q["C"]
    qA  = q["A"]
    log(f"- **{date}**：C 类占全部 tick 的 **{qC['pct']:.2f}%**（{qC['n']:,} 个）；"
        f"  C 类 fwd-200ms = {qC['fwd'][200_000_000]:+.4f} bps"
        f"  vs 基准 A 类 = {qA['fwd'][200_000_000]:+.4f} bps")
log()

# ── Section 2 output ─────────────────────────────────────────────────────────
log("---")
log("# Section 2: Guard 运行统计")
log()
log("## 2.1 各信号触发频率（3 日合计 + 逐日）")
log()
log("| 日期 | ticks | dOBI-bid | dOBI-ask | qty_drop-bid | qty_drop-ask | 双重bid重叠% | bid 综合抑制% |")
log("|------|------:|:--------:|:--------:|:------------:|:------------:|:-----------:|:------------:|")
for date in DATES:
    g = all_guard[date]
    log(f"| {date} | {g['n_ticks']:,} "
        f"| {g['dobi_bid_n']:,} ({g['dobi_bid_pct']:.2f}%) "
        f"| {g['dobi_ask_n']:,} ({g['dobi_ask_pct']:.2f}%) "
        f"| {g['qdrop_bid_n']:,} ({g['qdrop_bid_pct']:.2f}%) "
        f"| {g['qdrop_ask_n']:,} ({g['qdrop_ask_pct']:.2f}%) "
        f"| {g['dual_bid_pct']:.1f}% "
        f"| {g['supp_bid_pct']:.2f}% |")
log()

log("## 2.2 信号重叠分析（qty_drop 的新增拦截有多少是 dOBI 未覆盖的）")
log()
log("| 日期 | qty_drop-bid触发 | 其中已被dOBI覆盖 | qty_drop独有（C类） | 独有占比 |")
log("|------|:--------------:|:--------------:|:-----------------:|:-------:|")
for date in DATES:
    g = all_guard[date]
    log(f"| {date} "
        f"| {g['qdrop_bid_n']:,} "
        f"| {g['dual_bid_n']:,} ({g['overlap_frac_bid']:.1f}%) "
        f"| {g['qdrop_only_bid']:,} "
        f"| {100*g['qdrop_only_bid']/max(g['qdrop_bid_n'],1):.1f}% |")
log()

log("## 2.3 fills 变化（基准 vs dOBI-only）")
log()
log("| 日期 | 基准 fills | dOBI-only fills | 减少 |")
log("|------|:---------:|:---------------:|:----:|")
for date in DATES:
    g = all_guard[date]
    log(f"| {date} "
        f"| {g['fills_baseline']:,} "
        f"| {g['fills_dobi']:,} "
        f"| -{g['fills_reduction_pct']:.1f}% |")
log()
log("**注：Timing Guard 只抑制新报价，不撤已有挂单；成交数减少来自更少的新单生成，而非主动撤单。**")

# Save raw output for report
RAW_OUTPUT = {"quad": all_quad, "guard": all_guard}
print("\n四象限 + Guard 统计分析完成。", flush=True)
