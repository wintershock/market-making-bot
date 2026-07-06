"""
02_alpha_exploration.py — 探索数据中潜在的统计套利/做市信号机会。

分析内容：
  1. 订单簿失衡 (OBI) 对未来收益率的预测能力
  2. Microprice vs Mid price 的领先滞后关系
  3. 收益率自相关性（动量 vs 均值回归）
  4. 价差 (spread) 分布与穿越频率
  5. 大单成交后的价格冲击与回归模式
  6. 资金费率与价格动量的关系 / 资金费率自身的均值回归特征
  7. 成交流不平衡 (Trade Flow Imbalance) 信号

输出：docs/alpha_opportunities.md
"""

from __future__ import annotations

import sys
from pathlib import Path
from datetime import datetime

import numpy as np
import polars as pl

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).parent.parent))
from src.data.loader import load_day

DATA_ROOT = Path("take-home-project/take-home-project/data")
DATES = ["2026-03-19", "2026-03-20", "2026-03-21"]
REPORT_PATH = Path("docs/alpha_opportunities.md")

lines: list[str] = []


def log(s: str = "") -> None:
    print(s, flush=True)
    lines.append(s)


# ── Helper: build resampled feature panel ────────────────────────────────────

def build_panel(ob: pl.DataFrame, trades: pl.DataFrame, fundings: pl.DataFrame,
                 resample_ns: int = 1_000_000_000) -> pl.DataFrame:
    """
    Resample orderbook to a fixed grid (default 1s) using last-observation-carried-forward,
    compute mid, microprice, OBI, spread; merge in trade flow imbalance per bucket
    and forward-filled funding rate.
    """
    ob = ob.with_columns([
        ((pl.col("bid_price_1") + pl.col("ask_price_1")) / 2).alias("mid"),
        ((pl.col("bid_price_1") * pl.col("ask_qty_1") + pl.col("ask_price_1") * pl.col("bid_qty_1"))
         / (pl.col("bid_qty_1") + pl.col("ask_qty_1"))).alias("microprice"),
        ((pl.col("ask_price_1") - pl.col("bid_price_1"))).alias("spread"),
        ((pl.col("bid_qty_1") - pl.col("ask_qty_1")) / (pl.col("bid_qty_1") + pl.col("ask_qty_1"))).alias("obi"),
    ])

    # Bucket into fixed time grid
    ob = ob.with_columns((pl.col("datetime") // resample_ns * resample_ns).alias("bucket"))
    panel = ob.group_by("bucket").agg([
        pl.col("mid").last(),
        pl.col("microprice").last(),
        pl.col("spread").mean().alias("spread_mean"),
        pl.col("obi").last(),
    ]).sort("bucket")

    # Trade flow imbalance per bucket: signed volume (buy volume - sell volume)
    trades = trades.with_columns([
        (pl.col("datetime") // resample_ns * resample_ns).alias("bucket"),
        pl.when(pl.col("is_maker_ask") == 1).then(pl.col("size")).otherwise(-pl.col("size")).alias("signed_size"),
    ])
    tfi = trades.group_by("bucket").agg([
        pl.col("signed_size").sum().alias("tfi"),
        pl.col("size").sum().alias("vol"),
        pl.len().alias("n_trades"),
    ])
    panel = panel.join(tfi, on="bucket", how="left").fill_null(0)

    # Funding: forward-fill last known rate onto grid
    fundings = fundings.with_columns((pl.col("datetime") // resample_ns * resample_ns).alias("bucket"))
    fnd = fundings.group_by("bucket").agg(pl.col("funding_rate").last()).sort("bucket")
    panel = panel.sort("bucket").join_asof(fnd.sort("bucket"), on="bucket", strategy="backward")
    panel = panel.with_columns(pl.col("funding_rate").fill_null(strategy="forward"))

    return panel.drop_nulls(subset=["mid"])


def corr(a: np.ndarray, b: np.ndarray) -> float:
    mask = ~(np.isnan(a) | np.isnan(b))
    if mask.sum() < 10:
        return float("nan")
    return float(np.corrcoef(a[mask], b[mask])[0, 1])


# ── Analyses ──────────────────────────────────────────────────────────────────

def analyze_obi_predictive_power(panel: pl.DataFrame, date: str) -> None:
    log(f"\n### OBI（订单簿失衡）预测能力 — {date}")
    mid = panel["mid"].to_numpy()
    obi = panel["obi"].to_numpy()

    ret_fwd = {}
    for horizon in [1, 5, 10, 30, 60]:
        fwd_ret = np.full(len(mid), np.nan)
        fwd_ret[:-horizon] = (mid[horizon:] - mid[:-horizon]) / mid[:-horizon]
        ret_fwd[horizon] = fwd_ret
        c = corr(obi, fwd_ret)
        log(f"- OBI vs 未来 {horizon}s 收益率相关系数: {c:.4f}")


def analyze_microprice_lead(panel: pl.DataFrame, date: str) -> None:
    log(f"\n### Microprice 领先性分析 — {date}")
    mid = panel["mid"].to_numpy()
    micro = panel["microprice"].to_numpy()
    micro_dev = micro - mid  # microprice相对mid的偏离

    for horizon in [1, 5, 10]:
        fwd_ret = np.full(len(mid), np.nan)
        fwd_ret[:-horizon] = (mid[horizon:] - mid[:-horizon]) / mid[:-horizon]
        c = corr(micro_dev, fwd_ret)
        log(f"- (microprice-mid) vs 未来 {horizon}s mid收益率相关系数: {c:.4f}")


def analyze_return_autocorr(panel: pl.DataFrame, date: str) -> None:
    log(f"\n### 收益率自相关性（动量 vs 均值回归）— {date}")
    mid = panel["mid"].to_numpy()
    ret_1s = np.diff(mid) / mid[:-1]
    for lag in [1, 5, 10, 30]:
        if len(ret_1s) <= lag:
            continue
        c = corr(ret_1s[:-lag], ret_1s[lag:])
        log(f"- 收益率自相关 (lag={lag}s): {c:.4f}")


def analyze_spread(panel: pl.DataFrame, date: str) -> None:
    log(f"\n### 价差 (Spread) 特征 — {date}")
    spread = panel["spread_mean"].to_numpy()
    log(f"- 均值: {np.nanmean(spread):.4f}  中位数: {np.nanmedian(spread):.4f}  "
        f"标准差: {np.nanstd(spread):.4f}")
    log(f"- P10={np.nanpercentile(spread,10):.4f}  P90={np.nanpercentile(spread,90):.4f}")
    wide_frac = float((spread > np.nanmedian(spread) * 2).mean())
    log(f"- 价差 > 2x中位数 的时间占比: {wide_frac*100:.2f}%（潜在的宽价差挂单捕获机会）")


def analyze_tfi(panel: pl.DataFrame, date: str) -> None:
    log(f"\n### 成交流不平衡 (TFI) 信号 — {date}")
    mid = panel["mid"].to_numpy()
    tfi = panel["tfi"].to_numpy()
    for horizon in [1, 5, 10, 30]:
        fwd_ret = np.full(len(mid), np.nan)
        fwd_ret[:-horizon] = (mid[horizon:] - mid[:-horizon]) / mid[:-horizon]
        c = corr(tfi, fwd_ret)
        log(f"- TFI vs 未来 {horizon}s 收益率相关系数: {c:.4f}")


def analyze_large_trade_impact(trades: pl.DataFrame, ob_panel: pl.DataFrame, date: str) -> None:
    log(f"\n### 大单成交冲击与回归 — {date}")
    sizes = trades["size"].to_numpy()
    p90 = np.percentile(sizes, 90)
    p99 = np.percentile(sizes, 99)
    log(f"- 成交量 P90={p90:.3f} ETH, P99={p99:.3f} ETH, 最大单笔={sizes.max():.3f} ETH")

    large = trades.filter(pl.col("size") >= p99)
    log(f"- 超过P99的大单数量: {len(large)}")

    # Price impact: mid price change in the 5s after a large trade vs 5s before
    mid_ts = ob_panel["bucket"].to_numpy()
    mid_val = ob_panel["mid"].to_numpy()
    impacts = []
    reversions = []
    for row in large.iter_rows(named=True):
        t = row["datetime"]
        bucket = t // 1_000_000_000 * 1_000_000_000
        idx = np.searchsorted(mid_ts, bucket)
        if idx <= 0 or idx + 10 >= len(mid_val):
            continue
        pre = mid_val[max(0, idx - 5)]
        at = mid_val[idx]
        post5 = mid_val[min(len(mid_val) - 1, idx + 5)]
        post10 = mid_val[min(len(mid_val) - 1, idx + 10)]
        impact = (at - pre) / pre
        reversion = (post10 - at) / at
        impacts.append(impact)
        reversions.append(reversion)

    if impacts:
        log(f"- 大单后5s即时冲击均值: {np.mean(impacts)*1e4:.2f} bps")
        log(f"- 大单冲击后10s价格回归均值: {np.mean(reversions)*1e4:.2f} bps "
            f"（负值表示部分回吐冲击，存在均值回归特征）")


def analyze_funding(fundings: pl.DataFrame, ob_panel: pl.DataFrame, date: str) -> None:
    log(f"\n### 资金费率特征 — {date}")
    fr = fundings["funding_rate"].to_numpy()
    log(f"- 均值: {fr.mean():.6f}  标准差: {fr.std():.6f}")
    log(f"- 自相关(lag=1, ~20s): {corr(fr[:-1], fr[1:]):.4f}")
    n_sign_change = int((np.diff(np.sign(fr)) != 0).sum())
    log(f"- 符号翻转次数: {n_sign_change} / {len(fr)} 个观测")

    # 资金费率与近期价格动量的关系
    mid = ob_panel["mid"].to_numpy()
    fr_panel = ob_panel["funding_rate"].to_numpy()
    mom = np.full(len(mid), np.nan)
    mom[60:] = (mid[60:] - mid[:-60]) / mid[:-60]  # 过去60s动量
    c = corr(fr_panel, mom)
    log(f"- 资金费率 vs 过去60s价格动量 相关系数: {c:.4f}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    log("# 数据潜在套利/信号机会分析报告")
    log(f"生成时间: {datetime.now().isoformat()}")
    log("")
    log("> 说明：数据集仅包含单一 ETH 永续合约的订单簿、成交与资金费率，")
    log("> 不存在跨市场/跨品种价差，因此本报告中的“套利机会”特指")
    log("> **统计套利与做市信号（statistical / microstructure alpha）**，")
    log("> 而非无风险套利。")

    for date in DATES:
        log(f"\n---\n## {date}")
        data = load_day(DATA_ROOT, date)
        ob, trades, fundings = data["orderbook"], data["trades"], data["fundings"]

        panel = build_panel(ob, trades, fundings)
        log(f"- 1秒重采样后面板行数: {len(panel)}")

        analyze_obi_predictive_power(panel, date)
        analyze_microprice_lead(panel, date)
        analyze_return_autocorr(panel, date)
        analyze_spread(panel, date)
        analyze_tfi(panel, date)
        analyze_large_trade_impact(trades, panel, date)
        analyze_funding(fundings, panel, date)

    log("\n---\n## 综合结论")
    log("详见报告正文分析；关键信号强弱、可行性与风险请参考各小节数值与文字说明。")

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    log(f"\n报告已写入 {REPORT_PATH}")


if __name__ == "__main__":
    main()
