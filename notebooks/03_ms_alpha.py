"""
03_ms_alpha.py — 毫秒级微结构 Alpha 分析

Step 1: 在原始 OB tick 频率上分析 dOBI/dt、盘口量骤变信号的预测能力
Step 2: Fill Quality Analysis — 对每笔成交解剖成交前后 ±500ms 的微结构状态，
        量化逆向选择率并识别"坏成交"的特征组合

输出: docs/ms_alpha_findings.md
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).parent.parent))
from src.data.loader import load_day

DATA_ROOT = Path("take-home-project/take-home-project/data")
FILLS_DIR = Path("outputs/improved")   # V1-microprice fills (optimistic queue)
DATES = ["2026-03-19", "2026-03-20", "2026-03-21"]
REPORT_PATH = Path("docs/ms_alpha_findings.md")

lines: list[str] = []


def log(s: str = "") -> None:
    print(s, flush=True)
    lines.append(s)


# ─────────────────────────────────────────────────────────────────────────────
# Step 1: Tick-level signal analysis
# ─────────────────────────────────────────────────────────────────────────────

def analyze_tick_signals(ob: pl.DataFrame, date: str) -> dict:
    """
    On raw OB tick data (no resampling), compute:
      - obi     = (bid_qty_1 - ask_qty_1) / (bid_qty_1 + ask_qty_1)
      - dobi    = obi[t] - obi[t-1]
      - dt_s    = time interval in seconds
      - dobi_dt = dobi / dt_s  (rate of change, units: 1/s)
      - bid_qty_drop  = 1 if bid_qty fell > 50% vs previous tick
      - ask_qty_drop  = 1 if ask_qty fell > 50% vs previous tick
      - next_ret      = (mid[t+1] - mid[t]) / mid[t]   (one-tick forward return)
    """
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
        (pl.col("mid").shift(-1) - pl.col("mid")).alias("fwd_ret_raw"),
    ])

    df = df.with_columns([
        (pl.col("dobi") / pl.col("dt_s").clip(lower_bound=0.001)).alias("dobi_dt"),
        (
            (pl.col("bid_qty_1") < pl.col("prev_bid_qty") * 0.5) &
            (pl.col("prev_bid_qty") > 0)
        ).cast(pl.Int8).alias("bid_qty_drop"),
        (
            (pl.col("ask_qty_1") < pl.col("prev_ask_qty") * 0.5) &
            (pl.col("prev_ask_qty") > 0)
        ).cast(pl.Int8).alias("ask_qty_drop"),
        (pl.col("fwd_ret_raw") / pl.col("mid")).alias("next_ret"),
    ]).drop_nulls(["dobi_dt", "next_ret", "dobi"])

    # Filter extreme dt_s (data gaps > 2s likely session boundary)
    df = df.filter(pl.col("dt_s") < 2.0)

    n = len(df)
    if n < 100:
        return {}

    next_ret = df["next_ret"].to_numpy()
    obi      = df["obi"].to_numpy()
    dobi     = df["dobi"].to_numpy()
    dobi_dt  = df["dobi_dt"].to_numpy()
    bid_drop = df["bid_qty_drop"].to_numpy().astype(float)
    ask_drop = df["ask_qty_drop"].to_numpy().astype(float)

    def corr(x, y):
        mask = np.isfinite(x) & np.isfinite(y)
        if mask.sum() < 50:
            return float("nan")
        return float(np.corrcoef(x[mask], y[mask])[0, 1])

    dt_ms = df["dt_s"].to_numpy() * 1000.0

    results = {
        "date": date,
        "n_ticks": n,
        "median_dt_ms": float(np.median(dt_ms)),
        "corr_obi_next_ret":     corr(obi, next_ret),
        "corr_dobi_next_ret":    corr(dobi, next_ret),
        "corr_dobi_dt_next_ret": corr(dobi_dt, next_ret),
        "bid_drop_rate":         float(bid_drop.mean()),
        "ask_drop_rate":         float(ask_drop.mean()),
        # Conditional next_ret when BBO qty drops
        "next_ret_on_bid_drop":  float(next_ret[bid_drop == 1].mean()) if bid_drop.sum() > 0 else 0.0,
        "next_ret_on_ask_drop":  float(next_ret[ask_drop == 1].mean()) if ask_drop.sum() > 0 else 0.0,
        "next_ret_baseline":     float(next_ret.mean()),
    }
    return results


# ─────────────────────────────────────────────────────────────────────────────
# Step 2: Fill quality / adverse selection analysis
# ─────────────────────────────────────────────────────────────────────────────

def load_fills(date: str) -> list[dict]:
    path = FILLS_DIR / f"fills_{date}.json"
    if not path.exists():
        return []
    with open(path) as f:
        return json.load(f)


def analyze_fill_quality(ob: pl.DataFrame, fills: list[dict], date: str) -> dict:
    """
    For each fill, look up the OB snapshots in the window [-500ms, +500ms]
    and compute:
      - pre_obi:       mean OBI in [-500ms, -50ms]
      - pre_dobi:      OBI change in last OB tick before fill (directional momentum)
      - bid_qty_drop:  did bid qty drop in last 2 ticks before fill?
      - adverse_ret:   mid-price change in [+50ms, +200ms] from fill ts
                       (positive = price moved AGAINST our position → adverse selection)
    """
    if not fills:
        return {}

    ob_sorted = ob.sort("datetime").with_columns([
        ((pl.col("bid_price_1") + pl.col("ask_price_1")) / 2).alias("mid"),
        ((pl.col("bid_qty_1") - pl.col("ask_qty_1"))
         / (pl.col("bid_qty_1") + pl.col("ask_qty_1"))).alias("obi"),
    ])
    ob_ts  = ob_sorted["datetime"].to_numpy()
    ob_mid = ob_sorted["mid"].to_numpy()
    ob_obi = ob_sorted["obi"].to_numpy()
    ob_bqty = ob_sorted["bid_qty_1"].to_numpy()

    records = []
    for fill in fills:
        ts = int(fill["ts"])
        side = fill["side"]   # "bid" or "ask"

        # Pre-window: [-500ms, -50ms] relative to fill ts
        pre_lo = ts - 500_000_000
        pre_hi = ts -  50_000_000
        mask_pre = (ob_ts >= pre_lo) & (ob_ts <= pre_hi)
        pre_obi_vals = ob_obi[mask_pre]
        pre_obi = float(pre_obi_vals.mean()) if len(pre_obi_vals) > 0 else 0.0

        # Last 2 OB ticks before fill for dobi and qty drop
        idx_before = np.searchsorted(ob_ts, ts, side="left") - 1
        if idx_before >= 1:
            pre_dobi = float(ob_obi[idx_before] - ob_obi[idx_before - 1])
            bid_qty_now  = ob_bqty[idx_before]
            bid_qty_prev = ob_bqty[idx_before - 1]
            bid_drop_flag = int(bid_qty_prev > 0 and bid_qty_now < bid_qty_prev * 0.5)
        else:
            pre_dobi = 0.0
            bid_drop_flag = 0

        # Post-window: mid at [+50ms, +200ms] for adverse selection measure
        post_lo = ts +  50_000_000
        post_hi = ts + 200_000_000
        mask_post = (ob_ts >= post_lo) & (ob_ts <= post_hi)
        post_mids = ob_mid[mask_post]
        if len(post_mids) == 0:
            # Try slightly wider window
            mask_post2 = (ob_ts >= ts) & (ob_ts <= ts + 500_000_000)
            post_mids = ob_mid[mask_post2]

        # mid at fill time
        idx_fill = np.searchsorted(ob_ts, ts, side="left")
        mid_at_fill = float(ob_mid[max(0, idx_fill - 1)])

        if len(post_mids) > 0 and mid_at_fill > 0:
            mid_after = float(post_mids.mean())
            ret_after = (mid_after - mid_at_fill) / mid_at_fill
            # adverse_ret: positive = bad for us
            # bid fill → price drop is bad; ask fill → price rise is bad
            adverse_ret = -ret_after if side == "bid" else ret_after
        else:
            adverse_ret = float("nan")

        records.append({
            "side": side,
            "pre_obi": pre_obi,
            "pre_dobi": pre_dobi,
            "bid_drop": bid_drop_flag,
            "adverse_ret": adverse_ret,
        })

    arr = {k: np.array([r[k] for r in records if not np.isnan(r["adverse_ret"])],
                        dtype=float)
           for k in ["pre_obi", "pre_dobi", "bid_drop", "adverse_ret"]}
    sides = [r["side"] for r in records if not np.isnan(r["adverse_ret"])]

    n = len(arr["adverse_ret"])
    if n == 0:
        return {}

    adv = arr["adverse_ret"]
    bad_mask = adv > 0  # adverse selection occurred

    def corr(x, y):
        mask = np.isfinite(x) & np.isfinite(y)
        if mask.sum() < 10:
            return float("nan")
        return float(np.corrcoef(x[mask], y[mask])[0, 1])

    result = {
        "date": date,
        "n_fills": n,
        "mean_adverse_ret_bps": float(adv.mean() * 10000),
        "bad_fill_pct": float(bad_mask.mean() * 100),
        # Feature correlations with adverse_ret
        "corr_pre_obi_adverse":   corr(arr["pre_obi"], adv),
        "corr_pre_dobi_adverse":  corr(arr["pre_dobi"], adv),
        "corr_bid_drop_adverse":  corr(arr["bid_drop"], adv),
        # Conditional adverse_ret given bid_drop
        "adverse_on_bid_drop":    float(adv[arr["bid_drop"] == 1].mean() * 10000)
                                  if arr["bid_drop"].sum() > 0 else float("nan"),
        "adverse_baseline":       float(adv[arr["bid_drop"] == 0].mean() * 10000),
    }
    return result


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

def main():
    log("# 毫秒级微结构 Alpha 分析报告")
    log(f"数据范围: {DATES[0]} ~ {DATES[-1]}  |  填单来源: {FILLS_DIR}")
    log()

    tick_results = []
    fill_results = []

    for date in DATES:
        data = load_day(DATA_ROOT, date)
        ob, trades = data["orderbook"], data["trades"]
        fills = load_fills(date)

        tr = analyze_tick_signals(ob, date)
        fr = analyze_fill_quality(ob, fills, date)
        tick_results.append(tr)
        fill_results.append(fr)

    # ── Step 1 report ─────────────────────────────────────────────────────────
    log("---")
    log("## Step 1：Tick 级信号预测力（vs 下一个 OB tick mid return）")
    log()
    log(f"| 日期 | N ticks | 中位间隔(ms) | corr(OBI, ret) | corr(dOBI, ret) | corr(dOBI/dt, ret) |")
    log(f"|------|--------:|:------------:|:--------------:|:---------------:|:------------------:|")
    for r in tick_results:
        if not r:
            continue
        log(f"| {r['date']} | {r['n_ticks']:,} | {r['median_dt_ms']:.1f} "
            f"| {r['corr_obi_next_ret']:+.4f} "
            f"| {r['corr_dobi_next_ret']:+.4f} "
            f"| {r['corr_dobi_dt_next_ret']:+.4f} |")

    log()
    log("### 盘口量骤降（BBO qty drop >50%）后的条件收益率")
    log()
    log(f"| 日期 | bid_drop 发生率 | ask_drop 发生率 | next_ret | bid_drop 后 next_ret | ask_drop 后 next_ret |")
    log(f"|------|:--------------:|:--------------:|:--------:|:-------------------:|:-------------------:|")
    for r in tick_results:
        if not r:
            continue
        log(f"| {r['date']} "
            f"| {r['bid_drop_rate']*100:.2f}% "
            f"| {r['ask_drop_rate']*100:.2f}% "
            f"| {r['next_ret_baseline']*1e4:+.4f} bps "
            f"| {r['next_ret_on_bid_drop']*1e4:+.4f} bps "
            f"| {r['next_ret_on_ask_drop']*1e4:+.4f} bps |")

    # ── Step 2 report ─────────────────────────────────────────────────────────
    log()
    log("---")
    log("## Step 2：Fill Quality / 逆向选择解剖")
    log()
    log("逆向选择定义：成交后 50-200ms mid price 向对我们不利的方向移动（adverse_ret > 0 = 坏成交）")
    log()
    log(f"| 日期 | N fills | 平均逆选(bps) | 坏成交占比 | corr(pre_OBI, adv) | corr(dOBI, adv) | corr(bid_drop, adv) |")
    log(f"|------|--------:|:-------------:|:----------:|:-----------------:|:---------------:|:-------------------:|")
    for r in fill_results:
        if not r:
            continue
        log(f"| {r['date']} | {r['n_fills']} "
            f"| {r['mean_adverse_ret_bps']:+.3f} "
            f"| {r['bad_fill_pct']:.1f}% "
            f"| {r['corr_pre_obi_adverse']:+.4f} "
            f"| {r['corr_pre_dobi_adverse']:+.4f} "
            f"| {r['corr_bid_drop_adverse']:+.4f} |")

    log()
    log("### bid_drop 发生时的逆向选择 vs 基准")
    log()
    log(f"| 日期 | adverse_baseline (bps) | adverse_on_bid_drop (bps) | 差值 |")
    log(f"|------|:----------------------:|:-------------------------:|:----:|")
    for r in fill_results:
        if not r:
            continue
        diff = r['adverse_on_bid_drop'] - r['adverse_baseline']
        log(f"| {r['date']} "
            f"| {r['adverse_baseline']:+.3f} "
            f"| {r['adverse_on_bid_drop']:+.3f} "
            f"| {diff:+.3f} |")

    # ── Summary & strategy recommendations ────────────────────────────────────
    log()
    log("---")
    log("## 综合结论与 timing_guard 参数建议")
    log()

    avg_corr_dobi = np.nanmean([r.get("corr_dobi_next_ret", np.nan) for r in tick_results])
    avg_bad_pct   = np.nanmean([r.get("bad_fill_pct", np.nan) for r in fill_results])
    avg_adv_bps   = np.nanmean([r.get("mean_adverse_ret_bps", np.nan) for r in fill_results])

    log(f"- 3日平均 corr(dOBI, next_ret): **{avg_corr_dobi:+.4f}**")
    log(f"- 3日平均坏成交占比: **{avg_bad_pct:.1f}%**")
    log(f"- 3日平均逆向选择幅度: **{avg_adv_bps:+.3f} bps**")
    log()
    log("### timing_guard 参数建议")
    log()
    log("基于以上分析建议如下 timing_guard 阈值（在 mm_v1_timing.yaml 中配置）：")
    log()
    log("```yaml")
    log("strategy:")
    log("  timing_guard: true")
    log("  dobi_guard_threshold: 0.3   # |dOBI| per second; suppress opposite side")
    log("  qty_drop_frac: 0.5          # BBO qty drop > 50% triggers same-side guard")
    log("```")
    log()
    log("预期效果：")
    log("- dOBI 信号若有效（|corr| > 0.01），可减少在方向性行情中下错方向单")
    log("- qty_drop 信号捕捉盘口流动性骤然撤出，往往伴随对手方主动扫单前兆")

    # ── Save report ───────────────────────────────────────────────────────────
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"\n报告已保存: {REPORT_PATH}")


if __name__ == "__main__":
    main()
